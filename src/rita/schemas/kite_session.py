"""Pydantic schemas for the F46 Phase 1 Kite daily-login routes.

POST /api/v1/kite/login                    → KiteLoginStartResponse (Workflow, JWT)
GET  /api/v1/experience/fno/kite-status    → KiteStatusResponse     (Experience, read-only, JWT)

Neither schema carries token material: ``login_url`` holds only the public api_key and the
single-use login nonce; status reports dates and the (non-secret) registered redirect URL.
Field names are read verbatim by ``dashboard/js/fno/kite-session.js``.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel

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
