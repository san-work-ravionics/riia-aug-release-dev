"""Manoeuvre P&L history: record today's point per group + month total, read it back."""
from __future__ import annotations

from collections import OrderedDict
from datetime import date as _date

from sqlalchemy.orm import Session

from rita.repositories.man_pnl_history import ManPnlHistoryRepository
from rita.schemas.man_pnl_history import (
    ManPnlDay,
    ManPnlHistoryResponse,
    ManPnlPoint,
    ManPnlPortfolioDay,
    ManPnlRecordRequest,
)

TOTAL_ID = "total"


def _norm(value: str) -> str:
    return value.strip().upper()


class ManPnlHistoryService:
    def __init__(self, db: Session) -> None:
        self._repo = ManPnlHistoryRepository(db)

    def record(self, req: ManPnlRecordRequest, day: _date | None = None) -> None:
        """Store today's points; a later call on the same day replaces them."""
        rows = [
            {
                "group_id": p.id,
                "group_name": p.name,
                "pnl_now": p.pnl_now,
                "pnl_at_expiry": p.pnl_at_expiry,
                "sl_pnl": p.sl_pnl,
                "target_pnl": p.target_pnl,
                "lot_count": p.lot_count,
                "notes": None,
            }
            for p in req.groups
            if p.id != TOTAL_ID
        ]
        t = req.total
        rows.append({
            "group_id": TOTAL_ID,
            "group_name": None,
            "pnl_now": t.pnl_now,
            "pnl_at_expiry": t.pnl_at_expiry,
            "sl_pnl": t.sl_pnl,
            "target_pnl": t.target_pnl,
            "lot_count": t.lot_count,
            "notes": req.notes or None,
        })
        self._repo.replace_day(day or _date.today(), _norm(req.und), _norm(req.month), rows)

    def history(self, und: str, month: str) -> ManPnlHistoryResponse:
        days: OrderedDict[str, ManPnlDay] = OrderedDict()
        for r in self._repo.list_for(_norm(und), _norm(month)):
            key = r.date.isoformat()
            day = days.setdefault(key, ManPnlDay(date=key, groups=[]))
            point = ManPnlPoint(
                id=r.group_id,
                name=r.group_name,
                pnl_now=r.pnl_now,
                pnl_at_expiry=r.pnl_at_expiry,
                sl_pnl=r.sl_pnl,
                target_pnl=r.target_pnl,
                lot_count=r.lot_count,
            )
            if r.group_id == TOTAL_ID:
                day.total = point
            else:
                day.groups.append(point)
        return ManPnlHistoryResponse(days=list(days.values()), portfolio=self.portfolio())

    def portfolio(self) -> list[ManPnlPortfolioDay]:
        """Per day, the sum of every tile's month total (NIFTY + BANKNIFTY, all months).

        Only tiles recorded on that day count; ``tiles`` says how many.
        """
        sums: OrderedDict[str, list[float]] = OrderedDict()
        for r in self._repo.list_totals(TOTAL_ID):
            acc = sums.setdefault(r.date.isoformat(), [0.0, 0])
            acc[0] += r.pnl_now
            acc[1] += 1
        return [
            ManPnlPortfolioDay(date=d, pnl_now=round(v[0], 2), tiles=int(v[1]))
            for d, v in sums.items()
        ]
