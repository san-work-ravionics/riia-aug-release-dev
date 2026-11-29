"""Experience Layer — F47 Phase 2 Manoeuvre behaviour analytics (read-only).

GET /api/v1/experience/fno/manoeuvre/behaviour?und=NIFTY[&month=DEC][&ym=2026-12][&group=g1]

The four D1 patterns (rolling, exit timing, loss response, group outcome) as numbers, status
codes and basis codes — overall, per group and (group outcome) per view — built by the pure
``man_behaviour_builder`` from the stored history. Without ``month`` every tile / year of the
underlying is included. ``group`` limits ``by_group`` and the unit list; ``pool`` is not a group.

Why Experience tier (A4 precedent, like ``/manoeuvre/events``): the Phase 3 Manoeuvre page JS
is the consumer and dashboard JS may only call Experience / Workflow routes; it aggregates
several tables (man_events, man_pnl_history, man_group_assignments, market_data_cache) into
one UI payload.

ADR-001 Tier 3, read-only: no session commit, no write, no capture, no regroup. Only bad query
params give 422; an unknown underlying or tile gives 200 with ``no_history``, never 404.
JWT required.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.man_behaviour import ManBehaviourResponse
from rita.services.man_behaviour_service import ManBehaviourService
from rita.services.man_event_builder import tile_month

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-manoeuvre-behaviour"])


def _get_service(db: Session = Depends(get_db)) -> ManBehaviourService:
    return ManBehaviourService(db)


@router.get("/manoeuvre/behaviour", response_model=ManBehaviourResponse)
def get_manoeuvre_behaviour(
    und: str = Query(..., pattern=r"^[A-Z]{1,20}$"),
    month: Optional[str] = Query(default=None, pattern=r"^[A-Z]{3}$"),
    ym: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    group: Optional[str] = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$"),
    current_user: UserModel = Depends(get_current_user),
    svc: ManBehaviourService = Depends(_get_service),
) -> ManBehaviourResponse:
    """Behaviour patterns of one underlying (optionally one tile / contract / group)."""
    if ym is not None and tile_month(ym) is None:
        raise HTTPException(status_code=422, detail="invalid_ym")
    if month is not None and ym is not None and tile_month(ym) != month:
        raise HTTPException(status_code=422, detail="month_ym_mismatch")
    if group is not None and group.lower() == "pool":
        raise HTTPException(status_code=422, detail="pool_is_not_a_group")
    return svc.build(und, month=month, ym=ym, group=group)
