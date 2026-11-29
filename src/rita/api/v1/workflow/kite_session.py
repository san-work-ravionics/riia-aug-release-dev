"""Workflow tier — F46 Phase 1 daily Kite (Zerodha) login + Phase 3 token hand-off.

ADR-001 Tier 2: every route writes state (a login nonce; the session file) and calls
``KiteSessionService`` / ``kite_session_push`` only — no file I/O here (ADR-002: the session file
is owned by ``KiteSessionFileRepo``). The ``/api/v1/kite/*`` path family is fixed by the redirect
URL the user registers on the Kite developer app (precedent: ``/auth/google/*``).

POST /api/v1/kite/login      JWT. Returns the Kite login URL (the JS navigates to it). No body.
GET  /api/v1/kite/callback   No JWT (Kite's browser redirect) — protected by the single-use
                             login nonce + rate limit. Always 303 to the FnO Manoeuvre page
                             with ``?page=manoeuvre&kite_login=<code>`` only. F46 P3: after an
                             ``ok`` exchange, when ``RITA_KITE_PUSH_URL`` + ``RITA_KITE_PUSH_KEY``
                             are set, the session is pushed to prod in a BackgroundTask (never
                             blocks or changes the redirect).
PUT  /api/v1/kite/session    F46 P3 (prod, receiver mode). No JWT — header
                             ``X-RITA-Kite-Push-Key`` must equal env ``RITA_KITE_PUSH_KEY``
                             (constant-time). Checks BEFORE the body is read: env unset or key
                             shorter than 32 chars → 404 (route disabled, any body); production
                             and not HTTPS → 400; client over the failed-key limit → 429;
                             wrong/missing key → 401 (counts as a failure). Then the body is read
                             by hand (non-object / unreadable → 422 invalid_body, never echoed)
                             and the token is validated with one read-only Kite GET before it is
                             stored. Response ``{status:"stored", expires_at}`` or
                             ``{status:<code>}`` (409 not_configured, 422 invalid_body /
                             token_invalid, 502 kite_unavailable, 500 store_failed).

Every callback query param is Optional so a validation error can never echo the
request_token; ``action``/``type`` (sent by Kite) are ignored. The uvicorn access log line for
the callback path is query-stripped by ``logging_config.install_access_log_redaction``. The push
route parses its body itself, after the checks, so FastAPI's 422 handler never sees (or echoes)
it; nothing here logs the token or the key.
"""
from __future__ import annotations

import json
from typing import Optional
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from rita.auth import get_current_user
from rita.config import get_settings
from rita.limiter import limiter
from rita.models.user import UserModel
from rita.schemas.kite_session import (
    KiteLoginStartResponse,
    KiteSessionPushRequest,
    KiteSessionPushResponse,
)
from rita.services import kite_session_push
from rita.services.kite_session_service import (
    CODE_OK,
    RECV_INVALID_BODY,
    RECV_KITE_UNAVAILABLE,
    RECV_NOT_CONFIGURED,
    RECV_STORE_FAILED,
    RECV_STORED,
    RECV_TOKEN_INVALID,
    KiteSessionService,
)

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/kite", tags=["workflow:kite-session"])
callback_router = APIRouter(prefix="/api/v1/kite", tags=["workflow:kite-session"])
push_router = APIRouter(prefix="/api/v1/kite", tags=["workflow:kite-session"])

_RECEIVE_HTTP_STATUS = {
    RECV_INVALID_BODY: 422,
    RECV_NOT_CONFIGURED: 409,
    RECV_TOKEN_INVALID: 422,
    RECV_KITE_UNAVAILABLE: 502,
    RECV_STORE_FAILED: 500,
}
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_PUSH_BODY_BYTES = 4096   # {access_token, user_id, login_time} is ~200 bytes


def _get_service() -> KiteSessionService:
    return KiteSessionService.from_settings()


@router.post("/login", response_model=KiteLoginStartResponse)
def kite_login_start(
    current_user: UserModel = Depends(get_current_user),
    service: KiteSessionService = Depends(_get_service),
) -> KiteLoginStartResponse:
    """Always 200: ``available:false, reason:"not_configured"`` or a ``login_url``."""
    return service.start_login()


@callback_router.get("/callback", include_in_schema=False)
@limiter.limit("20/minute")
def kite_login_callback(
    request: Request,
    background_tasks: BackgroundTasks,
    request_token: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    rita_state: Optional[str] = Query(default=None),
    service: KiteSessionService = Depends(_get_service),
) -> RedirectResponse:
    code = service.complete_login(request_token, status, rita_state)
    if code == CODE_OK and service.push_enabled():
        # F46 P3: hand the new session to prod after the redirect is sent (never blocks/fails it).
        background_tasks.add_task(service.push_session_to_prod)
    target = get_settings().integrations.kite_post_login_redirect   # validated relative path
    sep = "&" if "?" in target else "?"
    location = f"{target}{sep}{urlencode({'page': 'manoeuvre', 'kite_login': code})}"
    return RedirectResponse(
        url=location,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        background=background_tasks,
    )


# ── F46 P3: prod receives the day's session from the local app ─────────────────

def _is_https(request: Request) -> bool:
    """TLS ends at Cloudflare (nginx passes ``X-Forwarded-Proto`` through), so accept the ASGI
    scheme or the FIRST value of a (possibly comma-separated) ``X-Forwarded-Proto``. A missing
    header means not HTTPS."""
    if request.url.scheme == "https":
        return True
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return forwarded == "https"


def _client_ip(request: Request) -> str:
    """First hop of ``X-Forwarded-For`` (set by Cloudflare/nginx), else the socket peer. Every
    request reaches the container from the Docker bridge, so the peer alone would be one bucket."""
    first = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if first:
        return first[:64]
    return request.client.host if request.client else "unknown"


def _check_push_gate(request: Request, push_key: Optional[str]) -> None:
    """Runs before the body is read: 404 disabled → 400 not HTTPS (production) → 429 too many
    failed keys from this client → 401 wrong/missing key (recorded as a failure). Only failures
    count, so strangers cannot use up the limit of the valid daily push."""
    if not kite_session_push.receive_enabled():
        raise HTTPException(status_code=404)                 # identical to an unknown route
    if kite_session_push.receive_requires_https() and not _is_https(request):
        log.warning("kite.session_push_refused", code="https_required")
        raise HTTPException(status_code=400, detail="https_required")
    client = _client_ip(request)
    if kite_session_push.FAILED_KEYS.blocked(client):
        log.warning("kite.session_push_refused", code="rate_limited")
        raise HTTPException(status_code=429)
    if not kite_session_push.push_key_matches(push_key):
        kite_session_push.FAILED_KEYS.record(client)
        log.warning("kite.session_push_refused", code="unauthorized")
        raise HTTPException(status_code=401)


async def _read_push_body(request: Request) -> Optional[KiteSessionPushRequest]:
    """The JSON object body, or ``None`` (unreadable / too large / not an object). Never echoed."""
    try:
        raw = await request.body()
        if not raw or len(raw) > _MAX_PUSH_BODY_BYTES:
            return None
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return KiteSessionPushRequest.model_validate(payload)   # loose ``Any`` fields: cannot fail


@push_router.put("/session", include_in_schema=False)
async def kite_session_receive(
    request: Request,
    x_rita_kite_push_key: Optional[str] = Header(default=None, alias="X-RITA-Kite-Push-Key"),
    service: KiteSessionService = Depends(_get_service),
) -> JSONResponse:
    """200 ``{status:"stored", expires_at}`` or ``{status:<code>}`` with the mapped status."""
    _check_push_gate(request, x_rita_kite_push_key)
    body = await _read_push_body(request)
    if body is None:
        log.info("kite.session_received", code=RECV_INVALID_BODY)
        return JSONResponse(status_code=422, content={"status": RECV_INVALID_BODY}, headers=_NO_STORE)
    # The Kite validation GET + file write are blocking: keep them off the event loop.
    code, expires_at = await run_in_threadpool(
        service.receive_session, body.access_token, body.user_id, body.login_time)
    if code == RECV_STORED and expires_at is not None:
        payload = KiteSessionPushResponse(status="stored", expires_at=expires_at)
        return JSONResponse(status_code=200, content=payload.model_dump(mode="json"), headers=_NO_STORE)
    return JSONResponse(status_code=_RECEIVE_HTTP_STATUS.get(code, 500), content={"status": code},
                        headers=_NO_STORE)
