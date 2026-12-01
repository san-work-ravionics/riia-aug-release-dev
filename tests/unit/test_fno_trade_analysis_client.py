"""F46 P4 — kite_market_data fetch_live_* and fetch_instrument_master_nfo (mocked KiteClient).

Replaces the former kite_middleware_client._request_ex / _request tests
(the middleware sidecar is retired; internal _request helpers no longer exist).
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from rita.services.kite_client import KiteResult
from rita.services.kite_market_data import (
    ClientResult,
    fetch_instrument_master_nfo,
    fetch_live_orders,
    fetch_live_positions,
    fetch_live_trades,
)

_KCF = "rita.services.kite_market_data.KiteGatewayClient.from_settings"


def _client(**overrides):
    c = MagicMock()
    c.orders.return_value = overrides.get("orders", KiteResult())
    c.trades.return_value = overrides.get("trades", KiteResult())
    c.positions.return_value = overrides.get("positions", KiteResult())
    c.instruments_nfo.return_value = overrides.get("instruments_nfo", KiteResult())
    return c


# ── ClientResult.ok behaviour ─────────────────────────────────────────────────

def test_client_result_ok_no_reason() -> None:
    assert ClientResult(body={}).ok is True


def test_client_result_not_ok_with_reason() -> None:
    assert ClientResult(body=None, reason="token_expired").ok is False


# ── fetch_live_orders ──────────────────────────────────────────────────────────

def test_fetch_live_orders_ok() -> None:
    kc = _client(orders=KiteResult(data=[{"order_id": "1"}]))
    with patch(_KCF, return_value=kc):
        r = fetch_live_orders()
    assert r.ok is True
    assert r.body == {"success": True, "data": [{"order_id": "1"}]}


def test_fetch_live_orders_token_expired() -> None:
    kc = _client(orders=KiteResult(reason="token_expired"))
    with patch(_KCF, return_value=kc):
        r = fetch_live_orders()
    assert r.ok is False
    assert r.reason == "token_expired"


# ── fetch_live_trades ─────────────────────────────────────────────────────────

def test_fetch_live_trades_ok() -> None:
    kc = _client(trades=KiteResult(data=[]))
    with patch(_KCF, return_value=kc):
        r = fetch_live_trades()
    assert r.ok is True


def test_fetch_live_trades_accepts_snapshot_flag() -> None:
    """snapshot param is accepted for call-site compatibility; has no effect."""
    kc = _client(trades=KiteResult(data=[]))
    with patch(_KCF, return_value=kc):
        r = fetch_live_trades(snapshot=True)
    assert r.ok is True


def test_fetch_live_trades_not_logged_in() -> None:
    kc = _client(trades=KiteResult(reason="not_logged_in"))
    with patch(_KCF, return_value=kc):
        r = fetch_live_trades()
    assert r.body is None and r.reason == "not_logged_in"


# ── fetch_live_positions ──────────────────────────────────────────────────────

def test_fetch_live_positions_ok() -> None:
    kc = _client(positions=KiteResult(data={"net": []}))
    with patch(_KCF, return_value=kc):
        r = fetch_live_positions()
    assert r.ok is True


def test_fetch_live_positions_unreachable() -> None:
    kc = _client(positions=KiteResult(reason="unreachable"))
    with patch(_KCF, return_value=kc):
        r = fetch_live_positions()
    assert r.body is None and r.reason == "unreachable"


# ── fetch_instrument_master_nfo ───────────────────────────────────────────────

_MASTER_ROWS = [
    {"name": "NIFTY", "tradingsymbol": "NIFTY25NOV24000CE", "expiry": "2026-11-24",
     "strike": 24000, "instrument_type": "CE", "lot_size": 65},
    {"name": "NIFTY", "tradingsymbol": "NIFTY25NOVFUT", "expiry": "2026-11-24",
     "strike": 0, "instrument_type": "FUT", "lot_size": 65},
    {"name": "RELIANCE", "tradingsymbol": "RELIANCE25NOV1500CE", "expiry": "2026-11-24",
     "strike": 1500, "instrument_type": "CE", "lot_size": 500},
    {"name": "BANKNIFTY", "tradingsymbol": "BAD", "expiry": "garbage",
     "strike": 1, "instrument_type": "PE"},
]


def test_master_filters_by_underlyings_and_keeps_ce_pe_only() -> None:
    kc = _client(instruments_nfo=KiteResult(data=_MASTER_ROWS))
    with patch(_KCF, return_value=kc):
        with patch("rita.services.kite_market_data.get_settings") as ms:
            ms.return_value.trade_analysis.underlyings = ["NIFTY"]
            r = fetch_instrument_master_nfo()
    assert r.ok is True
    assert list(r.body) == ["NIFTY25NOV24000CE"]
    assert r.body["NIFTY25NOV24000CE"]["lot_size"] == 65


def test_master_excludes_bad_expiry_rows() -> None:
    kc = _client(instruments_nfo=KiteResult(data=_MASTER_ROWS))
    with patch(_KCF, return_value=kc):
        with patch("rita.services.kite_market_data.get_settings") as ms:
            ms.return_value.trade_analysis.underlyings = ["BANKNIFTY"]
            r = fetch_instrument_master_nfo()
    # BANKNIFTY row has garbage expiry → skipped → empty body
    assert r.ok is True
    assert r.body == {}


def test_master_failure_propagates_reason() -> None:
    kc = _client(instruments_nfo=KiteResult(reason="token_expired"))
    with patch(_KCF, return_value=kc):
        r = fetch_instrument_master_nfo()
    assert r.ok is False
    assert r.reason == "token_expired"
