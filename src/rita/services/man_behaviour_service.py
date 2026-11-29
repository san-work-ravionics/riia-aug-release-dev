"""F47 Phase 2 — behaviour analytics service (read-only).

Fetches the stored Manoeuvre history through repositories only (ADR-002) — ``man_events``,
``man_pnl_history`` group rows (never the month-total rows), ``man_group_assignments`` and the
``market_data_cache`` dates — maps them to the builder's frozen inputs and calls the pure
``man_behaviour_builder.build_behaviour``. Writes nothing: no commit, no capture, no regroup.

Load (review A5): the whole und history (optionally one tile / contract) is read per call —
three indexed queries plus one pass. ``man_behaviour.built`` logs counts and ``elapsed_ms``
only; if calls above 1000 ms are seen, add an optional ``since_ym`` filter.

PERSONAL DATA: logs carry counts only — never symbols, prices, names or P&L.
"""
from __future__ import annotations

import time
from dataclasses import asdict, fields
from datetime import date, datetime
from typing import Optional

import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.kite_session_file import IST
from rita.repositories.man_event import ManEventRepository
from rita.repositories.man_group_assignment import ManGroupAssignmentRepository
from rita.repositories.man_pnl_history import ManPnlHistoryRepository
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.man_behaviour import ManBehaviourResponse
from rita.services import man_behaviour_builder as bb
from rita.services.man_event_builder import tile_month
from rita.services.man_pnl_history_service import TOTAL_ID

log = structlog.get_logger()

_EVENT_FIELDS = tuple(f.name for f in fields(bb.BEvent))


def behaviour_settings() -> bb.BehaviourSettings:
    c = get_settings().manoeuvre_history
    return bb.BehaviourSettings(
        min_rolls=c.min_rolls, min_exits=c.min_exits, min_loss_episodes=c.min_loss_episodes,
        min_closed_groups=c.min_closed_groups, roll_tested_band_pct=c.roll_tested_band_pct,
        exit_dte_buckets=tuple(c.exit_dte_buckets), early_exit_min_dte=c.early_exit_min_dte,
        loss_trigger_pnl=c.loss_trigger_pnl,
        loss_response_window_trading_days=c.loss_response_window_trading_days,
        close_pnl_max_gap_trading_days=c.close_pnl_max_gap_trading_days,
        roll_window_trading_days=c.roll_window_trading_days,
    )


class ManBehaviourService:
    def __init__(self, db: Session, today: Optional[date] = None) -> None:
        self._today = today or datetime.now(IST).date()
        self._events = ManEventRepository(db)
        self._pnl = ManPnlHistoryRepository(db)
        self._groups = ManGroupAssignmentRepository(db)
        self._market = MarketDataCacheRepository(db)

    def build(self, und: str, month: Optional[str] = None, ym: Optional[str] = None,
              group: Optional[str] = None) -> ManBehaviourResponse:
        t0 = time.perf_counter()
        und = und.strip().upper()
        month = month.strip().upper() if month else None
        row_month = month or (tile_month(ym) if ym else None)
        events = [bb.BEvent(**{k: getattr(e, k) for k in _EVENT_FIELDS})
                  for e in self._events.list_for_und(und, month, ym)]
        rows = [bb.BPnlRow(r.date, r.underlying, r.expiry_month, r.group_id, r.group_name,
                           r.pnl_now, r.lot_count or 0)
                for r in self._pnl.list_for_und(und, row_month, exclude_group_id=TOTAL_ID)]
        metas: list[bb.BGroupMeta] = []
        for a in self._groups.list_for_und(und):
            for gid, g in sorted((a.group_state or {}).items()):
                g = g if isinstance(g, dict) else {}
                metas.append(bb.BGroupMeta(a.underlying, a.expiry_month, str(gid),
                                           g.get("name"), g.get("view")))
        result = bb.build_behaviour(bb.BehaviourInput(
            und=und, month=month, ym=ym, group=group, today=self._today, events=events,
            pnl_rows=rows, groups=metas,
            cached_dates=frozenset(self._market.existing_dates(und)),
            settings=behaviour_settings()))
        log.info("man_behaviour.built", events=len(events), pnl_rows=len(rows),
                 groups=len(metas), elapsed_ms=round((time.perf_counter() - t0) * 1000, 1))
        return ManBehaviourResponse.model_validate(asdict(result))
