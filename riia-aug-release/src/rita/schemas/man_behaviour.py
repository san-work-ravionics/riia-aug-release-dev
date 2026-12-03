"""Pydantic response models — F47 Phase 2 behaviour analytics.

GET /api/v1/experience/fno/manoeuvre/behaviour. Field-for-field mirror of the dataclasses in
``services/man_behaviour_builder.py`` (``extra="forbid"`` everywhere, so a field the builder adds
or drops fails validation). No free text: every string is an id, an ISO date, a user-entered
name / view, or a code from the Literal sets below. Gated blocks (status not ``ok``) carry
``None`` / ``[]`` in their pattern numbers.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

Status = Literal["ok", "not_enough_history", "no_history"]
Action = Literal["add", "hedge", "roll", "cut", "hold"]
CloseKind = Literal["flat", "expired"]
KeyKind = Literal["overall", "group_id", "view"]
CalendarBasis = Literal["market_data_cache", "weekday_fallback"]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PnlStat(_M):
    n: int
    n_unknown: int
    sum: Optional[float] = None
    mean: Optional[float] = None
    median: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None


class NumStat(_M):
    n: int
    mean: Optional[float] = None
    median: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None


class LegCount(_M):
    instrument_type: str
    position_side: str
    count: int
    up: int
    down: int
    same_strike: int
    not_applicable: int


class RollingStats(_M):
    group_id: Optional[str] = None
    group_names: list[str]
    status: Status
    count: int
    needed: int
    up: Optional[int] = None
    down: Optional[int] = None
    same_strike: Optional[int] = None
    not_applicable: Optional[int] = None
    by_leg: list[LegCount]
    tested: Optional[int] = None
    untested: Optional[int] = None
    side_unknown: int
    closed_leg_win: Optional[int] = None
    closed_leg_loss: Optional[int] = None
    closed_leg_realised: Optional[PnlStat] = None
    new_leg_realised: Optional[PnlStat] = None
    roll_effect: Optional[PnlStat] = None
    tested_effect: Optional[PnlStat] = None
    untested_effect: Optional[PnlStat] = None
    new_leg_open: int
    new_leg_settled_no_fill: int
    spot_basis_counts: dict[str, int]
    window_basis_counts: dict[str, int]


class DteBucket(_M):
    label: str
    lo: int
    hi: Optional[int] = None
    count: int
    realised: PnlStat


class EarlyProfit(_M):
    eligible: int
    count: int
    share: Optional[float] = None


class ExitStats(_M):
    group_id: Optional[str] = None
    group_names: list[str]
    status: Status
    count: int
    needed: int
    fill_close: Optional[int] = None
    held_to_expiry: Optional[int] = None
    rolled_closes_excluded: int
    exit_unknown_expiry: int
    dte: Optional[NumStat] = None
    dte_buckets: list[DteBucket]
    realised: Optional[PnlStat] = None
    group_pnl_at_exit: Optional[PnlStat] = None
    group_pnl_missing: int
    early_profit_taking: Optional[EarlyProfit] = None
    expiry_day_close_count: Optional[int] = None
    hold_to_expiry_count: Optional[int] = None
    hold_to_expiry_share: Optional[float] = None


class ActionStat(_M):
    action: Action
    count: int
    share: Optional[float] = None
    recovered: int
    outcome_pnl: PnlStat
    outcome_change: PnlStat


class LossUnknown(_M):
    gap_before_trigger: int
    window_gap: int
    started_red: int


class EndKinds(_M):
    recovered: int
    closed: int
    expired: int
    open: int


class LossStats(_M):
    group_id: Optional[str] = None
    group_names: list[str]
    status: Status
    count: int
    needed: int
    episodes_total: int
    by_action: list[ActionStat]
    actions_all: Optional[dict[str, int]] = None
    cut_full: Optional[int] = None
    unknown: LossUnknown
    pending: int
    ongoing: Optional[int] = None
    end_kinds: Optional[EndKinds] = None
    same_day_events: int


class CloseKinds(_M):
    flat: int
    expired: int


class OutcomeStats(_M):
    key_kind: KeyKind
    key: Optional[str] = None
    group_names: list[str]
    status: Status
    count: int
    needed: int
    closed_total: int
    open_groups: int
    unknown_pnl: int
    has_unattributed_fills: int
    wins: Optional[int] = None
    losses: Optional[int] = None
    breakeven: Optional[int] = None
    win_rate: Optional[float] = None
    pnl_at_close: Optional[PnlStat] = None
    max_drawdown: Optional[PnlStat] = None
    worst_pnl: Optional[PnlStat] = None
    close_kinds: Optional[CloseKinds] = None
    mean_coverage: Optional[float] = None


class GroupUnitOut(_M):
    und: str
    month: str
    ym: str
    group_id: str
    group_name: Optional[str] = None
    view: str
    close_kind: CloseKind
    close_date: Optional[str] = None
    pnl_at_close: Optional[float] = None
    pnl_at_close_date: Optional[str] = None
    max_drawdown: Optional[float] = None
    worst_pnl: Optional[float] = None
    pnl_days: Optional[int] = None
    trading_days: Optional[int] = None
    realised_fifo: Optional[float] = None
    realised_complete: bool


class SourceInfo(_M):
    event_count: int
    fill_event_count: int
    roll_count: int
    first_event_date: Optional[str] = None
    last_event_date: Optional[str] = None
    event_sources: dict[str, int]
    pnl_history_rows: int
    pnl_history_first_date: Optional[str] = None
    pnl_history_last_date: Optional[str] = None
    calendar_basis: CalendarBasis


class Thresholds(_M):
    min_rolls: int
    min_exits: int
    min_loss_episodes: int
    min_closed_groups: int
    roll_tested_band_pct: float
    exit_dte_buckets: list[int]
    early_exit_min_dte: int
    loss_trigger_pnl: float
    loss_response_window_trading_days: int
    close_pnl_max_gap_trading_days: int
    roll_window_trading_days: int


class Excluded(_M):
    unattributed_pool: int
    unattributed_split: int
    unknown_contract: int
    position_mismatch: int
    duplicate_suspect: int
    opening_unknown: int
    realised_null: int
    page_events: int
    limitations: list[str]


class RollingBlock(_M):
    overall: RollingStats
    by_group: list[RollingStats]


class ExitBlock(_M):
    overall: ExitStats
    by_group: list[ExitStats]
    unattributed: int


class LossBlock(_M):
    overall: LossStats
    by_group: list[LossStats]


class OutcomeBlock(_M):
    overall: OutcomeStats
    by_group: list[OutcomeStats]
    by_view: list[OutcomeStats]
    units: list[GroupUnitOut]
    units_withheld: int


class ManBehaviourResponse(_M):
    """GET /api/v1/experience/fno/manoeuvre/behaviour (Phase 3 Manoeuvre panel consumes it)."""

    und: str
    month: Optional[str] = None
    ym: Optional[str] = None
    group: Optional[str] = None
    today: str
    source: SourceInfo
    thresholds: Thresholds
    excluded: Excluded
    basis: list[str]
    rolling: RollingBlock
    exit_timing: ExitBlock
    loss_response: LossBlock
    group_outcome: OutcomeBlock
