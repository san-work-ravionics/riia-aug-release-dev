"""F46 Phase 1 — Kite daily login orchestration (login start, callback, status).

Login protection: ``start_login`` (JWT-protected route) mints a ``secrets.token_urlsafe(32)``
nonce kept in a process-wide in-memory store (single use, TTL from config, cap 16, lock) and
returns the Kite login URL with ``redirect_params=rita_state=<nonce>``. Kite echoes
``rita_state`` on its redirect to the unauthenticated callback; ``complete_login`` accepts it
only on a constant-time match and deletes it, so a request_token is exchanged at most once per
nonce and never for a caller that did not start the login.

At the cap the OLDEST pending nonce is evicted (expired ones are purged on every access), so
repeated "Login" clicks never block a fresh login. A server restart drops every pending nonce
(callback → ``invalid_state``; the user simply logs in again).

Callback result codes (in evaluation order): ``invalid_state`` → ``cancelled`` →
``not_configured`` → ``failed`` → ``ok``. Codes are the only thing that leaves this module
towards the browser; the request_token, access token and secret never do.

F46 Phase 3 — token hand-off (local app -> prod):
  * ``push_session_to_prod`` (local) is queued by the callback route as a BackgroundTask after
    a successful exchange when ``RITA_KITE_PUSH_URL`` + ``RITA_KITE_PUSH_KEY`` are set; the push
    never blocks or fails the local login.
  * ``receive_session`` (prod, ``PUT /api/v1/kite/session``) validates the handed-over token
    with one read-only Kite GET and stores it with the same expiry rule. Receive codes:
    ``stored`` / ``invalid_body`` / ``not_configured`` / ``token_invalid`` / ``kite_unavailable``
    / ``store_failed``.
"""
from __future__ import annotations

import hmac
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import structlog

from rita.config import get_settings
from rita.repositories.kite_session_file import IST
from rita.schemas.kite_session import KiteLoginStartResponse, KiteStatusResponse
from rita.services import kite_session_push
from rita.services.kite_client import (
    REASON_NOT_CONFIGURED,
    REASON_NOT_LOGGED_IN,
    REASON_TOKEN_EXPIRED,
    REASON_UNREACHABLE,
    STATE_LOGGED_IN,
    STORE_FAILED_MESSAGE,
    KiteClient,
)
from rita.services.kite_credentials import load_kite_redirect_url

log = structlog.get_logger()

CODE_OK = "ok"
CODE_CANCELLED = "cancelled"
CODE_INVALID_STATE = "invalid_state"
CODE_NOT_CONFIGURED = "not_configured"
CODE_FAILED = "failed"
RETURN_CODES = (CODE_OK, CODE_CANCELLED, CODE_INVALID_STATE, CODE_NOT_CONFIGURED, CODE_FAILED)

# F46 P3 receive codes (PUT /api/v1/kite/session)
RECV_STORED = "stored"
RECV_INVALID_BODY = "invalid_body"
RECV_NOT_CONFIGURED = "not_configured"
RECV_TOKEN_INVALID = "token_invalid"
RECV_KITE_UNAVAILABLE = "kite_unavailable"
RECV_STORE_FAILED = "store_failed"
RECEIVE_CODES = (RECV_STORED, RECV_INVALID_BODY, RECV_NOT_CONFIGURED, RECV_TOKEN_INVALID,
                 RECV_KITE_UNAVAILABLE, RECV_STORE_FAILED)

# Kite access tokens are short alphanumeric strings; the bounds keep header/log abuse out.
ACCESS_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{8,128}$")
_USER_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
# A pushed login_time is trusted only inside this window (else the receive time is used).
_LOGIN_TIME_MAX_AGE = timedelta(hours=24)
_LOGIN_TIME_MAX_SKEW = timedelta(minutes=5)

NONCE_CAP = 16
_MAX_STATE_CHARS = 128

_STATUS_MESSAGES = {
    STATE_LOGGED_IN: "Logged in to Zerodha for today.",
    REASON_NOT_LOGGED_IN: "Not logged in to Zerodha today. Use 'Login to Zerodha'.",
    REASON_TOKEN_EXPIRED: "Zerodha session expired (Kite sessions end around 06:00 IST). Log in again.",
    REASON_NOT_CONFIGURED: "Kite is not configured: set KITE_API_KEY and KITE_API_SECRET in the "
                           "environment or the local key file.",
}
# F46 P3 receiver mode (API key, no secret): the session arrives from the local app.
_RECEIVER_NOT_LOGGED_IN = ("Not logged in to Zerodha today. Log in on the local RITA app; "
                           "it sends the session here.")


def _parse_login_time(value: Any, now: datetime) -> Optional[datetime]:
    """ISO-8601 login time (naive = IST) inside [now - 24 h, now + 5 min], else ``None``."""
    if not isinstance(value, str) or not value or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    parsed = parsed.astimezone(IST)
    if parsed > now + _LOGIN_TIME_MAX_SKEW or parsed < now - _LOGIN_TIME_MAX_AGE:
        return None
    return min(parsed, now)


class LoginNonceStore:
    """Single-use, TTL-bound login nonces. Thread-safe; in memory only (never persisted)."""

    def __init__(self, cap: int = NONCE_CAP, clock: Callable[[], float] = time.monotonic) -> None:
        self._cap = cap
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: "OrderedDict[str, float]" = OrderedDict()   # nonce -> expiry (monotonic)

    def _purge_locked(self) -> None:
        now = self._clock()
        for nonce in [n for n, exp in self._pending.items() if exp <= now]:
            del self._pending[nonce]

    def issue(self, ttl_seconds: float) -> str:
        nonce = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_locked()
            while len(self._pending) >= self._cap:
                self._pending.popitem(last=False)          # evict the oldest pending entry
            self._pending[nonce] = self._clock() + ttl_seconds
        return nonce

    def consume(self, candidate: Optional[str]) -> bool:
        """True (and the nonce is deleted) only for a pending, unexpired, exactly matching nonce."""
        if not candidate or len(candidate) > _MAX_STATE_CHARS:
            return False
        cand = candidate.encode("utf-8", errors="replace")
        with self._lock:
            self._purge_locked()
            match = None
            for nonce in self._pending:
                if hmac.compare_digest(nonce.encode("ascii"), cand):
                    match = nonce
            if match is None:
                return False
            del self._pending[match]
            return True

    def __len__(self) -> int:
        with self._lock:
            self._purge_locked()
            return len(self._pending)

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()


_DEFAULT_NONCES = LoginNonceStore()


class KiteSessionService:
    def __init__(
        self,
        client: KiteClient,
        nonces: LoginNonceStore = _DEFAULT_NONCES,
        redirect_url_loader: Callable[[], Optional[str]] = load_kite_redirect_url,
    ) -> None:
        cfg = get_settings().integrations
        self._client = client
        self._nonces = nonces
        self._load_redirect_url = redirect_url_loader
        self._ttl = cfg.kite_login_state_ttl_seconds
        self._callback_path = cfg.kite_callback_path

    @classmethod
    def from_settings(cls) -> "KiteSessionService":
        return cls(KiteClient.from_settings())

    # ── Route A: login start ──────────────────────────────────────────────────
    def start_login(self) -> KiteLoginStartResponse:
        """Not configured (no key, or receiver mode without the secret) → no nonce, no network.
        Otherwise a fresh nonce + Kite login URL."""
        if not self._client.can_login():
            return KiteLoginStartResponse(available=False, reason=REASON_NOT_CONFIGURED,
                                          message=_STATUS_MESSAGES[REASON_NOT_CONFIGURED])
        nonce = self._nonces.issue(self._ttl)
        url = self._client.login_url(nonce)
        if url is None:   # credentials vanished between the two reads
            self._nonces.consume(nonce)
            return KiteLoginStartResponse(available=False, reason=REASON_NOT_CONFIGURED,
                                          message=_STATUS_MESSAGES[REASON_NOT_CONFIGURED])
        log.info("kite.login_started")
        return KiteLoginStartResponse(available=True, login_url=url)

    # ── Route B: callback ─────────────────────────────────────────────────────
    def complete_login(self, request_token: Optional[str], status: Optional[str],
                       rita_state: Optional[str]) -> str:
        """Return one of ``RETURN_CODES``. Never raises; never logs the request_token."""
        reason: Optional[str] = None
        try:
            if not self._nonces.consume(rita_state):
                code = CODE_INVALID_STATE
            elif status != "success" or not request_token:
                code = CODE_CANCELLED
            elif not self._client.can_login():
                code = CODE_NOT_CONFIGURED
            else:
                result = self._client.exchange_request_token(request_token)
                code = CODE_OK if result.ok else CODE_FAILED
                reason = result.reason
        except Exception as exc:  # defensive — the callback must always redirect
            log.warning("kite.login_callback_error", error=type(exc).__name__)
            code = CODE_FAILED
        log.info("kite.login_callback", code=code, reason=reason)
        return code

    # ── Route C: status ───────────────────────────────────────────────────────
    def status(self) -> KiteStatusResponse:
        """Local-only (no network, no write): credentials + session file + expiry clock."""
        state = self._client.session_state()
        redirect_url = self._load_redirect_url()
        redirect_ok: Optional[bool] = None
        if redirect_url:
            try:
                path = urlparse(redirect_url).path or "/"
                redirect_ok = path.rstrip("/") == self._callback_path.rstrip("/")
            except ValueError:
                redirect_ok = False
        message = _STATUS_MESSAGES[state.status]
        if state.status == REASON_NOT_LOGGED_IN and not self._client.can_login():
            message = _RECEIVER_NOT_LOGGED_IN
        return KiteStatusResponse(
            available=state.status == STATE_LOGGED_IN,
            status=state.status,
            reason=None if state.status == STATE_LOGGED_IN else state.status,
            message=message,
            login_date=state.login_date,
            logged_in_at=state.logged_in_at,
            expires_at=state.expires_at,
            redirect_url=redirect_url,
            redirect_url_ok=redirect_ok,
        )

    # ── F46 P3: receive a handed-over session (prod) ──────────────────────────
    def receive_session(self, access_token: Any, user_id: Any = None,
                        login_time: Any = None) -> tuple[str, Optional[datetime]]:
        """Validate + store a session pushed by the local app. Returns ``(code, expires_at)``
        with ``code`` in ``RECEIVE_CODES``. Never raises; never logs the token or the user id
        (``user_id`` is checked for shape only — the session file does not keep it)."""
        try:
            result = self._receive(access_token, user_id, login_time)
        except Exception as exc:  # defensive — map to a code, never echo input
            log.warning("kite.session_receive_error", error=type(exc).__name__)
            result = (RECV_STORE_FAILED, None)
        log.info("kite.session_received", code=result[0])
        return result

    def _receive(self, access_token: Any, user_id: Any,
                 login_time: Any) -> tuple[str, Optional[datetime]]:
        if not isinstance(access_token, str) or not ACCESS_TOKEN_RE.fullmatch(access_token):
            return RECV_INVALID_BODY, None
        if user_id is not None and not (isinstance(user_id, str) and _USER_ID_RE.fullmatch(user_id)):
            return RECV_INVALID_BODY, None
        if login_time is not None and not isinstance(login_time, str):
            return RECV_INVALID_BODY, None
        if not self._client.is_configured():
            return RECV_NOT_CONFIGURED, None
        now = datetime.now(IST)
        saved_at = _parse_login_time(login_time, now) or now
        res = self._client.adopt_access_token(access_token, saved_at)
        if res.ok:
            return RECV_STORED, res.data["expires_at"]
        if res.reason == REASON_NOT_CONFIGURED:
            return RECV_NOT_CONFIGURED, None
        if res.reason == REASON_TOKEN_EXPIRED:      # Kite TokenException on the validation GET
            return RECV_TOKEN_INVALID, None
        if res.reason == REASON_UNREACHABLE:
            return RECV_KITE_UNAVAILABLE, None
        if res.data is None and res.message == STORE_FAILED_MESSAGE:
            return RECV_STORE_FAILED, None
        return RECV_KITE_UNAVAILABLE, None

    # ── F46 P3: push the local session to prod (local) ────────────────────────
    @staticmethod
    def push_enabled() -> bool:
        """True when ``RITA_KITE_PUSH_URL`` and ``RITA_KITE_PUSH_KEY`` are both set (local)."""
        return kite_session_push.push_configured()

    def push_session_to_prod(self) -> str:
        """BackgroundTask body: push the stored session to prod. Returns the outcome code.
        Never raises (a failed push must never affect the local login)."""
        try:
            session = self._client.current_session()
            if session is None:
                outcome = kite_session_push.OUTCOME_NO_SESSION
                log.info("kite.token_push", outcome=outcome, http_status=None)
                return outcome
            return kite_session_push.push_kite_token(
                session.access_token.get_secret_value(), session.saved_at).outcome
        except Exception as exc:
            log.warning("kite.token_push", outcome=kite_session_push.OUTCOME_FAILED, http_status=None,
                        error=type(exc).__name__)
            return kite_session_push.OUTCOME_FAILED
