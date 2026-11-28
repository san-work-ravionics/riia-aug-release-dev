"""Unit tests — F47 Phase 1: Manoeuvre event history service + capture task.

In-memory SQLite (``db_session``), fake Kite results (no network), fake Console rows (no real
trade data). Covers idempotency (capture twice, Console re-import, Kite + Console same fill,
roll re-detection, closed-legs fine-tune), plan-denied capture, unknown cost, regroup after a page
assign and the never-raise background task.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from rita.config import get_settings
from rita.models.fno_import import FnoImportRunModel, FnoTradeModel
from rita.models.man_closed_leg import ManClosedLegModel
from rita.models.man_event import ManEventModel
from rita.models.market_data import MarketDataCacheModel
from rita.repositories.kite_session_file import IST
from rita.repositories.man_closed_leg import ManClosedLegRepository
from rita.repositories.man_group_assignment import ManGroupAssignmentRepository
from rita.schemas.man_closed_leg import ManClosedLegsRecordRequest
from rita.schemas.manoeuvres import ManoeuvreCreate
from rita.services import man_event_capture as cap
from rita.services.man_closed_leg_service import ManClosedLegService
from rita.services.man_event_service import ManEventService

SYM_A = "NIFTY27JAN26000CE"
SYM_B = "NIFTY27JAN25800CE"
FULL_A = "NIFTY 26000 CE JAN"
FULL_B = "NIFTY 25800 CE JAN"
NOW = datetime(2027, 1, 5, 12, 0, tzinfo=IST)


def _ok(data):
    return SimpleNamespace(ok=True, data=data, reason=None, message=None)


def _fail(reason="kite_error", message="Kite refused order history (permission)."):
    return SimpleNamespace(ok=False, data=None, reason=reason, message=message)


def _trade(tid, sym, txn, qty, px, when):
    return {"trade_id": tid, "order_id": "O" + tid, "exchange": "NFO", "tradingsymbol": sym,
            "transaction_type": txn, "quantity": qty, "average_price": px, "fill_timestamp": when}


def _bundle(trades, net, orders=()):
    return SimpleNamespace(trades=_ok(list(trades)), orders=_ok(list(orders)),
                           positions=_ok({"net": list(net)}), instruments=None, quote=None)


def _net(sym, qty, overnight=0):
    return {"exchange": "NFO", "tradingsymbol": sym, "quantity": qty, "overnight_quantity": overnight}


ROLL_TRADES = [
    _trade("1", SYM_A, "SELL", 75, 100.0, "2027-01-05 10:00:00"),
    _trade("2", SYM_A, "BUY", 75, 60.0, "2027-01-05 11:00:00"),
    _trade("3", SYM_B, "SELL", 75, 150.0, "2027-01-05 11:01:00"),
]
ROLL_NET = [_net(SYM_A, 0), _net(SYM_B, -75)]


def _assign(db, mapping):
    ManGroupAssignmentRepository(db).save_for_und_month("NIFTY", "JAN", {}, mapping)


def _events(db):
    return db.query(ManEventModel).order_by(ManEventModel.event_ts, ManEventModel.fill_key).all()


def _console(db, *rows, symbol=SYM_A, ym="2027-01", expiry=date(2027, 1, 28), pad=True):
    """Fake Console fills of one contract. ``pad`` adds one earlier fill of an unsupported
    underlying (skipped by the back-fill) so the user's import history starts before these rows
    — otherwise the first cycle is ``opening_unknown`` by design (code review C3)."""
    if db.get(FnoImportRunModel, "run1") is None:
        db.add(FnoImportRunModel(id="run1", user_id="u1", kind="tradebook", file_name="tb.csv",
                                 file_sha256="0" * 64, file_size=1, status="ok"))
    if pad:
        rows = (("PAD1", date(2025, 6, 1), "buy", 1, 1.0, 10, "SENSEX"),) + rows
    for tid, day, side, qty, px, hour, *und in rows:
        db.add(FnoTradeModel(
            user_id="u1", import_run_id="run1", symbol=symbol, trade_date=day, trade_type=side,
            quantity=qty, price=px, trade_id=tid, order_id="O" + tid,
            order_execution_time=datetime(day.year, day.month, day.day, hour),
            underlying=und[0] if und else "NIFTY", instrument_type="CE", strike=26000,
            expiry_ym=ym, expiry_date=expiry, parse_status="ok"))
    db.commit()


TODAY = NOW.date()          # the JAN tile shows the Jan 2027 contract on this day


def _svc(db):
    return ManEventService(db, today=TODAY)


# ── Kite capture ──────────────────────────────────────────────────────────────

def test_capture_twice_adds_no_rows(db_session):
    _assign(db_session, {f"{FULL_A}_L1": "spread", f"{FULL_B}_L1": "spread"})
    first = _svc(db_session).capture_kite("NIFTY", "JAN", _bundle(ROLL_TRADES, ROLL_NET), NOW)
    n = db_session.query(ManEventModel).count()
    second = _svc(db_session).capture_kite("NIFTY", "JAN", _bundle(ROLL_TRADES, ROLL_NET), NOW)
    assert first.captured == 3 and first.rolls == 1
    assert second.captured == 0 and second.rolls == 0
    assert db_session.query(ManEventModel).count() == n == 4          # 3 fills + 1 roll


def test_capture_types_realised_and_roll_links(db_session):
    _assign(db_session, {f"{FULL_A}_L1": "spread", f"{FULL_B}_L1": "spread"})
    _svc(db_session).capture_kite("NIFTY", "JAN", _bundle(ROLL_TRADES, ROLL_NET), NOW)
    open_a, close_a, open_b, roll = _events(db_session)
    assert (open_a.event_type, close_a.event_type, open_b.event_type, roll.event_type) == (
        "open", "close", "open", "roll")
    assert close_a.realised_pnl == 3000.0 and close_a.position_side == "short"   # gross FIFO
    assert open_a.anchor and open_a.position_before == 0
    assert roll.source == "derived" and roll.group_id == "spread"
    assert (roll.roll_close_event_id, roll.roll_open_event_id) == (close_a.event_id, open_b.event_id)
    assert close_a.roll_id == open_b.roll_id == roll.event_id
    assert (close_a.roll_role, open_b.roll_role) == ("close", "open")
    assert roll.roll_strike_shift == -200.0 and roll.roll_trading_days == 0


def test_roll_removed_when_a_member_changes_group(db_session):
    _assign(db_session, {f"{FULL_A}_L1": "spread", f"{FULL_B}_L1": "spread"})
    svc = _svc(db_session)
    svc.capture_kite("NIFTY", "JAN", _bundle(ROLL_TRADES, ROLL_NET), NOW)
    open_b = next(e for e in _events(db_session) if e.instrument == SYM_B)
    open_b.group_id = "hedge"
    db_session.commit()
    assert _svc(db_session).detect_rolls("NIFTY", "JAN") == 0
    assert not [e for e in _events(db_session) if e.event_type == "roll"]
    assert all(e.roll_id is None for e in _events(db_session))


def test_plan_denied_capture_is_skipped(db_session):
    res = _svc(db_session).capture_kite(
        "NIFTY", "JAN", SimpleNamespace(trades=_fail()), NOW)
    assert res.reason == "kite_error" and "permission" in res.message
    assert res.captured == 0 and db_session.query(ManEventModel).count() == 0


def test_closed_legs_put_still_works_when_capture_cannot_read_kite(client, db_session):
    # conftest points the background capture at an unconfigured Kite client + a throwaway DB.
    body = {"month": "JAN", "und": "NIFTY", "legs": [
        {"instrument": SYM_A, "full": FULL_A, "group_id": "spread", "lot_count": 1,
         "realised_pnl": 3000.0}]}
    r = client.put("/api/v1/portfolio/man-closed-legs", json=body)
    assert r.status_code == 200
    assert r.json()["status"] == "ok" and r.json()["events_capture"] == "scheduled"
    assert db_session.query(ManClosedLegModel).count() == 1
    assert db_session.query(ManEventModel).count() == 0          # never the request session


def test_realised_is_null_when_cost_unknown(db_session):
    trades = [_trade("9", SYM_A, "BUY", 75, 60.0, "2027-01-05 10:00:00")]
    _svc(db_session).capture_kite(
        "NIFTY", "JAN", _bundle(trades, [_net(SYM_A, 0, overnight=-75)]), NOW)
    (e,) = _events(db_session)
    assert e.event_type == "close" and e.anchor and e.position_before == -75
    assert e.realised_pnl is None


def test_position_mismatch_and_open_order_notes(db_session):
    trades = [_trade("5", SYM_A, "SELL", 75, 100.0, "2027-01-05 10:00:00")]
    orders = [{"order_id": "O5", "status": "OPEN"}]
    _svc(db_session).capture_kite(
        "NIFTY", "JAN", _bundle(trades, [_net(SYM_A, -150)], orders), NOW)
    (e,) = _events(db_session)
    assert "position_mismatch" in e.notes and "partial_fill_order_open" in e.notes


# ── Console back-fill ─────────────────────────────────────────────────────────

def test_kite_then_console_is_one_confirmed_row(db_session):
    trades = [_trade("11", SYM_A, "BUY", 75, 61.0, "2027-01-05 11:00:05")]
    _svc(db_session).capture_kite(
        "NIFTY", "JAN", _bundle(trades, [_net(SYM_A, 0, overnight=-75)]), NOW)
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    res = _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    assert res.captured == 1 and res.updated == 1
    opened, closed = _events(db_session)
    assert opened.source == "console_import" and opened.event_type == "open"
    assert closed.source == "kite_trades" and closed.console_confirmed
    assert closed.price == 60.0 and "console_price_differs" in closed.notes   # tradebook wins
    assert closed.realised_pnl == 4500.0                                       # cost now known


def test_console_reimport_adds_no_rows(db_session):
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    svc = _svc(db_session)
    first = svc.ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    n_events = db_session.query(ManEventModel).count()
    n_legs = db_session.query(ManClosedLegModel).count()
    second = _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    assert first.captured == 2 and second.captured == 0 and second.updated == 0
    assert db_session.query(ManEventModel).count() == n_events == 2
    assert db_session.query(ManClosedLegModel).count() == n_legs == 1
    (leg,) = db_session.query(ManClosedLegModel).all()
    assert leg.source == "order_history" and leg.realised_pnl == 4500.0


def test_fine_tune_never_double_counts_a_kite_closed_leg(db_session):
    ManClosedLegRepository(db_session).replace_day(date(2027, 1, 5), "NIFTY", "JAN", [
        {"instrument": SYM_A, "full": FULL_A, "group_id": "spread", "lot_count": 1,
         "realised_pnl": 4400.0, "source": "kite_positions"}])
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    legs = db_session.query(ManClosedLegModel).all()
    assert [(c.source, c.realised_pnl) for c in legs] == [("kite_positions", 4400.0)]


def test_console_close_with_unknown_cost_adds_no_closed_leg(db_session):
    # Kite saw a carried short closed today (anchored, no stored opening fill); the Console file
    # holds only that close, so the cost stays unknown → no order_history leg, no estimate.
    trades = [_trade("11", SYM_A, "BUY", 75, 60.0, "2027-01-05 11:00:00")]
    _svc(db_session).capture_kite(
        "NIFTY", "JAN", _bundle(trades, [_net(SYM_A, 0, overnight=-75)]), NOW)
    _console(db_session, ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    (e,) = _events(db_session)
    assert e.event_type == "close" and e.console_confirmed and e.realised_pnl is None
    assert db_session.query(ManClosedLegModel).count() == 0


def test_replace_day_keeps_other_sources_and_kite_wins_same_day(db_session):
    repo = ManClosedLegRepository(db_session)
    day = date(2027, 1, 5)
    for instr in (SYM_A, SYM_B):
        repo.insert_order_history({"closed_on": day, "underlying": "NIFTY", "expiry_month": "JAN",
                                   "instrument": instr, "full": instr, "group_id": None,
                                   "lot_count": 1, "realised_pnl": 1.0})
    db_session.commit()
    repo.replace_day(day, "NIFTY", "JAN", [
        {"instrument": SYM_A, "full": FULL_A, "group_id": None, "lot_count": 1,
         "realised_pnl": 2.0, "source": "kite_positions"}])
    rows = {(c.instrument, c.source) for c in db_session.query(ManClosedLegModel).all()}
    assert rows == {(SYM_A, "kite_positions"), (SYM_B, "order_history")}
    assert repo.exists_near("NIFTY", "JAN", SYM_B, date(2027, 1, 4), day)
    assert not repo.exists_near("NIFTY", "JAN", SYM_B, date(2027, 1, 6), date(2027, 1, 7))


def test_sample_trade_ids_and_disabled_backfill_are_skipped(db_session, monkeypatch):
    _console(db_session, ("SMP1", date(2027, 1, 4), "sell", 75, 120.0, 10), pad=False)
    res = _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    assert res.captured == 0 and res.skipped == 1
    svc = _svc(db_session)
    monkeypatch.setattr(svc._cfg, "console_backfill_enabled", False)
    assert svc.ingest_console("u1", None, None).reason == "disabled"


def test_console_hook_failure_rolls_back_and_never_raises(db_session, monkeypatch):
    from rita.services import fno_import_service as fis
    from rita.services.man_event_service import ManEventService as Svc

    svc = fis.FnoImportService(db_session)
    monkeypatch.setattr(svc, "is_sample_data", lambda uid: False)

    def boom(self, *a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(Svc, "ingest_console", boom)
    rolled = []
    monkeypatch.setattr(db_session, "rollback", lambda: rolled.append(True))
    svc._ingest_man_events("u1", SimpleNamespace(period_from=None, period_to=None, rows_parsed=1))
    assert rolled == [True]


# ── Page action → regroup ─────────────────────────────────────────────────────

def test_regroup_after_page_assign(db_session):
    lot = get_settings().instruments.nifty.lot_size             # one lot, never hardcoded
    trades = [_trade("1", SYM_A, "SELL", lot, 100.0, "2027-01-05 10:00:00")]
    _svc(db_session).capture_kite("NIFTY", "JAN", _bundle(trades, [_net(SYM_A, -lot)]), NOW)
    (e,) = _events(db_session)
    assert e.group_id is None and e.group_basis == "pool"
    _assign(db_session, {f"{FULL_A}_L1": "spread"})
    payload = ManoeuvreCreate(timestamp=NOW, date=NOW.date(), month="JAN", action="assign",
                              lot_key=f"{FULL_A}_L1", to_group="spread", und="NIFTY",
                              nifty_spot=25900.0)
    assert _svc(db_session).record_page_action(payload, "m-1", NOW)
    fill, page = sorted(_events(db_session), key=lambda x: x.source != "kite_trades")
    assert (fill.group_id, fill.group_basis) == ("spread", "assigned")
    assert page.source == "page" and page.event_type == "assign" and page.spot == 25900.0
    assert page.expiry_date == fill.expiry_date and page.lot_key == f"{FULL_A}_L1"
    _svc(db_session).record_page_action(payload, "m-1", NOW)        # idempotent
    assert db_session.query(ManEventModel).filter(ManEventModel.source == "page").count() == 1


# ── Background task ───────────────────────────────────────────────────────────

def test_run_capture_task_never_raises(monkeypatch):
    def broken():
        raise RuntimeError("db down")
    cap.reset_bundle_cache()
    monkeypatch.setattr(cap, "_session_factory", broken)
    cap.run_capture_task("NIFTY", "JAN")                           # logs, does not raise


def test_bundle_is_one_kite_read_per_ttl(monkeypatch):
    calls = []

    class Fake:
        def trades(self):
            calls.append("trades")
            return _ok([])

        def orders(self):
            calls.append("orders")
            return _ok([])

        def positions(self):
            calls.append("positions")
            return _ok({"net": []})

        def instruments_nfo(self):
            calls.append("instruments")
            return _ok([])

        def quote(self, symbols):
            calls.append("quote")
            return _ok({})

    cap.reset_bundle_cache()
    try:
        first = cap.fetch_kite_bundle(Fake(), NOW)
        second = cap.fetch_kite_bundle(Fake(), NOW)
        assert first is second
        assert calls == ["trades", "orders", "positions", "instruments", "quote"]
    finally:
        cap.reset_bundle_cache()


def test_bundle_stops_after_failed_trades():
    class Denied:
        def trades(self):
            return _fail()

        def __getattr__(self, name):
            raise AssertionError(f"{name} must not be called")

    cap.reset_bundle_cache()
    try:
        b = cap.fetch_kite_bundle(Denied(), NOW)
        assert not b.trades.ok and b.orders is None
    finally:
        cap.reset_bundle_cache()


@pytest.mark.parametrize("tile", [("SENSEX", "JAN"), ("NIFTY", "XYZ")])
def test_unsupported_tile_is_skipped(db_session, tile):
    res = _svc(db_session).capture_kite(*tile, _bundle(ROLL_TRADES, ROLL_NET), NOW)
    assert res.reason == "unsupported_tile" and db_session.query(ManEventModel).count() == 0


# ── Code review fixes ─────────────────────────────────────────────────────────

def test_c1_past_year_console_fill_never_reaches_the_live_tile(db_session):
    # A Jan 2026 contract (same "NIFTY 26000 CE JAN" label) traded a year before the live Jan
    # 2027 contract: stored as history, never assigned from today's groups, no closed leg.
    _assign(db_session, {f"{FULL_A}_L1": "spread"})
    _console(db_session, ("20", date(2026, 1, 5), "sell", 75, 120.0, 10),
             ("21", date(2026, 1, 6), "buy", 75, 60.0, 11),
             symbol="NIFTY26JAN26000CE", ym="2026-01", expiry=date(2026, 1, 27))
    _svc(db_session).ingest_console("u1", None, date(2026, 1, 31))
    evs = _events(db_session)
    assert [e.event_type for e in evs] == ["open", "close"]
    assert all(e.expiry_ym == "2026-01" and e.expiry_month == "JAN" for e in evs)
    assert all(e.group_id is None and e.group_basis == "pool" for e in evs)
    assert evs[1].realised_pnl == 4500.0                # history keeps its FIFO value
    assert db_session.query(ManClosedLegModel).count() == 0


def test_c1_live_contract_console_fill_still_writes_its_leg(db_session):
    _assign(db_session, {f"{FULL_A}_L1": "spread"})
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    _svc(db_session).ingest_console("u1", None, date(2027, 1, 31))
    (leg,) = db_session.query(ManClosedLegModel).all()
    assert leg.group_id == "spread" and leg.source == "order_history"


def test_c1_regroup_on_a_page_assign_leaves_past_year_fills_alone(db_session):
    _console(db_session, ("20", date(2026, 1, 5), "sell", 75, 120.0, 10),
             symbol="NIFTY26JAN26000CE", ym="2026-01", expiry=date(2026, 1, 27))
    _svc(db_session).ingest_console("u1", None, None)
    _assign(db_session, {f"{FULL_A}_L1": "spread"})
    assert _svc(db_session).regroup("NIFTY", "JAN") == 0
    (e,) = _events(db_session)
    assert e.group_basis == "pool"


def test_c2_kite_refresh_next_day_removes_the_console_leg_of_the_previous_day(db_session):
    repo = ManClosedLegRepository(db_session)
    d, d1 = date(2027, 1, 4), date(2027, 1, 5)
    repo.insert_order_history({"closed_on": d, "underlying": "NIFTY", "expiry_month": "JAN",
                               "instrument": SYM_A, "full": FULL_A, "group_id": "spread",
                               "lot_count": 1, "realised_pnl": 4500.0})
    db_session.commit()
    ManClosedLegService(db_session).record(ManClosedLegsRecordRequest(
        month="JAN", und="NIFTY", legs=[{"instrument": SYM_A, "full": FULL_A,
                                         "group_id": "spread", "lot_count": 1,
                                         "realised_pnl": 4400.0}]), day=d1)
    legs = db_session.query(ManClosedLegModel).all()
    assert [(c.closed_on, c.source) for c in legs] == [(d1, "kite_positions")]


def test_c2_other_days_and_instruments_are_kept(db_session):
    repo = ManClosedLegRepository(db_session)
    for day, instr in ((date(2027, 1, 1), SYM_A), (date(2027, 1, 4), SYM_B)):
        repo.insert_order_history({"closed_on": day, "underlying": "NIFTY", "expiry_month": "JAN",
                                   "instrument": instr, "full": instr, "group_id": None,
                                   "lot_count": 1, "realised_pnl": 1.0})
    db_session.commit()
    repo.replace_day(date(2027, 1, 5), "NIFTY", "JAN", [
        {"instrument": SYM_A, "full": FULL_A, "group_id": None, "lot_count": 1,
         "realised_pnl": 2.0, "source": "kite_positions"}], prev_day=date(2027, 1, 4))
    kept = {(c.closed_on, c.instrument, c.source) for c in db_session.query(ManClosedLegModel)}
    assert (date(2027, 1, 1), SYM_A, "order_history") in kept          # older than the window
    assert (date(2027, 1, 4), SYM_B, "order_history") in kept          # another instrument


def test_c3_history_starting_on_the_first_import_day_is_opening_unknown(db_session):
    # The user's first imported day holds a buy: it may close a short opened before the file.
    _console(db_session, ("11", date(2027, 1, 4), "buy", 75, 60.0, 11),
             ("12", date(2027, 1, 5), "sell", 75, 80.0, 11), pad=False)
    _svc(db_session).ingest_console("u1", None, None)
    first, second = _events(db_session)
    assert "opening_unknown" in first.notes and "opening_unknown" in second.notes
    assert second.realised_pnl is None                  # never estimated
    assert db_session.query(ManClosedLegModel).count() == 0


def test_c3_earlier_imports_are_read_so_the_cycle_is_complete(db_session):
    # The opening sell was imported earlier (another file); the new file holds only the close.
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    _svc(db_session).ingest_console("u1", date(2027, 1, 5), date(2027, 1, 5))
    opened, closed = _events(db_session)
    assert (opened.event_type, closed.event_type) == ("open", "close")
    assert closed.realised_pnl == 4500.0 and not (closed.notes or "")


def test_c4_failed_run_rollback_undoes_its_inserts(db_session):
    from rita.repositories.man_event import ManEventRepository

    repo = ManEventRepository(db_session)
    row = {"fill_key": "k1", "source": "kite_trades", "event_type": "open",
           "event_ts": datetime(2027, 1, 5, 10), "event_date": date(2027, 1, 5),
           "underlying": "NIFTY", "expiry_month": "JAN", "full": FULL_A, "group_basis": "pool",
           "console_confirmed": False, "anchor": False}
    assert repo.insert_if_absent(row) and not repo.insert_if_absent(row)
    assert repo.insert_if_absent({**row, "fill_key": "k2"})
    db_session.rollback()
    assert db_session.query(ManEventModel).count() == 0


# ── QA additions (edge-case gaps) ─────────────────────────────────────────────

def test_qa_edge2_several_fills_of_one_order_and_a_sign_flip(db_session):
    # Edge 2: two fills of one order (open then add), then a fill that flips short → long:
    # stored as close (fill_key) + open (fill_key#flip); FIFO realised on the closed half only.
    t1 = _trade("1", SYM_A, "SELL", 75, 100.0, "2027-01-05 10:00:00")
    t2 = {**_trade("2", SYM_A, "SELL", 75, 110.0, "2027-01-05 10:01:00"), "order_id": "O1"}
    t3 = _trade("3", SYM_A, "BUY", 225, 60.0, "2027-01-05 11:00:00")
    orders = [{"order_id": "O1", "status": "COMPLETE"}, {"order_id": "O3", "status": "COMPLETE"}]
    bundle = _bundle([t1, t2, t3], [_net(SYM_A, 75)], orders)
    first = _svc(db_session).capture_kite("NIFTY", "JAN", bundle, NOW)
    opened, added, closed, flipped = _events(db_session)
    assert first.captured == 4
    assert [e.event_type for e in (opened, added, closed, flipped)] == ["open", "add", "close", "open"]
    assert (opened.position_before, added.position_after) == (0, -150)
    assert closed.qty_units == 150 and closed.position_side == "short"
    assert closed.realised_pnl == 6750.0                     # 75×(100−60) + 75×(110−60)
    assert flipped.fill_key == closed.fill_key + "#flip"
    assert (flipped.qty_units, flipped.position_before, flipped.position_after,
            flipped.position_side, flipped.realised_pnl) == (75, 0, 75, "long", None)
    assert not any("position_mismatch" in (e.notes or "") or "partial_fill_order_open"
                   in (e.notes or "") for e in (opened, added, closed, flipped))
    again = _svc(db_session).capture_kite("NIFTY", "JAN", bundle, NOW)
    assert again.captured == 0 and db_session.query(ManEventModel).count() == 4


def test_qa_edge3_unsupported_non_nfo_and_incomplete_trades_are_skipped_and_counted(db_session):
    trades = [
        {"trade_id": "50", "exchange": "NSE", "tradingsymbol": "INFY", "transaction_type": "BUY",
         "quantity": 1, "average_price": 1.0, "fill_timestamp": "2027-01-05 10:00:00"},
        _trade("51", "FINNIFTY27JAN20000CE", "SELL", 65, 10.0, "2027-01-05 10:01:00"),
        _trade("", SYM_A, "SELL", 75, 10.0, "2027-01-05 10:02:00"),     # no trade id
        _trade("52", "NIFTY27FEB26000CE", "SELL", 75, 10.0, "2027-01-05 10:03:00"),  # FEB tile
    ]
    res = _svc(db_session).capture_kite("NIFTY", "JAN", _bundle(trades, []), NOW)
    assert res.reason is None and res.captured == 0 and res.skipped == 3
    assert db_session.query(ManEventModel).count() == 0


_FUT_A = "NIFTY27JANFUT"


@pytest.mark.parametrize("quote, fut_ltp, spot, basis", [
    ("index", None, 25900.0, "quote_at_capture"),
    ("refused", 25950.0, 25950.0, "future_proxy"),
    (None, None, None, None),
])
def test_qa_edge5_kite_spot_fallback_chain(db_session, quote, fut_ltp, spot, basis):
    index_symbol = get_settings().integrations.kite_index_quote_symbols["NIFTY"]
    quote_res = {"index": _ok({index_symbol: {"last_price": 25900.0}}),
                 "refused": _fail(), None: None}[quote]
    net = [_net(SYM_A, -75)]
    if fut_ltp is not None:
        net.append({**_net(_FUT_A, 0), "last_price": fut_ltp})
    trades = [_trade("1", SYM_A, "SELL", 75, 100.0, "2027-01-05 10:00:00")]
    bundle = SimpleNamespace(trades=_ok(trades), orders=_ok([]), positions=_ok({"net": net}),
                             instruments=None, quote=quote_res)
    _svc(db_session).capture_kite("NIFTY", "JAN", bundle, NOW)
    (e,) = _events(db_session)
    assert (e.spot, e.spot_basis) == (spot, basis)            # missing spot never blocks the row


def test_qa_edge5_console_spot_is_daily_close_else_null(db_session):
    db_session.add(MarketDataCacheModel(
        cache_id="qa-c1", date=date(2027, 1, 4), underlying="NIFTY", open=25800.0, high=25800.0,
        low=25800.0, close=25800.0, recorded_at=datetime(2027, 1, 4, 16)))
    db_session.commit()
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10),
             ("11", date(2027, 1, 5), "buy", 75, 60.0, 11))
    _svc(db_session).ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    opened, closed = _events(db_session)
    assert (opened.spot, opened.spot_basis) == (25800.0, "daily_close")
    assert (closed.spot, closed.spot_basis) == (None, None)


def test_qa_edge7_page_event_utc_now_is_stored_as_ist(db_session):
    # Server time in UTC late on 4 Jan is 01:30 IST on 5 Jan: event_date follows IST.
    now_utc = datetime(2027, 1, 4, 20, 0, tzinfo=timezone.utc)
    payload = ManoeuvreCreate(timestamp=now_utc, date=date(2027, 1, 5), month="JAN",
                              action="assign", lot_key=f"{FULL_A}_L1", to_group="spread",
                              und="NIFTY")
    assert _svc(db_session).record_page_action(payload, "m-utc", now_utc)
    (e,) = _events(db_session)
    assert e.event_ts == datetime(2027, 1, 5, 1, 30) and e.event_date == date(2027, 1, 5)
    out = _svc(db_session).list_events("NIFTY", "JAN").events[0]
    assert out.event_ts == "2027-01-05T01:30:00+05:30" and out.event_date == "2027-01-05"


def test_qa_edge9_console_user_ids_limit_the_backfill(db_session, monkeypatch):
    _console(db_session, ("10", date(2027, 1, 4), "sell", 75, 120.0, 10))
    svc = _svc(db_session)
    monkeypatch.setattr(svc._cfg, "console_user_ids", ["someone-else"])
    res = svc.ingest_console("u1", date(2027, 1, 1), date(2027, 1, 31))
    assert res.reason == "user_not_enabled" and db_session.query(ManEventModel).count() == 0


def test_qa_edge9_console_hook_skips_sample_data_users(db_session, monkeypatch):
    from rita.services import fno_import_service as fis
    from rita.services.man_event_service import ManEventService as Svc

    calls = []
    monkeypatch.setattr(Svc, "ingest_console", lambda self, *a, **k: calls.append(a))
    svc = fis.FnoImportService(db_session)
    monkeypatch.setattr(svc, "is_sample_data", lambda uid: True)
    svc._ingest_man_events("u1", SimpleNamespace(period_from=None, period_to=None, rows_parsed=1))
    assert calls == []
    monkeypatch.setattr(svc, "is_sample_data", lambda uid: False)
    svc._ingest_man_events("u1", SimpleNamespace(period_from=None, period_to=None, rows_parsed=1))
    assert len(calls) == 1


def test_qa_contract_closed_legs_put_keeps_old_keys_plus_events_capture(client):
    body = {"month": "JAN", "und": "NIFTY", "legs": []}
    r = client.put("/api/v1/portfolio/man-closed-legs", json=body)
    assert r.status_code == 200
    assert set(r.json()) == {"status", "date", "events_capture"}
    assert r.json()["status"] == "ok" and r.json()["events_capture"] == "scheduled"
