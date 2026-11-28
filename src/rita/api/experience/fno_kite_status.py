"""Experience Layer — F46 Phase 1 Zerodha (Kite) login status for the FnO Manoeuvre chip.

GET /api/v1/experience/fno/kite-status   (JWT)

ADR-001 Tier 3, read-only: no network call, no file write, no db.commit(). Reads the
credentials (env → key file) and the session file through ``KiteSessionService`` only.
Always 200; returns dates and the non-secret registered redirect URL, never token material.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from rita.auth import get_current_user
from rita.models.user import UserModel
from rita.schemas.kite_session import KiteStatusResponse
from rita.services.kite_session_service import KiteSessionService

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-kite-status"])


def _get_service() -> KiteSessionService:
    return KiteSessionService.from_settings()


@router.get("/kite-status", response_model=KiteStatusResponse)
def get_kite_status(
    current_user: UserModel = Depends(get_current_user),
    service: KiteSessionService = Depends(_get_service),
) -> KiteStatusResponse:
    return service.status()
