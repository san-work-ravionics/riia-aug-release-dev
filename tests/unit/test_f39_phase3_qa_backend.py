"""QA gap-fill — F39 Phase 3 backend: kite_market_data edge cases (F46 P4 rewrite),
kite-live route mapping, hedge-plan last_step handling. All Kite calls mocked at
KiteClient level — no live Kite connection and no defunct fno-margin-fetch sidecar.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from rita.services.kite_client import KiteResult
from rita.services.kite_market_data import fetch_kite_quote

_KCF = "rita.services.kite_market_data.KiteGatewayClient.from_settings"
_ROUTE_CLIENT = "rita.api.experience.fno_kite_live.fetch_kite_quote"
_KEY_REPO = "rita.services.hedge_plan_service.UserPortfolioKeyRepo"  # F44 P1: GET logic moved to HedgePlanService
_PLAN_REPO = "rita.services.hedge_plan_service.UserHedgePlanRepo"  # F44 P1: GET logic moved to HedgePlanService
# F40: PUT logic lives in HedgePlanService
_SVC_KEY_REPO = "rita.services.hedge_plan_service.UserPortfolioKeyRepo"
_SVC_PLAN_REPO = "rita.services.hedge_plan_service.UserHedgePlanRepo"


def _kc(quote=None, instruments_nfo=None):
    c = MagicMock()
    c.quote.return_value = quote if quote is not None else KiteResult(reason="kite_error")
    c.instruments_nfo.return_value = instruments_nfo if instruments_nfo is not None else KiteResult(data=[])
    return c


def _quote_data(key: str = "NSE:NIFTY 50", **fields) -> dict:
    return {key: fields}


# ── kite_market_data edge cases (fetch_kite_quote via KiteClient) ─────────────

class TestKiteClientFallbacks:

    def test_both_calls_fail_returns_none(self) -> None:
        kc = _kc(
            quote=KiteResult(reason="not_logged_in"),
            instruments_nfo=KiteResult(reason="not_logged_in"),
        )
        with patch(_KCF, return_value=kc):
            assert fetch_kite_quote("NIFTY") is None

    def test_quote_ok_instruments_fail_returns_ltp_only(self) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=24100.0)),
            instruments_nfo=KiteResult(reason="kite_error"),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r is not None and r["ltp"] == 24100.0 and r["lot_size"] is None

    def test_empty_instrument_list_no_lot_size(self) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=24100.0)),
            instruments_nfo=KiteResult(data=[]),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r is not None and r["lot_size"] is None

    def test_instruments_data_none_does_not_raise(self) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=10.0)),
            instruments_nfo=KiteResult(data=None),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r == {"lot_size": None, "ltp": 10.0, "bid": None, "ask": None}

    def test_malformed_instrument_entries_ignored(self) -> None:
        instr = ["x", None, 3, {"name": "NIFTY", "lot_size": 75}]
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=1.0)),
            instruments_nfo=KiteResult(data=instr),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r["lot_size"] == 75

    @pytest.mark.parametrize("bad", [0, -75, "75", 75.0, True, None])
    def test_invalid_lot_size_values_rejected(self, bad) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=1.0)),
            instruments_nfo=KiteResult(data=[{"name": "NIFTY", "lot_size": bad}]),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r["lot_size"] is None

    def test_ambiguous_lot_size_is_none(self) -> None:
        instr = [{"name": "NIFTY", "lot_size": 75}, {"name": "NIFTY", "lot_size": 25}]
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=1.0)),
            instruments_nfo=KiteResult(data=instr),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r["lot_size"] is None

    def test_other_instrument_contracts_do_not_make_lot_ambiguous(self) -> None:
        instr = [{"name": "NIFTY", "lot_size": 75}, {"name": "BANKNIFTY", "lot_size": 30}]
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=1.0)),
            instruments_nfo=KiteResult(data=instr),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r["lot_size"] == 75

    def test_quote_missing_depth_gives_none_bid_ask(self) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=5.5)),
            instruments_nfo=KiteResult(data=[]),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r == {"lot_size": None, "ltp": 5.5, "bid": None, "ask": None}

    @pytest.mark.parametrize("depth", [{"buy": [], "sell": []}, {"buy": None}, "junk", []])
    def test_quote_odd_depth_shapes_do_not_raise(self, depth) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=5.5, depth=depth)),
            instruments_nfo=KiteResult(data=[]),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY")
        assert r is not None and r["ltp"] == 5.5

    def test_quote_entry_not_a_dict_returns_none(self) -> None:
        kc = _kc(
            quote=KiteResult(data={"NSE:NIFTY 50": "bad_string"}),
            instruments_nfo=KiteResult(data=[]),
        )
        with patch(_KCF, return_value=kc):
            assert fetch_kite_quote("NIFTY") is None

    def test_unexpected_exception_is_swallowed(self) -> None:
        with patch(_KCF, side_effect=RuntimeError("boom")):
            assert fetch_kite_quote("NIFTY") is None

    def test_settings_failure_is_swallowed(self) -> None:
        with patch("rita.services.kite_market_data.get_settings", side_effect=RuntimeError("cfg")):
            with patch(_KCF, side_effect=RuntimeError("cfg")):
                assert fetch_kite_quote("NIFTY") is None

    def test_never_returns_margin_keys(self) -> None:
        kc = _kc(
            quote=KiteResult(data=_quote_data(last_price=1.0, margin={"required": 99})),
            instruments_nfo=KiteResult(data=[{"name": "NIFTY", "lot_size": 75}]),
        )
        with patch(_KCF, return_value=kc):
            r = fetch_kite_quote("NIFTY", strike=24000, option_type="PE", quantity=75)
        assert set(r) == {"lot_size", "ltp", "bid", "ask"}


# ── fno_kite_live route ────────────────────────────────────────────────────────────

@pytest.fixture
def _auth(client):
    from rita.auth import get_current_user
    from rita.main import app
    user = MagicMock()
    user.id = "qa-user"
    app.dependency_overrides[get_current_user] = lambda: user
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.usefixtures("_auth")
class TestKiteLiveRoute:
    def _get(self, client, raw, **params):
        with patch(_ROUTE_CLIENT, return_value=raw) as m:
            resp = client.get("/api/v1/experience/fno/kite-live", params={"instrument_id": "NIFTY", **params})
        return resp, m

    def test_all_none_values_from_client_still_available_but_no_quote_or_margin(self, client) -> None:
        resp, _ = self._get(client, {"lot_size": None, "ltp": None, "bid": None, "ask": None})
        b = resp.json()
        assert resp.status_code == 200
        assert b["available"] is True and b["source"] == "kite"
        assert b["lot_size"] is None and b["quote"] is None and b["margin"] is None

    def test_empty_dict_from_client_does_not_raise(self, client) -> None:
        resp, _ = self._get(client, {})
        assert resp.status_code == 200 and resp.json()["quote"] is None

    def test_partial_quote_only_bid(self, client) -> None:
        resp, _ = self._get(client, {"lot_size": 75, "ltp": None, "bid": 1.5, "ask": None})
        assert resp.json()["quote"] == {"ltp": None, "bid": 1.5, "ask": None}

    def test_margin_partial_keys(self, client) -> None:
        resp, _ = self._get(client, {"lot_size": 75, "span": 1000.0})
        assert resp.json()["margin"] == {"required": None, "span": 1000.0, "exposure": None}

    def test_order_params_forwarded_to_client(self, client) -> None:
        _, m = self._get(client, None, strike=24000.0, option_type="PE", quantity=75, transaction_type="BUY")
        _, kw = m.call_args
        assert (kw["strike"], kw["option_type"], kw["quantity"], kw["transaction_type"]) == (24000.0, "PE", 75, "BUY")

    def test_client_none_is_fallback_with_null_fetched_at(self, client) -> None:
        resp, _ = self._get(client, None)
        b = resp.json()
        assert b["available"] is False and b["source"] == "fallback" and b["fetched_at"] is None

    def test_route_surfaces_margin_unchanged_currency_decision_is_client_side(self, client) -> None:
        # Route does not know the currency: it returns margin.required as-is. The
        # "INR only" rule lives in hedge-workflow-whatif.js (covered by the node flow test).
        resp, _ = self._get(client, {"lot_size": 75, "required": 5000.0})
        assert resp.json()["margin"]["required"] == 5000.0


# ── hedge-plan last_step ───────────────────────────────────────────────────────────

_NOW = datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc)


def _plan(last_step="exposure"):
    p = MagicMock()
    p.key_id, p.hedged_ids, p.coverage = "k", ["RELIANCE"], 40
    p.scenario_tab, p.duration, p.last_step, p.updated_at = "pp", "1y", last_step, _NOW
    p.selections = None
    return p


@pytest.mark.usefixtures("_auth")
class TestHedgePlanLastStep:
    def _put(self, client, db_session, body):
        with (
            patch(_SVC_KEY_REPO) as key_cls,
            patch(_SVC_PLAN_REPO) as plan_cls,
            patch.object(db_session, "commit", wraps=db_session.commit) as commit,
        ):
            key_cls.return_value.find_by_user_id.return_value = MagicMock(key_id="k")
            plan_cls.return_value.find_by_key_id.return_value = _plan()
            resp = client.put("/api/v1/experience/fno/hedge-plan", json=body)
            saved = plan_cls.return_value.upsert.call_args
        return resp, commit, saved

    @pytest.mark.parametrize("step", ["exposure", "recommendation", "whatif", "save"])
    def test_every_known_step_persisted_verbatim(self, client, db_session, step) -> None:
        resp, commit, saved = self._put(
            client, db_session, {"hedged_ids": ["A"], "coverage": 10, "scenario_tab": "ps", "last_step": step})
        assert resp.status_code == 200
        assert saved.args[0].last_step == step and commit.call_count == 1

    @pytest.mark.parametrize("bad", ["", "SAVE", "Save ", "history", "0"])
    def test_unknown_or_miscased_step_treated_as_omitted_not_422(self, client, db_session, bad) -> None:
        resp, _, saved = self._put(
            client, db_session, {"hedged_ids": [], "coverage": 0, "scenario_tab": "pp", "last_step": bad})
        assert resp.status_code == 200
        assert saved.args[0].last_step is None  # F40: unknown = preserve stored value

    def test_null_last_step_preserves(self, client, db_session) -> None:
        resp, _, saved = self._put(
            client, db_session, {"hedged_ids": [], "coverage": 0, "scenario_tab": "pp", "last_step": None})
        assert resp.status_code == 200 and saved.args[0].last_step is None

    def test_non_string_last_step_is_422(self, client, db_session) -> None:
        resp, _, _ = self._put(
            client, db_session, {"hedged_ids": [], "coverage": 0, "scenario_tab": "pp", "last_step": 5})
        assert resp.status_code == 422

    def test_coverage_out_of_range_still_422(self, client, db_session) -> None:
        resp, _, _ = self._put(
            client, db_session, {"hedged_ids": [], "coverage": 101, "scenario_tab": "pp", "last_step": "save"})
        assert resp.status_code == 422

    def test_put_no_portfolio_key_404_no_commit(self, client, db_session) -> None:
        with patch(_SVC_KEY_REPO) as key_cls, patch.object(db_session, "commit", wraps=db_session.commit) as c:
            key_cls.return_value.find_by_user_id.return_value = None
            resp = client.put("/api/v1/experience/fno/hedge-plan",
                              json={"hedged_ids": [], "coverage": 5, "scenario_tab": "pp", "last_step": "save"})
        assert resp.status_code == 404 and c.call_count == 0

    def test_get_saved_last_step_save(self, client) -> None:
        with patch(_KEY_REPO) as key_cls, patch(_PLAN_REPO) as plan_cls:
            key_cls.return_value.find_by_user_id.return_value = MagicMock(key_id="k")
            plan_cls.return_value.find_by_key_id.return_value = _plan("save")
            resp = client.get("/api/v1/experience/fno/hedge-plan")
        assert resp.json()["last_step"] == "save"

    def test_get_legacy_row_with_null_last_step(self, client) -> None:
        p = _plan()
        p.last_step = None
        with patch(_KEY_REPO) as key_cls, patch(_PLAN_REPO) as plan_cls:
            key_cls.return_value.find_by_user_id.return_value = MagicMock(key_id="k")
            plan_cls.return_value.find_by_key_id.return_value = p
            resp = client.get("/api/v1/experience/fno/hedge-plan")
        assert resp.status_code == 200 and resp.json()["last_step"] is None

    def test_get_null_body_when_no_plan_and_when_no_key_never_commits(self, client, db_session) -> None:
        with patch(_KEY_REPO) as key_cls, patch(_PLAN_REPO) as plan_cls, \
                patch.object(db_session, "commit", wraps=db_session.commit) as c:
            key_cls.return_value.find_by_user_id.return_value = MagicMock(key_id="k")
            plan_cls.return_value.find_by_key_id.return_value = None
            r1 = client.get("/api/v1/experience/fno/hedge-plan")
            key_cls.return_value.find_by_user_id.return_value = None
            r2 = client.get("/api/v1/experience/fno/hedge-plan")
        assert r1.status_code == r2.status_code == 200
        assert r1.json() is None and r2.json() is None and c.call_count == 0
