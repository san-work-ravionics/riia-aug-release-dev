"""Experience Layer — F47 Phase 1 Manoeuvre event history (read-only).

GET /api/v1/experience/fno/manoeuvre/events?und=BANKNIFTY&month=JAN[&group=..][&ym=..][&types=..]

Why Experience tier (review A4): the route reads one table (``man_events``), which the
project.md §1 decision tree would put in System, but its Phase 3 consumer is the Manoeuvre page
JS — dashboard JS may only call Experience / Workflow routes — and it applies view logic (the
``pool`` filter, ``split`` rows listed under each candidate group, ISO +05:30 times). In Phase 1
the user calls it directly (e.g. ``/docs``) to check one group's history against the Zerodha
console.

ADR-001 Tier 3, read-only: no ``db.commit()``, no write. Only bad query params give 422; an
unknown tile gives 200 with an empty list, never 404. JWT required.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.man_event import ManEventsResponse
from rita.services.man_event_service import ManEventService

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-manoeuvre-events"])

_TYPES_PATTERN = r"^(open|add|reduce|close|roll|assign|unassign|remove)(,(open|add|reduce|close|roll|assign|unassign|remove))*$"


def _get_service(db: Session = Depends(get_db)) -> ManEventService:
    return ManEventService(db)


@router.get("/manoeuvre/events", response_model=ManEventsResponse)
def get_manoeuvre_events(
    und: str = Query(..., pattern=r"^[A-Z]{1,20}$"),
    month: str = Query(..., pattern=r"^[A-Z]{3}$"),
    group: Optional[str] = Query(default=None, min_length=1, max_length=32),
    ym: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    types: Optional[str] = Query(default=None, max_length=100, pattern=_TYPES_PATTERN),
    current_user: UserModel = Depends(get_current_user),
    svc: ManEventService = Depends(_get_service),
) -> ManEventsResponse:
    """One tile's event history ordered by (event_ts, fill_key). ``group=pool`` lists events
    with no group; any other group id also lists ``split`` events whose candidates include it."""
    return svc.list_events(und, month, ym=ym, group=group,
                           types=types.split(",") if types else None)
