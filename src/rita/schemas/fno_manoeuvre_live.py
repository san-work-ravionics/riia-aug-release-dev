"""Pydantic schemas for the F46 Phase 2 Manoeuvre live view.

GET /api/v1/experience/fno/manoeuvre/live → ManoeuvreLiveResponse (Experience, read-only, JWT)

Built field by field by ``services/fno_manoeuvre_live_service.py`` — never a passthrough of
Kite rows, so no Kite field the UI does not need (and no token material) can reach the browser.
``ManoeuvreLiveLeg`` carries every key of ``api/v1/portfolio._position_to_row`` (same shape as
DB rows; the Manoeuvre page overlays them via ``manPositions()`` and never writes them into
the shared FnO ``state.positions`` list) plus the live extras. Field names are read verbatim
by ``dashboard/js/fno/manoeuvre-live.js`` and ``manoeuvre.js``.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

ManoeuvreLiveReason = Literal[
    "not_configured", "not_logged_in", "token_expired", "kite_error", "unreachable",
    "unsupported_underlying", "no_contract",
]


class ManoeuvreLiveLeg(BaseModel):
    # ── _position_to_row keys (same names, same meaning) ──
    instrument: str                    # Kite tradingsymbol
    full: str                          # position_full_label(...) — lotKey parity with DB rows
    und: str
    exp: str                           # JAN..DEC
    type: Literal["CE", "PE", "FUT"]
    strike: Optional[float] = None     # null for FUT
    side: Literal["Long", "Short"]
    qty: int                           # abs units
    avg: Optional[float] = None        # Kite average_price
    ltp: Optional[float] = None        # Kite last_price
    chg: float = 0.0                   # (ltp - close) / close * 100, or 0
    pnl: Optional[float] = None        # Kite pnl (never recomputed)
    currency: str = "INR"
    lot_size: Optional[int] = None     # Kite master / chain; null = unknown
    sl_price: Optional[float] = None
    target_price: Optional[float] = None
    entry_date: str = ""
    expiry_date: str = ""              # ISO date of this contract, "" when unknown
    # ── live extras ──
    quantity: int                      # signed units (+ long, - short)
    pnl_at_expiry: Optional[float] = None
    intrinsic: Optional[float] = None
    lots: Optional[int] = None         # max(1, round(qty / lot_size)); null when lot size unknown
    product: str = ""                  # NRML / MIS / "MIS+NRML"
    source: Literal["kite"] = "kite"


class ManoeuvreLiveClosedLeg(BaseModel):
    """A leg closed today (Kite net quantity 0). Kite reports it only until the next trading day,
    so the Manoeuvre page stores it against its group (PUT /api/v1/portfolio/man-closed-legs)."""
    instrument: str                    # Kite tradingsymbol
    full: str                          # position_full_label(...) — matches the group assignment lotKeys
    und: str
    exp: str
    type: Literal["CE", "PE", "FUT"]
    strike: Optional[float] = None
    pnl: Optional[float] = None        # Kite realised pnl for the closed leg; null = Kite sent none
    product: str = ""
    expiry_date: str = ""


class ManoeuvreLiveTotals(BaseModel):
    pnl_now: float = 0.0               # Σ open legs' Kite pnl
    pnl_at_expiry: Optional[float] = None   # null if any open leg's value is null
    booked_today: float = 0.0          # Σ pnl of legs closed to q = 0 (today)
    open_legs: int = 0
    closed_legs: int = 0
    month_pnl_now: float = 0.0         # pnl_now + booked_today
    month_pnl_at_expiry: Optional[float] = None


class ManoeuvreLiveResponse(BaseModel):
    available: bool
    reason: Optional[ManoeuvreLiveReason] = None
    message: Optional[str] = None
    underlying: str
    expiry_month: int
    expiry_ym: Optional[str] = None    # "2027-01"
    exp: Optional[str] = None          # "JAN"
    expiry_date: Optional[str] = None  # ISO; latest NFO option expiry of und in expiry_ym
    dte: Optional[int] = None
    spot: Optional[float] = None
    spot_source: Optional[Literal["index", "future_proxy"]] = None
    spot_symbol: Optional[str] = None
    spot_reason: Optional[str] = None
    spot_message: Optional[str] = None
    fetched_at: str                    # ISO, +05:30
    legs: list[ManoeuvreLiveLeg] = Field(default_factory=list)
    closed_legs: list[ManoeuvreLiveClosedLeg] = Field(default_factory=list)
    totals: ManoeuvreLiveTotals = Field(default_factory=ManoeuvreLiveTotals)
    notes: list[str] = Field(default_factory=list)


class ManoeuvreLiveAllResponse(BaseModel):
    """GET /manoeuvre/live-all — one Kite read (positions, NFO master, all index quotes) built into
    one ManoeuvreLiveResponse per supported underlying × requested month (the Manoeuvre tiles)."""
    fetched_at: str
    views: list[ManoeuvreLiveResponse] = Field(default_factory=list)
