"""Unit tests — F46 Phase 3: Kite token hand-off local -> prod ("Option B").

Covers receiver-mode credentials (API key, no secret), the prod receive route
``PUT /api/v1/kite/session``, the local push service ``kite_session_push`` and the callback's
BackgroundTask push.

FAKE values only. Kite and RITA prod are ``httpx.MockTransport`` handlers; the session repo lives
on ``tmp_path``; env vars are set with ``monkeypatch``. No real network, no real secret files.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from rita.api.v1.workflow import kite_session as session_mod
from rita.repositories.kite_session_file import IST, KiteSessionFileRepo
from rita.services import kite_client as kc
from rita.services import kite_session_push as ktp
from rita.services.kite_client import KiteClient
from rita.services.kite_credentials import KiteCredentials
from rita.services.kite_session_service import (
    CODE_NOT_CONFIGURED,
    KiteSessionService,
    LoginNonceStore,
)

FAKE_KEY = "fakekey123"
FAKE_SECRET = "FAKESECRETabcdefghijklmnop0123"
FAKE_REQ = "FAKEREQUESTabcdefghijklmn456"
FAKE_ACCESS = "FAKEACCESSabcdefghijklmnop789"
FAKE_PUSH_KEY = "FAKEPUSHKEYzyxwvutsrqponmlk9876543210"   # >= 32 chars (MIN_PUSH_KEY_CHARS)
FAKE_PROD = "https://prod.example.test"

PUSH = "/api/v1/kite/session"
CALLBACK = "/api/v1/kite/callback"
NOW = datetime(2026, 11, 29, 9, 15, tzinfo=IST)
SECRET_STRINGS = (FAKE_SECRET, FAKE_REQ, FAKE_ACCESS, FAKE_PUSH_KEY)


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    kc.reset_process_state()
    ktp.FAILED_KEYS.clear()
    for name in (ktp.ENV_PUSH_URL, ktp.ENV_PUSH_KEY):
        monkeypatch.delenv(name, raising=False)
    yield
    kc.reset_process_state()
    ktp.FAILED_KEYS.clear()


def _assert_no_secrets(*texts: str) -> None:
    for text in texts:
        for s in SECRET_STRINGS:
            assert s not in text, "a fake secret/token/key leaked"


class Kite:
    """Fake Kite API: records requests; /portfolio/positions answers ``positions_status``."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.positions_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/portfolio/positions":
            if self.positions_status == 200:
                return httpx.Response(200, json={"status": "success", "data": {"net": [], "day": []}})
            if self.positions_status == 403:
                return httpx.Response(403, json={"status": "error", "error_type": "TokenException",
                                                 "message": f"Incorrect token {FAKE_ACCESS}"})
            return httpx.Response(self.positions_status, json={"status": "error",
                                                               "error_type": "GeneralException",
                                                               "message": "down"})
        if request.url.path == "/session/token":
            return httpx.Response(200, json={"status": "success", "data": {"access_token": FAKE_ACCESS}})
        return httpx.Response(404, json={"status": "error"})


def _receiver_creds() -> KiteCredentials:
    return KiteCredentials(api_key=FAKE_KEY)


def _full_creds() -> KiteCredentials:
    return KiteCredentials(api_key=FAKE_KEY, api_secret=SecretStr(FAKE_SECRET))


# ── Receiver-mode credentials (KiteClient) ─────────────────────────────────────

def test_receiver_mode_read_calls_configured_exchange_not_configured(tmp_path):
    kite = Kite()
    repo = KiteSessionFileRepo(tmp_path / "s.json")
    repo.save(FAKE_ACCESS, NOW - timedelta(minutes=30))
    client = KiteClient(_receiver_creds, repo, transport=httpx.MockTransport(kite), now=lambda: NOW)

    assert client.is_configured() is True
    assert client.can_login() is False
    assert client.login_url("nonce") is None
    assert client.session_state().status == kc.STATE_LOGGED_IN

    res = client.positions()
    assert res.ok
    assert [r.url.path for r in kite.requests] == ["/portfolio/positions"]
    assert kite.requests[0].headers["Authorization"] == f"token {FAKE_KEY}:{FAKE_ACCESS}"

    exch = client.exchange_request_token(FAKE_REQ)
    assert exch.reason == kc.REASON_NOT_CONFIGURED
    assert all(r.url.path != "/session/token" for r in kite.requests)


def test_receiver_mode_session_state_expired_after_cutoff(tmp_path):
    repo = KiteSessionFileRepo(tmp_path / "s.json")
    repo.save(FAKE_ACCESS, NOW)
    later = NOW + timedelta(days=1)          # past the next 06:00 IST
    client = KiteClient(_receiver_creds, repo, transport=httpx.MockTransport(Kite()), now=lambda: later)
    assert client.session_state().status == kc.REASON_TOKEN_EXPIRED
    assert client.positions().reason == kc.REASON_TOKEN_EXPIRED


def test_redaction_tolerates_missing_secret(tmp_path):
    kite = Kite()
    kite.positions_status = 500
    repo = KiteSessionFileRepo(tmp_path / "s.json")
    repo.save(FAKE_ACCESS, NOW)
    client = KiteClient(_receiver_creds, repo, transport=httpx.MockTransport(kite), now=lambda: NOW)
    res = client.positions()
    assert res.reason == kc.REASON_KITE_ERROR
    assert kc._redact(f"bad {FAKE_ACCESS}", (FAKE_ACCESS,)) == "bad [redacted]"
    _assert_no_secrets(str(res.message), repr(_receiver_creds()))


def test_receiver_mode_service_login_and_callback_not_configured(tmp_path):
    kite = Kite()
    repo = KiteSessionFileRepo(tmp_path / "s.json")
    client = KiteClient(_receiver_creds, repo, transport=httpx.MockTransport(kite), now=lambda: NOW)
    nonces = LoginNonceStore()
    svc = KiteSessionService(client, nonces=nonces, redirect_url_loader=lambda: None)

    start = svc.start_login()
    assert start.available is False and start.reason == "not_configured"
    assert len(nonces) == 0

    state = nonces.issue(300)
    assert svc.complete_login(FAKE_REQ, "success", state) == CODE_NOT_CONFIGURED
    assert kite.requests == [] and repo.load() is None

    status = svc.status()
    assert status.status == "not_logged_in" and status.available is False
    assert "local" in status.message.lower()


def test_receiver_mode_status_logged_in_after_adopt(tmp_path):
    kite = Kite()
    repo = KiteSessionFileRepo(tmp_path / "s.json")
    client = KiteClient(_receiver_creds, repo, transport=httpx.MockTransport(kite), now=lambda: NOW)
    res = client.adopt_access_token(FAKE_ACCESS, NOW)
    assert res.ok and res.data["expires_at"] == datetime(2026, 11, 30, 6, 0, tzinfo=IST)
    status = KiteSessionService(client, nonces=LoginNonceStore(), redirect_url_loader=lambda: None).status()
    assert status.status == "logged_in" and status.available is True


# ── Prod receive route ─────────────────────────────────────────────────────────

class Env:
    def __init__(self, tmp_path):
        self.creds = _receiver_creds
        self.kite = Kite()
        self.repo = KiteSessionFileRepo(tmp_path / "kite_session.json")
        self.nonces = LoginNonceStore()

    def service(self) -> KiteSessionService:
        loader = lambda: self.creds() if self.creds else None  # noqa: E731
        client = KiteClient(loader, self.repo, transport=httpx.MockTransport(self.kite))
        return KiteSessionService(client, nonces=self.nonces, redirect_url_loader=lambda: None)


@pytest.fixture
def env(tmp_path, client, monkeypatch):
    from rita.limiter import limiter
    from rita.main import app

    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setattr(ktp, "receive_requires_https", lambda: False)
    e = Env(tmp_path)
    app.dependency_overrides[session_mod._get_service] = e.service
    yield e
    app.dependency_overrides.pop(session_mod._get_service, None)


@pytest.fixture
def enabled(env, monkeypatch):
    monkeypatch.setenv(ktp.ENV_PUSH_KEY, FAKE_PUSH_KEY)
    return env


def _put(client, body=None, key=FAKE_PUSH_KEY, headers=None):
    h = dict(headers or {})
    if key is not None:
        h[ktp.PUSH_KEY_HEADER] = key
    return client.put(PUSH, json=body if body is not None else {"access_token": FAKE_ACCESS}, headers=h)


def test_route_disabled_without_push_key_env(env, client):
    resp = _put(client)
    assert resp.status_code == 404
    assert env.kite.requests == [] and env.repo.load() is None


@pytest.mark.parametrize("key", [None, "", "wrong-key", FAKE_PUSH_KEY + "x"])
def test_route_bad_or_missing_key_401(enabled, client, key):
    resp = _put(client, key=key)
    assert resp.status_code == 401
    assert "status" not in resp.json()
    assert enabled.kite.requests == [] and enabled.repo.load() is None


def test_route_good_key_validates_and_stores(enabled, client, caplog, capsys):
    caplog.set_level("DEBUG")
    resp = _put(client, {"access_token": FAKE_ACCESS, "user_id": "AB1234",
                         "login_time": datetime.now(IST).isoformat()})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "stored" and body["expires_at"]
    assert resp.headers.get("cache-control") == "no-store"
    assert [r.url.path for r in enabled.kite.requests] == ["/portfolio/positions"]
    assert enabled.kite.requests[0].method == "GET"
    stored = enabled.repo.load()
    assert stored is not None and stored.access_token.get_secret_value() == FAKE_ACCESS
    out = capsys.readouterr()
    _assert_no_secrets(resp.text, caplog.text, out.out, out.err)


def test_route_token_invalid_422_not_stored(enabled, client, caplog, capsys):
    caplog.set_level("DEBUG")
    enabled.kite.positions_status = 403
    resp = _put(client)
    assert resp.status_code == 422
    assert resp.json() == {"status": "token_invalid"}
    assert enabled.repo.load() is None
    out = capsys.readouterr()
    _assert_no_secrets(resp.text, caplog.text, out.out, out.err)


def test_route_kite_down_502_not_stored(enabled, client):
    enabled.kite.positions_status = 503
    resp = _put(client)
    assert resp.status_code == 502 and resp.json() == {"status": "kite_unavailable"}
    assert enabled.repo.load() is None


def test_route_not_configured_409(enabled, client):
    enabled.creds = None
    resp = _put(client)
    assert resp.status_code == 409 and resp.json() == {"status": "not_configured"}
    assert enabled.kite.requests == [] and enabled.repo.load() is None


@pytest.mark.parametrize("token", ["short", "has space 12345", "bad;chars;1234", "x" * 129, 12345678, None])
def test_route_invalid_body_never_echoes_token(enabled, client, token):
    resp = _put(client, {"access_token": token})
    assert resp.status_code == 422 and resp.json() == {"status": "invalid_body"}
    assert enabled.kite.requests == [] and enabled.repo.load() is None
    if isinstance(token, str):
        assert token not in resp.text


def test_route_production_requires_https(enabled, client, monkeypatch):
    monkeypatch.setattr(ktp, "receive_requires_https", lambda: True)
    resp = _put(client)                                   # TestClient scheme is http
    assert resp.status_code == 400
    assert enabled.kite.requests == [] and enabled.repo.load() is None
    resp = _put(client, headers={"X-Forwarded-Proto": "http"})
    assert resp.status_code == 400
    resp = _put(client, headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200 and resp.json()["status"] == "stored"


def test_route_login_time_outside_window_falls_back_to_now(enabled, client):
    old = (datetime.now(IST) - timedelta(days=3)).isoformat()
    resp = _put(client, {"access_token": FAKE_ACCESS, "login_time": old})
    assert resp.status_code == 200
    saved = enabled.repo.load().saved_at
    assert abs((datetime.now(IST) - saved).total_seconds()) < 120


# ── Local push service ─────────────────────────────────────────────────────────

class Prod:
    """Fake RITA prod: replies with the queued responses (or raises queued exceptions)."""

    def __init__(self, *replies):
        self.requests: list[httpx.Request] = []
        self._replies = list(replies)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self._replies.pop(0) if self._replies else httpx.Response(200, json={"status": "stored"})
        if isinstance(reply, Exception):
            raise reply
        return reply


def _push_env(monkeypatch, url=FAKE_PROD):
    monkeypatch.setenv(ktp.ENV_PUSH_URL, url)
    monkeypatch.setenv(ktp.ENV_PUSH_KEY, FAKE_PUSH_KEY)


def test_push_disabled_without_env_makes_no_call():
    prod = Prod()
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_DISABLED and prod.requests == []
    assert ktp.push_configured() is False


@pytest.mark.parametrize("url", ["http://prod.example.test", "ftp://prod.example.test", "prod.example.test",
                                 "https://", "https://prod.example.test?x=1"])
def test_push_refuses_non_https_url(monkeypatch, url):
    _push_env(monkeypatch, url)
    prod = Prod()
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_INSECURE_URL and prod.requests == []


def test_push_success_sends_put_with_key_header(monkeypatch, caplog, capsys):
    caplog.set_level("DEBUG")
    _push_env(monkeypatch, FAKE_PROD + "/")
    prod = Prod(httpx.Response(200, json={"status": "stored"}))
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.ok and res.http_status == 200
    assert len(prod.requests) == 1
    req = prod.requests[0]
    assert req.method == "PUT" and str(req.url) == FAKE_PROD + PUSH
    assert req.headers[ktp.PUSH_KEY_HEADER] == FAKE_PUSH_KEY
    body = json.loads(req.content)
    assert body["access_token"] == FAKE_ACCESS and body["login_time"] == NOW.isoformat()
    out = capsys.readouterr()
    _assert_no_secrets(caplog.text, out.out, out.err, repr(res))
    assert "kite.token_push" in (caplog.text + out.out + out.err)


def test_push_timeout_retries_once_then_unreachable(monkeypatch):
    _push_env(monkeypatch)
    prod = Prod(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), httpx.Response(200))
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_UNREACHABLE and res.http_status is None
    assert len(prod.requests) == 2


def test_push_5xx_retry_then_success(monkeypatch):
    _push_env(monkeypatch)
    prod = Prod(httpx.Response(503), httpx.Response(200, json={"status": "stored"}))
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.ok and len(prod.requests) == 2


def test_push_5xx_twice_is_server_error(monkeypatch):
    _push_env(monkeypatch)
    prod = Prod(httpx.Response(502), httpx.Response(503))
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_SERVER_ERROR and res.http_status == 503
    assert len(prod.requests) == 2


@pytest.mark.parametrize("status", [401, 404, 409, 422, 302])
def test_push_4xx_or_redirect_is_final_rejected(monkeypatch, status):
    _push_env(monkeypatch)
    prod = Prod(httpx.Response(status, headers={"location": "http://evil.test/"}))
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_REJECTED and res.http_status == status
    assert len(prod.requests) == 1


def test_receive_key_compare(monkeypatch):
    assert ktp.receive_enabled() is False
    assert ktp.push_key_matches(FAKE_PUSH_KEY) is False      # disabled: nothing matches
    monkeypatch.setenv(ktp.ENV_PUSH_KEY, FAKE_PUSH_KEY)
    assert ktp.receive_enabled() is True
    assert ktp.push_key_matches(FAKE_PUSH_KEY) is True
    assert ktp.push_key_matches(None) is False
    assert ktp.push_key_matches("") is False
    assert ktp.push_key_matches(FAKE_PUSH_KEY[:-1]) is False


# ── Callback → BackgroundTask push (local) ─────────────────────────────────────

@pytest.fixture
def local_env(env):
    env.creds = _full_creds
    return env


def test_callback_ok_pushes_in_background(local_env, client, monkeypatch):
    _push_env(monkeypatch)
    calls = []
    monkeypatch.setattr(ktp, "push_kite_token",
                        lambda token, login_time=None, **kw: calls.append((token, login_time))
                        or ktp.PushResult(ktp.OUTCOME_STORED, 200))
    state = local_env.nonces.issue(300)
    resp = client.get(CALLBACK, params={"request_token": FAKE_REQ, "status": "success",
                                        "rita_state": state}, follow_redirects=False)
    assert resp.status_code == 303
    assert "kite_login=ok" in resp.headers["location"]
    assert len(calls) == 1 and calls[0][0] == FAKE_ACCESS
    _assert_no_secrets(resp.headers["location"], resp.text)


def test_callback_push_failure_never_fails_login(local_env, client, monkeypatch):
    _push_env(monkeypatch)

    def boom(*a, **kw):
        raise RuntimeError("prod down")

    monkeypatch.setattr(ktp, "push_kite_token", boom)
    state = local_env.nonces.issue(300)
    resp = client.get(CALLBACK, params={"request_token": FAKE_REQ, "status": "success",
                                        "rita_state": state}, follow_redirects=False)
    assert resp.status_code == 303 and "kite_login=ok" in resp.headers["location"]
    assert local_env.repo.load() is not None


def test_callback_push_timeout_logged_login_ok(local_env, client, monkeypatch, caplog, capsys):
    caplog.set_level("DEBUG")
    _push_env(monkeypatch)
    real_push = ktp.push_kite_token
    prod = Prod(httpx.ConnectTimeout("t"), httpx.ConnectTimeout("t"))
    outcomes = []

    def push(token, login_time=None, **kw):
        res = real_push(token, login_time, transport=httpx.MockTransport(prod))
        outcomes.append(res.outcome)
        return res

    monkeypatch.setattr(ktp, "push_kite_token", push)
    state = local_env.nonces.issue(300)
    resp = client.get(CALLBACK, params={"request_token": FAKE_REQ, "status": "success",
                                        "rita_state": state}, follow_redirects=False)
    assert resp.status_code == 303 and "kite_login=ok" in resp.headers["location"]
    assert outcomes == [ktp.OUTCOME_UNREACHABLE] and len(prod.requests) == 2
    out = capsys.readouterr()
    # httpx (or httpx2 on some CI images) logs the TEST client's own callback request line
    # (GET http://testserver/...callback?request_token=); that is the test harness, not RITA.
    # Match any httpx-family logger name to cover both "httpx" and "httpx2".
    app_logs = "\n".join(r.getMessage() for r in caplog.records
                         if not (r.name.startswith("httpx") and "testserver" in r.getMessage()))
    _assert_no_secrets(app_logs, out.out, out.err)


def test_callback_without_push_env_makes_no_push(local_env, client, monkeypatch):
    calls = []
    monkeypatch.setattr(ktp, "push_kite_token", lambda *a, **kw: calls.append(a))
    state = local_env.nonces.issue(300)
    resp = client.get(CALLBACK, params={"request_token": FAKE_REQ, "status": "success",
                                        "rita_state": state}, follow_redirects=False)
    assert resp.status_code == 303 and "kite_login=ok" in resp.headers["location"]
    assert calls == []


def test_callback_failed_exchange_makes_no_push(local_env, client, monkeypatch):
    _push_env(monkeypatch)
    calls = []
    monkeypatch.setattr(ktp, "push_kite_token", lambda *a, **kw: calls.append(a))
    resp = client.get(CALLBACK, params={"request_token": FAKE_REQ, "status": "success",
                                        "rita_state": "not-a-nonce"}, follow_redirects=False)
    assert "kite_login=invalid_state" in resp.headers["location"]
    assert calls == []


# ── New P3 files are tracked (.gitignore has a broad ``*token*`` rule) ─────────

def test_p3_files_not_git_ignored():
    import shutil
    import subprocess
    from pathlib import Path

    if shutil.which("git") is None:
        pytest.skip("git not available")
    root = Path(__file__).resolve().parents[2]
    files = ("src/rita/services/kite_session_push.py", "scripts/push_kite_session.py",
             "tests/unit/test_f46_p3_kite_session_handoff.py")
    res = subprocess.run(["git", "-C", str(root), "check-ignore", "--no-index", *files],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 1 and res.stdout.strip() == "", res.stdout


# ── Review fixes: body parsed after auth (A1), fail-only limit (A2), min key length (A3) ──

def _put_raw(client, content: bytes, key=FAKE_PUSH_KEY, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    if key is not None:
        h[ktp.PUSH_KEY_HEADER] = key
    return client.put(PUSH, content=content, headers=h)


@pytest.mark.parametrize("raw", [
    json.dumps(FAKE_ACCESS).encode(),                     # JSON string
    json.dumps([FAKE_ACCESS]).encode(),                   # JSON array
    json.dumps(12345).encode(),                           # JSON number
    b"{not json " + FAKE_ACCESS.encode(),                 # unreadable
    b"",                                                  # empty
])
def test_route_non_object_body_422_never_echoes(enabled, client, raw):
    resp = _put_raw(client, raw)
    assert resp.status_code == 422 and resp.json() == {"status": "invalid_body"}
    assert FAKE_ACCESS not in resp.text
    assert enabled.kite.requests == [] and enabled.repo.load() is None


@pytest.mark.parametrize("raw", [b"{broken", json.dumps([FAKE_ACCESS]).encode()])
def test_route_disabled_returns_404_for_any_body(env, client, raw):
    resp = _put_raw(client, raw)
    assert resp.status_code == 404
    assert FAKE_ACCESS not in resp.text


def test_route_bad_key_with_bad_body_is_401_not_422(enabled, client):
    resp = _put_raw(client, json.dumps([FAKE_ACCESS]).encode(), key="wrong-key")
    assert resp.status_code == 401
    assert FAKE_ACCESS not in resp.text


def test_failed_key_limit_counts_only_failures_per_client(enabled, client):
    stranger = {"X-Forwarded-For": "203.0.113.9, 10.0.0.1"}
    owner = {"X-Forwarded-For": "198.51.100.7"}
    for _ in range(10):
        assert _put(client, key="wrong-key", headers=stranger).status_code == 401
    assert _put(client, key="wrong-key", headers=stranger).status_code == 429
    assert _put(client, headers=stranger).status_code == 429          # blocked client stays blocked
    # the owner's valid pushes are unaffected and never count
    for _ in range(12):
        assert _put(client, headers=owner).status_code == 200


def test_failed_key_limiter_window_expires():
    t = [0.0]
    lim = ktp.FailedKeyLimiter(max_failures=2, window_seconds=60, clock=lambda: t[0])
    lim.record("a")
    lim.record("a")
    assert lim.blocked("a") and not lim.blocked("b")
    t[0] = 61.0
    assert not lim.blocked("a")


def test_short_push_key_disables_route_and_push(env, client, monkeypatch):
    short = "x" * (ktp.MIN_PUSH_KEY_CHARS - 1)
    monkeypatch.setenv(ktp.ENV_PUSH_KEY, short)
    assert ktp.receive_enabled() is False
    resp = _put(client, key=short)
    assert resp.status_code == 404 and env.repo.load() is None

    monkeypatch.setenv(ktp.ENV_PUSH_URL, FAKE_PROD)
    prod = Prod()
    res = ktp.push_kite_token(FAKE_ACCESS, NOW, transport=httpx.MockTransport(prod))
    assert res.outcome == ktp.OUTCOME_KEY_TOO_SHORT and prod.requests == []
    assert ktp.push_configured() is False
