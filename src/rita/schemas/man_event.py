"""Pydantic schemas for the Manoeuvre event history (man_events table, F47 Phase 1)."""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict


class ManEventSchema(BaseModel):
    """One stored man_events row (every column)."""

    model_config = ConfigDict(from_attributes=True)

    event_id: str
    fill_key: str
    source: str
    console_confirmed: bool = False
    user_id: Optional[str] = None
    event_type: str
    event_ts: datetime
    event_date: _date
    underlying: str
    expiry_month: str
    expiry_ym: Optional[str] = None
    expiry_date: Optional[_date] = None
    instrument: Optional[str] = None
    full: str
    lot_key: Optional[str] = None
    instrument_type: Optional[str] = None
    strike: Optional[float] = None
    txn: Optional[str] = None
    qty_units: Optional[int] = None
    lot_size: Optional[int] = None
    lots: Optional[float] = None
    price: Optional[float] = None
    position_before: Optional[int] = None
    position_after: Optional[int] = None
    position_side: Optional[str] = None
    anchor: bool = False
    realised_pnl: Optional[float] = None
    spot: Optional[float] = None
    spot_basis: Optional[str] = None
    dte: Optional[int] = None
    group_id: Optional[str] = None
    group_basis: str = "pool"
    group_candidates: Optional[list[Any]] = None
    from_group: Optional[str] = None
    to_group: Optional[str] = None
    group_pnl: Optional[float] = None
    group_pnl_date: Optional[_date] = None
    trade_id: Optional[str] = None
    order_id: Optional[str] = None
    exchange_order_id: Optional[str] = None
    roll_id: Optional[str] = None
    roll_role: Optional[str] = None
    roll_close_event_id: Optional[str] = None
    roll_open_event_id: Optional[str] = None
    roll_trading_days: Optional[int] = None
    roll_window_basis: Optional[str] = None
    roll_strike_shift: Optional[float] = None
    notes: Optional[str] = None
    recorded_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ManEventOut(BaseModel):
    """One event as GET /api/v1/experience/fno/manoeuvre/events returns it (ISO strings)."""

    event_id: str
    event_type: str
    source: str
    console_confirmed: bool
    event_ts: str                       # ISO 8601 with +05:30
    event_date: str
    instrument: Optional[str] = None
    full: str
    lot_key: Optional[str] = None
    instrument_type: Optional[str] = None
    strike: Optional[float] = None
    txn: Optional[str] = None
    qty_units: Optional[int] = None
    lots: Optional[float] = None
    lot_size: Optional[int] = None
    price: Optional[float] = None
    position_before: Optional[int] = None
    position_after: Optional[int] = None
    position_side: Optional[str] = None
    realised_pnl: Optional[float] = None
    spot: Optional[float] = None
    spot_basis: Optional[str] = None
    dte: Optional[int] = None
    expiry_date: Optional[str] = None
    expiry_ym: Optional[str] = None
    group_id: Optional[str] = None
    group_basis: str
    group_candidates: Optional[list[Any]] = None
    from_group: Optional[str] = None
    to_group: Optional[str] = None
    group_pnl: Optional[float] = None
    group_pnl_date: Optional[str] = None
    trade_id: Optional[str] = None
    order_id: Optional[str] = None
    roll_id: Optional[str] = None
    roll_role: Optional[str] = None
    roll_close_event_id: Optional[str] = None
    roll_open_event_id: Optional[str] = None
    roll_trading_days: Optional[int] = None
    roll_window_basis: Optional[str] = None
    roll_strike_shift: Optional[float] = None
    notes: Optional[str] = None


class ManEventsResponse(BaseModel):
    """GET /api/v1/experience/fno/manoeuvre/events — one tile's history, ordered by time."""

    und: str
    month: str
    ym: Optional[str] = None
    group: Optional[str] = None
    count: int
    events: list[ManEventOut]


class ManEventCaptureResult(BaseModel):
    """Outcome of one capture / ingest run (logged; not an HTTP response)."""

    captured: int = 0
    updated: int = 0
    rolls: int = 0
    skipped: int = 0
    reason: Optional[str] = None
    message: Optional[str] = None
