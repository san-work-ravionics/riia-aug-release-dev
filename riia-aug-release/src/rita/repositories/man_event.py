"""Repository for the man_events table (ADR-002, F47 Phase 1).

Writes never commit except ``commit()``: the service makes one commit per capture / ingest run.
``insert_if_absent`` runs inside a SAVEPOINT so a duplicate ``fill_key`` (a concurrent writer or a
re-run) is skipped without losing the rest of the run.
"""
from __future__ import annotations

import uuid
from datetime import date as _date
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rita.models.man_event import ManEventModel
from rita.repositories.base import SqlRepository
from rita.schemas.man_event import ManEventSchema

FILL_TYPES = ("open", "add", "reduce", "close")
_UNRESOLVED = ("pool", "split")

_M = ManEventModel


class ManEventRepository(SqlRepository[ManEventSchema, ManEventModel]):
    def __init__(self, db: Session) -> None:
        super().__init__(db, ManEventModel, ManEventSchema, "event_id")

    # ── reads ─────────────────────────────────────────────────────────────────
    def _all(self, q) -> list[ManEventSchema]:
        return [self._to_schema(r) for r in q.order_by(_M.event_ts, _M.fill_key).all()]

    def get_by_fill_key(self, fill_key: str) -> Optional[ManEventSchema]:
        row = self._db.query(_M).filter(_M.fill_key == fill_key).first()
        return self._to_schema(row) if row is not None else None

    def find_same_fill(
        self, event_date: _date, trade_id: str, txn: str, qty_units: int
    ) -> Optional[ManEventSchema]:
        """A non-Console fill with the same day + trade id + side + quantity (symbol alias)."""
        row = (
            self._db.query(_M)
            .filter(
                _M.event_date == event_date, _M.trade_id == trade_id, _M.txn == txn,
                _M.qty_units == qty_units, _M.source != "console_import",
                _M.event_type.in_(FILL_TYPES), ~_M.fill_key.like("%#flip"),
            )
            .first()
        )
        return self._to_schema(row) if row is not None else None

    def list_for(
        self, underlying: str, expiry_month: str, ym: Optional[str] = None,
        group_id: Optional[str] = None, pool: bool = False,
    ) -> list[ManEventSchema]:
        """Events of one tile ordered by (event_ts, fill_key). ``group_id`` also returns ``split``
        rows whose candidates contain it; ``pool`` returns rows with no group."""
        q = self._db.query(_M).filter(_M.underlying == underlying, _M.expiry_month == expiry_month)
        if ym:
            q = q.filter(_M.expiry_ym == ym)
        if pool:
            q = q.filter(_M.group_id.is_(None))
        elif group_id:
            q = q.filter(or_(_M.group_id == group_id, _M.group_basis == "split"))
        rows = self._all(q)
        if group_id and not pool:
            rows = [r for r in rows
                    if r.group_id == group_id or group_id in (r.group_candidates or [])]
        return rows

    def list_for_und(
        self, underlying: str, expiry_month: Optional[str] = None, ym: Optional[str] = None,
    ) -> list[ManEventSchema]:
        """F47 Phase 2 (read-only): every event of one underlying — all types, optionally one
        month tile and / or one contract ``YYYY-MM`` — ordered by (event_ts, fill_key)."""
        q = self._db.query(_M).filter(_M.underlying == underlying)
        if expiry_month:
            q = q.filter(_M.expiry_month == expiry_month)
        if ym:
            q = q.filter(_M.expiry_ym == ym)
        return self._all(q)

    def list_for_instrument(self, instrument: str) -> list[ManEventSchema]:
        return self._all(self._db.query(_M).filter(_M.instrument == instrument,
                                                   _M.event_type.in_(FILL_TYPES)))

    def list_unresolved(
        self, underlying: str, expiry_month: str, full: Optional[str] = None
    ) -> list[ManEventSchema]:
        q = self._db.query(_M).filter(
            _M.underlying == underlying, _M.expiry_month == expiry_month,
            _M.group_basis.in_(_UNRESOLVED), _M.event_type.in_(FILL_TYPES),
        )
        if full is not None:
            q = q.filter(_M.full == full)
        return self._all(q)

    def list_fills(self, underlying: str, expiry_month: str) -> list[ManEventSchema]:
        return self._all(self._db.query(_M).filter(
            _M.underlying == underlying, _M.expiry_month == expiry_month,
            _M.event_type.in_(FILL_TYPES)))

    def list_roll_candidates(self, underlying: str, expiry_month: str) -> list[ManEventSchema]:
        return self._all(self._db.query(_M).filter(
            _M.underlying == underlying, _M.expiry_month == expiry_month,
            _M.event_type.in_(("open", "close")), _M.group_id.isnot(None)))

    def list_rolls(self, underlying: str, expiry_month: str) -> list[ManEventSchema]:
        return self._all(self._db.query(_M).filter(
            _M.underlying == underlying, _M.expiry_month == expiry_month, _M.event_type == "roll"))

    # ── writes (no commit) ────────────────────────────────────────────────────
    def insert_if_absent(self, row: dict[str, Any]) -> bool:
        """Insert ``row`` unless its ``fill_key`` exists. True when inserted."""
        if self.get_by_fill_key(row["fill_key"]) is not None:
            return False
        data = {"event_id": str(uuid.uuid4()), **row}
        self._ensure_outer_transaction()
        try:
            with self._db.begin_nested():
                self._db.add(_M(**data))
        except IntegrityError:
            return False                       # savepoint rolled back; the run continues
        return True

    def _ensure_outer_transaction(self) -> None:
        """Code review C4: pysqlite opens a transaction only before DML, so a SAVEPOINT issued
        first would itself start the transaction and its RELEASE would COMMIT it — a failed run's
        rollback could then not undo earlier inserts. Emit BEGIN on the DBAPI connection when it
        is not in a transaction yet, so SAVEPOINTs nest inside the run's one outer transaction.
        No-op on other databases (PostgreSQL savepoints nest correctly)."""
        conn = self._db.connection()
        if conn.dialect.name != "sqlite":
            return
        raw = getattr(conn.connection, "dbapi_connection", None)
        if raw is not None and not getattr(raw, "in_transaction", True):
            conn.exec_driver_sql("BEGIN")

    def update_fields(self, event_id: str, fields: dict[str, Any]) -> None:
        if not fields:
            return
        row = self._db.get(_M, event_id)
        if row is None:
            return
        for k, v in fields.items():
            setattr(row, k, v)
        self._db.flush()

    def delete_event(self, event_id: str) -> None:
        row = self._db.get(_M, event_id)
        if row is not None:
            self._db.delete(row)
            self._db.flush()

    def delete_roll(self, roll_event_id: str) -> None:
        """Delete a roll row and clear its members' roll_id / roll_role (ORM-level, so the
        identity map stays in step)."""
        for member in self._db.query(_M).filter(_M.roll_id == roll_event_id).all():
            member.roll_id = None
            member.roll_role = None
        row = self._db.get(_M, roll_event_id)
        if row is not None:
            self._db.delete(row)
        self._db.flush()

    def commit(self) -> None:
        self._db.commit()
