"""Pydantic schemas for Manoeuvre P&L history (man_pnl_history table)."""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime

from pydantic import BaseModel, Field


class ManPnlHistorySchema(BaseModel):
    """One stored row."""

    history_id: str
    date: _date
    underlying: str
    expiry_month: str
    group_id: str
    group_name: str | None = None
    pnl_now: float
    pnl_at_expiry: float | None = None
    sl_pnl: float | None = None
    target_pnl: float | None = None
    lot_count: int = 0
    notes: str | None = None
    recorded_at: datetime | None = None

    model_config = {"from_attributes": True}


class ManPnlPoint(BaseModel):
    """One group's (or the month total's) P&L on one day, as sent and returned."""

    id: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, max_length=80)
    pnl_now: float
    pnl_at_expiry: float | None = None
    sl_pnl: float | None = None
    target_pnl: float | None = None
    lot_count: int = 0


class ManPnlRecordRequest(BaseModel):
    """PUT /api/v1/portfolio/man-pnl-history body (manoeuvre.js manRecordHistory())."""

    month: str = Field(min_length=1, max_length=8)
    und: str = Field(min_length=1, max_length=32)
    groups: list[ManPnlPoint] = Field(default_factory=list, max_length=20)
    total: ManPnlPoint
    notes: str | None = Field(default=None, max_length=200)


class ManPnlDay(BaseModel):
    date: str
    groups: list[ManPnlPoint]
    total: ManPnlPoint | None = None


class ManPnlPortfolioDay(BaseModel):
    """Whole-portfolio P&L on one day: the sum of every tile's month total recorded that day."""

    date: str
    pnl_now: float
    tiles: int


class ManPnlHistoryResponse(BaseModel):
    """GET /api/v1/portfolio/man-pnl-history?month=&und= (manoeuvre.js manLoadHistory())."""

    days: list[ManPnlDay]
    portfolio: list[ManPnlPortfolioDay] = Field(default_factory=list)
