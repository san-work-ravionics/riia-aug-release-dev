"""Manoeuvre group assignments: load and save per underlying + expiry month."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from rita.repositories.man_group_assignment import ManGroupAssignmentRepository
from rita.schemas.man_group_assignment import ManGroupsResponse, ManGroupsSaveRequest


def _norm(value: str) -> str:
    return value.strip().upper()


class ManGroupService:
    def __init__(self, db: Session) -> None:
        self._repo = ManGroupAssignmentRepository(db)

    def load(self, und: str, month: str) -> Optional[ManGroupsResponse]:
        row = self._repo.get_by_und_month(_norm(und), _norm(month))
        if row is None:
            return None
        return ManGroupsResponse(group_state=row.group_state, assign=row.assign)

    def save(self, req: ManGroupsSaveRequest) -> ManGroupsResponse:
        row = self._repo.save_for_und_month(
            _norm(req.und), _norm(req.month), req.group_state, req.assign
        )
        return ManGroupsResponse(group_state=row.group_state, assign=row.assign)
