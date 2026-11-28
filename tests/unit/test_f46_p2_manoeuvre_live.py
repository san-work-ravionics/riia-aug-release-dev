"""Unit tests — F46 Phase 2: Manoeuvre live view (pure builder + Experience routes).

The builder is fed in-memory ``KiteResult`` values; the routes get a fake Kite client through
``app.dependency_overrides``. No network, no real Kite session, no real DB.

Reference book (REQUIREMENTS.md, BANKNIFTY JAN, 1 lot of 30 each): P&L now +72,027 and P&L at
expiry with spot unchanged at 63,702 = +6,147.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from rita.repositories.kite_session_file import IST
from rita.services import fno_manoeuvre_live_service as svc
from rita.services.fno_position_label import position_full_label
from rita.services.kite_client import REASON_NOT_LOGGED_IN, KiteResult

TODAY = date(2026, 11, 28)
FETCHED = datetime(2026, 11, 28, 11, 0, tzinfo=IST)
SPOT = 63702.0
BNK_INDEX = "NSE:NIFTY BANK"
NIFTY_INDEX = "NSE:NIFTY 50"
JAN_EXPIRY = "2027-01-26"

# (tradingsymbol, type, strike, signed qty, avg, ltp, kite pnl)
BOOK = [
    ("BANKNIFTY27JANFUT", "FUT", None, 30, 57845.0, 63702.0, 175710.0),
    ("BANKNIFTY27JAN60000CE", "CE", 60000.0, -30, 1330.0, 4130.0, -84000.0),
    ("BANKNIFTY27JAN61000PE", "PE", 61000.0, -30, 855.0, 746.0, 3270.0),
    ("BANKNIFTY27JAN61500PE", "PE", 61500.0, 30, 1350.0, 876.0, -14220.0),
    ("BANKNIFTY27JAN63000PE", "PE", 63000.0, 30, 1249.95, 1394.0, 4321.5),
    ("BANKNIFTY27JAN65000CE", "CE", 65000.0, 30, 1535.15, 1100.0, -13054.5),
]


def _net_row(ts, q, avg, ltp, pnl, product="NRML"):
    return {"exchange": "NFO", "tradingsymbol": ts, "quantity": q, "average_price": avg,
            "last_price": ltp, "close_price": ltp, "pnl": pnl, "product": product}


def _positions(rows=None):
    rows = rows if rows is not None else [_net_row(ts, q, avg, ltp, pnl) for ts, _, _, q, avg, ltp, pnl in BOOK]
    return KiteResult(data={"net": rows, "day": []})


def _master(lot=30):
    rows = []
    for ts, typ, strike, *_ in BOOK:
        rows.append({"tradingsymbol": ts, "name": "BANKNIFTY", "instrument_type": typ,
                     "expiry": JAN_EXPIRY, "strike": strike or 0.0, "lot_size": lot})
    return KiteResult(data=rows)


def _quote(spot=SPOT, symbol=BNK_INDEX):
    return KiteResult(data={symbol: {"last_price": spot}})


def _build(**kw):
    args = dict(underlying="BANKNIFTY", expiry_month=1, today=TODAY, fetched_at=FETCHED,
                index_symbol=BNK_INDEX, positions=_positions(), instruments=_master(), quote=_quote(),
                config_lot_size=30)
    args.update(kw)
    return svc.build_manoeuvre_live_payload(**args)


# ── Reference book ─────────────────────────────────────────────────────────────

def test_reference_book_pnl_now_and_at_expiry():
    view = _build()
    assert view.available is True
    assert view.totals.pnl_now == pytest.approx(72027.0)
    assert view.totals.pnl_at_expiry == pytest.approx(6147.0)
    assert view.totals.open_legs == 6 and view.totals.closed_legs == 0
    assert view.spot == SPOT and view.spot_source == "index"
    assert view.exp == "JAN" and view.expiry_ym == "2027-01"
    assert view.expiry_date == JAN_EXPIRY and view.dte == (date(2027, 1, 26) - TODAY).days


def test_reference_book_per_leg_values():
    legs = {leg.instrument: leg for leg in _build().legs}
    ce60 = legs["BANKNIFTY27JAN60000CE"]
    # short 60000 CE: -84,000 + (-30) × (3,702 − 4,130) = -71,160
    assert ce60.side == "Short" and ce60.qty == 30 and ce60.quantity == -30
    assert ce60.intrinsic == pytest.approx(3702.0)
    assert ce60.pnl_at_expiry == pytest.approx(-71160.0)
    fut = legs["BANKNIFTY27JANFUT"]
    assert fut.pnl_at_expiry == pytest.approx(175710.0)  # LTP == spot: no move to expiry
    for leg in legs.values():
        assert leg.lot_size == 30 and leg.lots == 1
        assert leg.avg is not None and leg.pnl is not None


def test_full_label_matches_db_rows_helper():
    """lotKey parity (R3): live `full` is built by the same helper as DB position rows."""
    for leg in _build().legs:
        opt = leg.type if leg.type != "FUT" else None
        assert leg.full == position_full_label("BANKNIFTY", opt, leg.strike, "JAN")


def test_kite_pnl_is_used_not_recomputed():
    rows = [_net_row("BANKNIFTY27JAN60000CE", -30, 1330.0, 4130.0, -12345.0)]
    view = _build(positions=_positions(rows))
    assert view.totals.pnl_now == -12345.0


# ── Month → year (R4) ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("month,expected", [(1, (2027, "2027-01")), (10, (2027, "2027-10")),
                                            (11, (2026, "2026-11")), (12, (2026, "2026-12"))])
def test_resolve_expiry_ym(month, expected):
    assert svc.resolve_expiry_ym(month, TODAY) == expected


def test_other_months_and_underlyings_are_left_out():
    rows = [_net_row(ts, q, avg, ltp, pnl) for ts, _, _, q, avg, ltp, pnl in BOOK]
    rows.append(_net_row("BANKNIFTY26DEC60000CE", -30, 900.0, 800.0, 3000.0))
    rows.append(_net_row("NIFTY27JAN25000CE", -75, 100.0, 90.0, 750.0))
    rows.append({**_net_row("SBIN", 10, 1.0, 1.0, 5.0), "exchange": "NSE"})
    view = _build(positions=_positions(rows))
    assert view.totals.open_legs == 6 and view.totals.pnl_now == pytest.approx(72027.0)


# ── Spot fallback ──────────────────────────────────────────────────────────────

def test_spot_falls_back_to_same_month_future_when_index_quote_fails():
    view = _build(quote=KiteResult(reason="kite_error", message="quote failed"))
    assert view.spot_source == "future_proxy" and view.spot == 63702.0
    assert any("future price" in n for n in view.notes)
    assert view.totals.pnl_at_expiry == pytest.approx(6147.0)


def test_no_spot_means_no_pnl_at_expiry():
    rows = [_net_row(ts, q, avg, ltp, pnl) for ts, typ, _, q, avg, ltp, pnl in BOOK if typ != "FUT"]
    view = _build(positions=_positions(rows), quote=KiteResult(reason="kite_error", message="x"))
    assert view.spot is None
    assert view.totals.pnl_at_expiry is None
    assert all(leg.pnl_at_expiry is None for leg in view.legs)


def test_index_quote_without_price_is_not_used():
    view = _build(quote=KiteResult(data={BNK_INDEX: {"last_price": 0}}))
    assert view.spot_source == "future_proxy"


# ── Missing values (server side of Code Review C2) ─────────────────────────────

def test_leg_without_kite_pnl_is_null_and_left_out_of_pnl_now():
    rows = [_net_row(ts, q, avg, ltp, pnl) for ts, _, _, q, avg, ltp, pnl in BOOK]
    rows[1]["pnl"] = None   # short 60000 CE (-84,000)
    view = _build(positions=_positions(rows))
    leg = next(lg for lg in view.legs if lg.instrument == "BANKNIFTY27JAN60000CE")
    assert leg.pnl is None and leg.pnl_at_expiry is None
    assert view.totals.pnl_now == pytest.approx(72027.0 + 84000.0)
    assert view.totals.pnl_at_expiry is None
    assert any("BANKNIFTY27JAN60000CE" in n and "no P&L" in n for n in view.notes)


def test_closed_today_leg_is_booked_not_open():
    rows = [_net_row(ts, q, avg, ltp, pnl) for ts, _, _, q, avg, ltp, pnl in BOOK]
    rows.append(_net_row("BANKNIFTY27JAN62000CE", 0, 0.0, 2000.0, 1500.0))
    view = _build(positions=_positions(rows))
    assert view.totals.open_legs == 6 and view.totals.closed_legs == 1
    assert view.totals.booked_today == 1500.0
    assert view.totals.month_pnl_now == pytest.approx(72027.0 + 1500.0)


def test_nrml_and_mis_rows_of_one_symbol_are_merged():
    rows = [_net_row("BANKNIFTY27JAN60000CE", -15, 1300.0, 4130.0, -42000.0, "NRML"),
            _net_row("BANKNIFTY27JAN60000CE", -15, 1360.0, 4130.0, -42000.0, "MIS")]
    (leg,) = _build(positions=_positions(rows)).legs
    assert leg.quantity == -30 and leg.pnl == -84000.0
    assert leg.avg == pytest.approx(1330.0) and leg.product == "MIS+NRML"


# ── Lot size chain (R6) ────────────────────────────────────────────────────────

def test_lot_size_from_config_when_instruments_missing():
    view = _build(instruments=KiteResult(reason="unreachable", message="down"), config_lot_size=30)
    assert all(leg.lot_size == 30 for leg in view.legs)
    assert any("RITA config" in n for n in view.notes)
    assert any("instruments list unavailable" in n for n in view.notes)


def test_lot_size_unknown_shows_one_lot_note():
    view = _build(instruments=KiteResult(reason="unreachable", message="down"), config_lot_size=None)
    assert all(leg.lot_size is None and leg.lots is None for leg in view.legs)
    assert any("Lot size unknown" in n for n in view.notes)


# ── Not available ──────────────────────────────────────────────────────────────

def test_unsupported_underlying():
    view = _build(underlying="FINNIFTY", index_symbol=None)
    assert view.available is False and view.reason == svc.REASON_UNSUPPORTED


def test_positions_failure_passes_reason_through():
    view = _build(positions=KiteResult(reason=REASON_NOT_LOGGED_IN, message="Not logged in"))
    assert view.available is False and view.reason == REASON_NOT_LOGGED_IN


def test_no_contract_for_month():
    view = _build(expiry_month=3, positions=_positions([]))
    assert view.available is False and view.reason == svc.REASON_NO_CONTRACT


# ── Routes ─────────────────────────────────────────────────────────────────────

class FakeKite:
    def __init__(self, positions=None, raise_on=None):
        self._positions = positions if positions is not None else _positions()
        self.raise_on = raise_on
        self.calls: list[str] = []

    def positions(self):
        self.calls.append("positions")
        if self.raise_on == "positions":
            raise RuntimeError("boom")
        return self._positions

    def instruments_nfo(self):
        self.calls.append("instruments")
        return _master()

    def quote(self, symbols):
        self.calls.append("quote:" + ",".join(sorted(symbols)))
        return KiteResult(data={BNK_INDEX: {"last_price": SPOT}, NIFTY_INDEX: {"last_price": 26000.0}})


@pytest.fixture
def live_client(client):
    """conftest ``client`` (in-memory DB) + a fake Kite client + a logged-in user."""
    from rita.api.experience import fno_manoeuvre_live as route
    from rita.auth import get_current_user
    from rita.main import app

    state = {"fake": FakeKite()}
    app.dependency_overrides[get_current_user] = lambda: object()
    app.dependency_overrides[route._get_client] = lambda: state["fake"]
    yield client, state
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(route._get_client, None)


def test_live_all_one_kite_read_for_every_tile(live_client):
    c, state = live_client
    r = c.get("/api/v1/experience/fno/manoeuvre/live-all?months=12,1,2")
    assert r.status_code == 200
    body = r.json()
    views = {(v["underlying"], v["expiry_month"]): v for v in body["views"]}
    assert set(views) == {(u, m) for u in ("NIFTY", "BANKNIFTY") for m in (12, 1, 2)}
    bnk_jan = views[("BANKNIFTY", 1)]
    assert bnk_jan["available"] is True
    assert bnk_jan["totals"]["pnl_now"] == pytest.approx(72027.0)
    assert bnk_jan["totals"]["pnl_at_expiry"] == pytest.approx(6147.0)
    # one positions read, one master read, ONE quote for both indices
    assert state["fake"].calls == ["positions", "instruments", f"quote:{NIFTY_INDEX},{BNK_INDEX}"]


def test_live_all_is_200_when_not_logged_in(live_client):
    c, state = live_client
    state["fake"] = FakeKite(positions=KiteResult(reason=REASON_NOT_LOGGED_IN, message="Not logged in"))
    r = c.get("/api/v1/experience/fno/manoeuvre/live-all?months=1")
    assert r.status_code == 200
    assert all(v["available"] is False and v["reason"] == REASON_NOT_LOGGED_IN for v in r.json()["views"])
    assert state["fake"].calls == ["positions"]  # no master / quote call when positions failed


def test_live_all_is_200_when_the_client_raises(live_client):
    c, state = live_client
    state["fake"] = FakeKite(raise_on="positions")
    r = c.get("/api/v1/experience/fno/manoeuvre/live-all?months=1,2")
    assert r.status_code == 200
    assert all(v["available"] is False and v["reason"] == "kite_error" for v in r.json()["views"])


@pytest.mark.parametrize("months", ["", "0", "13", "1,,2", "a", "1;2"])
def test_live_all_rejects_bad_months(live_client, months):
    c, _ = live_client
    assert c.get(f"/api/v1/experience/fno/manoeuvre/live-all?months={months}").status_code == 422


def test_live_single_tile(live_client):
    c, _ = live_client
    r = c.get("/api/v1/experience/fno/manoeuvre/live?underlying=BANKNIFTY&expiry_month=1")
    assert r.status_code == 200 and r.json()["totals"]["pnl_now"] == pytest.approx(72027.0)


def test_live_single_unsupported_underlying_makes_no_kite_call(live_client):
    c, state = live_client
    r = c.get("/api/v1/experience/fno/manoeuvre/live?underlying=FINNIFTY&expiry_month=1")
    assert r.status_code == 200 and r.json()["reason"] == svc.REASON_UNSUPPORTED
    assert state["fake"].calls == []


def test_live_routes_require_login(client):
    assert client.get("/api/v1/experience/fno/manoeuvre/live-all?months=1").status_code == 401
    assert client.get("/api/v1/experience/fno/manoeuvre/live?underlying=BANKNIFTY&expiry_month=1").status_code == 401
