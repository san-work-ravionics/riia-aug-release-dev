"""Unit tests — F46 Phase 1: Kite login start, callback and status routes.

POST /api/v1/kite/login                  (Workflow, JWT)
GET  /api/v1/kite/callback               (Workflow, no JWT; nonce + rate limit)
GET  /api/v1/experience/fno/kite-status  (Experience, JWT, read-only)

FAKE credentials only; the service is injected through ``app.dependency_overrides`` on each
route module's ``_get_service``, with a session repo on ``tmp_path``, a fresh
``LoginNonceStore`` and an ``httpx.MockTransport`` — no real network, no real files.
"""
from __future__ import annotations

import logging
from datetime import datetime
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import SecretStr

from rita.api.experience import fno_kite_status as status_mod
from rita.api.v1.workflow import kite_session as session_mod
from rita.logging_config import RedactKiteCallbackQueryFilter
from rita.repositories.kite_session_file import IST, KiteSessionFileRepo
from rita.services import kite_client as kc
from rita.services.kite_client import KiteClient
from rita.services.kite_credentials import KiteCredentials
from rita.services.kite_session_service import KiteSessionService, LoginNonceStore

FAKE_KEY = "fakekey123"
FAKE_SECRET = "FAKESECRETabcdefghijklmnop0123"
FAKE_REQ = "FAKEREQUESTabcdefghijklmn456"
FAKE_ACCESS = "FAKEACCESSabcdefghijklmnop789"
CALLBACK_URL = "http://localhost:8000/api/v1/kite/callback"

LOGIN = "/api/v1/kite/login"
CALLBACK = "/api/v1/kite/callback"
STATUS = "/api/v1/experience/fno/kite-status"


class FakeClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class MonoClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Env:
    """Mutable test environment the injected service is built from."""

    def __init__(self, tmp_path):
        self.configured = True
        self.redirect_url = CALLBACK_URL
        self.clock = FakeClock(datetime(2026, 11, 28, 10, 0, tzinfo=IST))
        self.mono = MonoClock()
        self.nonces = LoginNonceStore(clock=self.mono)
        self.repo = KiteSessionFileRepo(tmp_path / "kite_session.json")
        self.requests: list[httpx.Request] = []
        self.exchange_status = 200

    def creds(self):
        if not self.configured:
            return None
        return KiteCredentials(api_key=FAKE_KEY, api_secret=SecretStr(FAKE_SECRET),
                               redirect_url=self.redirect_url)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/session/token" and self.exchange_status == 200:
            return httpx.Response(200, json={"status": "success", "data": {"access_token": FAKE_ACCESS}})
        return httpx.Response(self.exchange_status, json={"status": "error", "error_type": "GeneralException",
                                                          "message": "fail"})

    def service(self) -> KiteSessionService:
        client = KiteClient(self.creds, self.repo, transport=httpx.MockTransport(self.handler), now=self.clock)
        return KiteSessionService(client, nonces=self.nonces, redirect_url_loader=lambda: self.redirect_url)


@pytest.fixture
def env(tmp_path, client, monkeypatch):
    from unittest.mock import MagicMock

    from rita.limiter import limiter
    from rita.main import app

    kc.reset_process_state()
    monkeypatch.setattr(limiter, "enabled", False)
    e = Env(tmp_path)
    app.dependency_overrides[session_mod._get_service] = e.service
    # F52 P3: kite_session login route now uses _get_client (KiteGatewayClient);
    # bridge via mock so login tests keep running against the same KiteSessionService
    login_gw = MagicMock()
    login_gw.start_login.side_effect = lambda: e.service().start_login()
    app.dependency_overrides[session_mod._get_client] = lambda: login_gw
    # F52 P2: fno_kite_status now uses KiteGatewayClient._get_client; same bridge
    status_gw = MagicMock()
    status_gw.auth_status.side_effect = lambda: e.service().status()
    app.dependency_overrides[status_mod._get_client] = lambda: status_gw
    yield e
    app.dependency_overrides.pop(session_mod._get_service, None)
    app.dependency_overrides.pop(session_mod._get_client, None)
    app.dependency_overrides.pop(status_mod._get_client, None)
    kc.reset_process_state()


@pytest.fixture
def authed(env):
    from rita.auth import get_current_user
    from rita.main import app

    user = MagicMock()
    user.id = "user-f46"
    app.dependency_overrides[get_current_user] = lambda: user
    yield env
    app.dependency_overrides.pop(get_current_user, None)


def _start(client) -> str:
    resp = client.post(LOGIN)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["available"] is True
    q = parse_qs(urlparse(body["login_url"]).query)
    rp = parse_qs(q["redirect_params"][0])
    return rp["rita_state"][0]


def _callback(client, **params):
    return client.get(CALLBACK, params=params, follow_redirects=False)


def _location_query(resp) -> dict:
    loc = resp.headers["location"]
    assert loc.startswith("/dashboard/fno.html?")
    return parse_qs(urlparse(loc).query)


# ── JWT required ───────────────────────────────────────────────────────────────

def test_login_requires_jwt(env, client):
    assert client.post(LOGIN).status_code in (401, 403)
    assert len(env.nonces) == 0


def test_status_requires_jwt(env, client):
    assert client.get(STATUS).status_code in (401, 403)


# ── Login start ────────────────────────────────────────────────────────────────

def test_login_not_configured_returns_available_false_no_nonce(authed, client):
    authed.configured = False
    resp = client.post(LOGIN)
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is False
    assert body["reason"] == "not_configured"
    assert body["login_url"] is None
    assert len(authed.nonces) == 0
    assert authed.requests == []


def test_login_configured_returns_login_url_with_rita_state(authed, client):
    resp = client.post(LOGIN)
    body = resp.json()
    assert body["available"] is True and body["reason"] is None
    url = body["login_url"]
    assert url.startswith("https://kite.zerodha.com/connect/login?v=3&api_key=" + FAKE_KEY)
    assert "redirect_params=rita_state%3D" in url
    assert FAKE_SECRET not in resp.text
    assert len(authed.nonces) == 1
    assert authed.requests == []


# ── Callback: nonce protection ─────────────────────────────────────────────────

def test_callback_missing_nonce_is_invalid_state(authed, client):
    _start(client)
    resp = _callback(client, request_token=FAKE_REQ, status="success")
    assert resp.status_code == 303
    assert _location_query(resp)["kite_login"] == ["invalid_state"]
    assert authed.requests == [] and authed.repo.load() is None


def test_callback_wrong_nonce_is_invalid_state(authed, client):
    _start(client)
    resp = _callback(client, request_token=FAKE_REQ, status="success", rita_state="not-the-nonce")
    assert _location_query(resp)["kite_login"] == ["invalid_state"]
    assert authed.requests == [] and authed.repo.load() is None


def test_callback_expired_nonce_is_invalid_state(authed, client):
    state = _start(client)
    authed.mono.t += 301   # TTL 300 s from config
    resp = _callback(client, request_token=FAKE_REQ, status="success", rita_state=state)
    assert _location_query(resp)["kite_login"] == ["invalid_state"]
    assert authed.requests == []


def test_callback_cancelled_on_non_success_status(authed, client):
    state = _start(client)
    resp = _callback(client, request_token=FAKE_REQ, status="cancelled", rita_state=state)
    assert _location_query(resp)["kite_login"] == ["cancelled"]
    assert authed.requests == [] and authed.repo.load() is None


def test_callback_success_stores_session_and_redirects_without_token(authed, client):
    state = _start(client)
    resp = _callback(client, request_token=FAKE_REQ, status="success", rita_state=state,
                     action="login", type="login")
    assert resp.status_code == 303
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"
    q = _location_query(resp)
    assert set(q) == {"page", "kite_login"}
    assert q == {"page": ["manoeuvre"], "kite_login": ["ok"]}
    loc = resp.headers["location"]
    for s in (FAKE_REQ, FAKE_ACCESS, FAKE_SECRET):
        assert s not in loc and s not in resp.text

    assert len(authed.requests) == 1 and authed.requests[0].url.path == "/session/token"
    assert authed.repo.path.is_file()
    stored = authed.repo.load()
    assert stored.access_token.get_secret_value() == FAKE_ACCESS

    status = client.get(STATUS).json()
    assert status["status"] == "logged_in" and status["available"] is True


def test_callback_reused_nonce_is_invalid_state_and_not_exchanged_twice(authed, client):
    state = _start(client)
    assert _location_query(_callback(client, request_token=FAKE_REQ, status="success",
                                     rita_state=state))["kite_login"] == ["ok"]
    again = _callback(client, request_token=FAKE_REQ, status="success", rita_state=state)
    assert _location_query(again)["kite_login"] == ["invalid_state"]
    assert len(authed.requests) == 1


def test_callback_exchange_failure_is_failed(authed, client):
    authed.exchange_status = 500
    state = _start(client)
    resp = _callback(client, request_token=FAKE_REQ, status="success", rita_state=state)
    assert _location_query(resp)["kite_login"] == ["failed"]
    assert authed.repo.load() is None


def test_callback_not_configured_after_nonce(authed, client):
    state = _start(client)
    authed.configured = False
    resp = _callback(client, request_token=FAKE_REQ, status="success", rita_state=state)
    assert _location_query(resp)["kite_login"] == ["not_configured"]
    assert authed.requests == []


def test_callback_no_params_never_422(authed, client):
    resp = _callback(client)
    assert resp.status_code == 303
    assert _location_query(resp)["kite_login"] == ["invalid_state"]


# ── Status: daily expiry around 06:00 IST ──────────────────────────────────────

def _status(client) -> dict:
    resp = client.get(STATUS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_status_not_configured(authed, client):
    authed.configured = False
    body = _status(client)
    assert body["status"] == "not_configured" and body["available"] is False
    assert body["reason"] == "not_configured"


def test_status_not_logged_in(authed, client):
    body = _status(client)
    assert body["status"] == "not_logged_in" and body["available"] is False
    assert body["login_date"] is None and body["expires_at"] is None


def test_status_login_after_0600_expires_next_day(authed, client):
    authed.repo.save(FAKE_ACCESS, datetime(2026, 11, 27, 9, 15, tzinfo=IST))

    authed.clock.now = datetime(2026, 11, 27, 15, 0, tzinfo=IST)
    body = _status(client)
    assert body["status"] == "logged_in" and body["available"] is True and body["reason"] is None
    assert body["login_date"] == "2026-11-27"
    assert datetime.fromisoformat(body["expires_at"]) == datetime(2026, 11, 28, 6, 0, tzinfo=IST)
    assert body["expires_at"].endswith("+05:30")

    authed.clock.now = datetime(2026, 11, 28, 5, 59, tzinfo=IST)
    assert _status(client)["status"] == "logged_in"

    authed.clock.now = datetime(2026, 11, 28, 6, 0, tzinfo=IST)
    body = _status(client)
    assert body["status"] == "token_expired" and body["reason"] == "token_expired"
    assert body["available"] is False
    assert FAKE_ACCESS not in str(body)
    assert authed.requests == []   # status never touches the network


def test_status_login_before_0600_expires_same_day(authed, client):
    authed.repo.save(FAKE_ACCESS, datetime(2026, 11, 28, 5, 30, tzinfo=IST))
    authed.clock.now = datetime(2026, 11, 28, 5, 45, tzinfo=IST)
    body = _status(client)
    assert body["status"] == "logged_in"
    assert datetime.fromisoformat(body["expires_at"]) == datetime(2026, 11, 28, 6, 0, tzinfo=IST)

    authed.clock.now = datetime(2026, 11, 28, 6, 1, tzinfo=IST)
    assert _status(client)["status"] == "token_expired"


def test_status_corrupt_session_file_is_not_logged_in(authed, client):
    authed.repo.path.write_text("{not json", encoding="utf-8")
    assert _status(client)["status"] == "not_logged_in"


@pytest.mark.parametrize("redirect_url, expected", [
    (CALLBACK_URL, True),
    (CALLBACK_URL + "/", True),
    ("http://localhost:8000/other/callback", False),
    (None, None),
])
def test_status_redirect_url_ok(authed, client, redirect_url, expected):
    authed.redirect_url = redirect_url
    body = _status(client)
    assert body["redirect_url"] == redirect_url
    assert body["redirect_url_ok"] is expected


# ── Nonce store cap ────────────────────────────────────────────────────────────

def test_nonce_store_evicts_oldest_at_cap_16():
    store = LoginNonceStore()
    issued = [store.issue(300) for _ in range(17)]
    assert len(store) == 16
    assert store.consume(issued[0]) is False        # oldest evicted
    assert store.consume(issued[-1]) is True        # newest kept
    assert store.consume(issued[-1]) is False       # single use
    assert store.consume(issued[1]) is True


def test_nonce_store_ttl_expiry():
    mono = MonoClock()
    store = LoginNonceStore(clock=mono)
    n = store.issue(300)
    mono.t += 299
    assert len(store) == 1
    mono.t += 2
    assert store.consume(n) is False


# ── Access-log redaction filter ────────────────────────────────────────────────

def _access_record(full_path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", full_path, "1.1", 303), None,
    )


def test_access_log_filter_strips_callback_query():
    f = RedactKiteCallbackQueryFilter("/api/v1/kite/callback")
    rec = _access_record(f"/api/v1/kite/callback?request_token={FAKE_REQ}&status=success&rita_state=abc")
    assert f.filter(rec) is True
    msg = rec.getMessage()
    assert "/api/v1/kite/callback?[redacted]" in msg
    assert FAKE_REQ not in msg and "rita_state" not in msg


def test_access_log_filter_strips_request_token_on_other_path():
    f = RedactKiteCallbackQueryFilter("/api/v1/kite/callback")
    rec = _access_record(f"/something/else?request_token={FAKE_REQ}")
    f.filter(rec)
    assert FAKE_REQ not in rec.getMessage()


@pytest.mark.parametrize("path", [
    "/api/v1/experience/fno/kite-status",
    "/api/v1/experience/fno/kite-live?instrument_id=NIFTY",
    "/dashboard/fno.html?page=manoeuvre&kite_login=ok",
])
def test_access_log_filter_leaves_other_paths_unchanged(path):
    f = RedactKiteCallbackQueryFilter("/api/v1/kite/callback")
    rec = _access_record(path)
    before = rec.getMessage()
    assert f.filter(rec) is True
    assert rec.getMessage() == before


def test_access_log_filter_installed_on_uvicorn_access():
    import rita.main  # noqa: F401  (installs the filter at import)

    filters = logging.getLogger("uvicorn.access").filters
    assert sum(isinstance(f, RedactKiteCallbackQueryFilter) for f in filters) == 1
