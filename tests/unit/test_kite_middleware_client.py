"""Unit tests — F46 Phase 4: kite_market_data wrappers via mocked KiteClient.

Replaces the former kite_middleware_client tests (the middleware sidecar is retired).
All Kite HTTP calls are mocked at the KiteClient method level — no live Kite connection.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from rita.services.kite_client import KiteResult
from rita.services.kite_market_data import (
    ClientResult,
    fetch_instrument_master_nfo,
    fetch_kite_quote,
    fetch_live_orders,
    fetch_live_positions,
    fetch_live_trades,
    fetch_put_premium,
    fetch_snapshot_status,
    put_premium_from_csv,
)

_KCF = "rita.services.kite_market_data.KiteGatewayClient.from_settings"


def _client(**overrides):
    """Mock KiteClient instance with configurable method returns."""
    c = MagicMock()
    c.quote.return_value = overrides.get("quote", KiteResult())
    c.instruments_nfo.return_value = overrides.get("instruments_nfo", KiteResult())
    c.orders.return_value = overrides.get("orders", KiteResult())
    c.trades.return_value = overrides.get("trades", KiteResult())
    c.positions.return_value = overrides.get("positions", KiteResult())
    return c


# ── ClientResult.ok ───────────────────────────────────────────────────────────

def test_client_result_ok_when_no_reason() -> None:
    assert ClientResult(body={}).ok is True


def test_client_result_not_ok_when_reason_set() -> None:
    assert ClientResult(body=None, reason="token_expired").ok is False


# ── fetch_kite_quote ──────────────────────────────────────────────────────────

def test_fetch_kite_quote_returns_none_when_both_calls_fail() -> None:
    kc = _client(
        quote=KiteResult(reason="not_logged_in"),
        instruments_nfo=KiteResult(reason="not_logged_in"),
    )
    with patch(_KCF, return_value=kc):
        assert fetch_kite_quote("NIFTY") is None


def test_fetch_kite_quote_returns_ltp_even_without_lot_size() -> None:
    kc = _client(
        quote=KiteResult(data={"NSE:NIFTY 50": {"last_price": 24100.0, "depth": {}}}),
        instruments_nfo=KiteResult(reason="not_logged_in"),
    )
    with patch(_KCF, return_value=kc):
        result = fetch_kite_quote("NIFTY")
    assert result is not None
    assert result["ltp"] == 24100.0
    assert result["lot_size"] is None


def test_fetch_kite_quote_returns_lot_size_when_all_contracts_agree() -> None:
    instr = [
        {"name": "NIFTY", "lot_size": 75, "instrument_type": "CE"},
        {"name": "NIFTY", "lot_size": 75, "instrument_type": "PE"},
    ]
    kc = _client(
        quote=KiteResult(data={"NSE:NIFTY 50": {"last_price": 24100.0, "depth": {}}}),
        instruments_nfo=KiteResult(data=instr),
    )
    with patch(_KCF, return_value=kc):
        result = fetch_kite_quote("NIFTY")
    assert result["lot_size"] == 75


def test_fetch_kite_quote_lot_size_none_when_ambiguous() -> None:
    instr = [
        {"name": "NIFTY", "lot_size": 75, "instrument_type": "CE"},
        {"name": "NIFTY", "lot_size": 50, "instrument_type": "PE"},
    ]
    kc = _client(
        quote=KiteResult(data={"NSE:NIFTY 50": {"last_price": 24100.0, "depth": {}}}),
        instruments_nfo=KiteResult(data=instr),
    )
    with patch(_KCF, return_value=kc):
        result = fetch_kite_quote("NIFTY")
    assert result["lot_size"] is None
    assert result["ltp"] == 24100.0


def test_fetch_kite_quote_never_raises_on_exception() -> None:
    with patch(_KCF, side_effect=RuntimeError("unexpected")):
        assert fetch_kite_quote("NIFTY") is None


# ── fetch_put_premium ─────────────────────────────────────────────────────────

_TODAY = date(2026, 10, 4)


def _pe(name: str, expiry: str, strike: float) -> dict:
    sym = f"{name}{expiry.replace('-', '')}{int(strike)}PE"
    return {
        "name": name, "instrument_type": "PE", "expiry": expiry,
        "strike": strike, "tradingsymbol": sym,
    }


def _master_instr() -> list:
    return [
        _pe("RELIANCE", "2026-10-27", 2400),
        _pe("RELIANCE", "2026-10-27", 2300),
        _pe("RELIANCE", "2026-10-13", 2400),  # < 20 days to expiry → ignored
        _pe("RELIANCE", "2026-11-24", 2400),
        {"name": "RELIANCE", "instrument_type": "CE", "expiry": "2026-10-27",
         "strike": 2400, "tradingsymbol": "X"},
    ]


def _spot_quote(spot: float = 2500.0) -> dict:
    return {"NSE:RELIANCE": {"last_price": spot}}


def _opt_quotes(buy_sym: str, sell_sym: str | None = None) -> dict:
    d: dict = {
        f"NFO:{buy_sym}": {"last_price": 30.0, "depth": {"buy": [{"price": 29.0}], "sell": [{"price": 31.0}]}},
    }
    if sell_sym:
        d[f"NFO:{sell_sym}"] = {"last_price": 12.0, "depth": {"buy": [{"price": 11.0}], "sell": [{"price": 13.0}]}}
    return d


def _two_call_client(instr, first_quote_data, second_quote_data=None):
    """Client that returns different quote results on successive calls."""
    c = MagicMock()
    c.instruments_nfo.return_value = KiteResult(data=instr)
    if second_quote_data is None:
        c.quote.return_value = KiteResult(data=first_quote_data)
    else:
        c.quote.side_effect = [
            KiteResult(data=first_quote_data),
            KiteResult(data=second_quote_data),
        ]
    return c


def test_fetch_put_premium_returns_expected_cost() -> None:
    instr = _master_instr()
    buy_sym = "RELIANCE2026102724002400PE"  # will be computed; use correct symbol
    # find actual symbol from master
    buy_sym = next(r["tradingsymbol"] for r in instr if r.get("strike") == 2400
                   and r.get("expiry") == "2026-10-27" and r.get("instrument_type") == "PE")
    kc = _two_call_client(instr, _spot_quote(), _opt_quotes(buy_sym))
    with patch(_KCF, return_value=kc):
        out = fetch_put_premium("RELIANCE", -4.0, today=_TODAY)
    assert out is not None
    assert out["cost_pct"] == pytest.approx(31.0 / 2500.0 * 100, abs=1e-3)
    assert out["expiry"] == "2026-10-27"


def test_fetch_put_premium_none_when_instruments_fail() -> None:
    kc = _client(instruments_nfo=KiteResult(reason="not_logged_in"))
    with patch(_KCF, return_value=kc):
        assert fetch_put_premium("RELIANCE", -4.0, today=_TODAY) is None


def test_fetch_put_premium_none_for_unknown_underlying() -> None:
    kc = _two_call_client(_master_instr(), _spot_quote())
    with patch(_KCF, return_value=kc):
        assert fetch_put_premium("NOSUCH", -4.0, today=_TODAY) is None


def test_fetch_put_premium_never_raises() -> None:
    with patch(_KCF, side_effect=RuntimeError("boom")):
        assert fetch_put_premium("RELIANCE", -4.0, today=_TODAY) is None


# ── put_premium_from_csv ──────────────────────────────────────────────────────

_CSV_HEADER = "as_of,instrument,spot,expiry,strike,tradingsymbol,bid,ask,ltp\n"


def _csv_row(as_of: str = "2026-10-04") -> str:
    return f"{as_of},RELIANCE,2500.0,2026-10-27,2400.0,RELIANCE202610272400PE,29.0,31.0,30.0\n"


def test_put_premium_from_csv_returns_cost(tmp_path: Path) -> None:
    f = tmp_path / "put_premiums.csv"
    f.write_text(_CSV_HEADER + _csv_row())
    out = put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY)
    assert out is not None
    assert out["cost_pct"] == pytest.approx(31.0 / 2500.0 * 100, abs=1e-3)
    assert out["as_of"] == "2026-10-04"


def test_put_premium_from_csv_none_when_file_missing(tmp_path: Path) -> None:
    f = tmp_path / "missing.csv"
    assert put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY) is None


def test_put_premium_from_csv_none_for_unknown_instrument(tmp_path: Path) -> None:
    f = tmp_path / "put_premiums.csv"
    f.write_text(_CSV_HEADER + _csv_row())
    assert put_premium_from_csv("INFY", -4.0, path=f, today=_TODAY) is None


def test_put_premium_from_csv_none_when_stale(tmp_path: Path) -> None:
    f = tmp_path / "put_premiums.csv"
    f.write_text(_CSV_HEADER + _csv_row("2026-09-20"))  # 14 days old > 10-day max
    assert put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY) is None


def test_put_premium_from_csv_none_when_expired(tmp_path: Path) -> None:
    f = tmp_path / "put_premiums.csv"
    f.write_text(_CSV_HEADER + _csv_row("2026-10-27"))  # expiry same day as as_of
    # use today > expiry
    assert put_premium_from_csv("RELIANCE", -4.0, path=f, today=date(2026, 10, 28)) is None


# ── fetch_live_orders / trades / positions ────────────────────────────────────

def test_fetch_live_orders_ok_wraps_data() -> None:
    kc = _client(orders=KiteResult(data=[{"order_id": "1"}]))
    with patch(_KCF, return_value=kc):
        r = fetch_live_orders()
    assert r.ok is True
    assert r.body == {"success": True, "data": [{"order_id": "1"}]}


def test_fetch_live_orders_fail_propagates_reason() -> None:
    kc = _client(orders=KiteResult(reason="token_expired"))
    with patch(_KCF, return_value=kc):
        r = fetch_live_orders()
    assert r.ok is False
    assert r.reason == "token_expired"


def test_fetch_live_trades_ok() -> None:
    kc = _client(trades=KiteResult(data=[]))
    with patch(_KCF, return_value=kc):
        r = fetch_live_trades()
    assert r.ok is True


def test_fetch_live_positions_ok() -> None:
    kc = _client(positions=KiteResult(data={"net": []}))
    with patch(_KCF, return_value=kc):
        r = fetch_live_positions()
    assert r.ok is True


# ── fetch_instrument_master_nfo ───────────────────────────────────────────────

def test_fetch_instrument_master_nfo_builds_keyed_dict() -> None:
    instr = [
        {"name": "NIFTY", "instrument_type": "CE", "expiry": "2026-10-27",
         "strike": 24000.0, "tradingsymbol": "NIFTY24000CE", "lot_size": 75},
        {"name": "NIFTY", "instrument_type": "PE", "expiry": "2026-10-27",
         "strike": 24000.0, "tradingsymbol": "NIFTY24000PE", "lot_size": 75},
        {"name": "OTHER", "instrument_type": "PE", "expiry": "2026-10-27",
         "strike": 100.0, "tradingsymbol": "OTHER100PE", "lot_size": 10},
    ]
    kc = _client(instruments_nfo=KiteResult(data=instr))
    with patch(_KCF, return_value=kc):
        with patch("rita.services.kite_market_data.get_settings") as ms:
            ms.return_value.trade_analysis.underlyings = ["NIFTY"]
            r = fetch_instrument_master_nfo()
    assert r.ok is True
    assert "NIFTY24000CE" in r.body
    assert "NIFTY24000PE" in r.body
    assert "OTHER100PE" not in r.body
    assert r.body["NIFTY24000CE"]["lot_size"] == 75


def test_fetch_instrument_master_nfo_fail_propagates() -> None:
    kc = _client(instruments_nfo=KiteResult(reason="not_logged_in"))
    with patch(_KCF, return_value=kc):
        r = fetch_instrument_master_nfo()
    assert r.ok is False


# ── fetch_snapshot_status ─────────────────────────────────────────────────────

def test_fetch_snapshot_status_always_not_configured() -> None:
    r = fetch_snapshot_status()
    assert r.ok is False
    assert r.reason == "not_configured"
    assert r.body is None
