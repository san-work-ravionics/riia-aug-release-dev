"""F46 Phase 3 — push the day's Kite access token from the local app to RITA prod.

The user logs in to Kite on the local app each morning (localhost redirect unchanged). Prod
runs in receiver mode (``KITE_API_KEY`` only, no secret) and accepts the token on
``PUT {RITA_KITE_PUSH_URL}{settings.integrations.kite_session_push_path}``.

This is a call to RITA prod, NOT to Kite: ``kite_client.py`` and its read-only allow-list are
untouched.

Configuration (environment only, never Settings/YAML, never logged):
  * ``RITA_KITE_PUSH_URL`` — prod base URL, must start with ``https://`` (else ``insecure_url``)
  * ``RITA_KITE_PUSH_KEY`` — shared key sent in ``X-RITA-Kite-Push-Key``; at least
    ``MIN_PUSH_KEY_CHARS`` (32) characters, else it counts as unset (push: ``key_too_short``,
    nothing sent; receive route: disabled → 404). Log code ``kite.push_key_too_short``.

Behaviour: one PUT, at most one retry (on a network error or a 5xx; never on a 4xx), timeout
from ``settings.integrations.kite_session_push_timeout_seconds``, redirects not followed (a
redirect could downgrade to http). Never raises. Logs ``kite.token_push`` with the outcome code
and the HTTP status only — never the URL, the key or the token.
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import urlparse

import httpx
import structlog

from rita.config import get_settings

log = structlog.get_logger()

ENV_PUSH_URL = "RITA_KITE_PUSH_URL"
ENV_PUSH_KEY = "RITA_KITE_PUSH_KEY"
PUSH_KEY_HEADER = "X-RITA-Kite-Push-Key"

OUTCOME_STORED = "stored"              # prod 200
OUTCOME_DISABLED = "disabled"          # push env not set — nothing sent
OUTCOME_INSECURE_URL = "insecure_url"  # RITA_KITE_PUSH_URL is not https:// — nothing sent
OUTCOME_NO_SESSION = "no_session"      # no local session to push
OUTCOME_REJECTED = "rejected"          # prod 4xx (bad key, token_invalid, not_configured, ...)
OUTCOME_SERVER_ERROR = "server_error"  # prod 5xx after the retry
OUTCOME_UNREACHABLE = "unreachable"    # network error / timeout after the retry
OUTCOME_FAILED = "failed"              # anything else (unexpected)
OUTCOME_KEY_TOO_SHORT = "key_too_short"  # RITA_KITE_PUSH_KEY < MIN_PUSH_KEY_CHARS — nothing sent
OUTCOMES = (OUTCOME_STORED, OUTCOME_DISABLED, OUTCOME_INSECURE_URL, OUTCOME_NO_SESSION,
            OUTCOME_REJECTED, OUTCOME_SERVER_ERROR, OUTCOME_UNREACHABLE, OUTCOME_FAILED,
            OUTCOME_KEY_TOO_SHORT)

MIN_PUSH_KEY_CHARS = 32   # secrets.token_urlsafe(32) gives 43

_MAX_ATTEMPTS = 2   # the first try + one retry


@dataclass(frozen=True)
class PushResult:
    outcome: str
    http_status: Optional[int] = None

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_STORED


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _push_key() -> str:
    """``RITA_KITE_PUSH_KEY``, or ``""`` when unset or shorter than ``MIN_PUSH_KEY_CHARS``."""
    key = _env(ENV_PUSH_KEY)
    if key and len(key) < MIN_PUSH_KEY_CHARS:
        log.warning("kite.push_key_too_short", min_chars=MIN_PUSH_KEY_CHARS)
        return ""
    return key


def push_configured() -> bool:
    """The push URL and a long-enough push key are set (the URL may still be refused)."""
    return bool(_env(ENV_PUSH_URL)) and bool(_push_key())


def _secure_base_url(raw: str) -> Optional[str]:
    """``https://host[:port][/prefix]`` without a trailing slash, or ``None``."""
    try:
        parts = urlparse(raw)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
        return None
    return raw.rstrip("/")


def _log(result: PushResult, **extra: object) -> PushResult:
    log.info("kite.token_push", outcome=result.outcome, http_status=result.http_status, **extra)
    return result


def push_kite_token(
    access_token: str,
    login_time: Optional[datetime] = None,
    user_id: Optional[str] = None,
    transport: Optional[httpx.BaseTransport] = None,
) -> PushResult:
    """PUT the token to prod. Returns a ``PushResult``; never raises."""
    try:
        raw_url, raw_key = _env(ENV_PUSH_URL), _env(ENV_PUSH_KEY)
        if not raw_url or not raw_key:
            return _log(PushResult(OUTCOME_DISABLED))
        key = _push_key()
        if not key:
            return _log(PushResult(OUTCOME_KEY_TOO_SHORT))
        base = _secure_base_url(raw_url)
        if base is None:
            return _log(PushResult(OUTCOME_INSECURE_URL))
        if not access_token:
            return _log(PushResult(OUTCOME_NO_SESSION))

        cfg = get_settings().integrations
        url = base + cfg.kite_session_push_path
        body: dict[str, Optional[str]] = {
            "access_token": access_token,
            "user_id": user_id,
            "login_time": login_time.isoformat() if login_time is not None else None,
        }
        headers = {PUSH_KEY_HEADER: key}

        result = PushResult(OUTCOME_FAILED)
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                with httpx.Client(transport=transport, timeout=cfg.kite_session_push_timeout_seconds,
                                  follow_redirects=False) as client:
                    resp = client.put(url, json=body, headers=headers)
            except httpx.RequestError as exc:
                result = PushResult(OUTCOME_UNREACHABLE)
                log.info("kite.token_push_attempt", attempt=attempt, outcome=result.outcome,
                         error=type(exc).__name__)
                continue
            if resp.status_code == 200:
                return _log(PushResult(OUTCOME_STORED, 200), attempt=attempt)
            if resp.status_code >= 500:
                result = PushResult(OUTCOME_SERVER_ERROR, resp.status_code)
                log.info("kite.token_push_attempt", attempt=attempt, outcome=result.outcome,
                         http_status=resp.status_code)
                continue
            # 3xx (not followed) and 4xx are final — retrying cannot help.
            return _log(PushResult(OUTCOME_REJECTED, resp.status_code), attempt=attempt)
        return _log(result)
    except Exception as exc:  # never raise into the login flow
        return _log(PushResult(OUTCOME_FAILED), error=type(exc).__name__)


# ── Receiver side (prod) — the push-key gate used by PUT /api/v1/kite/session ──
def receive_enabled() -> bool:
    """The receive route exists only when ``RITA_KITE_PUSH_KEY`` is set and at least
    ``MIN_PUSH_KEY_CHARS`` long (else 404)."""
    return bool(_push_key())


def push_key_matches(candidate: Optional[str]) -> bool:
    """Constant-time compare of the presented header with ``RITA_KITE_PUSH_KEY``."""
    expected = _push_key()
    if not expected or not isinstance(candidate, str) or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def receive_requires_https() -> bool:
    """In production (``RITA_ENV=production``) the token may only arrive over HTTPS."""
    return get_settings().env == "production"


class FailedKeyLimiter:
    """Per-client sliding window of FAILED push-key checks (in process, thread-safe).

    Only failures are recorded, so a stranger hammering the route cannot use up the valid daily
    push's allowance (all traffic reaches the container from one Docker bridge IP, which is why
    slowapi's per-peer limit is not used here). Bounded: at most ``max_clients`` tracked clients,
    the oldest dropped first.
    """

    def __init__(self, max_failures: int = 10, window_seconds: float = 60.0,
                 max_clients: int = 1024, clock=time.monotonic) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._max_clients = max_clients
        self._clock = clock
        self._lock = threading.Lock()
        self._fails: dict[str, deque] = {}

    def _prune_locked(self, client: str, now: float) -> deque:
        q = self._fails.get(client)
        if q is None:
            return deque()
        while q and q[0] <= now - self._window:
            q.popleft()
        if not q:
            del self._fails[client]
        return q

    def blocked(self, client: str) -> bool:
        with self._lock:
            return len(self._prune_locked(client, self._clock())) >= self._max

    def record(self, client: str) -> None:
        with self._lock:
            now = self._clock()
            q = self._prune_locked(client, now)
            if client not in self._fails:
                while len(self._fails) >= self._max_clients:
                    self._fails.pop(next(iter(self._fails)))
                self._fails[client] = q
            q.append(now)

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


FAILED_KEYS = FailedKeyLimiter()
