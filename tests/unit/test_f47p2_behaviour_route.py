"""Unit tests — F47 Phase 2: GET /api/v1/experience/fno/manoeuvre/behaviour (read-only, JWT).

In-memory DB via the ``client`` / ``db_session`` fixtures; JWT overridden per test. Covers auth,
422 params, empty DB → 200 with no_history, the reference fixture stored in the DB and read
back through the repositories (default thresholds), no commit / add / delete (session spy +
static), no capture / regroup, banned words on the response.
"""
from __future__ import annotations

import uuid
from dataclasses import fields
from pathlib import Path

import pytest

from rita.models.man_event import ManEventModel
from rita.models.man_group_assignment import ManGroupAssignmentModel
from rita.models.man_pnl_history import ManPnlHistoryModel
from tests.unit.fixtures import f47p2_reference_history as ref

URL = "/api/v1/experience/fno/manoeuvre/behaviour"
ROOT = Path(__file__).resolve().parents[2]
BANNED = ("should", "recommend", "buy", "sell", "advice")


@pytest.fixture()
def authed(client):
    from rita.auth import get_current_user
    from rita.main import app

    app.dependency_overrides[get_current_user] = lambda: object()
    yield client
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture()
def fixed_today(authed, db_session):
    """The service with TODAY of the reference fixture (the route default is the IST date)."""
    from rita.api.experience import fno_manoeuvre_behaviour as route
    from rita.main import app
    from rita.services.man_behaviour_service import ManBehaviourService

    app.dependency_overrides[route._get_service] = lambda: ManBehaviourService(
        db_session, today=ref.TODAY)
    yield authed
    app.dependency_overrides.pop(route._get_service, None)


def _seed(db):
    from rita.services.man_behaviour_builder import BEvent

    for e in ref.EVENTS:
        data = {f.name: getattr(e, f.name) for f in fields(BEvent)}
        db.add(ManEventModel(**data, full=e.instrument or "roll", console_confirmed=False,
                             anchor=False))
    for r in ref.PNL_ROWS:
        db.add(ManPnlHistoryModel(history_id=str(uuid.uuid4()), date=r.date,
                                  underlying=r.underlying, expiry_month=r.expiry_month,
                                  group_id=r.group_id, group_name=r.group_name,
                                  pnl_now=r.pnl_now, lot_count=r.lot_count))
    db.add(ManPnlHistoryModel(history_id=str(uuid.uuid4()), date=ref.PNL_ROWS[0].date,
                              underlying=ref.UND, expiry_month=ref.MONTH, group_id="total",
                              group_name=None, pnl_now=600.0, lot_count=4))
    db.add(ManGroupAssignmentModel(
        assignment_id=str(uuid.uuid4()), underlying=ref.UND, expiry_month=ref.MONTH,
        group_state={g.group_id: {"name": g.name, "view": g.view} for g in ref.GROUPS},
        assign={}))
    db.commit()


def test_jwt_required(client):
    assert client.get(URL + "?und=NIFTY").status_code == 401


@pytest.mark.parametrize("qs", [
    "", "?und=nifty", "?und=NIFTY&month=DECEMBER", "?und=NIFTY&month=dec",
    "?und=NIFTY&ym=2026-1", "?und=NIFTY&ym=2026-13", "?und=NIFTY&month=JAN&ym=2026-12",
    "?und=NIFTY&group=pool", "?und=NIFTY&group=POOL", "?und=NIFTY&group=a%20b",
    "?und=NIFTY&group=" + "x" * 33,
])
def test_bad_params_are_422(authed, qs):
    assert authed.get(URL + qs).status_code == 422


def test_empty_db_is_200_with_no_history(authed):
    r = authed.get(URL + "?und=NIFTY&month=DEC")
    assert r.status_code == 200
    body = r.json()
    assert (body["und"], body["month"], body["ym"], body["group"]) == ("NIFTY", "DEC", None, None)
    for pat in ("rolling", "exit_timing", "loss_response", "group_outcome"):
        assert body[pat]["overall"]["status"] == "no_history"
        assert body[pat]["overall"]["count"] == 0
        assert body[pat]["by_group"] == []
    assert body["source"]["event_count"] == 0 and body["source"]["first_event_date"] is None
    assert body["group_outcome"]["units"] == [] and body["group_outcome"]["units_withheld"] == 0
    assert body["thresholds"]["min_rolls"] == 3 and body["thresholds"]["min_exits"] == 5


def test_stored_reference_history_through_the_repositories(fixed_today, db_session):
    _seed(db_session)
    body = fixed_today.get(URL + "?und=NIFTY&month=DEC").json()
    exp = ref.EXPECTED_REF
    assert body["source"] == exp["source"]          # total row not read (24 group rows)
    assert {k: v for k, v in body["excluded"].items()} == exp["excluded"]
    st = ref.EXPECTED_DEFAULT_STATUS
    for pat in ("rolling", "exit_timing", "loss_response"):
        got = {"overall": (body[pat]["overall"]["status"], body[pat]["overall"]["count"],
                           body[pat]["overall"]["needed"])}
        got.update({b["group_id"]: (b["status"], b["count"], b["needed"])
                    for b in body[pat]["by_group"]})
        assert got == st[pat], pat
    assert body["group_outcome"]["units"] == [] and body["group_outcome"]["units_withheld"] == 2
    assert body["rolling"]["overall"]["roll_effect"] == exp["rolling"]["overall"]["roll_effect"]


def test_ym_and_group_filters(fixed_today, db_session):
    _seed(db_session)
    body = fixed_today.get(URL + "?und=NIFTY&ym=2026-12&group=g2").json()
    assert (body["month"], body["ym"], body["group"]) == (None, "2026-12", "g2")
    assert body["source"]["event_count"] == 22
    assert [b["group_id"] for b in body["rolling"]["by_group"]] == ["g2"]
    other = fixed_today.get(URL + "?und=NIFTY&ym=2025-12").json()
    assert other["source"]["event_count"] == 0
    assert fixed_today.get(URL + "?und=BANKNIFTY").json()["source"]["event_count"] == 0


def test_route_never_commits_adds_or_deletes(fixed_today, db_session, monkeypatch):
    _seed(db_session)
    calls = []
    for name in ("commit", "add", "add_all", "delete"):
        monkeypatch.setattr(db_session, name, lambda *a, _n=name, **k: calls.append(_n))
    assert fixed_today.get(URL + "?und=NIFTY").status_code == 200
    assert calls == []


def test_route_never_captures_or_regroups(fixed_today, db_session, monkeypatch):
    from rita.services import man_event_service as mes

    hit = []
    for name in ("capture_kite", "regroup", "detect_rolls", "ingest_console"):
        monkeypatch.setattr(mes.ManEventService, name,
                            lambda *a, _n=name, **k: hit.append(_n), raising=False)
    _seed(db_session)
    assert fixed_today.get(URL + "?und=NIFTY&month=DEC").status_code == 200
    assert hit == []


def test_route_and_service_modules_have_no_write_calls():
    for rel in ("src/rita/api/experience/fno_manoeuvre_behaviour.py",
                "src/rita/services/man_behaviour_service.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        for banned in (".commit(", ".add(", ".add_all(", ".delete(", "add_task(",
                       "capture_kite", "regroup(", "detect_rolls("):
            assert banned not in src, (rel, banned)
    route = (ROOT / "src/rita/api/experience/fno_manoeuvre_behaviour.py").read_text(
        encoding="utf-8")
    assert "get_current_user" in route and "experience" in route


def _strings(obj, key=None, parent=None):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, k, obj
            yield from _strings(v, k, obj)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v, key, parent)
    elif isinstance(obj, str):
        yield key, obj, parent


def test_no_banned_words_in_response(fixed_today, db_session):
    _seed(db_session)
    for qs in ("?und=NIFTY&month=DEC", "?und=NIFTY&month=FEB"):
        for key, value, parent in _strings(fixed_today.get(URL + qs).json()):
            if key in ("group_names", "group_name", "view") or (
                    key == "key" and (parent or {}).get("key_kind") == "view"):
                continue
            assert not any(w in value.lower() for w in BANNED), (key, value)


def test_response_top_level_fields_match_the_design(authed):
    body = authed.get(URL + "?und=NIFTY").json()
    assert set(body) == {"und", "month", "ym", "group", "today", "source", "thresholds",
                         "excluded", "basis", "rolling", "exit_timing", "loss_response",
                         "group_outcome"}
    assert set(body["group_outcome"]) == {"overall", "by_group", "by_view", "units",
                                          "units_withheld"}
    assert set(body["exit_timing"]) == {"overall", "by_group", "unattributed"}
    assert set(body["thresholds"]) == {
        "min_rolls", "min_exits", "min_loss_episodes", "min_closed_groups",
        "roll_tested_band_pct", "exit_dte_buckets", "early_exit_min_dte", "loss_trigger_pnl",
        "loss_response_window_trading_days", "close_pnl_max_gap_trading_days",
        "roll_window_trading_days"}
    assert body["excluded"]["limitations"] == [
        "c5_symbol_alias_duplicates_detected_by_trade_id",
        "r2a2_import_gap_may_misclassify_fills", "r2a3_full_history_read_per_call"]
