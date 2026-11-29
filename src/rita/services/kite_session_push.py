"""F46 Phase 3 — push the day's Kite access token from the local app to RITA prod.

The user logs in to Kite on the local app each morning (localhost redirect unchanged). Prod
runs in receiver mode (``KITE_API_KEY`` only, no secret) and accepts the token on
``PUT {RITA_KITE_PUSH_URL}{settings.integrations.kite_session_push_path}``.

This is a call to RITA prod, NOT to Kite: ``kite_client.py`` and its read-only allow-list are
untouched.

Configuration (environment only, never Settings/YAML, never logged):
  * ``RITA_KITE_PUSH_URL`` — prod base URL, must start with ``https://`` (else ``insecure_url``)
  * ``RITA_KITE_PUSH_KEY`` — shared key sent in ``X-RITA-Kite-Push-Key``

Behaviour: one PUT, at most one retry (on a network error or a 5xx; never on a 4xx), timeout
from ``settings.integrations.kite_session_push_timeout_seconds``, redirects not followed (a
redirect could downgrade to http). Never raises. Logs ``kite.token_push`` with the outcome code
and the HTTP status only — never the URL, the key or the token.
"""
from __future__ import annotations

import hmac
import os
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
OUTCOMES = (OUTCOME_STORED, OUTCOME_DISABLED, OUTCOME_INSECURE_URL, OUTCOME_NO_SESSION,
            OUTCOME_REJECTED, OUTCOME_SERVER_ERROR, OUTCOME_UNREACHABLE, OUTCOME_FAILED)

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


def push_configured() -> bool:
    """Both push env vars are set (the URL may still be refused as insecure)."""
    return bool(_env(ENV_PUSH_URL)) and bool(_env(ENV_PUSH_KEY))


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
        raw_url, key = _env(ENV_PUSH_URL), _env(ENV_PUSH_KEY)
        if not raw_url or not key:
            return _log(PushResult(OUTCOME_DISABLED))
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
    """The receive route exists only when ``RITA_KITE_PUSH_KEY`` is set (else 404)."""
    return bool(_env(ENV_PUSH_KEY))


def push_key_matches(candidate: Optional[str]) -> bool:
    """Constant-time compare of the presented header with ``RITA_KITE_PUSH_KEY``."""
    expected = _env(ENV_PUSH_KEY)
    if not expected or not isinstance(candidate, str) or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def receive_requires_https() -> bool:
    """In production (``RITA_ENV=production``) the token may only arrive over HTTPS."""
    return get_settings().env == "production"
