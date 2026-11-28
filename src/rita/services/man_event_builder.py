"""F47 Phase 1 — pure helpers for the Manoeuvre event history (no I/O, no settings, no clock).

Used by ``man_event_service`` (writes) and testable with plain in-memory inputs:

* ``fill_key`` — the idempotency key of a fill: ``YYYY-MM-DD|TRADINGSYMBOL|trade_id``.
* ``classify`` / ``split_flip`` — event type from the signed position before / after a fill
  (b=0,a≠0 open; b≠0,a=0 close; same sign larger add / smaller reduce; sign flip = close + open).
* ``walk_fills`` / ``fifo_realised`` — the running position of one instrument and FIFO realised
  P&L on ACTUAL fill prices, GROSS of charges (review A1). An anchor row resets the running
  position to Kite's ``overnight_quantity``; its cost is known only when the stored fills already
  reach the same position, otherwise the carried units have unknown cost and closing them gives
  ``None`` (never estimated).
* ``TradingCalendar`` / ``trading_days_between`` — NSE trading days from the ``market_data_cache``
  dates; any span after the last cached date (or nothing cached) counts Mon–Fri only and is
  labelled ``weekday_fallback``.
* ``pair_rolls`` — close + replacing open (same group, type, side; other instrument; within the
  window), one-to-one greedy, nearest in time first, ties by fill_key.
* ``resolve_group`` — inherited → closed_leg → current assignment (assigned / partial / split) →
  pool. ``split`` never guesses: group NULL + candidates.
* ``derive_und`` — the underlying of a page lot key.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Optional, Sequence

from rita.services.fno_symbol_parser import parse_symbol

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
FLIP_SUFFIX = "#flip"

OPEN, ADD, REDUCE, CLOSE, ROLL = "open", "add", "reduce", "close", "roll"
PAGE_ACTIONS = ("assign", "unassign", "remove")

BASIS_CACHE = "market_data_cache"
BASIS_WEEKDAY = "weekday_fallback"

_NOTES_MAX = 300


# ── Small helpers ─────────────────────────────────────────────────────────────

def num(x: Any) -> Optional[float]:
    """Finite float or None."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def to_int(x: Any) -> Optional[int]:
    v = num(x)
    return int(v) if v is not None else None


def parse_ts(x: Any) -> Optional[datetime]:
    """Kite / Console timestamp → naive datetime (IST wall clock), or None."""
    if isinstance(x, datetime):
        return x.replace(tzinfo=None)
    if isinstance(x, str) and len(x) >= 10:
        try:
            return datetime.fromisoformat(x.strip().replace("T", " ")[:19]).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def parse_day(x: Any) -> Optional[date]:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    if isinstance(x, str) and len(x) >= 10:
        try:
            return date.fromisoformat(x[:10])
        except ValueError:
            return None
    return None


def tile_month(ym: Optional[str]) -> Optional[str]:
    """``YYYY-MM`` → the Manoeuvre month tile key (``JAN``..``DEC``)."""
    if not ym or len(ym) < 7:
        return None
    try:
        m = int(ym[5:7])
    except ValueError:
        return None
    return MONTHS[m - 1] if 1 <= m <= 12 else None


def live_ym(month: str, today: date) -> Optional[str]:
    """``YYYY-MM`` of the contract a Manoeuvre month tile shows today (code review C1): a month
    earlier than today's month is next year; the current month stays this year even after its
    expiry (same rule as the F46 live view). None for an unknown month key."""
    key = (month or "").strip().upper()
    if key not in MONTHS:
        return None
    m = MONTHS.index(key) + 1
    year = today.year + 1 if m < today.month else today.year
    return f"{year:04d}-{m:02d}"


def is_live_contract(expiry_ym: Optional[str], month: str, today: date) -> bool:
    """True when a fill's contract (``expiry_ym``) is the one the tile shows today. Unknown
    expiry → False (never attached to the live tile)."""
    return bool(expiry_ym) and expiry_ym == live_ym(month, today)


def remove_note(notes: Optional[str], tag: str) -> Optional[str]:
    parts = [p for p in (notes or "").split(",") if p and p != tag]
    return ",".join(parts) or None


def dte(expiry: Optional[date], on: date) -> Optional[int]:
    """Calendar days to expiry, clamped at 0 (0 on expiry day); None without an expiry date."""
    return max(0, (expiry - on).days) if expiry else None


def add_note(notes: Optional[str], tag: str) -> str:
    parts = [p for p in (notes or "").split(",") if p]
    if tag not in parts:
        parts.append(tag)
    return ",".join(parts)[:_NOTES_MAX]


def fill_key(event_date: date, symbol: str, trade_id: Any) -> str:
    return f"{event_date:%Y-%m-%d}|{(symbol or '').strip().upper()}|{trade_id}"


def side_of(q: int) -> Optional[str]:
    return "long" if q > 0 else "short" if q < 0 else None


# ── Event type ────────────────────────────────────────────────────────────────

def classify(before: int, after: int) -> Optional[str]:
    """open / close / add / reduce, ``flip`` on a sign change, None when nothing changed."""
    if before == after:
        return None
    if before == 0:
        return OPEN
    if after == 0:
        return CLOSE
    if before * after < 0:
        return "flip"
    return ADD if abs(after) > abs(before) else REDUCE


@dataclass(frozen=True)
class Segment:
    event_type: str
    qty_units: int
    position_before: int
    position_after: int
    position_side: Optional[str]
    flip_open: bool = False          # the open half of a sign flip (fill_key + "#flip")


def split_flip(before: int, after: int) -> list[Segment]:
    """One segment per event; a sign flip becomes close (|b|) + open (|a|)."""
    kind = classify(before, after)
    if kind is None:
        return []
    if kind == "flip":
        return [Segment(CLOSE, abs(before), before, 0, side_of(before)),
                Segment(OPEN, abs(after), 0, after, side_of(after), flip_open=True)]
    side = side_of(before) if kind in (CLOSE, REDUCE) else side_of(after)
    return [Segment(kind, abs(after - before), before, after, side)]


# ── Running position + FIFO realised P&L ──────────────────────────────────────

@dataclass(frozen=True)
class FillIn:
    signed_qty: int                     # BUY +, SELL −
    price: Optional[float]
    anchor_before: Optional[int] = None  # Kite overnight_quantity on the day's first fill
    # Code review C3: the stored history may start mid-position (first stored fill of the
    # instrument, no anchor, on or before the first imported Console day) → its cycle's cost and
    # direction are unknown.
    history_start_unknown: bool = False


def _consume(queue: list[list[Any]], units: int, exit_price: Optional[float]) -> Optional[float]:
    """Match ``units`` against the FIFO queue of open lots; gross P&L or None if any cost is
    unknown (or more units close than are known open)."""
    pnl = 0.0
    known = exit_price is not None
    left = units
    while left > 0 and queue:
        lot = queue[0]
        take = min(left, abs(lot[0]))
        sign = 1 if lot[0] > 0 else -1
        if lot[1] is None or not known:
            known = False
        else:
            pnl += take * (exit_price - lot[1]) * sign  # type: ignore[operator]
        lot[0] -= take * sign
        if lot[0] == 0:
            queue.pop(0)
        left -= take
    if left > 0:
        known = False
    return round(pnl, 2) if known else None


def walk_fills(fills: Sequence[FillIn]) -> list[list[tuple[Segment, Optional[float]]]]:
    """Per fill: its segments, each with its realised P&L (None for open/add or unknown cost)."""
    return walk_fills_flagged(fills)[0]


def walk_fills_flagged(
    fills: Sequence[FillIn],
) -> tuple[list[list[tuple[Segment, Optional[float]]]], list[bool]]:
    """``walk_fills`` plus one ``opening_unknown`` flag per fill (code review C3).

    A fill is flagged — and every realised P&L of its cycle is None, never estimated — when
      * its cycle starts at a fill with ``history_start_unknown`` (the stored history may begin
        mid-position, so a "close" could look like an "open"), or
      * a later anchor (Kite ``overnight_quantity``) disagrees with the running position: the
        fills since the position was last flat were sequenced on a wrong starting position.
    A cycle ends when the running position returns to 0.
    """
    running = 0
    queue: list[list[Any]] = []          # [signed units, price | None]
    out: list[list[tuple[Segment, Optional[float]]]] = []
    flags: list[bool] = []
    cycle: list[int] = []                # fill indexes since the position was last flat
    unknown = False
    for i, f in enumerate(fills):
        if f.anchor_before is not None and f.anchor_before != running:
            for j in cycle:              # sequenced on a wrong start → no trustworthy cost
                flags[j] = True
                out[j] = [(s, None) for s, _r in out[j]]
            cycle = []
            unknown = False
            running = f.anchor_before
            queue = [[running, None]] if running else []
        if running == 0 and f.history_start_unknown:
            unknown = True
        after = running + f.signed_qty
        res: list[tuple[Segment, Optional[float]]] = []
        for seg in split_flip(running, after):
            if seg.event_type in (OPEN, ADD):
                queue.append([seg.position_after - seg.position_before, f.price])
                res.append((seg, None))
            else:
                realised = _consume(queue, seg.qty_units, f.price)
                res.append((seg, None if unknown else realised))
        out.append(res)
        flags.append(unknown)
        cycle.append(i)
        running = after
        if running == 0:
            cycle = []
            unknown = False
    return out, flags


def fifo_realised(fills: Sequence[FillIn]) -> list[Optional[float]]:
    """Realised P&L per fill (sum of its closing segments); None for a pure open/add or when any
    matched cost is unknown."""
    out: list[Optional[float]] = []
    for segs in walk_fills(fills):
        closing = [r for s, r in segs if s.event_type in (REDUCE, CLOSE)]
        if not closing or any(r is None for r in closing):
            out.append(None)
        else:
            out.append(round(sum(closing), 2))  # type: ignore[arg-type]
    return out


# ── Trading-day calendar ──────────────────────────────────────────────────────

def _weekdays(lo: date, hi: date) -> int:
    """Mon–Fri days d with lo < d <= hi."""
    n, d = 0, lo + timedelta(days=1)
    while d <= hi:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


class TradingCalendar:
    """NSE trading days = the ``market_data_cache`` dates of the underlying (holidays are absent
    there); after the last cached date, Mon–Fri only."""

    def __init__(self, cached_dates: Iterable[date]) -> None:
        self._dates = sorted(set(cached_dates))

    def between(self, d1: date, d2: date) -> tuple[int, str]:
        """Trading days in (min, max]; same day = 0. Returns (days, basis)."""
        lo, hi = (d1, d2) if d1 <= d2 else (d2, d1)
        if not self._dates:
            return _weekdays(lo, hi), BASIS_WEEKDAY
        last = self._dates[-1]
        n = 0
        top = min(hi, last)
        if top > lo:
            n = bisect.bisect_right(self._dates, top) - bisect.bisect_right(self._dates, lo)
        if hi > last:
            return n + _weekdays(max(lo, last), hi), BASIS_WEEKDAY
        return n, BASIS_CACHE

    def prev_day(self, d: date) -> date:
        """The trading day before ``d``.

        Same rule as ``between`` / ``next_day`` (review R2-A1): the cache is trusted only where
        it covers the span — when the last cached date reaches the previous weekday of ``d``,
        the answer is the latest cached date before ``d`` (holidays skipped); after the last
        cached date (stale or empty cache) it is the previous weekday."""
        pd = d - timedelta(days=1)
        while pd.weekday() >= 5:
            pd -= timedelta(days=1)
        if self._dates and self._dates[-1] >= pd:
            i = bisect.bisect_left(self._dates, d)
            if i > 0:
                return self._dates[i - 1]
        return pd

    def next_day(self, d: date) -> date:
        """The next trading day after ``d``."""
        i = bisect.bisect_right(self._dates, d)
        if i < len(self._dates):
            return self._dates[i]
        nd = d + timedelta(days=1)
        while nd.weekday() >= 5:
            nd += timedelta(days=1)
        return nd


def trading_days_between(d1: date, d2: date, cached_dates: Iterable[date]) -> tuple[int, str]:
    return TradingCalendar(cached_dates).between(d1, d2)


# ── Rolls ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RollPair:
    close: Any
    open: Any
    trading_days: int
    basis: str


def roll_compatible(c: Any, o: Any) -> bool:
    return (
        c.event_type == CLOSE and o.event_type == OPEN
        and bool(c.group_id) and c.group_id == o.group_id
        and c.underlying == o.underlying and c.expiry_month == o.expiry_month
        and c.instrument_type == o.instrument_type and c.position_side == o.position_side
        and c.instrument != o.instrument
    )


def pair_rolls(
    events: Sequence[Any],
    td_between: Callable[[date, date], tuple[int, str]],
    window: int,
) -> list[RollPair]:
    """Pair closes with replacing opens (events not yet in a roll). The open may come first."""
    closes = [e for e in events if e.event_type == CLOSE and e.group_id and not e.roll_id]
    opens = [e for e in events if e.event_type == OPEN and e.group_id and not e.roll_id]
    cands: list[tuple[float, str, str, Any, Any, int, str]] = []
    for c in closes:
        for o in opens:
            if not roll_compatible(c, o):
                continue
            days, basis = td_between(c.event_date, o.event_date)
            if days > window:
                continue
            gap = abs((o.event_ts - c.event_ts).total_seconds())
            cands.append((gap, c.fill_key, o.fill_key, c, o, days, basis))
    cands.sort(key=lambda t: (t[0], t[1], t[2]))
    used: set[str] = set()
    out: list[RollPair] = []
    for _gap, _ck, _ok, c, o, days, basis in cands:
        if c.event_id in used or o.event_id in used:
            continue
        used.update((c.event_id, o.event_id))
        out.append(RollPair(c, o, days, basis))
    return out


def roll_fill_key(close_key: str, open_key: str) -> str:
    return f"roll|{close_key}|{open_key}"


# ── Group resolution ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class GroupResolution:
    group_id: Optional[str]
    basis: str
    candidates: Optional[list[str]] = None


def resolve_group(
    event_type: str,
    full: str,
    *,
    inherited: Sequence[Optional[str]] = (),
    closed_leg_groups: Sequence[Optional[str]] = (),
    assign: Optional[dict[str, Any]] = None,
    lots_in_position: Optional[int] = None,
) -> GroupResolution:
    """First match wins: inherited → closed_leg → current assignment → pool."""
    if event_type in (ADD, REDUCE, CLOSE) and inherited:
        distinct = set(inherited)
        if len(distinct) == 1 and None not in distinct:
            return GroupResolution(next(iter(distinct)), "inherited")
    if event_type in (REDUCE, CLOSE) and closed_leg_groups:
        distinct = set(closed_leg_groups)
        named = sorted(g for g in distinct if g)
        if len(named) == 1 and len(distinct) == 1:
            return GroupResolution(named[0], "closed_leg")
        if len(named) >= 2:
            return GroupResolution(None, "split", named)
    prefix = f"{full}_L"
    vals = [str(v) for k, v in (assign or {}).items()
            if isinstance(k, str) and k.startswith(prefix) and k[len(prefix):].isdigit() and v]
    groups = sorted(set(vals))
    if len(groups) >= 2:
        return GroupResolution(None, "split", groups)
    if len(groups) == 1:
        if lots_in_position and len(vals) < lots_in_position:
            return GroupResolution(groups[0], "partial")
        return GroupResolution(groups[0], "assigned")
    return GroupResolution(None, "pool")


# ── Page action underlying ────────────────────────────────────────────────────

def derive_und(lot_key: Optional[str], explicit: Optional[str], supported: Iterable[str]) -> Optional[str]:
    """Explicit supported und → first space token of lot_key → parse_symbol(lot_key minus _L<n>)
    → None."""
    sup = {s.upper() for s in supported}
    if explicit and explicit.strip().upper() in sup:
        return explicit.strip().upper()
    lk = (lot_key or "").strip()
    if not lk:
        return None
    tok = lk.split(" ", 1)[0].upper()
    if tok in sup:
        return tok
    base = lk.rsplit("_L", 1)[0] if "_L" in lk else lk
    info = parse_symbol(base)
    return info.underlying if info.underlying in sup else None
