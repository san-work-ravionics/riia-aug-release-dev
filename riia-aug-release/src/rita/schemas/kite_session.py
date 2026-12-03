"""Pydantic schemas for the F46 Phase 1 Kite daily-login routes.

POST /api/v1/kite/login                    → KiteLoginStartResponse (Workflow, JWT)
GET  /api/v1/experience/fno/kite-status    → KiteStatusResponse     (Experience, read-only, JWT)
PUT  /api/v1/kite/session                  → KiteSessionPushRequest / KiteSessionPushResponse
                                             (Workflow, F46 P3, push-key header)

No response schema carries token material (only the P3 push *request* does): ``login_url`` holds only the public api_key and the
single-use login nonce; status reports dates and the (non-secret) registered redirect URL.
Field names are read verbatim by ``dashboard/js/fno/kite-session.js``.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict

KiteStatus = Literal["logged_in", "not_logged_in", "token_expired", "not_configured"]


class KiteLoginStartResponse(BaseModel):
    available: bool
    reason: Optional[Literal["not_configured"]] = None
    message: Optional[str] = None
    login_url: Optional[str] = None


class KiteStatusResponse(BaseModel):
    available: bool
    status: KiteStatus
    reason: Optional[Literal["not_logged_in", "token_expired", "not_configured"]] = None
    message: str
    login_date: Optional[date] = None
    logged_in_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    redirect_url: Optional[str] = None
    redirect_url_ok: Optional[bool] = None


# ── F46 Phase 3: PUT /api/v1/kite/session (prod receives the local app's session) ──
class KiteSessionPushRequest(BaseModel):
    """Body pushed by the local app. Fields are deliberately loose (``Any``) so a malformed
    value can never trigger a 422 that echoes the input back; the service validates them
    (``access_token`` ``[A-Za-z0-9]{8,128}``, ``user_id`` ``[A-Za-z0-9]{1,32}`` or null,
    ``login_time`` ISO-8601 string or null) and answers ``invalid_body``."""

    model_config = ConfigDict(extra="ignore")

    access_token: Any = None
    user_id: Any = None
    login_time: Any = None


class KiteSessionPushResponse(BaseModel):
    status: Literal["stored"]
    expires_at: datetime
