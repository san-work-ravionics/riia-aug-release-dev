"""Manoeuvre closed legs: record today's closed legs per group, read every closed leg of a tile."""
from __future__ import annotations

from datetime import date as _date

from sqlalchemy.orm import Session

from rita.repositories.man_closed_leg import ManClosedLegRepository
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.man_closed_leg import (
    ManClosedLegOut,
    ManClosedLegsRecordRequest,
    ManClosedLegsResponse,
)
from rita.services.man_event_builder import TradingCalendar

SOURCE_KITE = "kite_positions"


def _norm(value: str) -> str:
    return value.strip().upper()


class ManClosedLegService:
    def __init__(self, db: Session) -> None:
        self._repo = ManClosedLegRepository(db)
        self._market = MarketDataCacheRepository(db)

    def record(self, req: ManClosedLegsRecordRequest, day: _date | None = None) -> None:
        """Store today's closed legs for the tile; a later call on the same day replaces them."""
        rows = [
            {
                "instrument": leg.instrument,
                "full": leg.full,
                "group_id": leg.group_id or None,
                "lot_count": leg.lot_count,
                "realised_pnl": leg.realised_pnl,
                "source": SOURCE_KITE,
            }
            for leg in req.legs
        ]
        und, day = _norm(req.und), day or _date.today()
        prev = TradingCalendar(self._market.existing_dates(und)).prev_day(day)   # C2 window
        self._repo.replace_day(day, und, _norm(req.month), rows, prev_day=prev)

    def list_for(self, und: str, month: str) -> ManClosedLegsResponse:
        return ManClosedLegsResponse(legs=[
            ManClosedLegOut(
                instrument=r.instrument, full=r.full, group_id=r.group_id, lot_count=r.lot_count,
                realised_pnl=r.realised_pnl, closed_on=r.closed_on.isoformat(), source=r.source,
            )
            for r in self._repo.list_for(_norm(und), _norm(month))
        ])
