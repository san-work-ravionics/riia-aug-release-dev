"""Unit tests — F47 Phase 1: GET /api/v1/experience/fno/manoeuvre/events (read-only, JWT).

In-memory DB via the ``client`` / ``db_session`` fixtures; JWT overridden per test. Covers auth,
filters (group, pool, split candidates, ym, types), empty → 200, 422 on bad params, no commit.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest

from rita.models.man_event import ManEventModel

URL = "/api/v1/experience/fno/manoeuvre/events"


@pytest.fixture()
def authed(client):
    from rita.auth import get_current_user
    from rita.main import app

    app.dependency_overrides[get_current_user] = lambda: object()
    yield client
    app.dependency_overrides.pop(get_current_user, None)


def _row(db, key, etype, *, group=None, basis="pool", cands=None, minute=0, ym="2027-01",
         und="NIFTY", month="JAN"):
    ts = datetime(2027, 1, 5, 10, minute)
    db.add(ManEventModel(
        event_id=str(uuid.uuid4()), fill_key=key, source="kite_trades", event_type=etype,
        event_ts=ts, event_date=ts.date(), underlying=und, expiry_month=month, expiry_ym=ym,
        expiry_date=date(2027, 1, 28), instrument="NIFTY27JAN26000CE", full="NIFTY 26000 CE JAN",
        group_id=group, group_basis=basis, group_candidates=cands, console_confirmed=False,
        anchor=False))
    db.commit()


def test_jwt_required(client):
    assert client.get(URL + "?und=NIFTY&month=JAN").status_code == 401


def test_empty_tile_is_200_with_empty_list(authed):
    r = authed.get(URL + "?und=NIFTY&month=FEB")
    assert r.status_code == 200
    assert r.json() == {"und": "NIFTY", "month": "FEB", "ym": None, "group": None, "count": 0,
                        "events": []}


@pytest.mark.parametrize("qs", [
    "", "?und=NIFTY", "?month=JAN", "?und=nifty&month=JAN", "?und=NIFTY&month=JANUARY",
    "?und=NIFTY&month=JAN&ym=2027-1", "?und=NIFTY&month=JAN&types=buy",
    "?und=NIFTY&month=JAN&group=" + "x" * 33,
])
def test_bad_params_are_422(authed, qs):
    assert authed.get(URL + qs).status_code == 422


def test_order_and_iso_ist_times(authed, db_session):
    _row(db_session, "b", "close", group="spread", basis="inherited", minute=5)
    _row(db_session, "a", "open", group="spread", basis="assigned", minute=5)
    _row(db_session, "c", "open", minute=1)
    body = authed.get(URL + "?und=NIFTY&month=JAN").json()
    assert body["count"] == 3
    assert [e["event_type"] for e in body["events"]] == ["open", "open", "close"]
    assert body["events"][0]["event_ts"] == "2027-01-05T10:01:00+05:30"
    assert body["events"][1]["event_ts"].endswith("+05:30")
    assert body["events"][0]["expiry_date"] == "2027-01-28"


def test_group_pool_and_split_filters(authed, db_session):
    _row(db_session, "g", "open", group="spread", basis="assigned")
    _row(db_session, "p", "open", minute=1)
    _row(db_session, "s", "open", basis="split", cands=["hedge", "spread"], minute=2)
    _row(db_session, "h", "open", group="hedge", basis="assigned", minute=3)
    spread = authed.get(URL + "?und=NIFTY&month=JAN&group=spread").json()
    assert sorted(e["group_basis"] for e in spread["events"]) == ["assigned", "split"]
    assert spread["group"] == "spread"
    pool = authed.get(URL + "?und=NIFTY&month=JAN&group=pool").json()
    assert {e["group_basis"] for e in pool["events"]} == {"pool", "split"}
    assert all(e["group_id"] is None for e in pool["events"])


def test_types_and_ym_filters(authed, db_session):
    _row(db_session, "o", "open")
    _row(db_session, "c", "close", minute=1)
    _row(db_session, "old", "open", ym="2026-01", minute=2)
    r = authed.get(URL + "?und=NIFTY&month=JAN&types=close").json()
    assert [e["event_type"] for e in r["events"]] == ["close"]
    r = authed.get(URL + "?und=NIFTY&month=JAN&ym=2026-01").json()
    assert r["count"] == 1 and r["ym"] == "2026-01"


def test_other_tiles_are_not_returned(authed, db_session):
    _row(db_session, "x", "open", und="BANKNIFTY")
    assert authed.get(URL + "?und=NIFTY&month=JAN").json()["count"] == 0


def test_route_never_commits(authed, db_session, monkeypatch):
    _row(db_session, "a", "open")
    calls = []
    monkeypatch.setattr(db_session, "commit", lambda: calls.append(1))
    assert authed.get(URL + "?und=NIFTY&month=JAN").status_code == 200
    assert calls == []


# QA contract check: the design's ManEventOut field list (brief, API contract route 1), written
# out here rather than read from the schema, so a dropped or renamed field fails.
_DESIGN_EVENT_FIELDS = {
    "event_id", "event_type", "source", "console_confirmed", "event_ts", "event_date",
    "instrument", "full", "lot_key", "instrument_type", "strike", "txn", "qty_units", "lots",
    "lot_size", "price", "position_before", "position_after", "position_side", "realised_pnl",
    "spot", "spot_basis", "dte", "expiry_date", "expiry_ym", "group_id", "group_basis",
    "group_candidates", "from_group", "to_group", "group_pnl", "group_pnl_date", "trade_id",
    "order_id", "roll_id", "roll_role", "roll_close_event_id", "roll_open_event_id",
    "roll_trading_days", "roll_window_basis", "roll_strike_shift", "notes",
}


def test_qa_contract_response_fields_match_the_design(authed, db_session):
    _row(db_session, "a", "open", group="spread", basis="assigned")
    body = authed.get(URL + "?und=NIFTY&month=JAN&group=spread&ym=2027-01").json()
    assert set(body) == {"und", "month", "ym", "group", "count", "events"}
    (ev,) = body["events"]
    assert set(ev) == _DESIGN_EVENT_FIELDS
    assert len(_DESIGN_EVENT_FIELDS) == 42
    for internal in ("fill_key", "user_id", "exchange_order_id", "anchor", "underlying",
                     "expiry_month", "recorded_at", "updated_at"):
        assert internal not in ev


def test_route_module_has_no_write_calls():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "src" / "rita" / "api" / "experience"
           / "fno_manoeuvre_events.py").read_text(encoding="utf-8")
    import ast

    # Check the code, not the docstring (it says "no ``db.commit()``").
    called = {n.func.attr for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    for banned in ("commit", "add", "delete", "add_task"):
        assert banned not in called
