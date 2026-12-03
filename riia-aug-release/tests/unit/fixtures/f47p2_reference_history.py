"""F47 Phase 2 reference history — hand-built events / P&L rows and the hand-computed result.

Task brief 20261129-0545, Architect "Round 2 delta" (reference fixture seed) + Design Review
round 2 (arithmetic re-verified) + advisory N1 (event 17 has spot NULL and spot_basis NULL, so
``spot_basis_counts == {quote_at_capture: 2, daily_close: 1, unknown: 1}``).

Setup: NIFTY, tile DEC, contract 2026-12, expiry 2026-12-29 (Tue) on every instrument,
TODAY 2027-01-10, CACHED_DATES empty → weekday fallback (12-25 counts as a trading day and the
fixture has a 12-25 row). December 2026 weekdays: 01 Tue .. 04 Fri, 07-11, 14-18, 21-25,
28 Mon, 29 Tue = 4 + 5 + 5 + 5 + 2 = 21 trading days.

Groups: g1 view "Bearish" (→ ``bearish``), named "Bear call" on every P&L row except 12-28
("Hedge", rename inside the same contract month); g2 no view (→ ``unset``), named "Iron leg".

Exports: EVENTS, PNL_ROWS, GROUPS, TODAY, CACHED_DATES, SETTINGS_REF, SETTINGS_DEFAULT,
EXPECTED_REF, EXPECTED_DEFAULT_STATUS, make_input().
EXPECTED_REF is a partial nested dict: every key listed must equal the builder output
(``dataclasses.asdict``); lists are compared element by element.
"""
from __future__ import annotations

from datetime import date, datetime

from rita.services.man_behaviour_builder import (
    BehaviourInput,
    BehaviourSettings,
    BEvent,
    BGroupMeta,
    BPnlRow,
)

UND, MONTH, YM = "NIFTY", "DEC", "2026-12"
EXPIRY = date(2026, 12, 29)
TODAY = date(2027, 1, 10)
CACHED_DATES: frozenset[date] = frozenset()
LOT = 75                                  # fixture data only (the builder reads lot_size)


def _d(day: int) -> date:
    return date(2026, 12, day)


def _ev(n: int, day: int, gid: str | None, strike: int | None, itype: str, etype: str,
        before: int, after: int, *, realised: float | None = None, spot: float | None = None,
        spot_basis: str | None = "quote_at_capture", source: str = "kite_trades",
        notes: str | None = None, roll_role: str | None = None,
        roll_id: str | None = None) -> BEvent:
    d = _d(day)
    instr = f"NIFTY26DEC{strike}{itype}"
    side = "long" if (after or before) > 0 else "short"
    txn = "SELL" if after < before else "BUY"
    return BEvent(
        event_id=f"e{n:02d}", fill_key=f"{d.isoformat()}|{instr}|t{n}", source=source,
        event_type=etype, event_ts=datetime(2026, 12, day, 10, n), event_date=d,
        underlying=UND, expiry_month=MONTH, expiry_ym=YM, expiry_date=EXPIRY, instrument=instr,
        instrument_type=itype, strike=float(strike) if strike is not None else None,
        position_before=before, position_after=after, position_side=side, lots=1.0,
        lot_size=LOT, realised_pnl=realised, spot=spot, spot_basis=spot_basis,
        dte=(EXPIRY - d).days, group_id=gid, group_basis="assigned" if gid else "pool",
        trade_id=f"t{n}", txn=txn, qty_units=LOT, roll_id=roll_id, roll_role=roll_role,
        notes=notes)


def _roll(n: int, day: int, close_id: str, open_id: str, strike: int, itype: str, side: str,
          shift: float) -> BEvent:
    d = _d(day)
    return BEvent(
        event_id=f"e{n:02d}", fill_key=f"roll|{close_id}|{open_id}", source="derived",
        event_type="roll", event_ts=datetime(2026, 12, day, 10, n - 1), event_date=d,
        underlying=UND, expiry_month=MONTH, expiry_ym=YM, expiry_date=EXPIRY, instrument=None,
        instrument_type=itype, strike=float(strike), position_side=side, lots=1.0,
        lot_size=LOT, dte=(EXPIRY - d).days, group_id="g1", group_basis="assigned",
        roll_close_event_id=close_id, roll_open_event_id=open_id, roll_trading_days=0,
        roll_window_basis="weekday_fallback", roll_strike_shift=shift)


S, L = -LOT, LOT
EVENTS: list[BEvent] = [
    # 12-01 opens: g1 CE 24000 / PE 23500 / CE 24500 short, g2 CE 24800 short, pool CE 25000
    _ev(1, 1, "g1", 24000, "CE", "open", 0, S),
    _ev(2, 1, "g1", 23500, "PE", "open", 0, S),
    _ev(3, 1, "g1", 24500, "CE", "open", 0, S),
    _ev(4, 1, "g2", 24800, "CE", "open", 0, S),
    _ev(5, 1, None, 25000, "CE", "open", 0, S),
    # R1 12-04: close CE 24000 +1,200 (spot 24,100: (24100-24000)/24000 = +0.00417 → tested),
    # open CE 24300, shift +300 → up
    _ev(6, 4, "g1", 24000, "CE", "close", S, 0, realised=1200.0, spot=24100.0,
        roll_role="close", roll_id="e08"),
    _ev(7, 4, "g1", 24300, "CE", "open", 0, S, roll_role="open", roll_id="e08"),
    _roll(8, 4, "e06", "e07", 24300, "CE", "short", 300.0),
    # pool close 12-09 +200, dte 20
    _ev(9, 9, None, 25000, "CE", "close", S, 0, realised=200.0),
    # g2 close 12-10 +900, dte 19 → g2 flat on 12-10
    _ev(10, 10, "g2", 24800, "CE", "close", S, 0, realised=900.0),
    # R2 12-10: close PE 23500 −2,000 (spot 23,600: (23500-23600)/23500 = −0.00426 ≥ −0.01 →
    # tested), open PE 23300 (never closed → settled at expiry, no fill), shift −200 → down
    _ev(11, 10, "g1", 23500, "PE", "close", S, 0, realised=-2000.0, spot=23600.0,
        roll_role="close", roll_id="e13"),
    _ev(12, 10, "g1", 23300, "PE", "open", 0, S, roll_role="open", roll_id="e13"),
    _roll(13, 10, "e11", "e12", 23300, "PE", "short", -200.0),
    # R3 12-11: Console row, close CE 24500 +300 (spot 23,900 daily close:
    # (23900-24500)/24500 = −0.02449 < −0.01 → untested), open CE 24200, shift −300 → down
    _ev(14, 11, "g1", 24500, "CE", "close", S, 0, realised=300.0, spot=23900.0,
        spot_basis="daily_close", source="console_import", roll_role="close", roll_id="e16"),
    _ev(15, 11, "g1", 24200, "CE", "open", 0, S, roll_role="open", roll_id="e16"),
    _roll(16, 11, "e14", "e15", 24200, "CE", "short", -300.0),
    # R4 12-14: close long PE 23000 — first stored fill, opening_unknown, realised NULL,
    # spot NULL and spot_basis NULL (N1) → side unknown; open long PE 22800, shift −200 → down
    _ev(17, 14, "g1", 23000, "PE", "close", L, 0, spot_basis=None, notes="opening_unknown",
        roll_role="close", roll_id="e19"),
    _ev(18, 14, "g1", 22800, "PE", "open", 0, L, roll_role="open", roll_id="e19"),
    _roll(19, 14, "e17", "e18", 22800, "PE", "long", -200.0),
    # new-leg closes: CE 24300 −500 (dte 12), PE 22800 −100 (dte 11), CE 24200 +400 (dte 8)
    _ev(20, 17, "g1", 24300, "CE", "close", S, 0, realised=-500.0),
    _ev(21, 18, "g1", 22800, "PE", "close", L, 0, realised=-100.0),
    _ev(22, 21, "g1", 24200, "CE", "close", S, 0, realised=400.0),
]
# Totals: 18 fills + 4 roll rows = 22; sources kite_trades 17, console_import 1 (e14),
# page 0, derived 4; dates 12-01..12-21. Pool events e05, e09 → unattributed_pool 2.

_G1 = [  # (day, pnl_now) — 20 rows, 12-15 deliberately missing
    (1, 500), (2, -300), (3, -800), (4, -600), (7, 100), (8, 200), (9, 250), (10, 150),
    (11, 300), (14, 200), (16, -400), (17, -350), (18, 50), (21, 100), (22, -200),
    (23, -250), (24, -300), (25, -150), (28, -100), (29, 1500),
]
# g1 drawdown (peak starts 0): peak 500 from 12-01; the lowest later value before a new peak is
# −800 (12-03) → max_drawdown 500 − (−800) = 1,300; no row exceeds 500 until 12-29 (+1,500, new
# peak, drawdown 0). worst −800. pnl_days 20 / trading_days 21 → coverage 0.9524.
_G2 = [(1, 100), (4, 400), (10, 900), (11, 900)]
# g2 rows ≤ close 12-10: 100, 400, 900 — rising from the 0 peak → max_drawdown 0, worst +100;
# pnl_days 3 / trading_days 8 (12-01..12-10: 1,2,3,4,7,8,9,10) → coverage 0.375.

PNL_ROWS: list[BPnlRow] = (
    [BPnlRow(_d(day), UND, MONTH, "g1", "Hedge" if day == 28 else "Bear call", float(p), 3)
     for day, p in _G1]
    + [BPnlRow(_d(day), UND, MONTH, "g2", "Iron leg", float(p), 1) for day, p in _G2]
)

GROUPS: list[BGroupMeta] = [
    BGroupMeta(UND, MONTH, "g1", "Bear call", "Bearish"),
    BGroupMeta(UND, MONTH, "g2", "Iron leg", None),
]


def _settings(minimum: int | None) -> BehaviourSettings:
    return BehaviourSettings(
        min_rolls=minimum or 3, min_exits=minimum or 5, min_loss_episodes=minimum or 3,
        min_closed_groups=minimum or 5, roll_tested_band_pct=0.01,
        exit_dte_buckets=(0, 2, 7, 14), early_exit_min_dte=3, loss_trigger_pnl=0.0,
        loss_response_window_trading_days=5, close_pnl_max_gap_trading_days=0,
        roll_window_trading_days=5)


SETTINGS_REF = _settings(1)               # every minimum 1 (review B1)
SETTINGS_DEFAULT = _settings(None)        # the config defaults 3 / 5 / 3 / 5


def make_input(settings: BehaviourSettings = SETTINGS_REF, *, events=None, pnl_rows=None,
               groups=None, month: str | None = MONTH, ym: str | None = None,
               group: str | None = None, today: date = TODAY) -> BehaviourInput:
    return BehaviourInput(
        und=UND, month=month, ym=ym, group=group, today=today,
        events=list(EVENTS if events is None else events),
        pnl_rows=list(PNL_ROWS if pnl_rows is None else pnl_rows),
        groups=list(GROUPS if groups is None else groups),
        cached_dates=CACHED_DATES, settings=settings)


def _p(n, nu, s=None, mean=None, median=None, lo=None, hi=None) -> dict:
    return {"n": n, "n_unknown": nu, "sum": s, "mean": mean, "median": median, "min": lo,
            "max": hi}


_EMPTY = _p(0, 0)

# ── Rolling (identical overall and g1: every roll is g1) ──
# closed legs {1200, −2000, 300} + R4 unknown: sum −500, mean −166.67, median 300.
# new legs {−500 (R1), −100 (R4), 400 (R3)} + R2 settled no fill: sum −200, mean −66.67.
# effects R1 1200 − 500 = 700, R3 300 + 400 = 700; R2 / R4 unknown.
_ROLL = {
    "status": "ok", "count": 4, "needed": 1,
    "up": 1, "down": 3, "same_strike": 0, "not_applicable": 0,
    "by_leg": [
        {"instrument_type": "CE", "position_side": "short", "count": 2, "up": 1, "down": 1,
         "same_strike": 0, "not_applicable": 0},
        {"instrument_type": "PE", "position_side": "long", "count": 1, "up": 0, "down": 1,
         "same_strike": 0, "not_applicable": 0},
        {"instrument_type": "PE", "position_side": "short", "count": 1, "up": 0, "down": 1,
         "same_strike": 0, "not_applicable": 0},
    ],
    "tested": 2, "untested": 1, "side_unknown": 1,
    "closed_leg_win": 2, "closed_leg_loss": 1,
    "closed_leg_realised": _p(3, 1, -500.0, -166.67, 300.0, -2000.0, 1200.0),
    "new_leg_realised": _p(3, 1, -200.0, -66.67, -100.0, -500.0, 400.0),
    "roll_effect": _p(2, 2, 1400.0, 700.0, 700.0, 700.0, 700.0),
    "tested_effect": _p(1, 1, 700.0, 700.0, 700.0, 700.0, 700.0),
    "untested_effect": _p(1, 0, 700.0, 700.0, 700.0, 700.0, 700.0),
    "new_leg_open": 0, "new_leg_settled_no_fill": 1,
    "spot_basis_counts": {"daily_close": 1, "quote_at_capture": 2, "unknown": 1},
    "window_basis_counts": {"weekday_fallback": 4},
}
_ROLL_NONE = {
    "group_id": "g2", "group_names": ["Iron leg"], "status": "no_history", "count": 0,
    "needed": 1, "up": None, "down": None, "by_leg": [], "tested": None,
    "closed_leg_realised": None, "roll_effect": None, "side_unknown": 0,
}


def _buckets(b0, b1, b2, b3, b4) -> list[dict]:
    spec = [("0", 0, 0), ("1-2", 1, 2), ("3-7", 3, 7), ("8-14", 8, 14), ("15+", 15, None)]
    return [{"label": lab, "lo": lo, "hi": hi, "count": c, "realised": r}
            for (lab, lo, hi), (c, r) in zip(spec, (b0, b1, b2, b3, b4))]


# ── Exit timing ──
# Exits: fill closes e09 (pool, dte 20, +200), e10 (g2, 19, +900), e20 (g1, 12, −500),
# e21 (g1, 11, −100), e22 (g1, 8, +400) + PE 23300 held to expiry (g1, dte 0, realised unknown,
# exit date 12-29). Rolled closes e06/e11/e14/e17 excluded (4).
# DTE overall {20,19,12,11,8,0}: mean 70/6 = 11.67, median 11.5. g1 {0,8,11,12}: 7.75 / 9.5.
# Group P&L on exit day: g1 12-17 −350, 12-18 +50, 12-21 +100, 12-29 +1500; g2 12-10 +900;
# pool exit unknown → overall {−350, 50, 100, 900, 1500}: sum 2200, mean 440, median 100.
_EXIT_ALL = {
    "group_id": None, "status": "ok", "count": 6, "needed": 1,
    "fill_close": 5, "held_to_expiry": 1, "rolled_closes_excluded": 4, "exit_unknown_expiry": 0,
    "dte": {"n": 6, "mean": 11.67, "median": 11.5, "min": 0, "max": 20},
    "dte_buckets": _buckets(
        (1, _p(0, 1)), (0, _EMPTY), (0, _EMPTY),
        (3, _p(3, 0, -200.0, -66.67, -100.0, -500.0, 400.0)),
        (2, _p(2, 0, 1100.0, 550.0, 550.0, 200.0, 900.0))),
    "realised": _p(5, 1, 900.0, 180.0, 200.0, -500.0, 900.0),
    "group_pnl_at_exit": _p(5, 1, 2200.0, 440.0, 100.0, -350.0, 1500.0),
    "group_pnl_missing": 0,
    "early_profit_taking": {"eligible": 5, "count": 3, "share": 0.6},
    "expiry_day_close_count": 0, "hold_to_expiry_count": 1, "hold_to_expiry_share": 0.1667,
}
_EXIT_G1 = {
    "group_id": "g1", "group_names": ["Bear call", "Hedge"], "status": "ok", "count": 4,
    "fill_close": 3, "held_to_expiry": 1, "rolled_closes_excluded": 4,
    "dte": {"n": 4, "mean": 7.75, "median": 9.5, "min": 0, "max": 12},
    "dte_buckets": _buckets(
        (1, _p(0, 1)), (0, _EMPTY), (0, _EMPTY),
        (3, _p(3, 0, -200.0, -66.67, -100.0, -500.0, 400.0)), (0, _EMPTY)),
    "realised": _p(3, 1, -200.0, -66.67, -100.0, -500.0, 400.0),
    "group_pnl_at_exit": _p(4, 0, 1300.0, 325.0, 75.0, -350.0, 1500.0),
    "early_profit_taking": {"eligible": 3, "count": 1, "share": 0.3333},
    "hold_to_expiry_count": 1, "hold_to_expiry_share": 0.25,
}
_EXIT_G2 = {
    "group_id": "g2", "group_names": ["Iron leg"], "status": "ok", "count": 1,
    "fill_close": 1, "held_to_expiry": 0, "rolled_closes_excluded": 0,
    "dte": {"n": 1, "mean": 19, "median": 19, "min": 19, "max": 19},
    "dte_buckets": _buckets((0, _EMPTY), (0, _EMPTY), (0, _EMPTY), (0, _EMPTY),
                            (1, _p(1, 0, 900.0, 900.0, 900.0, 900.0, 900.0))),
    "realised": _p(1, 0, 900.0, 900.0, 900.0, 900.0, 900.0),
    "group_pnl_at_exit": _p(1, 0, 900.0, 900.0, 900.0, 900.0, 900.0),
    "early_profit_taking": {"eligible": 1, "count": 1, "share": 1.0},
    "hold_to_expiry_count": 0, "hold_to_expiry_share": 0.0,
}

# ── Loss response (all g1) ──
# A: 12-01 +500 → 12-02 −300 (prev_day exact). Recovered 12-07 (+100). Window 12-03, 12-04,
#    12-07 (capped at the end, inside add_trading_days(12-02, 5) = 12-09); roll row e08 on 12-04
#    (members skipped) → roll, recovered, outcome +100, change 100 − (−300) = +400.
# B: 12-16 −400, previous row 12-14 but prev_day(12-16) = 12-15 has no row → gap_before_trigger
#    (unclassified), ends recovered 12-18 (+50).
# C: 12-21 +100 → 12-22 −200 exact; window 12-23, 24, 25, 28, 29 all have rows; no g1 event →
#    hold. 12-29: recovered (+1500) and expired tie → expired wins (closed > expired >
#    recovered); outcome = P&L at close +1500, change 1500 − (−200) = +1700, not recovered.
_LOSS = {
    "status": "ok", "count": 2, "needed": 1, "episodes_total": 3,
    "by_action": [
        {"action": "add", "count": 0, "share": 0.0, "recovered": 0, "outcome_pnl": _EMPTY,
         "outcome_change": _EMPTY},
        {"action": "hedge", "count": 0, "share": 0.0, "recovered": 0, "outcome_pnl": _EMPTY,
         "outcome_change": _EMPTY},
        {"action": "roll", "count": 1, "share": 0.5, "recovered": 1,
         "outcome_pnl": _p(1, 0, 100.0, 100.0, 100.0, 100.0, 100.0),
         "outcome_change": _p(1, 0, 400.0, 400.0, 400.0, 400.0, 400.0)},
        {"action": "cut", "count": 0, "share": 0.0, "recovered": 0, "outcome_pnl": _EMPTY,
         "outcome_change": _EMPTY},
        {"action": "hold", "count": 1, "share": 0.5, "recovered": 0,
         "outcome_pnl": _p(1, 0, 1500.0, 1500.0, 1500.0, 1500.0, 1500.0),
         "outcome_change": _p(1, 0, 1700.0, 1700.0, 1700.0, 1700.0, 1700.0)},
    ],
    "actions_all": {"add": 0, "hedge": 0, "roll": 1, "cut": 0},
    "cut_full": 0,
    "unknown": {"gap_before_trigger": 1, "window_gap": 0, "started_red": 0},
    "pending": 0, "ongoing": 0,
    "end_kinds": {"recovered": 1, "closed": 0, "expired": 1, "open": 0},
    "same_day_events": 0,
}

# ── Group outcome ──
# g1: not flat (PE 23300 still open), expiry 12-29 < today → expired, close 12-29, P&L at close
#     = row 12-29 +1500 → win; realised_fifo 1200 − 2000 + 300 − 500 − 100 + 400 = −700,
#     incomplete (PE 23000 opening_unknown, PE 23300 settled with no fill).
# g2: flat after e10 → flat, close 12-10, P&L = first row ≥ 12-10 = +900 → win; realised 900.
# mean_coverage (20/21 + 3/8) / 2 = (0.95238 + 0.375) / 2 = 0.6637.
_OUT_G1 = {
    "key_kind": "group_id", "key": "g1", "group_names": ["Bear call", "Hedge"], "status": "ok",
    "count": 1, "needed": 1, "closed_total": 1, "open_groups": 0, "unknown_pnl": 0,
    "has_unattributed_fills": 0, "wins": 1, "losses": 0, "breakeven": 0, "win_rate": 1.0,
    "pnl_at_close": _p(1, 0, 1500.0, 1500.0, 1500.0, 1500.0, 1500.0),
    "max_drawdown": _p(1, 0, 1300.0, 1300.0, 1300.0, 1300.0, 1300.0),
    "worst_pnl": _p(1, 0, -800.0, -800.0, -800.0, -800.0, -800.0),
    "close_kinds": {"flat": 0, "expired": 1}, "mean_coverage": 0.9524,
}
_OUT_G2 = {
    "key_kind": "group_id", "key": "g2", "group_names": ["Iron leg"], "status": "ok",
    "count": 1, "needed": 1, "closed_total": 1, "open_groups": 0, "unknown_pnl": 0,
    "wins": 1, "losses": 0, "breakeven": 0, "win_rate": 1.0,
    "pnl_at_close": _p(1, 0, 900.0, 900.0, 900.0, 900.0, 900.0),
    "max_drawdown": _p(1, 0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "worst_pnl": _p(1, 0, 100.0, 100.0, 100.0, 100.0, 100.0),
    "close_kinds": {"flat": 1, "expired": 0}, "mean_coverage": 0.375,
}

EXPECTED_REF: dict = {
    "und": "NIFTY", "month": "DEC", "ym": None, "group": None, "today": "2027-01-10",
    "source": {
        "event_count": 22, "fill_event_count": 18, "roll_count": 4,
        "first_event_date": "2026-12-01", "last_event_date": "2026-12-21",
        "event_sources": {"kite_trades": 17, "console_import": 1, "page": 0, "derived": 4},
        "pnl_history_rows": 24, "pnl_history_first_date": "2026-12-01",
        "pnl_history_last_date": "2026-12-29", "calendar_basis": "weekday_fallback",
    },
    "excluded": {
        "unattributed_pool": 2, "unattributed_split": 0, "unknown_contract": 0,
        "position_mismatch": 0, "duplicate_suspect": 0, "opening_unknown": 1,
        "realised_null": 0, "page_events": 0,
        "limitations": ["c5_symbol_alias_duplicates_detected_by_trade_id",
                        "r2a2_import_gap_may_misclassify_fills",
                        "r2a3_full_history_read_per_call"],
    },
    "rolling": {
        "overall": {"group_id": None, "group_names": [], **_ROLL},
        "by_group": [{"group_id": "g1", "group_names": ["Bear call", "Hedge"], **_ROLL},
                     _ROLL_NONE],
    },
    "exit_timing": {"overall": _EXIT_ALL, "by_group": [_EXIT_G1, _EXIT_G2], "unattributed": 1},
    "loss_response": {
        "overall": {"group_id": None, **_LOSS},
        "by_group": [
            {"group_id": "g1", "group_names": ["Bear call", "Hedge"], **_LOSS},
            {"group_id": "g2", "status": "no_history", "count": 0, "episodes_total": 0,
             "by_action": [], "actions_all": None, "end_kinds": None},
        ],
    },
    "group_outcome": {
        "overall": {
            "key_kind": "overall", "key": None, "status": "ok", "count": 2, "needed": 1,
            "closed_total": 2, "open_groups": 0, "unknown_pnl": 0, "has_unattributed_fills": 0,
            "wins": 2, "losses": 0, "breakeven": 0, "win_rate": 1.0,
            "close_kinds": {"flat": 1, "expired": 1}, "mean_coverage": 0.6637,
            "pnl_at_close": _p(2, 0, 2400.0, 1200.0, 1200.0, 900.0, 1500.0),
            "max_drawdown": _p(2, 0, 1300.0, 650.0, 650.0, 0.0, 1300.0),
            "worst_pnl": _p(2, 0, -700.0, -350.0, -350.0, -800.0, 100.0),
        },
        "by_group": [_OUT_G1, _OUT_G2],
        "by_view": [
            {**_OUT_G1, "key_kind": "view", "key": "bearish"},
            {**_OUT_G2, "key_kind": "view", "key": "unset"},
        ],
        "units": [
            {"und": "NIFTY", "month": "DEC", "ym": "2026-12", "group_id": "g1",
             "group_name": "Bear call", "view": "bearish", "close_kind": "expired",
             "close_date": "2026-12-29", "pnl_at_close": 1500.0,
             "pnl_at_close_date": "2026-12-29", "max_drawdown": 1300.0, "worst_pnl": -800.0,
             "pnl_days": 20, "trading_days": 21, "realised_fifo": -700.0,
             "realised_complete": False},
            {"und": "NIFTY", "month": "DEC", "ym": "2026-12", "group_id": "g2",
             "group_name": "Iron leg", "view": "unset", "close_kind": "flat",
             "close_date": "2026-12-10", "pnl_at_close": 900.0,
             "pnl_at_close_date": "2026-12-10", "max_drawdown": 0.0, "worst_pnl": 100.0,
             "pnl_days": 3, "trading_days": 8, "realised_fifo": 900.0,
             "realised_complete": True},
        ],
        "units_withheld": 0,
    },
}

# Same fixture, SETTINGS_DEFAULT (3 / 5 / 3 / 5): status of every block.
EXPECTED_DEFAULT_STATUS: dict = {
    "rolling": {"overall": ("ok", 4, 3), "g1": ("ok", 4, 3), "g2": ("no_history", 0, 3)},
    "exit_timing": {"overall": ("ok", 6, 5), "g1": ("not_enough_history", 4, 5),
                    "g2": ("not_enough_history", 1, 5)},
    "loss_response": {"overall": ("not_enough_history", 2, 3),
                      "g1": ("not_enough_history", 2, 3), "g2": ("no_history", 0, 3)},
    "group_outcome": {"overall": ("not_enough_history", 2, 5),
                      "g1": ("not_enough_history", 1, 5), "g2": ("not_enough_history", 1, 5),
                      "bearish": ("not_enough_history", 1, 5),
                      "unset": ("not_enough_history", 1, 5)},
    "units": [], "units_withheld": 2,
}
