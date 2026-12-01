"""Workflow tier — F46 Phase 1 daily Kite (Zerodha) login.

ADR-001 Tier 2: every route writes state (a login nonce; the session file) and calls
``KiteSessionService`` only — no file I/O here (ADR-002: the session file is owned by
``KiteSessionFileRepo``). The ``/api/v1/kite/*`` path family is fixed by the redirect
URL the user registers on the Kite developer app (precedent: ``/auth/google/*``).

POST /api/v1/kite/login      JWT. Returns the Kite login URL (the JS navigates to it). No body.
GET  /api/v1/kite/callback   No JWT (Kite's browser redirect) — protected by the single-use
                             login nonce + rate limit. Always 303 to the FnO Manoeuvre page
                             with ``?page=manoeuvre&kite_login=<code>`` only.

F52 Phase 2: the token push mechanism (PUT /api/v1/kite/session, kite_session_push) has been
removed. Session ownership resides in the kite_gateway standalone service (port 8002).

Every callback query param is Optional so a validation error can never echo the
request_token; ``action``/``type`` (sent by Kite) are ignored. The uvicorn access log line for
the callback path is query-stripped by ``logging_config.install_access_log_redaction``.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse

from rita.auth import get_current_user
from rita.config import get_settings
from rita.limiter import limiter
from rita.models.user import UserModel
from rita.schemas.kite_session import KiteLoginStartResponse
from rita.services.kite_gateway_client import KiteGatewayClient
from rita.services.kite_session_service import (
    KiteSessionService,
)

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/kite", tags=["workflow:kite-session"])
callback_router = APIRouter(prefix="/api/v1/kite", tags=["workflow:kite-session"])


def _get_service() -> KiteSessionService:
    return KiteSessionService.from_settings()


def _get_client() -> KiteGatewayClient:
    return KiteGatewayClient.from_settings()


@router.post("/login", response_model=KiteLoginStartResponse)
def kite_login_start(
    current_user: UserModel = Depends(get_current_user),
    client: KiteGatewayClient = Depends(_get_client),
) -> KiteLoginStartResponse:
    """Always 200: ``available:false, reason:"not_configured"`` or a ``login_url``.
    F52 P3: delegates to gateway so the OAuth nonce lives in the gateway's store,
    matching the callback which now arrives at /kite/auth/callback (gateway).
    """
    return client.start_login()


@callback_router.get("/callback", include_in_schema=False)
@limiter.limit("20/minute")
def kite_login_callback(
    request: Request,
    request_token: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    rita_state: Optional[str] = Query(default=None),
    service: KiteSessionService = Depends(_get_service),
) -> RedirectResponse:
    code = service.complete_login(request_token, status, rita_state)
    target = get_settings().integrations.kite_post_login_redirect   # validated relative path
    sep = "&" if "?" in target else "?"
    location = f"{target}{sep}{urlencode({'page': 'manoeuvre', 'kite_login': code})}"
    return RedirectResponse(
        url=location,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
