"""Repository for the man_group_assignments table (ADR-002)."""
from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from rita.models.man_group_assignment import ManGroupAssignmentModel
from rita.repositories.base import SqlRepository
from rita.schemas.man_group_assignment import ManGroupAssignmentSchema


class ManGroupAssignmentRepository(
    SqlRepository[ManGroupAssignmentSchema, ManGroupAssignmentModel]
):
    def __init__(self, db: Session) -> None:
        super().__init__(db, ManGroupAssignmentModel, ManGroupAssignmentSchema, "assignment_id")

    def _row(self, underlying: str, expiry_month: str) -> Optional[ManGroupAssignmentModel]:
        return (
            self._db.query(ManGroupAssignmentModel)
            .filter(
                ManGroupAssignmentModel.underlying == underlying,
                ManGroupAssignmentModel.expiry_month == expiry_month,
            )
            .first()
        )

    def get_by_und_month(
        self, underlying: str, expiry_month: str
    ) -> Optional[ManGroupAssignmentSchema]:
        row = self._row(underlying, expiry_month)
        return self._to_schema(row) if row is not None else None

    def list_for_und(self, underlying: str) -> list[ManGroupAssignmentSchema]:
        """F47 Phase 2 (read-only): the group setup of every month tile of one underlying,
        ordered by expiry_month."""
        rows = (
            self._db.query(ManGroupAssignmentModel)
            .filter(ManGroupAssignmentModel.underlying == underlying)
            .order_by(ManGroupAssignmentModel.expiry_month)
            .all()
        )
        return [self._to_schema(r) for r in rows]

    def save_for_und_month(
        self,
        underlying: str,
        expiry_month: str,
        group_state: dict[str, Any],
        assign: dict[str, Any],
    ) -> ManGroupAssignmentSchema:
        """Insert or replace the row for underlying + month, and commit.

        Not the inherited upsert(): that would write updated_at=None over the
        NOT NULL column instead of leaving it to server_default / onupdate.
        """
        row = self._row(underlying, expiry_month)
        if row is None:
            row = ManGroupAssignmentModel(
                assignment_id=str(uuid.uuid4()),
                underlying=underlying,
                expiry_month=expiry_month,
                group_state=group_state,
                assign=assign,
            )
            self._db.add(row)
        else:
            row.group_state = group_state
            row.assign = assign
        self._db.commit()
        self._db.refresh(row)
        return self._to_schema(row)
