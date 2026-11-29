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
                             (constant-time). Env unset → 404 (route disabled); production and
                             not HTTPS → 400; wrong/missing key → 401; then the body is read and
                             the token is validated with one read-only Kite GET before it is
                             stored. Response ``{status:"stored", expires_at}`` or
                             ``{status:<code>}`` (409 not_configured, 422 invalid_body /
                             token_invalid, 502 kite_unavailable, 500 store_failed).

Every callback query param is Optional so a validation error can never echo the
request_token; ``action``/``type`` (sent by Kite) are ignored. The uvicorn access log line for
the callback path is query-stripped by ``logging_config.install_access_log_redaction``. The push
route takes its body as loose fields so a 422 never echoes the access token; nothing here logs
the token or the key.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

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
    """TLS is terminated by the proxy in front of the container, so accept either the ASGI
    scheme or the first ``X-Forwarded-Proto`` value."""
    if request.url.scheme == "https":
        return True
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return forwarded == "https"


def _check_push_gate(request: Request, push_key: Optional[str]) -> None:
    """First thing in the handler (after the rate limit, so failed keys are limited too):
    404 disabled → 400 not HTTPS (production) → 401 wrong/missing key."""
    if not kite_session_push.receive_enabled():
        raise HTTPException(status_code=404)                 # identical to an unknown route
    if kite_session_push.receive_requires_https() and not _is_https(request):
        log.warning("kite.session_push_refused", code="https_required")
        raise HTTPException(status_code=400, detail="https_required")
    if not kite_session_push.push_key_matches(push_key):
        log.warning("kite.session_push_refused", code="unauthorized")
        raise HTTPException(status_code=401)


@push_router.put("/session", include_in_schema=False)
@limiter.limit("10/minute")
def kite_session_receive(
    request: Request,
    body: KiteSessionPushRequest,
    x_rita_kite_push_key: Optional[str] = Header(default=None, alias="X-RITA-Kite-Push-Key"),
    service: KiteSessionService = Depends(_get_service),
) -> JSONResponse:
    """200 ``{status:"stored", expires_at}`` or ``{status:<code>}`` with the mapped status.
    The body model is loose (never a 422 echo); it is only read after the gate passes."""
    _check_push_gate(request, x_rita_kite_push_key)
    code, expires_at = service.receive_session(body.access_token, body.user_id, body.login_time)
    if code == RECV_STORED and expires_at is not None:
        payload = KiteSessionPushResponse(status="stored", expires_at=expires_at)
        return JSONResponse(status_code=200, content=payload.model_dump(mode="json"), headers=_NO_STORE)
    return JSONResponse(status_code=_RECEIVE_HTTP_STATUS.get(code, 500), content={"status": code},
                        headers=_NO_STORE)
