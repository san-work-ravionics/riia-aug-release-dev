"""Experience Layer — F45 Phase C Hedge Signal endpoints (read-only).

GET /api/v1/experience/fno/hedge-projections   — C-A: 12-week DDQN price projections
GET /api/v1/experience/fno/hedge-pnl           — C-B: projected P&L per Manoeuvre group
GET /api/v1/experience/fno/hedge-suggestions   — C-C: hedge instrument suggestions vs Journey

ADR-001 Tier 3 (Experience): read-only aggregation; no session commit; no write.
JWT required on all three endpoints.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.fno_hedge_signal import (
    HedgePnlResponse,
    HedgeProjectionsResponse,
    HedgeSuggestionsResponse,
)
from rita.services.hedge_signal_service import HedgeSignalService

router = APIRouter(
    prefix="/api/v1/experience/fno",
    tags=["experience:fno-hedge-signal"],
)


def _get_service(db: Session = Depends(get_db)) -> HedgeSignalService:
    return HedgeSignalService(db)


# ── C-A ──────────────────────────────────────────────────────────────────────


@router.get("/hedge-projections", response_model=HedgeProjectionsResponse)
def get_hedge_projections(
    weeks: int = Query(default=12, ge=4, le=26),
    current_user: UserModel = Depends(get_current_user),
    svc: HedgeSignalService = Depends(_get_service),
) -> HedgeProjectionsResponse:
    """12-week DDQN-driven weekly price projections for NIFTY and BANKNIFTY."""
    return svc.get_projections(weeks=weeks)


# ── C-B ──────────────────────────────────────────────────────────────────────


@router.get("/hedge-pnl", response_model=HedgePnlResponse)
def get_hedge_pnl(
    und: Optional[str] = Query(default=None),
    month: Optional[str] = Query(default=None),
    current_user: UserModel = Depends(get_current_user),
    svc: HedgeSignalService = Depends(_get_service),
) -> HedgePnlResponse:
    """Projected P&L per Manoeuvre group over 12 weeks, scaled by instrument projections."""
    return svc.get_pnl_projection(und=und, month=month)


# ── C-C ──────────────────────────────────────────────────────────────────────


@router.get("/hedge-suggestions", response_model=HedgeSuggestionsResponse)
def get_hedge_suggestions(
    und: Optional[str] = Query(default=None),
    month: Optional[str] = Query(default=None),
    current_user: UserModel = Depends(get_current_user),
    svc: HedgeSignalService = Depends(_get_service),
) -> HedgeSuggestionsResponse:
    """Hedge instrument suggestions comparing projected P&L against Journey monthly target."""
    return svc.get_suggestions(
        user_id=current_user.user_id,
        und=und,
        month=month,
    )
