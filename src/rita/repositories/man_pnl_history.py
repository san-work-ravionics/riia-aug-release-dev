"""Repository for the man_pnl_history table (ADR-002)."""
from __future__ import annotations

import uuid
from datetime import date as _date
from typing import Any

from sqlalchemy.orm import Session

from rita.models.man_pnl_history import ManPnlHistoryModel
from rita.repositories.base import SqlRepository
from rita.schemas.man_pnl_history import ManPnlHistorySchema


class ManPnlHistoryRepository(SqlRepository[ManPnlHistorySchema, ManPnlHistoryModel]):
    def __init__(self, db: Session) -> None:
        super().__init__(db, ManPnlHistoryModel, ManPnlHistorySchema, "history_id")

    def list_for(self, underlying: str, expiry_month: str) -> list[ManPnlHistorySchema]:
        rows = (
            self._db.query(ManPnlHistoryModel)
            .filter(
                ManPnlHistoryModel.underlying == underlying,
                ManPnlHistoryModel.expiry_month == expiry_month,
            )
            .order_by(ManPnlHistoryModel.date)
            .all()
        )
        return [self._to_schema(r) for r in rows]

    def list_totals(self, total_id: str) -> list[ManPnlHistorySchema]:
        """Every tile's month-total row (all underlyings and months), ordered by date."""
        rows = (
            self._db.query(ManPnlHistoryModel)
            .filter(ManPnlHistoryModel.group_id == total_id)
            .order_by(ManPnlHistoryModel.date)
            .all()
        )
        return [self._to_schema(r) for r in rows]

    def list_for_und(
        self, underlying: str, expiry_month: str | None = None, exclude_group_id: str = "total",
    ) -> list[ManPnlHistorySchema]:
        """F47 Phase 2 (read-only): the group rows of one underlying (optionally one month tile),
        without the ``exclude_group_id`` month-total rows, ordered by (date, expiry_month,
        group_id)."""
        q = self._db.query(ManPnlHistoryModel).filter(
            ManPnlHistoryModel.underlying == underlying,
            ManPnlHistoryModel.group_id != exclude_group_id,
        )
        if expiry_month:
            q = q.filter(ManPnlHistoryModel.expiry_month == expiry_month)
        rows = q.order_by(
            ManPnlHistoryModel.date, ManPnlHistoryModel.expiry_month, ManPnlHistoryModel.group_id
        ).all()
        return [self._to_schema(r) for r in rows]

    def replace_day(
        self, day: _date, underlying: str, expiry_month: str, rows: list[dict[str, Any]]
    ) -> None:
        """Delete that day's rows for underlying + month, insert ``rows``, commit."""
        (
            self._db.query(ManPnlHistoryModel)
            .filter(
                ManPnlHistoryModel.date == day,
                ManPnlHistoryModel.underlying == underlying,
                ManPnlHistoryModel.expiry_month == expiry_month,
            )
            .delete(synchronize_session=False)
        )
        self._db.add_all(
            ManPnlHistoryModel(
                history_id=str(uuid.uuid4()),
                date=day,
                underlying=underlying,
                expiry_month=expiry_month,
                **r,
            )
            for r in rows
        )
        self._db.commit()
