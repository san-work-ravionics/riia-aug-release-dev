"""F52 Phase 2 — unit tests for KiteGatewayClient and the new /historical/day gateway endpoint.

Tests use httpx.MockTransport (or unittest.mock.patch) to avoid real HTTP calls.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from rita.services.kite_client import (
    REASON_KITE_ERROR,
    REASON_NOT_CONFIGURED,
    REASON_UNREACHABLE,
)
from rita.services.kite_gateway_client import KiteGatewayClient


# ── Helpers ───────────────────────────────────────────────────────────────────

def _mock_transport(status: int, body: Any) -> httpx.MockTransport:
    """Return a MockTransport that replies with the given status and JSON body."""
    raw = json.dumps(body).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=status, content=raw,
                              headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)


def _error_transport() -> httpx.MockTransport:
    """Return a transport that always raises httpx.ConnectError (simulates unreachable)."""
    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        raise httpx.ConnectError("connection refused")

    return httpx.MockTransport(handler)


def _client(transport: httpx.MockTransport) -> KiteGatewayClient:
    return KiteGatewayClient(
        gateway_url="http://gateway.test",
        gateway_key="a" * 32,
        transport=transport,
        timeout=5.0,
    )


# ── Test 1: positions() — happy path ─────────────────────────────────────────

def test_positions_ok():
    pos_data = {"net": [{"tradingsymbol": "NIFTY"}], "day": []}
    t = _mock_transport(200, {"positions": pos_data, "error": None})
    result = _client(t).positions()
    assert result.ok
    assert result.data == pos_data


# ── Test 2: positions() — gateway unreachable ─────────────────────────────────

def test_positions_unreachable():
    result = _client(_error_transport()).positions()
    assert not result.ok
    assert result.reason == REASON_UNREACHABLE
    assert result.data is None


# ── Test 3: quote() — happy path ─────────────────────────────────────────────

def test_quote_ok():
    quote_data = {"NSE:NIFTY 50": {"last_price": 24000.0}}
    t = _mock_transport(200, {"quotes": quote_data, "error": None})
    result = _client(t).quote(["NSE:NIFTY 50"])
    assert result.ok
    assert result.data == quote_data


# ── Test 4: instruments_nfo() — happy path ───────────────────────────────────

def test_instruments_nfo_ok():
    inst_data = [{"tradingsymbol": "NIFTY24DEC24000CE", "lot_size": 75}]
    t = _mock_transport(200, {"instruments": inst_data, "error": None})
    result = _client(t).instruments_nfo()
    assert result.ok
    assert result.data == inst_data


# ── Test 5: auth_status() — logged in ────────────────────────────────────────

def test_auth_status_logged_in():
    payload = {
        "available": True,
        "status": "logged_in",
        "login_date": "2026-12-01",
        "expires_at": "2026-12-02T06:00:00+05:30",
        "redirect_url_ok": True,
    }
    t = _mock_transport(200, payload)
    result = _client(t).auth_status()
    assert result.available is True
    assert result.status == "logged_in"
    assert result.login_date == date(2026, 12, 1)


# ── Test 6: auth_status() — 401 from gateway ─────────────────────────────────

def test_auth_status_401():
    t = _mock_transport(401, {"detail": "unauthorized"})
    result = _client(t).auth_status()
    assert result.available is False
    assert result.status == "not_configured"


# ── Test 7: historical_day_candles() — happy path ────────────────────────────

def test_historical_day_candles_ok():
    candles = [["2026-12-01T00:00:00+0530", 24000, 24100, 23900, 24050, 1000000, 0]]
    t = _mock_transport(200, {"candles": candles, "error": None})
    result = _client(t).historical_day_candles(256265, date(2026, 11, 1), date(2026, 12, 1))
    assert result.ok
    assert result.data == candles


# ── Test 8: from_settings() — missing KITE_GATEWAY_KEY ───────────────────────

def test_from_settings_missing_key(monkeypatch):
    monkeypatch.delenv("KITE_GATEWAY_KEY", raising=False)
    with pytest.raises(RuntimeError, match="KITE_GATEWAY_KEY"):
        KiteGatewayClient.from_settings()


# ── Test 9: from_settings() — KITE_GATEWAY_KEY too short ─────────────────────

def test_from_settings_key_too_short(monkeypatch):
    monkeypatch.setenv("KITE_GATEWAY_KEY", "tooshort")
    with pytest.raises(RuntimeError, match="too short"):
        KiteGatewayClient.from_settings()


# ── BONUS A1: gateway /historical/day endpoint (FastAPI TestClient) ───────────

def test_gateway_historical_day_endpoint():
    """Test the new GET /historical/day route via FastAPI TestClient."""
    try:
        from fastapi.testclient import TestClient
        from kite_gateway.main import app
    except ImportError:
        pytest.skip("kite_gateway not importable in this test environment")

    # Patch the KiteClient.from_settings to return a fake client
    from rita.services.kite_client import KiteResult

    class _FakeKiteClient:
        @classmethod
        def from_settings(cls):
            return cls()

        def historical_day_candles(self, token, from_date, to_date):
            return KiteResult(data=[["2026-12-01T00:00:00+0530", 24000, 24100, 23900, 24050, 1000000, 0]])

    with (
        patch("kite_gateway.src.market.KiteClient", _FakeKiteClient),
        patch("kite_gateway.src.auth.get_gateway_key", return_value="a" * 32),
    ):
        client = TestClient(app)
        response = client.get(
            "/historical/day",
            params={"instrument_token": 256265,
                    "from_date": "2026-11-01",
                    "to_date": "2026-12-01"},
            headers={"X-Kite-Gateway-Key": "a" * 32},
        )
    assert response.status_code == 200
    body = response.json()
    assert "candles" in body
    assert body["error"] is None
