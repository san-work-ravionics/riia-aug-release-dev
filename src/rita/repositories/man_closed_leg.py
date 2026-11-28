"""Repository for the man_closed_legs table (ADR-002)."""
from __future__ import annotations

import uuid
from datetime import date as _date
from typing import Any

from sqlalchemy.orm import Session

from rita.models.man_closed_leg import ManClosedLegModel
from rita.repositories.base import SqlRepository
from rita.schemas.man_closed_leg import ManClosedLegSchema

SOURCE_KITE_POSITIONS = "kite_positions"
SOURCE_ORDER_HISTORY = "order_history"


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
        """Replace that day's ``kite_positions`` rows for underlying + month with ``rows``, commit.

        F47 P1: rows of another source (``order_history``, from the Console import) are kept,
        except an ``order_history`` row of the same day + instrument as one of ``rows`` — Kite
        wins the same day, so a leg is never counted twice.
        """
        base = (
            self._db.query(ManClosedLegModel)
            .filter(
                ManClosedLegModel.closed_on == day,
                ManClosedLegModel.underlying == underlying,
                ManClosedLegModel.expiry_month == expiry_month,
            )
        )
        base.filter(ManClosedLegModel.source == SOURCE_KITE_POSITIONS).delete(
            synchronize_session=False)
        instruments = sorted({r["instrument"] for r in rows if r.get("instrument")})
        if instruments:
            base.filter(
                ManClosedLegModel.source == SOURCE_ORDER_HISTORY,
                ManClosedLegModel.instrument.in_(instruments),
            ).delete(synchronize_session=False)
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

    def exists_near(
        self, underlying: str, expiry_month: str, instrument: str, day: _date, next_day: _date
    ) -> bool:
        """Any stored row (any source) of this instrument closed on ``day`` or ``next_day`` (Kite
        lists a closed leg until the next trading day, so its row may carry that date)."""
        return (
            self._db.query(ManClosedLegModel.closed_id)
            .filter(
                ManClosedLegModel.underlying == underlying,
                ManClosedLegModel.expiry_month == expiry_month,
                ManClosedLegModel.instrument == instrument,
                ManClosedLegModel.closed_on.in_([day, next_day]),
            )
            .first()
            is not None
        )

    def insert_order_history(self, row: dict[str, Any]) -> bool:
        """Add one ``order_history`` row (no commit; the caller commits). False when a row of the
        same day + instrument already exists."""
        if self.exists_near(row["underlying"], row["expiry_month"], row["instrument"],
                            row["closed_on"], row["closed_on"]):
            return False
        self._db.add(ManClosedLegModel(
            closed_id=str(uuid.uuid4()), source=SOURCE_ORDER_HISTORY, **row))
        self._db.flush()
        return True
