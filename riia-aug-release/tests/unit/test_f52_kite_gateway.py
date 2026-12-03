"""Unit tests — F52 Phase 1: kite_gateway standalone FastAPI service (port 8002).

Covers:
  POST /auth/login  — configured + not configured
  GET  /auth/status — logged in + not configured
  GET  /auth/callback — valid nonce + invalid nonce (no auth header required)
  GET  /positions   — logged in + not logged in
  GET  /quote       — with instruments + empty instruments
  GET  /orders      — delegated to KiteClient
  GET  /trades      — delegated to KiteClient
  GET  /instruments/nfo — delegated to KiteClient
  Startup config    — missing / too-short KITE_GATEWAY_KEY

All rita.* services are mocked via FastAPI dependency_overrides; no real network,
no real files, no Kite credentials needed.
KITE_GATEWAY_KEY is set to a fake 32-char value for each test via monkeypatch.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

# ── Constants ─────────────────────────────────────────────────────────────────

FAKE_GATEWAY_KEY = "fakegatewaykeyabcdefghijklmnopqr"  # exactly 32 chars
BAD_KEY = "wrongkey"
IST = timezone(timedelta(hours=5, minutes=30))


# ── Autouse: set KITE_GATEWAY_KEY and clear config cache ─────────────────────

@pytest.fixture(autouse=True)
def _set_gateway_key(monkeypatch):
    monkeypatch.setenv("KITE_GATEWAY_KEY", FAKE_GATEWAY_KEY)
    from kite_gateway.src import config as cfg_mod
    cfg_mod.reset_gateway_key_cache()
    yield
    cfg_mod.reset_gateway_key_cache()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _auth_header() -> dict[str, str]:
    return {"X-Kite-Gateway-Key": FAKE_GATEWAY_KEY}


def _make_login_response(available: bool, login_url: Optional[str] = None,
                         reason: Optional[str] = None) -> MagicMock:
    r = MagicMock()
    r.available = available
    r.login_url = login_url
    r.reason = reason
    return r


def _make_status_response(
    available: bool = True,
    status: str = "logged_in",
    login_date: Optional[date] = None,
    expires_at: Optional[datetime] = None,
    redirect_url_ok: Optional[bool] = None,
) -> MagicMock:
    r = MagicMock()
    r.available = available
    r.status = status
    r.login_date = login_date
    r.expires_at = expires_at
    r.redirect_url_ok = redirect_url_ok
    return r


# ── App fixture ───────────────────────────────────────────────────────────────

@pytest.fixture()
def _app():
    """Create a fresh app per test; return the FastAPI app object for dependency override use."""
    from kite_gateway.main import create_app
    return create_app()


@pytest.fixture()
def client(_app):
    """TestClient wrapping the app; dependency overrides are set by each test."""
    return TestClient(_app, raise_server_exceptions=True)


# ── POST /auth/login ──────────────────────────────────────────────────────────

class TestAuthLogin:
    def test_login_configured(self, _app, client):
        """When Kite is configured, login start returns a login URL."""
        from kite_gateway.src import auth as auth_mod
        fake_url = "https://kite.zerodha.com/connect/login?v=3&api_key=fakekey"
        mock_svc = MagicMock()
        mock_svc.start_login.return_value = _make_login_response(available=True, login_url=fake_url)
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.post("/auth/login", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is True
        assert body["login_url"] == fake_url
        assert body["reason"] is None

    def test_login_not_configured(self, _app, client):
        """When Kite is not configured, returns available=False + reason."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.start_login.return_value = _make_login_response(
            available=False, reason="not_configured"
        )
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.post("/auth/login", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is False
        assert body["reason"] == "not_configured"
        assert body["login_url"] is None

    def test_login_missing_key(self, client):
        """Missing gateway key returns 401."""
        resp = client.post("/auth/login")
        assert resp.status_code == 401
        assert resp.json()["detail"] == "unauthorized"

    def test_login_wrong_key(self, client):
        """Wrong gateway key returns 401."""
        resp = client.post("/auth/login", headers={"X-Kite-Gateway-Key": BAD_KEY})
        assert resp.status_code == 401


# ── GET /auth/status ──────────────────────────────────────────────────────────

class TestAuthStatus:
    def test_status_logged_in(self, _app, client):
        """Status returns all fields when logged in."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.status.return_value = _make_status_response(
            available=True,
            status="logged_in",
            login_date=date(2026, 12, 1),
            expires_at=datetime(2026, 12, 2, 6, 0, tzinfo=IST),
            redirect_url_ok=True,
        )
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.get("/auth/status", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is True
        assert body["status"] == "logged_in"
        assert body["login_date"] == "2026-12-01"
        assert body["expires_at"] is not None
        assert body["redirect_url_ok"] is True

    def test_status_not_configured(self, _app, client):
        """Status returns not_configured when no credentials."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.status.return_value = _make_status_response(
            available=False,
            status="not_configured",
            login_date=None,
            expires_at=None,
            redirect_url_ok=None,
        )
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.get("/auth/status", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is False
        assert body["status"] == "not_configured"
        assert body["login_date"] is None
        assert body["expires_at"] is None

    def test_status_missing_key(self, client):
        """Missing gateway key returns 401."""
        resp = client.get("/auth/status")
        assert resp.status_code == 401


# ── GET /auth/callback ────────────────────────────────────────────────────────

class TestAuthCallback:
    def test_callback_valid_nonce(self, _app, client):
        """Valid nonce + success status → 303 redirect with kite_login=ok."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.complete_login.return_value = "ok"
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.get(
                "/auth/callback",
                params={"request_token": "FAKEREQabcdefghijkl456", "status": "success",
                        "rita_state": "fakenonce123"},
                follow_redirects=False,
            )
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 303
        assert "kite_login=ok" in resp.headers["location"]

    def test_callback_invalid_nonce(self, _app, client):
        """Invalid nonce → 303 redirect with kite_login=invalid_state."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.complete_login.return_value = "invalid_state"
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.get(
                "/auth/callback",
                params={"status": "success", "rita_state": "badnonce"},
                follow_redirects=False,
            )
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 303
        assert "kite_login=invalid_state" in resp.headers["location"]

    def test_callback_no_auth_header_required(self, _app, client):
        """Callback must be reachable without X-Kite-Gateway-Key (Zerodha calls it)."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.complete_login.return_value = "cancelled"
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            # NOTE: no auth header
            resp = client.get(
                "/auth/callback",
                params={"status": "cancelled"},
                follow_redirects=False,
            )
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 303
        assert "kite_login=cancelled" in resp.headers["location"]

    def test_callback_cancelled(self, _app, client):
        """Cancelled Kite login → kite_login=cancelled."""
        from kite_gateway.src import auth as auth_mod
        mock_svc = MagicMock()
        mock_svc.complete_login.return_value = "cancelled"
        _app.dependency_overrides[auth_mod._get_service] = lambda: mock_svc
        try:
            resp = client.get(
                "/auth/callback",
                params={"status": "cancelled"},
                follow_redirects=False,
            )
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 303
        assert "kite_login=cancelled" in resp.headers["location"]


# ── GET /positions ────────────────────────────────────────────────────────────

class TestPositions:
    def test_positions_logged_in(self, _app, client):
        """When logged in, positions data is returned with no error."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_data = {"net": [{"tradingsymbol": "NIFTY"}], "day": []}
        mock_client = MagicMock()
        mock_client.positions.return_value = KiteResult(data=mock_data)
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/positions", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["positions"] == mock_data
        assert body["error"] is None

    def test_positions_not_logged_in(self, _app, client):
        """When not logged in, positions is None with an error message."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_client = MagicMock()
        mock_client.positions.return_value = KiteResult(
            reason="not_logged_in", message="Not logged in to Zerodha today."
        )
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/positions", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["positions"] is None
        assert body["error"] is not None

    def test_positions_missing_key(self, client):
        """Missing gateway key returns 401."""
        resp = client.get("/positions")
        assert resp.status_code == 401


# ── GET /quote ────────────────────────────────────────────────────────────────

class TestQuote:
    def test_quote_valid(self, _app, client):
        """Valid instruments list returns quotes."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_data = {"NSE:NIFTY 50": {"last_price": 24500.0}}
        mock_client = MagicMock()
        mock_client.quote.return_value = KiteResult(data=mock_data)
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/quote", params={"instruments": "NSE:NIFTY 50"},
                              headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["quotes"] == mock_data
        assert body["error"] is None

    def test_quote_empty_instruments(self, client):
        """Empty instruments param returns 400."""
        resp = client.get("/quote", params={"instruments": ""}, headers=_auth_header())
        assert resp.status_code == 400

    def test_quote_missing_param(self, client):
        """Missing instruments query param returns 422 (FastAPI validation)."""
        resp = client.get("/quote", headers=_auth_header())
        assert resp.status_code == 422


# ── GET /orders ───────────────────────────────────────────────────────────────

class TestOrders:
    def test_orders_ok(self, _app, client):
        """Orders endpoint delegates to KiteClient.orders()."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_client = MagicMock()
        mock_client.orders.return_value = KiteResult(data=[{"order_id": "123"}])
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/orders", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["orders"] == [{"order_id": "123"}]
        assert body["error"] is None


# ── GET /trades ───────────────────────────────────────────────────────────────

class TestTrades:
    def test_trades_ok(self, _app, client):
        """Trades endpoint delegates to KiteClient.trades()."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_client = MagicMock()
        mock_client.trades.return_value = KiteResult(data=[{"trade_id": "456"}])
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/trades", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert body["trades"] == [{"trade_id": "456"}]
        assert body["error"] is None


# ── GET /instruments/nfo ──────────────────────────────────────────────────────

class TestInstrumentsNfo:
    def test_instruments_nfo_ok(self, _app, client):
        """Instruments NFO delegates to KiteClient.instruments_nfo()."""
        from kite_gateway.src import market as market_mod
        from rita.services.kite_client import KiteResult
        mock_client = MagicMock()
        mock_client.instruments_nfo.return_value = KiteResult(
            data=[{"tradingsymbol": "NIFTY24DEC24000CE", "lot_size": 25}]
        )
        _app.dependency_overrides[market_mod._client] = lambda: mock_client
        try:
            resp = client.get("/instruments/nfo", headers=_auth_header())
        finally:
            _app.dependency_overrides.clear()
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["instruments"]) == 1
        assert body["error"] is None


# ── Startup config validation ─────────────────────────────────────────────────

class TestStartup:
    def test_missing_gateway_key_raises(self, monkeypatch):
        """get_gateway_key() raises when KITE_GATEWAY_KEY is absent."""
        monkeypatch.delenv("KITE_GATEWAY_KEY", raising=False)
        from kite_gateway.src import config as cfg_mod
        cfg_mod.reset_gateway_key_cache()
        with pytest.raises(RuntimeError, match="KITE_GATEWAY_KEY"):
            cfg_mod.get_gateway_key()
        cfg_mod.reset_gateway_key_cache()

    def test_short_gateway_key_raises(self, monkeypatch):
        """get_gateway_key() raises when KITE_GATEWAY_KEY is shorter than 32 chars."""
        monkeypatch.setenv("KITE_GATEWAY_KEY", "tooshort")
        from kite_gateway.src import config as cfg_mod
        cfg_mod.reset_gateway_key_cache()
        with pytest.raises(RuntimeError, match="32"):
            cfg_mod.get_gateway_key()
        cfg_mod.reset_gateway_key_cache()
