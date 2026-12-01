"""F45 Phase C — Hedge Signal: static-analysis and unit tests.

Tests cover:
  1. Pydantic schema fields (contract verification)
  2. Router registration (3 endpoints present in app)
  3. HedgeSignalService._weekly_stats helper
  4. HedgeSignalService.get_projections — insufficient data path
  5. HedgeSignalService.get_pnl_projection — empty positions path
  6. HedgeSignalService.get_suggestions — no plan path
  7. HedgeSignalService.get_suggestions — negative-all-weeks BUY_PUT guard
  8. Instrument names in suggestions are bare (not FUT-suffixed)
  9. hedge-signal.js exports loadHedgeSignal
 10. fno.html contains sec-hedge-signal and cv-hedge-pnl DOM IDs
 11. main.js binds window.loadHedgeSignal and loads hedge-signal.js
"""
from __future__ import annotations

import ast
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest

from rita.schemas.fno_hedge_signal import (
    GroupPnlProjection,
    HedgePnlResponse,
    HedgeProjectionsResponse,
    HedgeSuggestion,
    HedgeSuggestionsResponse,
    InstrumentProjection,
    WeekProjection,
)
from rita.services.hedge_signal_service import HedgeSignalService, _weekly_stats

REPO_ROOT = Path(__file__).parents[2]
JS_FNO = REPO_ROOT / "dashboard" / "js" / "fno"
HTML = REPO_ROOT / "dashboard" / "fno.html"


# ── 1. Schema field presence ──────────────────────────────────────────────────

def test_week_projection_fields():
    wp = WeekProjection(
        week_num=1, week_date="2026-12-08",
        projected_close=24000.0, projected_low=23800.0, projected_high=24200.0,
    )
    assert wp.week_num == 1
    assert wp.projected_close == 24000.0


def test_instrument_projection_optional_warning():
    ip = InstrumentProjection(underlying="NIFTY", last_close=24000.0, weeks=[])
    assert ip.warning is None


def test_hedge_projections_response_shape():
    resp = HedgeProjectionsResponse(as_of="2026-12-01", instruments=[])
    assert resp.instruments == []


def test_hedge_pnl_response_shape():
    resp = HedgePnlResponse(
        as_of="2026-12-01", has_positions=False, weeks=[], groups=[], portfolio_projected_pnl=[],
    )
    assert not resp.has_positions


def test_hedge_suggestion_all_fields():
    s = HedgeSuggestion(
        instrument="NIFTY", action="BUY_PUT", strike_guidance="ATM-200",
        lot_quantity=2, rationale="bearish", confidence=0.5,
    )
    assert s.action == "BUY_PUT"
    assert s.instrument == "NIFTY"


def test_hedge_suggestions_response_nullable_fields():
    r = HedgeSuggestionsResponse(plan_saved=False, has_positions=False, suggestions=[])
    assert r.monthly_target_inr is None
    assert r.gap_inr is None


# ── 2. Router registration ────────────────────────────────────────────────────

def test_hedge_signal_router_registered_in_main():
    main_text = (REPO_ROOT / "src" / "rita" / "main.py").read_text()
    assert "fno_hedge_signal_router" in main_text


def test_all_three_endpoints_in_router():
    router_text = (
        REPO_ROOT / "src" / "rita" / "api" / "experience" / "fno_hedge_signal.py"
    ).read_text()
    for path in ("/hedge-projections", "/hedge-pnl", "/hedge-suggestions"):
        assert path in router_text, f"Endpoint path missing: {path}"


def test_hedge_suggestions_uses_current_user_id_not_user_id():
    router_text = (
        REPO_ROOT / "src" / "rita" / "api" / "experience" / "fno_hedge_signal.py"
    ).read_text()
    assert "current_user.id" in router_text, "Must use current_user.id (UserModel PK is 'id')"
    assert "current_user.user_id" not in router_text, "user_id attr does not exist on UserModel"


# ── 3. _weekly_stats helper ───────────────────────────────────────────────────

def test_weekly_stats_needs_at_least_6_closes():
    mean, std = _weekly_stats([100.0, 101.0, 102.0])
    assert mean == 0.0
    assert std == pytest.approx(0.01)


def test_weekly_stats_stable_series():
    closes = [100.0] * 30
    mean, std = _weekly_stats(closes)
    assert mean == pytest.approx(0.0)
    assert std == pytest.approx(0.0)


def test_weekly_stats_growing_series():
    # 1% daily growth over 30 days
    closes = [100.0 * (1.01 ** i) for i in range(30)]
    mean, std = _weekly_stats(closes)
    assert mean > 0.0, "growing series should produce positive weekly drift"


# ── 4. get_projections — insufficient data path ───────────────────────────────

def _make_svc() -> HedgeSignalService:
    db = MagicMock()
    svc = HedgeSignalService.__new__(HedgeSignalService)
    svc._db = db
    svc._mdc = MagicMock()
    svc._pnl_repo = MagicMock()
    return svc


def test_get_projections_insufficient_data_returns_empty_weeks():
    svc = _make_svc()
    # Provide only 10 rows for NIFTY; nothing for BANKNIFTY
    today = date(2026, 12, 1)
    rows = [(today, 24000.0)] * 10
    # Patch the SQLAlchemy query chain
    q = MagicMock()
    q.filter.return_value = q
    q.order_by.return_value = q
    q.limit.return_value = q
    q.all.return_value = rows
    svc._db.query.return_value = q

    with patch("rita.services.hedge_signal_service._get_model_action", return_value=(1, None)):
        resp = svc.get_projections(weeks=12)

    nifty_proj = next((i for i in resp.instruments if i.underlying == "NIFTY"), None)
    assert nifty_proj is not None
    assert nifty_proj.weeks == []
    assert nifty_proj.warning is not None


# ── 5. get_pnl_projection — empty positions path ─────────────────────────────

def test_get_pnl_projection_empty_positions_returns_no_positions():
    svc = _make_svc()

    proj_resp = HedgeProjectionsResponse(as_of="2026-12-01", instruments=[])
    with patch.object(svc, "get_projections", return_value=proj_resp):
        svc._pnl_repo.read_all.return_value = []
        result = svc.get_pnl_projection()

    assert not result.has_positions
    assert result.groups == []
    assert result.portfolio_projected_pnl == []


# ── 6. get_suggestions — no plan saved ───────────────────────────────────────

def test_get_suggestions_no_plan_returns_plan_saved_false():
    svc = _make_svc()

    plan = NS(saved=False)
    plan_svc = MagicMock()
    plan_svc.load.return_value = plan

    with patch("rita.services.retirement_plan_service.RetirementPlanService", return_value=plan_svc):
        result = svc.get_suggestions(user_id="u1")

    assert not result.plan_saved
    assert result.suggestions == []
    assert "No Journey plan" in (result.plan_error or "")


# ── 7. get_suggestions — all-negative P&L → at least one BUY_PUT ─────────────

def test_get_suggestions_all_negative_pnl_has_buy_put():
    svc = _make_svc()

    plan = NS(
        saved=True,
        inputs=NS(idx_monthly=500_000.0, idx_rate=0.12),
    )
    plan_svc = MagicMock()
    plan_svc.load.return_value = plan

    # portfolio P&L all negative — gap > 0 triggers suggestions
    pnl_resp = HedgePnlResponse(
        as_of="2026-12-01",
        has_positions=True,
        weeks=["2026-12-08"] * 12,
        groups=[],
        portfolio_projected_pnl=[-1000.0] * 12,
    )

    with (
        patch("rita.services.retirement_plan_service.RetirementPlanService", return_value=plan_svc),
        patch.object(svc, "get_pnl_projection", return_value=pnl_resp),
        patch("rita.services.hedge_signal_service._get_model_action", return_value=(1, None)),
    ):
        result = svc.get_suggestions(user_id="u1")

    actions = [s.action for s in result.suggestions]
    assert "BUY_PUT" in actions, "all-negative projection must include at least one BUY_PUT"


# ── 8. Suggestion instrument names are bare (CR-B1 regression) ───────────────

def test_suggestion_instruments_are_not_fut_suffixed():
    svc = _make_svc()

    plan = NS(
        saved=True,
        inputs=NS(idx_monthly=1_000_000.0, idx_rate=0.12),
    )
    plan_svc = MagicMock()
    plan_svc.load.return_value = plan

    pnl_resp = HedgePnlResponse(
        as_of="2026-12-01",
        has_positions=True,
        weeks=["2026-12-08"] * 12,
        groups=[],
        portfolio_projected_pnl=[0.0] * 12,
    )
    # Force gap > 0: monthly_target = 1_000_000 * 0.12 / 12 = 10_000; 3-month target = 30_000
    # projected_12w = 0 → gap = 30_000 > 0 → suggestions generated
    with (
        patch("rita.services.retirement_plan_service.RetirementPlanService", return_value=plan_svc),
        patch.object(svc, "get_pnl_projection", return_value=pnl_resp),
        patch("rita.services.hedge_signal_service._get_model_action", return_value=(0, None)),
    ):
        result = svc.get_suggestions(user_id="u1")

    for s in result.suggestions:
        assert not s.instrument.endswith("FUT"), (
            f"Instrument '{s.instrument}' must not use FUT suffix for options actions"
        )


# ── 9. JS: hedge-signal.js exports loadHedgeSignal ───────────────────────────

def test_hedge_signal_js_exports_load_hedge_signal():
    js = (JS_FNO / "hedge-signal.js").read_text()
    assert "export async function loadHedgeSignal" in js


def test_hedge_signal_js_calls_hedge_pnl_and_hedge_suggestions():
    js = (JS_FNO / "hedge-signal.js").read_text()
    assert "/api/v1/experience/fno/hedge-pnl" in js
    assert "/api/v1/experience/fno/hedge-suggestions" in js


# ── 10. fno.html DOM IDs ─────────────────────────────────────────────────────

@pytest.mark.parametrize("dom_id", [
    "sec-hedge-signal",
    "cv-hedge-pnl",
    "hedge-suggestion-table",
    "hedge-signal-gap",
    "hedge-signal-plan-status",
    "hedge-signal-status",
])
def test_fno_html_contains_hedge_signal_dom_ids(dom_id):
    html = HTML.read_text()
    assert f'id="{dom_id}"' in html, f"Missing DOM id: {dom_id}"


def test_fno_html_hedge_signal_after_man_advice_panel():
    html = HTML.read_text()
    man_advice_pos = html.find('id="man-advice-panel"')
    hedge_signal_pos = html.find('id="sec-hedge-signal"')
    assert man_advice_pos != -1, "man-advice-panel not found in fno.html"
    assert hedge_signal_pos != -1, "sec-hedge-signal not found in fno.html"
    assert hedge_signal_pos > man_advice_pos, (
        "sec-hedge-signal must appear after man-advice-panel in fno.html"
    )


# ── 11. main.js wiring ────────────────────────────────────────────────────────

def test_main_js_imports_hedge_signal():
    main_js = (JS_FNO / "main.js").read_text()
    assert "hedge-signal.js" in main_js


def test_main_js_window_binding():
    main_js = (JS_FNO / "main.js").read_text()
    assert "window.loadHedgeSignal" in main_js


def test_main_js_section_loader_manoeuvre_includes_hedge_signal():
    main_js = (JS_FNO / "main.js").read_text()
    # The manoeuvre loader line must reference loadHedgeSignal()
    manoeuvre_line = next(
        (ln for ln in main_js.splitlines() if "_sectionLoaders['manoeuvre']" in ln), None
    )
    assert manoeuvre_line is not None, "_sectionLoaders['manoeuvre'] not found"
    assert "loadHedgeSignal" in manoeuvre_line, (
        "loadHedgeSignal must be called in _sectionLoaders['manoeuvre']"
    )
