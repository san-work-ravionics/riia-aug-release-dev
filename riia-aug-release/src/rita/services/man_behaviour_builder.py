"""F47 Phase 2 — pure behaviour analytics builder (no DB, no clock, no logging, no I/O).

Turns the stored Manoeuvre history — ``man_events`` (Phase 1), ``man_pnl_history`` group rows,
the current ``man_group_assignments`` names / views and the trading calendar — into the four D1
behaviour patterns, overall and per group:

* rolling        — Phase 1 roll rows (within the month tile only): direction, tested / untested
                   side, FIFO P&L of the closed leg, the new leg and the roll. Side and
                   ``spot_basis_counts`` use the close member's capture spot: a NULL spot (or
                   a NULL ``spot_basis``) is counted under ``spot_basis_counts["unknown"]``
                   and gives side ``unknown`` (review N1), never guessed;
* exit timing    — the end of each position cycle: DTE, FIFO realised, group P&L that day,
                   early profit taking vs hold to expiry;
* loss response  — what happened after a group turned red (``man_pnl_history.pnl_now``):
                   add / hedge / roll / cut / hold and the outcome;
* group outcome  — closed group-months: P&L at close, win rate, drawdown, by group and by view.

Rules (task brief 20261129-0545, Architect design + Round 2 delta):
* Never estimate. A NULL / unknown value is left out of every sum, mean, median and share and
  counted (``n_unknown`` / ``excluded.*`` / ``unknown.*``). Pool and split events belong to no
  group; ``group_candidates`` is never read.
* Two bases, never added together: rolling and exit realised P&L = FIFO on actual fills, gross
  (``man_events.realised_pnl``); group P&L at exit, loss response and group outcome =
  ``man_pnl_history.pnl_now`` (refresh days only, Kite mark, includes closed legs).
* Every threshold comes from ``BehaviourSettings`` (built from ``settings.manoeuvre_history``).
  Below its minimum a pattern is ``not_enough_history`` (``no_history`` at 0): status, count,
  needed and the exclusion / unknown counters stay, every other number is null.
* Output strings are ids, ISO dates or fixed codes — no sentences (D6; Phase 3 writes them).
* Deterministic: inputs are sorted by (event_ts, fill_key) / (date, group_id) before use and
  rounding happens at output only, so a shuffled input gives the same result.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime
from typing import Any, Iterable, Optional, Sequence

from rita.services.man_event_builder import (
    BASIS_CACHE,
    BASIS_WEEKDAY,
    FLIP_SUFFIX,
    MONTHS,
    PAGE_ACTIONS,
    TradingCalendar,
    live_ym,
    tile_month,
)

OK, NOT_ENOUGH, NO_HISTORY = "ok", "not_enough_history", "no_history"
FILL_TYPES = ("open", "add", "reduce", "close")
ACTIONS = ("add", "hedge", "roll", "cut", "hold")
FLAT, EXPIRED, OPEN_UNIT = "flat", "expired", "open"
SOURCES = ("kite_trades", "console_import", "page", "derived")
NOTE_OPENING_UNKNOWN = "opening_unknown"
NOTE_POSITION_MISMATCH = "position_mismatch"
UNKNOWN = "unknown"

BASIS_CODES = (
    "realised_fifo_actual_fills_gross",
    "rolls_within_month_tile_only",
    "spot_at_capture_not_at_fill",
    "group_pnl_refresh_days_only",
    "missing_refresh_day_is_unknown",
    "unknown_values_excluded_not_estimated",
    "pool_and_split_not_in_groups",
    "group_assignment_current_best_effort",
    "group_view_is_current_setup",
    "same_day_actions_not_counted",
    "drawdown_over_refresh_days_only",
    "history_gaps_may_misclassify_fills",
    "rolling_and_exit_realised_use_fifo_fills",
    "loss_response_and_group_outcome_use_man_pnl_history",
    "exit_group_pnl_uses_man_pnl_history",
    "full_history_read_per_call",
)
LIMITATION_CODES = (
    "c5_symbol_alias_duplicates_detected_by_trade_id",
    "r2a2_import_gap_may_misclassify_fills",
    "r2a3_full_history_read_per_call",
)

Contract = tuple[str, str, str]          # (underlying, month tile, YYYY-MM)


# ── Inputs ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class BEvent:
    """One ``man_events`` row (the columns the builder needs). ``txn`` / ``trade_id`` are used
    only for the C5 duplicate check and never output."""

    event_id: str
    fill_key: str
    source: str
    event_type: str
    event_ts: datetime
    event_date: date
    underlying: str
    expiry_month: str
    expiry_ym: Optional[str] = None
    expiry_date: Optional[date] = None
    instrument: Optional[str] = None
    instrument_type: Optional[str] = None
    strike: Optional[float] = None
    position_before: Optional[int] = None
    position_after: Optional[int] = None
    position_side: Optional[str] = None
    lots: Optional[float] = None
    lot_size: Optional[int] = None
    realised_pnl: Optional[float] = None
    spot: Optional[float] = None
    spot_basis: Optional[str] = None
    dte: Optional[int] = None
    group_id: Optional[str] = None
    group_basis: str = "pool"
    trade_id: Optional[str] = None
    txn: Optional[str] = None
    qty_units: Optional[int] = None
    roll_id: Optional[str] = None
    roll_role: Optional[str] = None
    roll_close_event_id: Optional[str] = None
    roll_open_event_id: Optional[str] = None
    roll_trading_days: Optional[int] = None
    roll_window_basis: Optional[str] = None
    roll_strike_shift: Optional[float] = None
    notes: Optional[str] = None


@dataclass(frozen=True)
class BPnlRow:
    """One ``man_pnl_history`` group row (never the month-total row)."""

    date: date
    underlying: str
    expiry_month: str
    group_id: str
    group_name: Optional[str]
    pnl_now: float
    lot_count: int = 0


@dataclass(frozen=True)
class BGroupMeta:
    """One group of a tile's current setup (``man_group_assignments.group_state``)."""

    underlying: str
    expiry_month: str
    group_id: str
    name: Optional[str] = None
    view: Optional[str] = None


@dataclass(frozen=True)
class BehaviourSettings:
    """The ``settings.manoeuvre_history`` values the builder uses (no defaults here)."""

    min_rolls: int
    min_exits: int
    min_loss_episodes: int
    min_closed_groups: int
    roll_tested_band_pct: float
    exit_dte_buckets: tuple[int, ...]
    early_exit_min_dte: int
    loss_trigger_pnl: float
    loss_response_window_trading_days: int
    close_pnl_max_gap_trading_days: int
    roll_window_trading_days: int


@dataclass(frozen=True)
class BehaviourInput:
    und: str
    month: Optional[str]
    ym: Optional[str]
    group: Optional[str]
    today: date
    events: Sequence[BEvent]
    pnl_rows: Sequence[BPnlRow]
    groups: Sequence[BGroupMeta]
    cached_dates: frozenset[date]
    settings: BehaviourSettings


# ── Outputs (mirror schemas/man_behaviour.py) ─────────────────────────────────

@dataclass
class PnlStat:
    n: int
    n_unknown: int
    sum: Optional[float]
    mean: Optional[float]
    median: Optional[float]
    min: Optional[float]
    max: Optional[float]


@dataclass
class NumStat:
    n: int
    mean: Optional[float]
    median: Optional[float]
    min: Optional[float]
    max: Optional[float]


@dataclass
class LegCount:
    instrument_type: str
    position_side: str
    count: int
    up: int
    down: int
    same_strike: int
    not_applicable: int


@dataclass
class RollingStats:
    group_id: Optional[str]
    group_names: list[str]
    status: str
    count: int
    needed: int
    up: Optional[int]
    down: Optional[int]
    same_strike: Optional[int]
    not_applicable: Optional[int]
    by_leg: list[LegCount]
    tested: Optional[int]
    untested: Optional[int]
    side_unknown: int
    closed_leg_win: Optional[int]
    closed_leg_loss: Optional[int]
    closed_leg_realised: Optional[PnlStat]
    new_leg_realised: Optional[PnlStat]
    roll_effect: Optional[PnlStat]
    tested_effect: Optional[PnlStat]
    untested_effect: Optional[PnlStat]
    new_leg_open: int
    new_leg_settled_no_fill: int
    spot_basis_counts: dict[str, int]
    window_basis_counts: dict[str, int]


@dataclass
class DteBucket:
    label: str
    lo: int
    hi: Optional[int]
    count: int
    realised: PnlStat


@dataclass
class EarlyProfit:
    eligible: int
    count: int
    share: Optional[float]


@dataclass
class ExitStats:
    group_id: Optional[str]
    group_names: list[str]
    status: str
    count: int
    needed: int
    fill_close: Optional[int]
    held_to_expiry: Optional[int]
    rolled_closes_excluded: int
    exit_unknown_expiry: int
    dte: Optional[NumStat]
    dte_buckets: list[DteBucket]
    realised: Optional[PnlStat]
    group_pnl_at_exit: Optional[PnlStat]
    group_pnl_missing: int
    early_profit_taking: Optional[EarlyProfit]
    expiry_day_close_count: Optional[int]
    hold_to_expiry_count: Optional[int]
    hold_to_expiry_share: Optional[float]


@dataclass
class ActionStat:
    action: str
    count: int
    share: Optional[float]
    recovered: int
    outcome_pnl: PnlStat
    outcome_change: PnlStat


@dataclass
class LossUnknown:
    gap_before_trigger: int
    window_gap: int
    started_red: int


@dataclass
class EndKinds:
    recovered: int
    closed: int
    expired: int
    open: int


@dataclass
class LossStats:
    group_id: Optional[str]
    group_names: list[str]
    status: str
    count: int
    needed: int
    episodes_total: int
    by_action: list[ActionStat]
    actions_all: Optional[dict[str, int]]
    cut_full: Optional[int]
    unknown: LossUnknown
    pending: int
    ongoing: Optional[int]
    end_kinds: Optional[EndKinds]
    same_day_events: int


@dataclass
class CloseKinds:
    flat: int
    expired: int


@dataclass
class OutcomeStats:
    key_kind: str
    key: Optional[str]
    group_names: list[str]
    status: str
    count: int
    needed: int
    closed_total: int
    open_groups: int
    unknown_pnl: int
    has_unattributed_fills: int
    wins: Optional[int]
    losses: Optional[int]
    breakeven: Optional[int]
    win_rate: Optional[float]
    pnl_at_close: Optional[PnlStat]
    max_drawdown: Optional[PnlStat]
    worst_pnl: Optional[PnlStat]
    close_kinds: Optional[CloseKinds]
    mean_coverage: Optional[float]


@dataclass
class GroupUnitOut:
    und: str
    month: str
    ym: str
    group_id: str
    group_name: Optional[str]
    view: str
    close_kind: str
    close_date: Optional[str]
    pnl_at_close: Optional[float]
    pnl_at_close_date: Optional[str]
    max_drawdown: Optional[float]
    worst_pnl: Optional[float]
    pnl_days: Optional[int]
    trading_days: Optional[int]
    realised_fifo: Optional[float]
    realised_complete: bool


@dataclass
class SourceInfo:
    event_count: int
    fill_event_count: int
    roll_count: int
    first_event_date: Optional[str]
    last_event_date: Optional[str]
    event_sources: dict[str, int]
    pnl_history_rows: int
    pnl_history_first_date: Optional[str]
    pnl_history_last_date: Optional[str]
    calendar_basis: str


@dataclass
class Thresholds:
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


@dataclass
class Excluded:
    unattributed_pool: int = 0
    unattributed_split: int = 0
    unknown_contract: int = 0
    position_mismatch: int = 0
    duplicate_suspect: int = 0
    opening_unknown: int = 0
    realised_null: int = 0
    page_events: int = 0
    limitations: list[str] = field(default_factory=lambda: list(LIMITATION_CODES))


@dataclass
class RollingBlock:
    overall: RollingStats
    by_group: list[RollingStats]


@dataclass
class ExitBlock:
    overall: ExitStats
    by_group: list[ExitStats]
    unattributed: int


@dataclass
class LossBlock:
    overall: LossStats
    by_group: list[LossStats]


@dataclass
class OutcomeBlock:
    overall: OutcomeStats
    by_group: list[OutcomeStats]
    by_view: list[OutcomeStats]
    units: list[GroupUnitOut]
    units_withheld: int


@dataclass
class BehaviourResult:
    und: str
    month: Optional[str]
    ym: Optional[str]
    group: Optional[str]
    today: str
    source: SourceInfo
    thresholds: Thresholds
    excluded: Excluded
    basis: list[str]
    rolling: RollingBlock
    exit_timing: ExitBlock
    loss_response: LossBlock
    group_outcome: OutcomeBlock


# ── Internal records ──────────────────────────────────────────────────────────

@dataclass
class Prepared:
    events: list[BEvent]                 # in scope, page / unknown-contract / duplicates removed
    fills: list[BEvent]
    rolls: list[BEvent]
    by_id: dict[str, BEvent]
    member_ids: set[str]                 # roll members (close + open legs)
    tainted: set[tuple[Contract, str]]   # (contract, instrument) with a C5 duplicate
    excluded: Excluded
    source: dict[str, Any]


@dataclass
class Cycle:
    contract: Contract
    instrument: str
    events: list[BEvent]
    closed: bool
    realised: Optional[float]            # Σ realised of its reduce/close fills, when all known
    mismatch: bool

    @property
    def first(self) -> BEvent:
        return self.events[0]

    @property
    def last(self) -> BEvent:
        return self.events[-1]

    @property
    def group_id(self) -> Optional[str]:
        return self.last.group_id


@dataclass
class ExitRec:
    group_id: Optional[str]
    kind: str                            # fill_close | held_to_expiry | rolled | unknown_expiry
    dte: Optional[int]
    realised: Optional[float]
    group_pnl: Optional[float]
    group_pnl_missing: bool


@dataclass
class GroupUnit:
    contract: Contract
    group_id: str
    name: Optional[str]
    view: str
    rows: list[BPnlRow]
    fills: list[BEvent]
    events: list[BEvent]                 # attributed fills + roll rows, sorted
    close_kind: str
    close_date: Optional[date]
    pnl_at_close: Optional[float]
    pnl_at_close_date: Optional[date]
    max_drawdown: Optional[float]
    worst_pnl: Optional[float]
    pnl_days: Optional[int]
    trading_days: Optional[int]
    coverage: Optional[float]
    realised_fifo: Optional[float]
    realised_complete: bool
    has_unattributed: bool


@dataclass
class Episode:
    group_id: str
    kind: str                            # exact | gap_before_trigger | started_red
    cls: Optional[str]                   # add/hedge/roll/cut/hold | window_gap | pending | None
    end_kind: str                        # recovered | closed | expired | open
    outcome: Optional[float]
    change: Optional[float]
    actions: list[str]
    cut_full: bool
    same_day: int


# ── Small pure helpers ────────────────────────────────────────────────────────

def _r2(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(x, 2)


def _r4(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(x, 4)


def _iso(d: Optional[date]) -> Optional[str]:
    return d.isoformat() if d is not None else None


def _has_note(e: BEvent, tag: str) -> bool:
    return tag in (e.notes or "").split(",")


def _ekey(e: BEvent) -> tuple[datetime, str]:
    return (e.event_ts, e.fill_key)


def _contract(e: BEvent) -> Optional[Contract]:
    return (e.underlying, e.expiry_month, e.expiry_ym) if e.expiry_ym else None


def _row_contract(r: BPnlRow) -> Optional[Contract]:
    ym = live_ym(r.expiry_month, r.date)
    return (r.underlying, r.expiry_month, ym) if ym else None


def _norm_view(v: Optional[str]) -> str:
    s = (v or "").strip().lower()
    return s or "unset"


def pnl_stat(values: Iterable[float], n_unknown: int) -> PnlStat:
    """PnlStat over known values (money, 2 dp); null numbers when there is none."""
    vals = list(values)
    if not vals:
        return PnlStat(0, n_unknown, None, None, None, None, None)
    return PnlStat(len(vals), n_unknown, _r2(sum(vals)), _r2(statistics.fmean(vals)),
                   _r2(statistics.median(vals)), _r2(min(vals)), _r2(max(vals)))


def _num_stat(values: Iterable[float]) -> NumStat:
    vals = list(values)
    if not vals:
        return NumStat(0, None, None, None, None)
    return NumStat(len(vals), _r2(statistics.fmean(vals)), _r2(statistics.median(vals)),
                   _r2(min(vals)), _r2(max(vals)))


def _stat_of(values: Iterable[Optional[float]]) -> PnlStat:
    vals = list(values)
    known = [v for v in vals if v is not None]
    return pnl_stat(known, len(vals) - len(known))


def _share(num: int, den: int) -> Optional[float]:
    return _r4(num / den) if den > 0 else None


def status_of(count: int, needed: int) -> str:
    if count <= 0:
        return NO_HISTORY
    return OK if count >= needed else NOT_ENOUGH


_GATED: dict[type, tuple[str, ...]] = {}


def gate(block: Any, count: int, needed: int) -> Any:
    """Status from count vs needed. Not ok → every pattern number of ``block`` is null (lists
    empty); status, count, needed and the exclusion / unknown counters stay."""
    st = status_of(count, needed)
    if st == OK:
        return replace(block, status=st, count=count, needed=needed)
    blank = {}
    for f in fields(block):
        if f.name in _GATED.get(type(block), ()):
            blank[f.name] = [] if isinstance(getattr(block, f.name), list) else None
    return replace(block, status=st, count=count, needed=needed, **blank)


_GATED[RollingStats] = (
    "up", "down", "same_strike", "not_applicable", "by_leg", "tested", "untested",
    "closed_leg_win", "closed_leg_loss", "closed_leg_realised", "new_leg_realised",
    "roll_effect", "tested_effect", "untested_effect",
)
_GATED[ExitStats] = (
    "fill_close", "held_to_expiry", "dte", "dte_buckets", "realised", "group_pnl_at_exit",
    "early_profit_taking", "expiry_day_close_count", "hold_to_expiry_count",
    "hold_to_expiry_share",
)
_GATED[LossStats] = ("by_action", "actions_all", "cut_full", "ongoing", "end_kinds")
_GATED[OutcomeStats] = (
    "wins", "losses", "breakeven", "win_rate", "pnl_at_close", "max_drawdown", "worst_pnl",
    "close_kinds", "mean_coverage",
)


def add_trading_days(cal: TradingCalendar, d: date, n: int) -> date:
    """The n-th trading day after ``d`` (``cal.next_day`` n times)."""
    for _ in range(n):
        d = cal.next_day(d)
    return d


def _trading_days_upto(cal: TradingCalendar, lo: date, hi: date) -> list[date]:
    """Trading days t with lo < t <= hi."""
    out: list[date] = []
    t = cal.next_day(lo)
    while t <= hi:
        out.append(t)
        t = cal.next_day(t)
    return out


def direction_sign(instrument_type: Optional[str], side: Optional[str]) -> Optional[int]:
    """Market direction of a leg: CE long +1, CE short −1, PE long −1, PE short +1,
    FUT long +1, FUT short −1; None when type or side is unknown."""
    base = {"CE": 1, "FUT": 1, "PE": -1}.get((instrument_type or "").upper())
    if base is None or side not in ("long", "short"):
        return None
    return base if side == "long" else -base


def roll_side(instrument_type: Optional[str], strike: Optional[float], spot: Optional[float],
              band: float) -> str:
    """``tested`` / ``untested`` for the rolled (closed) leg from the capture spot; FUT →
    ``not_applicable``; NULL spot or strike → ``unknown`` (never guessed)."""
    t = (instrument_type or "").upper()
    if t == "FUT":
        return "not_applicable"
    if t not in ("CE", "PE") or spot is None or not strike:
        return UNKNOWN
    dist = (spot - strike) / strike if t == "CE" else (strike - spot) / strike
    return "tested" if dist >= -band else "untested"


def _buckets(edges: Sequence[int]) -> list[tuple[str, int, Optional[int]]]:
    out: list[tuple[str, int, Optional[int]]] = []
    lo = 0
    for hi in edges:
        out.append((str(lo) if lo == hi else f"{lo}-{hi}", lo, hi))
        lo = hi + 1
    out.append((f"{lo}+", lo, None))
    return out


def dte_bucket(dte: int, edges: Sequence[int]) -> str:
    for label, lo, hi in _buckets(edges):
        if dte >= lo and (hi is None or dte <= hi):
            return label
    return _buckets(edges)[-1][0]


def drawdown(values: Sequence[float]) -> tuple[Optional[float], Optional[float]]:
    """(max drawdown, worst value) over a P&L series; the peak starts at 0."""
    if not values:
        return None, None
    peak, dd = 0.0, 0.0
    for v in values:
        peak = max(peak, v)
        dd = max(dd, peak - v)
    return dd, min(values)


# ── Prepare ───────────────────────────────────────────────────────────────────

def _in_scope_event(e: BEvent, inp: BehaviourInput) -> bool:
    if e.underlying != inp.und:
        return False
    if inp.month and e.expiry_month != inp.month:
        return False
    return not (inp.ym and e.expiry_ym != inp.ym)


def _in_scope_row(r: BPnlRow, inp: BehaviourInput) -> bool:
    if r.underlying != inp.und:           # month-total rows are never passed in (repository)
        return False
    month = inp.month or (tile_month(inp.ym) if inp.ym else None)
    if month and r.expiry_month != month:
        return False
    return not (inp.ym and live_ym(r.expiry_month, r.date) != inp.ym)


def prepare(events: Sequence[BEvent], inp: BehaviourInput) -> Prepared:
    ordered = sorted((e for e in events if _in_scope_event(e, inp)), key=_ekey)
    ex = Excluded()
    sources = {s: 0 for s in SOURCES}
    for e in ordered:
        if e.source in sources:
            sources[e.source] += 1
    src = {
        "event_count": len(ordered),
        "fill_event_count": sum(1 for e in ordered if e.event_type in FILL_TYPES),
        "roll_count": sum(1 for e in ordered if e.event_type == "roll"),
        "first_event_date": _iso(ordered[0].event_date) if ordered else None,
        "last_event_date": _iso(ordered[-1].event_date) if ordered else None,
        "event_sources": sources,
    }
    kept: list[BEvent] = []
    for e in ordered:
        if e.event_type in PAGE_ACTIONS:
            ex.page_events += 1
            continue
        if e.event_type not in FILL_TYPES and e.event_type != "roll":
            continue
        if not e.expiry_ym:
            ex.unknown_contract += 1
            continue
        kept.append(e)

    # C5: same day + trade id + side + quantity, different fill_key → keep one (Console first,
    # then fill_key); the instrument's contract P&L becomes unknown.
    tainted: set[tuple[Contract, str]] = set()
    dropped: set[str] = set()
    seen: dict[tuple[Any, ...], list[BEvent]] = {}
    for e in kept:
        if (e.event_type in FILL_TYPES and e.trade_id and e.txn and e.qty_units is not None
                and not e.fill_key.endswith(FLIP_SUFFIX)):
            seen.setdefault((e.event_date, e.trade_id, e.txn, e.qty_units), []).append(e)
    for same in seen.values():
        if len({e.fill_key for e in same}) < 2:
            continue
        same = sorted(same, key=lambda e: (e.source != "console_import", e.fill_key))
        for e in same:
            tainted.add((_contract(e), e.instrument or ""))  # type: ignore[arg-type]
        for e in same[1:]:
            dropped.add(e.event_id)
            ex.duplicate_suspect += 1
    kept = [e for e in kept if e.event_id not in dropped]

    for e in kept:
        if e.group_basis == "split":
            ex.unattributed_split += 1
        elif e.group_id is None:
            ex.unattributed_pool += 1
        if e.event_type not in FILL_TYPES:
            continue
        if _has_note(e, NOTE_POSITION_MISMATCH):
            ex.position_mismatch += 1
        elif _has_note(e, NOTE_OPENING_UNKNOWN):
            ex.opening_unknown += 1
        elif e.event_type in ("reduce", "close") and e.realised_pnl is None:
            ex.realised_null += 1

    fills = [e for e in kept if e.event_type in FILL_TYPES]
    rolls = [e for e in kept if e.event_type == "roll"]
    member_ids = {e.event_id for e in fills if e.roll_role in ("close", "open")}
    for r in rolls:
        member_ids.update(x for x in (r.roll_close_event_id, r.roll_open_event_id) if x)
    return Prepared(kept, fills, rolls, {e.event_id: e for e in kept}, member_ids, tainted,
                    ex, src)


# ── Cycles ────────────────────────────────────────────────────────────────────

def build_cycles(prepared: Prepared) -> list[Cycle]:
    """Per contract + instrument, fills in (event_ts, fill_key) order: a cycle runs from its
    first fill (an open, or the first stored fill when the history starts mid-position) to the
    close that leaves the position at 0."""
    by_instr: dict[tuple[Contract, str], list[BEvent]] = {}
    for e in prepared.fills:
        by_instr.setdefault((_contract(e), e.instrument or ""), []).append(e)  # type: ignore[arg-type]
    cycles: list[Cycle] = []
    for (contract, instr), evs in sorted(by_instr.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        cur: list[BEvent] = []
        for e in evs:
            cur.append(e)
            if e.event_type == "close" and not e.position_after:
                cycles.append(_cycle(contract, instr, cur, True, prepared))
                cur = []
        if cur:
            cycles.append(_cycle(contract, instr, cur, False, prepared))
    return cycles


def _cycle(contract: Contract, instr: str, evs: list[BEvent], closed: bool,
           prepared: Prepared) -> Cycle:
    closing = [e for e in evs if e.event_type in ("reduce", "close")]
    mismatch = any(_has_note(e, NOTE_POSITION_MISMATCH) for e in evs)
    known = (bool(closing) and all(e.realised_pnl is not None for e in closing)
             and not mismatch and not any(_has_note(e, NOTE_OPENING_UNKNOWN) for e in evs)
             and (contract, instr) not in prepared.tainted)
    realised = sum(e.realised_pnl for e in closing) if known else None  # type: ignore[misc]
    return Cycle(contract, instr, list(evs), closed, realised, mismatch)


# ── Group units (group-months) ────────────────────────────────────────────────

def build_units(prepared: Prepared, cycles: list[Cycle], pnl_rows: Sequence[BPnlRow],
                groups: Sequence[BGroupMeta], cal: TradingCalendar, today: date,
                s: BehaviourSettings) -> list[GroupUnit]:
    meta = {(g.underlying, g.expiry_month, g.group_id): g for g in groups}
    rows_by: dict[tuple[Contract, str], list[BPnlRow]] = {}
    for r in pnl_rows:
        c = _row_contract(r)
        if c is not None:
            rows_by.setdefault((c, r.group_id), []).append(r)
    keys: set[tuple[Contract, str]] = set()
    for e in prepared.fills:
        if e.group_id is not None:
            keys.add((_contract(e), e.group_id))  # type: ignore[arg-type]
    for k, rs in rows_by.items():
        if any(r.lot_count > 0 for r in rs):
            keys.add(k)
    expiry: dict[Contract, date] = {}
    for e in prepared.events:
        c = _contract(e)
        if c is not None and e.expiry_date is not None:
            expiry[c] = max(expiry.get(c, e.expiry_date), e.expiry_date)
    today_ym = f"{today.year:04d}-{today.month:02d}"
    units: list[GroupUnit] = []
    for contract, gid in sorted(keys, key=lambda k: (k[1], k[0][2], k[0][1], k[0][0])):
        rows = sorted(rows_by.get((contract, gid), []), key=lambda r: r.date)
        fills = [e for e in prepared.fills if e.group_id == gid and _contract(e) == contract]
        evs = sorted(fills + [e for e in prepared.rolls
                              if e.group_id == gid and _contract(e) == contract], key=_ekey)
        last: dict[str, BEvent] = {}
        for e in fills:
            last[e.instrument or ""] = e
        cexp = expiry.get(contract)
        close_kind, close_date = OPEN_UNIT, None
        if last and all(e.position_after == 0 for e in last.values()):
            close_kind, close_date = FLAT, max(e.event_date for e in last.values())
        elif cexp is not None and cexp < today:
            close_kind, close_date = EXPIRED, cexp
        elif cexp is None and today_ym > contract[2]:
            close_kind = EXPIRED                        # expired_date_unknown → P&L unknown
        pnl, pnl_date = _pnl_at_close(rows, close_kind, close_date, cal, s)
        upto = [r for r in rows if close_date is None or r.date <= close_date]
        dd, worst = drawdown([r.pnl_now for r in upto])
        pnl_days = len(upto) if upto else None
        tdays: Optional[int] = None
        if upto:
            end = close_date or upto[-1].date
            tdays = cal.between(upto[0].date, end)[0] + 1
        cov = (pnl_days / tdays) if pnl_days and tdays else None
        mine = [c for c in cycles if c.contract == contract and c.group_id == gid]
        known = [c.realised for c in mine if c.realised is not None]
        instr = set(last)
        unattr = any(e.group_id is None and _contract(e) == contract
                     and (e.instrument or "") in instr for e in prepared.fills)
        g = meta.get((contract[0], contract[1], gid))
        name = rows[-1].group_name if rows and rows[-1].group_name else (g.name if g else None)
        units.append(GroupUnit(
            contract, gid, name, _norm_view(g.view if g else None), rows, fills, evs,
            close_kind, close_date, pnl, pnl_date, dd, worst, pnl_days, tdays, cov,
            sum(known) if known else None, bool(mine) and len(known) == len(mine), unattr))
    return units


def _pnl_at_close(rows: list[BPnlRow], kind: str, close_date: Optional[date],
                  cal: TradingCalendar, s: BehaviourSettings
                  ) -> tuple[Optional[float], Optional[date]]:
    if close_date is None or kind == OPEN_UNIT:
        return None, None
    if kind == FLAT:
        r = next((r for r in rows if r.date >= close_date), None)
        return (r.pnl_now, r.date) if r else (None, None)
    for r in reversed(rows):
        if r.date > close_date:
            continue
        if r.date == close_date or cal.between(r.date, close_date)[0] <= \
                s.close_pnl_max_gap_trading_days:
            return r.pnl_now, r.date
        break
    return None, None


# ── Rolling ───────────────────────────────────────────────────────────────────

@dataclass
class _Roll:
    group_id: str
    leg: tuple[str, str]
    direction: str
    side: str
    spot_basis: str
    window_basis: str
    closed: Optional[float]
    new: Optional[float]
    new_reason: Optional[str]            # new_leg_open | new_leg_settled_no_fill | None


def _rolls(prepared: Prepared, cycles: list[Cycle], today: date,
           s: BehaviourSettings) -> list[_Roll]:
    cyc_of: dict[str, Cycle] = {}
    for c in cycles:
        for e in c.events:
            cyc_of[e.event_id] = c
    out: list[_Roll] = []
    for r in prepared.rolls:
        if r.group_id is None:
            continue
        shift = r.roll_strike_shift
        direction = ("not_applicable" if shift is None else
                     "up" if shift > 0 else "down" if shift < 0 else "same_strike")
        close = prepared.by_id.get(r.roll_close_event_id or "")
        opn = prepared.by_id.get(r.roll_open_event_id or "")
        if close is not None:
            side = roll_side(close.instrument_type, close.strike, close.spot,
                             s.roll_tested_band_pct)
            sb = close.spot_basis if close.spot is not None and close.spot_basis else UNKNOWN
        else:
            side, sb = UNKNOWN, UNKNOWN
        closed_val: Optional[float] = None
        if close is not None:
            cc = cyc_of.get(close.event_id)
            if cc is not None and cc.closed and cc.last.event_id == close.event_id:
                closed_val = cc.realised
        new_val, reason = None, None
        if opn is not None:
            oc = cyc_of.get(opn.event_id)
            if oc is not None and oc.first.event_id == opn.event_id:
                if oc.closed:
                    new_val = oc.realised
                elif opn.expiry_date is not None and opn.expiry_date < today:
                    reason = "new_leg_settled_no_fill"
                elif opn.expiry_date is not None:
                    reason = "new_leg_open"
        out.append(_Roll(r.group_id, (r.instrument_type or UNKNOWN, r.position_side or UNKNOWN),
                         direction, side, sb, r.roll_window_basis or UNKNOWN, closed_val,
                         new_val, reason))
    return out


def _count_by(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for k in items:
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


def rolling_stats(rolls: list[_Roll], gid: Optional[str], names: list[str],
                  s: BehaviourSettings) -> RollingStats:
    rs = [r for r in rolls if gid is None or r.group_id == gid]
    legs: dict[tuple[str, str], list[_Roll]] = {}
    for r in rs:
        legs.setdefault(r.leg, []).append(r)
    by_leg = [LegCount(t, sd, len(v), sum(x.direction == "up" for x in v),
                       sum(x.direction == "down" for x in v),
                       sum(x.direction == "same_strike" for x in v),
                       sum(x.direction == "not_applicable" for x in v))
              for (t, sd), v in sorted(legs.items())]

    def eff(r: _Roll) -> Optional[float]:
        return r.closed + r.new if r.closed is not None and r.new is not None else None

    block = RollingStats(
        group_id=gid, group_names=names, status=NO_HISTORY, count=0, needed=0,
        up=sum(r.direction == "up" for r in rs), down=sum(r.direction == "down" for r in rs),
        same_strike=sum(r.direction == "same_strike" for r in rs),
        not_applicable=sum(r.direction == "not_applicable" for r in rs),
        by_leg=by_leg,
        tested=sum(r.side == "tested" for r in rs),
        untested=sum(r.side == "untested" for r in rs),
        side_unknown=sum(r.side == UNKNOWN for r in rs),
        closed_leg_win=sum(r.closed is not None and r.closed > 0 for r in rs),
        closed_leg_loss=sum(r.closed is not None and r.closed < 0 for r in rs),
        closed_leg_realised=_stat_of(r.closed for r in rs),
        new_leg_realised=_stat_of(r.new for r in rs),
        roll_effect=_stat_of(eff(r) for r in rs),
        tested_effect=_stat_of(eff(r) for r in rs if r.side == "tested"),
        untested_effect=_stat_of(eff(r) for r in rs if r.side == "untested"),
        new_leg_open=sum(r.new_reason == "new_leg_open" for r in rs),
        new_leg_settled_no_fill=sum(r.new_reason == "new_leg_settled_no_fill" for r in rs),
        spot_basis_counts=_count_by(r.spot_basis for r in rs),
        window_basis_counts=_count_by(r.window_basis for r in rs),
    )
    return gate(block, len(rs), s.min_rolls)


# ── Exit timing ───────────────────────────────────────────────────────────────

def _exits(prepared: Prepared, cycles: list[Cycle], pnl_index: dict[tuple[Any, ...], float],
           today: date) -> list[ExitRec]:
    out: list[ExitRec] = []
    for c in cycles:
        gid = c.group_id
        if c.closed:
            last = c.last
            if last.event_id in prepared.member_ids:
                out.append(ExitRec(gid, "rolled", None, None, None, False))
                continue
            if c.mismatch:
                continue                      # position_mismatch: out of exits (counted)
            d, dte = last.event_date, last.dte
            kind = "fill_close"
        else:
            exp = c.last.expiry_date or c.first.expiry_date
            if exp is None:
                out.append(ExitRec(gid, "unknown_expiry", None, None, None, False))
                continue
            if not exp < today:
                continue                      # still open: not an exit
            d, dte, kind = exp, 0, "held_to_expiry"
        realised = c.realised if kind == "fill_close" else None
        gp = pnl_index.get((c.contract, gid, d)) if gid is not None else None
        out.append(ExitRec(gid, kind, dte, realised, gp, gid is not None and gp is None))
    return out


def exit_stats(recs: list[ExitRec], gid: Optional[str], names: list[str],
               s: BehaviourSettings) -> ExitStats:
    mine = [r for r in recs if gid is None or r.group_id == gid]
    exits = [r for r in mine if r.kind in ("fill_close", "held_to_expiry")]
    buckets = []
    for label, lo, hi in _buckets(s.exit_dte_buckets):
        inb = [r for r in exits if r.dte is not None and r.dte >= lo and (hi is None or r.dte <= hi)]
        buckets.append(DteBucket(label, lo, hi, len(inb), _stat_of(r.realised for r in inb)))
    eligible = [r for r in exits
                if r.dte is not None and r.dte >= s.early_exit_min_dte and r.realised is not None]
    early_n = sum(r.realised > 0 for r in eligible)  # type: ignore[operator]
    held = sum(r.kind == "held_to_expiry" for r in exits)
    expiry_day = sum(r.kind == "fill_close" and r.dte == 0 for r in exits)
    block = ExitStats(
        group_id=gid, group_names=names, status=NO_HISTORY, count=0, needed=0,
        fill_close=sum(r.kind == "fill_close" for r in exits), held_to_expiry=held,
        rolled_closes_excluded=sum(r.kind == "rolled" for r in mine),
        exit_unknown_expiry=sum(r.kind == "unknown_expiry" for r in mine),
        dte=_num_stat(r.dte for r in exits if r.dte is not None),
        dte_buckets=buckets,
        realised=_stat_of(r.realised for r in exits),
        group_pnl_at_exit=_stat_of(r.group_pnl for r in exits),
        group_pnl_missing=sum(r.group_pnl_missing for r in exits),
        early_profit_taking=EarlyProfit(len(eligible), early_n, _share(early_n, len(eligible))),
        expiry_day_close_count=expiry_day,
        hold_to_expiry_count=held + expiry_day,
        hold_to_expiry_share=_share(held + expiry_day, len(exits)),
    )
    return gate(block, len(exits), s.min_exits)


# ── Loss response ─────────────────────────────────────────────────────────────

def _red(pnl: float, s: BehaviourSettings) -> bool:
    return pnl < -s.loss_trigger_pnl


def _net_before(fills: list[BEvent], e: BEvent, inclusive: bool = False) -> tuple[float, bool]:
    """(net direction, all flat) of the group's instruments at their last fill before ``e``
    (or up to and including it). Net = Σ sign × |position| / lot_size (units without one)."""
    last: dict[str, BEvent] = {}
    for f in fills:
        if _ekey(f) > _ekey(e) or (_ekey(f) == _ekey(e) and not inclusive):
            break
        last[f.instrument or ""] = f
    net, flat = 0.0, True
    for f in last.values():
        pa = f.position_after or 0
        if pa == 0:
            continue
        flat = False
        sg = direction_sign(f.instrument_type, "long" if pa > 0 else "short")
        if sg is not None:
            net += sg * abs(pa) / (f.lot_size or 1)
    return net, flat


def classify_window(e: BEvent, unit: GroupUnit) -> str:
    """Response class of one event in a loss window."""
    if e.event_type == "roll":
        return "roll"
    if e.event_type in ("reduce", "close"):
        return "cut"
    net, _flat = _net_before(unit.fills, e)
    sg = direction_sign(e.instrument_type, e.position_side) or 0
    return "hedge" if sg * net < 0 else "add"


def loss_episodes(units: list[GroupUnit], prepared: Prepared, cal: TradingCalendar,
                  today: date, s: BehaviourSettings) -> list[Episode]:
    out: list[Episode] = []
    for u in units:
        rows = u.rows
        c_date = u.close_date if u.close_kind in (FLAT, EXPIRED) else None
        acts = [e for e in u.events if e.event_id not in prepared.member_ids]
        i = 0
        while i < len(rows):
            r = rows[i]
            if c_date is not None and r.date >= c_date:
                break                             # no new episode on / after the close
            if not _red(r.pnl_now, s):
                i += 1
                continue
            if i == 0:
                kind = "started_red"
            elif rows[i - 1].date == cal.prev_day(r.date):
                kind = "exact"
            else:
                kind = "gap_before_trigger"
            j = next((k for k in range(i + 1, len(rows)) if rows[k].pnl_now >= 0), None)
            rec = rows[j] if j is not None else None
            if c_date is not None and (rec is None or c_date <= rec.date):
                end_kind = "closed" if u.close_kind == FLAT else "expired"
                end_date, outcome = c_date, u.pnl_at_close
            elif rec is not None:
                end_kind, end_date, outcome = "recovered", rec.date, rec.pnl_now
            else:
                end_kind, end_date, outcome = "open", None, None
            ep = Episode(u.group_id, kind, None, end_kind, outcome,
                         outcome - r.pnl_now if outcome is not None else None, [], False, 0)
            if kind == "exact":
                _classify(ep, u, acts, r.date, end_date, cal, today, s)
            out.append(ep)
            if end_kind != "recovered":
                break
            i = j  # type: ignore[assignment]
    return out


def _classify(ep: Episode, u: GroupUnit, acts: list[BEvent], d_red: date,
              end_date: Optional[date], cal: TradingCalendar, today: date,
              s: BehaviourSettings) -> None:
    nominal = add_trading_days(cal, d_red, s.loss_response_window_trading_days)
    cap = min(nominal, today) if end_date is None else min(nominal, end_date, today)
    days = _trading_days_upto(cal, d_red, cap)
    in_win = [e for e in acts if d_red < e.event_date <= cap]
    ep.same_day = sum(1 for e in acts if e.event_date == d_red)
    if in_win:
        ep.actions = [classify_window(e, u) for e in in_win]
        ep.cls = ep.actions[0]
        if ep.cls == "cut":
            ep.cut_full = _net_before(u.fills, in_win[0], inclusive=True)[1]
        return
    done = nominal <= today or (end_date is not None and end_date <= today)
    have = {r.date for r in u.rows}
    if not done:
        ep.cls = "pending"
    elif any(d not in have for d in days):
        ep.cls = "window_gap"
    else:
        ep.cls = "hold"


def loss_stats(eps: list[Episode], gid: Optional[str], names: list[str],
               s: BehaviourSettings) -> LossStats:
    mine = [e for e in eps if gid is None or e.group_id == gid]
    classified = [e for e in mine if e.cls in ACTIONS]
    n = len(classified)
    by_action = []
    for a in ACTIONS:
        xs = [e for e in classified if e.cls == a]
        by_action.append(ActionStat(
            a, len(xs), _r4(len(xs) / n) if n else None,
            sum(e.end_kind == "recovered" for e in xs),
            _stat_of(e.outcome for e in xs), _stat_of(e.change for e in xs)))
    all_acts = {a: 0 for a in ACTIONS if a != "hold"}
    for e in classified:
        for a in e.actions:
            all_acts[a] += 1
    block = LossStats(
        group_id=gid, group_names=names, status=NO_HISTORY, count=0, needed=0,
        episodes_total=len(mine), by_action=by_action, actions_all=all_acts,
        cut_full=sum(e.cls == "cut" and e.cut_full for e in classified),
        unknown=LossUnknown(
            sum(e.kind == "gap_before_trigger" for e in mine),
            sum(e.cls == "window_gap" for e in mine),
            sum(e.kind == "started_red" for e in mine)),
        pending=sum(e.cls == "pending" for e in mine),
        ongoing=sum(e.end_kind == "open" for e in classified),
        end_kinds=EndKinds(*(sum(e.end_kind == k for e in classified)
                             for k in ("recovered", "closed", "expired", "open"))),
        same_day_events=sum(e.same_day for e in classified),
    )
    return gate(block, n, s.min_loss_episodes)


# ── Group outcome ─────────────────────────────────────────────────────────────

def outcome_stats(units: list[GroupUnit], key_kind: str, key: Optional[str],
                  names: list[str], s: BehaviourSettings) -> OutcomeStats:
    closed = [u for u in units if u.close_kind != OPEN_UNIT]
    known = [u.pnl_at_close for u in closed if u.pnl_at_close is not None]
    covs = [u.coverage for u in closed if u.coverage is not None]
    wins = sum(v > 0 for v in known)
    losses = sum(v < 0 for v in known)
    even = sum(v == 0 for v in known)
    block = OutcomeStats(
        key_kind=key_kind, key=key, group_names=names, status=NO_HISTORY, count=0, needed=0,
        closed_total=len(closed), open_groups=sum(u.close_kind == OPEN_UNIT for u in units),
        unknown_pnl=len(closed) - len(known),
        has_unattributed_fills=sum(u.has_unattributed for u in units),
        wins=wins, losses=losses, breakeven=even, win_rate=_share(wins, len(known)),
        pnl_at_close=pnl_stat(known, len(closed) - len(known)),
        max_drawdown=_stat_of(u.max_drawdown for u in closed),
        worst_pnl=_stat_of(u.worst_pnl for u in closed),
        close_kinds=CloseKinds(sum(u.close_kind == FLAT for u in closed),
                               sum(u.close_kind == EXPIRED for u in closed)),
        mean_coverage=_r4(statistics.fmean(covs)) if covs else None,
    )
    return gate(block, len(known), s.min_closed_groups)


def _unit_out(u: GroupUnit) -> GroupUnitOut:
    und, month, ym = u.contract
    return GroupUnitOut(
        und=und, month=month, ym=ym, group_id=u.group_id, group_name=u.name, view=u.view,
        close_kind=u.close_kind, close_date=_iso(u.close_date), pnl_at_close=_r2(u.pnl_at_close),
        pnl_at_close_date=_iso(u.pnl_at_close_date), max_drawdown=_r2(u.max_drawdown),
        worst_pnl=_r2(u.worst_pnl), pnl_days=u.pnl_days, trading_days=u.trading_days,
        realised_fifo=_r2(u.realised_fifo), realised_complete=u.realised_complete)


# ── Entry point ───────────────────────────────────────────────────────────────

def build_behaviour(inp: BehaviourInput) -> BehaviourResult:
    s = inp.settings
    cal = TradingCalendar(inp.cached_dates)
    prepared = prepare(inp.events, inp)
    rows = sorted((r for r in inp.pnl_rows if _in_scope_row(r, inp)),
                  key=lambda r: (r.date, r.expiry_month, r.group_id))
    groups = [g for g in inp.groups
              if g.underlying == inp.und and (not inp.month or g.expiry_month == inp.month)]
    cycles = build_cycles(prepared)
    units = build_units(prepared, cycles, rows, groups, cal, inp.today, s)

    pnl_index: dict[tuple[Any, ...], float] = {}
    for r in rows:
        c = _row_contract(r)
        if c is not None:
            pnl_index[(c, r.group_id, r.date)] = r.pnl_now

    # group ids and the names each one had in scope (renames keep the id)
    names: dict[str, set[str]] = {}
    for e in prepared.events:
        if e.group_id is not None:
            names.setdefault(e.group_id, set())
    for r in rows:
        names.setdefault(r.group_id, set())
        if r.group_name:
            names[r.group_id].add(r.group_name)
    for g in groups:
        if g.group_id in names and g.name:
            names[g.group_id].add(g.name)
    gids = sorted(names) if not inp.group else [inp.group]

    def nm(gid: str) -> list[str]:
        return sorted(names.get(gid, set()))

    rolls = _rolls(prepared, cycles, inp.today, s)
    exits = _exits(prepared, cycles, pnl_index, inp.today)
    eps = loss_episodes(units, prepared, cal, inp.today, s)

    outcome_overall = outcome_stats(units, "overall", None, [], s)
    outcome_by_group = [outcome_stats([u for u in units if u.group_id == g], "group_id", g,
                                      nm(g), s) for g in gids]
    views = sorted({u.view for u in units})
    outcome_by_view = [
        outcome_stats([u for u in units if u.view == v], "view", v,
                      sorted({n for u in units if u.view == v for n in nm(u.group_id)}), s)
        for v in views]
    listed_units = [u for u in units if u.close_kind != OPEN_UNIT
                    and (not inp.group or u.group_id == inp.group)]
    ok_groups = {b.key for b in outcome_by_group if b.status == OK}
    shown = ([u for u in listed_units if u.group_id in ok_groups]
             if outcome_overall.status == OK else [])

    last_dates = [d for d in (prepared.events[-1].event_date if prepared.events else None,
                              rows[-1].date if rows else None) if d is not None]
    cached = sorted(inp.cached_dates)
    cal_basis = (BASIS_CACHE if cached and (not last_dates or cached[-1] >= max(last_dates))
                 else BASIS_WEEKDAY)
    src = prepared.source
    return BehaviourResult(
        und=inp.und, month=inp.month, ym=inp.ym, group=inp.group, today=inp.today.isoformat(),
        source=SourceInfo(
            event_count=src["event_count"], fill_event_count=src["fill_event_count"],
            roll_count=src["roll_count"], first_event_date=src["first_event_date"],
            last_event_date=src["last_event_date"], event_sources=src["event_sources"],
            pnl_history_rows=len(rows),
            pnl_history_first_date=_iso(rows[0].date) if rows else None,
            pnl_history_last_date=_iso(rows[-1].date) if rows else None,
            calendar_basis=cal_basis),
        thresholds=Thresholds(
            s.min_rolls, s.min_exits, s.min_loss_episodes, s.min_closed_groups,
            s.roll_tested_band_pct, list(s.exit_dte_buckets), s.early_exit_min_dte,
            s.loss_trigger_pnl, s.loss_response_window_trading_days,
            s.close_pnl_max_gap_trading_days, s.roll_window_trading_days),
        excluded=prepared.excluded,
        basis=list(BASIS_CODES),
        rolling=RollingBlock(rolling_stats(rolls, None, [], s),
                             [rolling_stats(rolls, g, nm(g), s) for g in gids]),
        exit_timing=ExitBlock(
            exit_stats(exits, None, [], s), [exit_stats(exits, g, nm(g), s) for g in gids],
            sum(1 for r in exits if r.group_id is None
                and r.kind in ("fill_close", "held_to_expiry"))),
        loss_response=LossBlock(loss_stats(eps, None, [], s),
                                [loss_stats(eps, g, nm(g), s) for g in gids]),
        group_outcome=OutcomeBlock(
            outcome_overall, outcome_by_group, outcome_by_view,
            [_unit_out(u) for u in shown], len(listed_units) - len(shown)),
    )


__all__ = [
    "ACTIONS", "BASIS_CODES", "LIMITATION_CODES", "MONTHS", "BEvent", "BPnlRow", "BGroupMeta",
    "BehaviourSettings", "BehaviourInput", "BehaviourResult", "build_behaviour",
    "add_trading_days", "direction_sign", "roll_side", "dte_bucket", "drawdown", "pnl_stat",
    "gate", "status_of",
]
