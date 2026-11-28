"""Pydantic schemas for Manoeuvre closed legs (man_closed_legs table)."""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime

from pydantic import BaseModel, Field


class ManClosedLegSchema(BaseModel):
    """One stored row."""

    closed_id: str
    closed_on: _date
    underlying: str
    expiry_month: str
    instrument: str
    full: str
    group_id: str | None = None
    lot_count: int = 1
    realised_pnl: float
    source: str = "kite_positions"
    recorded_at: datetime | None = None

    model_config = {"from_attributes": True}


class ManClosedLegIn(BaseModel):
    """One closed leg (or the share of it that sat in one group), as sent by manoeuvre.js."""

    instrument: str = Field(min_length=1, max_length=64)
    full: str = Field(min_length=1, max_length=80)
    group_id: str | None = Field(default=None, max_length=32)     # null = the lots were in the pool
    lot_count: int = Field(default=1, ge=1, le=1000)
    realised_pnl: float


class ManClosedLegsRecordRequest(BaseModel):
    """PUT /api/v1/portfolio/man-closed-legs body: today's closed legs of one und + month tile."""

    month: str = Field(min_length=1, max_length=8)
    und: str = Field(min_length=1, max_length=32)
    legs: list[ManClosedLegIn] = Field(default_factory=list, max_length=200)


class ManClosedLegOut(BaseModel):
    instrument: str
    full: str
    group_id: str | None = None
    lot_count: int
    realised_pnl: float
    closed_on: str
    source: str


class ManClosedLegsResponse(BaseModel):
    """GET /api/v1/portfolio/man-closed-legs?month=&und= — every stored closed leg of the tile."""

    legs: list[ManClosedLegOut]
