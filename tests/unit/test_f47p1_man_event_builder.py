"""Unit tests — F47 Phase 1: pure Manoeuvre event helpers (``man_event_builder``).

No DB, no network, no settings: classify + flip, fill_key, FIFO realised P&L, trading days
(market_data_cache dates with a holiday gap, weekday fallback), roll pairing, group resolution
and the page-action underlying.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from rita.services import man_event_builder as b

SUPPORTED = ("NIFTY", "BANKNIFTY")


# ── classify / split_flip ──────────────────────────────────────────────────────

@pytest.mark.parametrize("before, after, kind", [
    (0, 75, "open"), (0, -75, "open"), (75, 0, "close"), (-150, 0, "close"),
    (75, 150, "add"), (-75, -150, "add"), (150, 75, "reduce"), (-150, -75, "reduce"),
    (75, -75, "flip"), (-75, 150, "flip"), (75, 75, None),
])
def test_classify(before, after, kind):
    assert b.classify(before, after) == kind


def test_split_flip_gives_close_then_open():
    close, open_ = b.split_flip(75, -150)
    assert (close.event_type, close.qty_units, close.position_before, close.position_after,
            close.position_side, close.flip_open) == ("close", 75, 75, 0, "long", False)
    assert (open_.event_type, open_.qty_units, open_.position_before, open_.position_after,
            open_.position_side, open_.flip_open) == ("open", 150, 0, -150, "short", True)


def test_split_flip_sides_follow_the_rule():
    (red,) = b.split_flip(-150, -75)
    assert red.event_type == "reduce" and red.position_side == "short" and red.qty_units == 75
    (add,) = b.split_flip(75, 150)
    assert add.event_type == "add" and add.position_side == "long"
    assert b.split_flip(10, 10) == []


def test_fill_key_is_stable_and_upper_case():
    k = b.fill_key(date(2027, 1, 5), " nifty27jan26000ce ", "123")
    assert k == "2027-01-05|NIFTY27JAN26000CE|123"
    assert b.fill_key(date(2027, 1, 5), "NIFTY27JAN26000CE", 123) == k


# ── FIFO realised P&L (gross, actual fill prices) ──────────────────────────────

def test_fifo_short_round_trip():
    fills = [b.FillIn(-75, 100.0), b.FillIn(75, 60.0)]
    assert b.fifo_realised(fills) == [None, 3000.0]


def test_fifo_partial_closes_match_oldest_first():
    fills = [b.FillIn(75, 100.0), b.FillIn(75, 120.0), b.FillIn(-100, 130.0), b.FillIn(-50, 110.0)]
    # 75 @100 + 25 @120 closed at 130 → 2250 + 250; then 50 @120 closed at 110 → −500
    assert b.fifo_realised(fills) == [None, None, 2500.0, -500.0]


def test_fifo_anchor_without_stored_cost_is_none():
    fills = [b.FillIn(75, 60.0, anchor_before=-75)]       # carried short, no opening fill stored
    assert b.fifo_realised(fills) == [None]
    (segs,) = b.walk_fills(fills)
    assert segs[0][0].event_type == "close" and segs[0][1] is None


def test_fifo_anchor_matching_running_keeps_cost():
    fills = [b.FillIn(-75, 120.0), b.FillIn(75, 60.0, anchor_before=-75)]
    assert b.fifo_realised(fills) == [None, 4500.0]


def test_walk_fills_flip_realises_only_the_closed_half():
    (_, flip) = b.walk_fills([b.FillIn(75, 100.0), b.FillIn(-150, 110.0)])
    (close, r_close), (open_, r_open) = flip
    assert close.event_type == "close" and r_close == 750.0
    assert open_.event_type == "open" and open_.flip_open and r_open is None


# ── Trading days ──────────────────────────────────────────────────────────────

def _weekdays(start: date, n: int, skip: tuple[date, ...] = ()) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5 and d not in skip:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_trading_days_from_cache_skip_a_holiday():
    holiday = date(2027, 1, 26)                          # Republic Day, absent from the cache
    cached = _weekdays(date(2027, 1, 18), 15, skip=(holiday,))
    cal = b.TradingCalendar(cached)
    assert cal.between(date(2027, 1, 25), date(2027, 1, 27)) == (1, b.BASIS_CACHE)
    assert cal.between(date(2027, 1, 27), date(2027, 1, 25)) == (1, b.BASIS_CACHE)
    assert cal.between(date(2027, 1, 25), date(2027, 1, 25)) == (0, b.BASIS_CACHE)
    assert cal.next_day(date(2027, 1, 25)) == date(2027, 1, 27)


def test_trading_days_weekday_fallback_after_last_cached_date():
    cal = b.TradingCalendar([date(2027, 1, 4), date(2027, 1, 5)])
    days, basis = cal.between(date(2027, 1, 4), date(2027, 1, 11))   # Tue..Mon after the cache
    assert basis == b.BASIS_WEEKDAY and days == 5
    assert b.trading_days_between(date(2027, 1, 8), date(2027, 1, 11), []) == (1, b.BASIS_WEEKDAY)
    assert b.TradingCalendar([]).next_day(date(2027, 1, 8)) == date(2027, 1, 11)


# ── Rolls ─────────────────────────────────────────────────────────────────────

_T0 = datetime(2027, 1, 4, 10, 0)


def _ev(eid, etype, instr, day_offset, *, group="spread", itype="CE", side="short", strike=26000.0,
        minutes=0):
    ts = _T0 + timedelta(days=day_offset, minutes=minutes)
    return SimpleNamespace(event_id=eid, event_type=etype, instrument=instr, group_id=group,
                           instrument_type=itype, position_side=side, underlying="NIFTY",
                           expiry_month="JAN", event_ts=ts, event_date=ts.date(),
                           fill_key=f"{ts.date()}|{instr}|{eid}", roll_id=None, strike=strike)


def _wd(d1, d2):
    return b.trading_days_between(d1, d2, [])


def test_roll_within_window_pairs_close_and_open():
    c = _ev("c", "close", "A", 0)
    o = _ev("o", "open", "B", 0, minutes=5)
    (p,) = b.pair_rolls([c, o], _wd, 5)
    assert (p.close.event_id, p.open.event_id, p.trading_days) == ("c", "o", 0)


def test_roll_window_5_vs_6_trading_days():
    c = _ev("c", "close", "A", 0)                          # Mon 4 Jan
    o5 = _ev("o", "open", "B", 7)                          # Mon 11 Jan = 5 weekdays later
    o6 = _ev("o", "open", "B", 8)                          # Tue 12 Jan = 6
    assert len(b.pair_rolls([c, o5], _wd, 5)) == 1
    assert b.pair_rolls([c, o6], _wd, 5) == []


def test_roll_open_may_precede_close():
    o = _ev("o", "open", "B", 0)
    c = _ev("c", "close", "A", 1)
    (p,) = b.pair_rolls([o, c], _wd, 5)
    assert p.close.event_id == "c" and p.open.event_id == "o" and p.trading_days == 1


def test_reduce_never_starts_a_roll():
    r = _ev("r", "reduce", "A", 0)
    o = _ev("o", "open", "B", 0)
    assert b.pair_rolls([r, o], _wd, 5) == []


def test_multi_leg_rolls_are_one_to_one_nearest_first():
    c1 = _ev("c1", "close", "A", 0, minutes=0)
    c2 = _ev("c2", "close", "C", 0, minutes=30)
    o1 = _ev("o1", "open", "B", 0, minutes=31)
    pairs = b.pair_rolls([c1, c2, o1], _wd, 5)
    assert [(p.close.event_id, p.open.event_id) for p in pairs] == [("c2", "o1")]


@pytest.mark.parametrize("change", [{"itype": "PE"}, {"side": "long"}, {"group": "hedge"},
                                    {"group": None}])
def test_type_side_or_group_mismatch_is_not_a_roll(change):
    c = _ev("c", "close", "A", 0)
    o = _ev("o", "open", "B", 0, **change)
    assert b.pair_rolls([c, o], _wd, 5) == []


def test_same_instrument_is_not_a_roll():
    assert b.pair_rolls([_ev("c", "close", "A", 0), _ev("o", "open", "A", 0)], _wd, 5) == []


# ── resolve_group ─────────────────────────────────────────────────────────────

FULL = "NIFTY 26000 CE JAN"


def test_resolve_inherited_first():
    r = b.resolve_group("close", FULL, inherited=["spread", "spread"],
                        closed_leg_groups=["hedge"], assign={f"{FULL}_L1": "hedge"})
    assert (r.group_id, r.basis) == ("spread", "inherited")


def test_resolve_closed_leg_then_split():
    assert b.resolve_group("close", FULL, closed_leg_groups=["hedge"]).basis == "closed_leg"
    r = b.resolve_group("reduce", FULL, closed_leg_groups=["hedge", "spread"])
    assert (r.group_id, r.basis, r.candidates) == (None, "split", ["hedge", "spread"])


def test_resolve_assignment_assigned_partial_split_pool():
    one = {f"{FULL}_L1": "spread", f"{FULL}_L2": "spread", "NIFTY 25800 CE JAN_L1": "hedge"}
    assert b.resolve_group("open", FULL, assign=one).basis == "assigned"
    r = b.resolve_group("open", FULL, assign={f"{FULL}_L1": "spread"}, lots_in_position=2)
    assert (r.group_id, r.basis) == ("spread", "partial")
    r = b.resolve_group("open", FULL, assign={f"{FULL}_L1": "spread", f"{FULL}_L2": "hedge"})
    assert (r.group_id, r.basis, r.candidates) == (None, "split", ["hedge", "spread"])
    assert b.resolve_group("open", FULL, assign={}) == b.GroupResolution(None, "pool")
    # a weekly lot ("... W07_L1") and another strike do not match this full
    assert b.resolve_group("open", FULL, assign={f"{FULL} W07_L1": "x"}).basis == "pool"


def test_inherited_ignored_for_open_and_when_ambiguous():
    assert b.resolve_group("open", FULL, inherited=["spread"]).basis == "pool"
    assert b.resolve_group("close", FULL, inherited=["spread", None]).basis == "pool"


# ── derive_und ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lot_key, explicit, und", [
    ("BANKNIFTY 60000 CE JAN_L1", "", "BANKNIFTY"),
    ("NIFTY FUT JAN_L2", None, "NIFTY"),
    ("NIFTY26MAY22700CE_L1", "", "NIFTY"),
    ("X_L1", "banknifty", "BANKNIFTY"),
    ("X_L1", "", None),
    ("", "", None),
    ("SENSEX 80000 CE JAN_L1", "SENSEX", None),
])
def test_derive_und(lot_key, explicit, und):
    assert b.derive_und(lot_key, explicit, SUPPORTED) == und


def test_dte_clamped_and_tile_month():
    assert b.dte(date(2027, 1, 28), date(2027, 1, 28)) == 0
    assert b.dte(date(2027, 1, 28), date(2027, 1, 30)) == 0
    assert b.dte(date(2027, 1, 28), date(2027, 1, 20)) == 8
    assert b.dte(None, date(2027, 1, 20)) is None
    assert b.tile_month("2027-01") == "JAN" and b.tile_month(None) is None


# ── Code review fixes ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("month, today, ym", [
    ("JAN", date(2026, 11, 28), "2027-01"),      # earlier month → next year
    ("NOV", date(2026, 11, 28), "2026-11"),      # current month stays this year (even expired)
    ("DEC", date(2026, 11, 28), "2026-12"),
    ("dec", date(2026, 12, 31), "2026-12"),
    ("XYZ", date(2026, 11, 28), None),
])
def test_c1_live_ym(month, today, ym):
    assert b.live_ym(month, today) == ym


def test_c1_is_live_contract():
    today = date(2026, 11, 28)
    assert b.is_live_contract("2027-01", "JAN", today)
    assert not b.is_live_contract("2026-01", "JAN", today)     # a past year's contract
    assert not b.is_live_contract(None, "JAN", today)          # unknown expiry never attached


def test_c2_prev_day():
    cal = b.TradingCalendar([date(2027, 1, 22), date(2027, 1, 25), date(2027, 1, 27)])
    assert cal.prev_day(date(2027, 1, 27)) == date(2027, 1, 25)   # 26 Jan holiday skipped
    assert cal.prev_day(date(2027, 1, 25)) == date(2027, 1, 22)
    assert b.TradingCalendar([]).prev_day(date(2027, 1, 11)) == date(2027, 1, 8)   # Mon → Fri


def test_c3_history_start_unknown_nulls_the_whole_first_cycle():
    fills = [b.FillIn(75, 60.0, history_start_unknown=True), b.FillIn(-75, 80.0),
             b.FillIn(-75, 100.0), b.FillIn(75, 90.0)]
    out, flags = b.walk_fills_flagged(fills)
    assert flags == [True, True, False, False]
    assert out[1][0][1] is None                      # no estimate inside the unknown cycle
    assert out[3][0][1] == 750.0                     # the next cycle is known again


def test_c3_anchor_mismatch_flags_the_fills_before_it():
    fills = [b.FillIn(-75, 100.0), b.FillIn(75, 60.0, anchor_before=-150)]
    out, flags = b.walk_fills_flagged(fills)
    assert flags[0] is True and out[0][0][1] is None
    assert b.remove_note("a,opening_unknown", "opening_unknown") == "a"
    assert b.remove_note("opening_unknown", "opening_unknown") is None


def test_r2a1_prev_day_ignores_a_stale_cache():
    stale = b.TradingCalendar([date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 1)])
    assert stale.prev_day(date(2027, 1, 6)) == date(2027, 1, 5)      # weekday fallback
    assert stale.prev_day(date(2027, 1, 4)) == date(2027, 1, 1)      # cache covers Fri 1 Jan
    assert stale.next_day(date(2027, 1, 4)) == date(2027, 1, 5)      # same rule forward
    assert stale.between(date(2027, 1, 1), date(2027, 1, 6)) == (3, b.BASIS_WEEKDAY)
