"""Pydantic schemas for F45 Phase C Hedge Signal endpoints.

Three read-only Experience-tier endpoints:
  GET /api/v1/experience/fno/hedge-projections
  GET /api/v1/experience/fno/hedge-pnl
  GET /api/v1/experience/fno/hedge-suggestions
"""
from __future__ import annotations

from pydantic import BaseModel


# ── C-A: hedge-projections ────────────────────────────────────────────────────


class WeekProjection(BaseModel):
    week_num: int
    week_date: str          # ISO date
    projected_close: float
    projected_low: float    # projected_close - 1 * weekly_std
    projected_high: float   # projected_close + 1 * weekly_std


class InstrumentProjection(BaseModel):
    underlying: str
    last_close: float
    warning: str | None = None
    weeks: list[WeekProjection]


class HedgeProjectionsResponse(BaseModel):
    as_of: str              # ISO date of last market_data_cache row
    instruments: list[InstrumentProjection]


# ── C-B: hedge-pnl ───────────────────────────────────────────────────────────


class GroupPnlProjection(BaseModel):
    underlying: str
    expiry_month: str
    group_id: str
    group_name: str | None = None
    lot_count: int
    pnl_now: float
    projected_pnl: list[float]          # 12 values in INR
    projected_pnl_at_expiry: float | None = None


class HedgePnlResponse(BaseModel):
    as_of: str
    has_positions: bool
    weeks: list[str]                    # 12 ISO date strings
    groups: list[GroupPnlProjection]
    portfolio_projected_pnl: list[float]  # sum across all groups, 12 values


# ── C-C: hedge-suggestions ───────────────────────────────────────────────────


class HedgeSuggestion(BaseModel):
    instrument: str
    action: str             # "BUY_PUT" | "BUY_CALL" | "SELL_PUT" | "SELL_CALL" | "NONE"
    strike_guidance: str
    lot_quantity: int
    rationale: str
    confidence: float


class HedgeSuggestionsResponse(BaseModel):
    monthly_target_inr: float | None = None
    monthly_target_pct: float | None = None
    plan_saved: bool
    plan_error: str | None = None
    has_positions: bool
    projected_portfolio_pnl_12w: float | None = None
    gap_inr: float | None = None
    suggestions: list[HedgeSuggestion]
