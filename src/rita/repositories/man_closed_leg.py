"""Repository for the man_closed_legs table (ADR-002)."""
from __future__ import annotations

import uuid
from datetime import date as _date
from typing import Any

from sqlalchemy.orm import Session

from rita.models.man_closed_leg import ManClosedLegModel
from rita.repositories.base import SqlRepository
from rita.schemas.man_closed_leg import ManClosedLegSchema


class ManClosedLegRepository(SqlRepository[ManClosedLegSchema, ManClosedLegModel]):
    def __init__(self, db: Session) -> None:
        super().__init__(db, ManClosedLegModel, ManClosedLegSchema, "closed_id")

    def list_for(self, underlying: str, expiry_month: str) -> list[ManClosedLegSchema]:
        rows = (
            self._db.query(ManClosedLegModel)
            .filter(
                ManClosedLegModel.underlying == underlying,
                ManClosedLegModel.expiry_month == expiry_month,
            )
            .order_by(ManClosedLegModel.closed_on, ManClosedLegModel.instrument)
            .all()
        )
        return [self._to_schema(r) for r in rows]

    def replace_day(
        self, day: _date, underlying: str, expiry_month: str, rows: list[dict[str, Any]]
    ) -> None:
        """Delete that day's rows for underlying + month, insert ``rows``, commit."""
        (
            self._db.query(ManClosedLegModel)
            .filter(
                ManClosedLegModel.closed_on == day,
                ManClosedLegModel.underlying == underlying,
                ManClosedLegModel.expiry_month == expiry_month,
            )
            .delete(synchronize_session=False)
        )
        self._db.add_all(
            ManClosedLegModel(
                closed_id=str(uuid.uuid4()),
                closed_on=day,
                underlying=underlying,
                expiry_month=expiry_month,
                **r,
            )
            for r in rows
        )
        self._db.commit()
