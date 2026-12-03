"""Unit tests — F47 Phase 2: pure behaviour analytics builder (no DB).

Reference fixture (``tests/unit/fixtures/f47p2_reference_history.py``, hand-computed values in
its comments) with SETTINGS_REF == EXPECTED_REF and SETTINGS_DEFAULT == EXPECTED_DEFAULT_STATUS;
gating, determinism, tie-break, no estimation, thresholds from settings, D6 wording, purity,
written-out field lists, helpers and the design's edge cases.
"""
from __future__ import annotations

import random
import re
from dataclasses import asdict, fields, replace
from datetime import date
from pathlib import Path

import pytest

from rita.services import man_behaviour_builder as bb
from tests.unit.fixtures import f47p2_reference_history as ref

ROOT = Path(__file__).resolve().parents[2]
BANNED = ("should", "recommend", "buy", "sell", "advice")
USER_TEXT = {"group_names", "group_name", "view"}


def run(settings=ref.SETTINGS_REF, **kw) -> dict:
    return asdict(bb.build_behaviour(ref.make_input(settings, **kw)))


def assert_subset(expected, actual, path="$"):
    if isinstance(expected, dict):
        assert isinstance(actual, dict), path
        for k, v in expected.items():
            assert k in actual, f"{path}.{k} missing"
            assert_subset(v, actual[k], f"{path}.{k}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), path
        for i, (e, a) in enumerate(zip(expected, actual)):
            assert_subset(e, a, f"{path}[{i}]")
    else:
        assert actual == expected, f"{path}: expected {expected!r}, got {actual!r}"


def _status(b):
    return (b["status"], b["count"], b["needed"])


def _ev(n):
    return next(e for e in ref.EVENTS if e.event_id == f"e{n:02d}")


# ── Reference fixture ─────────────────────────────────────────────────────────

def test_reference_fixture_matches_expected_ref():
    assert_subset(ref.EXPECTED_REF, run())


def test_reference_basis_codes_and_thresholds():
    out = run()
    assert out["basis"] == list(bb.BASIS_CODES)
    for code in ("rolling_and_exit_realised_use_fifo_fills",
                 "loss_response_and_group_outcome_use_man_pnl_history",
                 "exit_group_pnl_uses_man_pnl_history", "full_history_read_per_call"):
        assert code in out["basis"]
    assert len(out["basis"]) == 16
    assert out["thresholds"] == {
        "min_rolls": 1, "min_exits": 1, "min_loss_episodes": 1, "min_closed_groups": 1,
        "roll_tested_band_pct": 0.01, "exit_dte_buckets": [0, 2, 7, 14],
        "early_exit_min_dte": 3, "loss_trigger_pnl": 0.0,
        "loss_response_window_trading_days": 5, "close_pnl_max_gap_trading_days": 0,
        "roll_window_trading_days": 5,
    }


def test_default_settings_match_expected_default_status():
    out = run(ref.SETTINGS_DEFAULT)
    exp = ref.EXPECTED_DEFAULT_STATUS
    for pat in ("rolling", "exit_timing", "loss_response"):
        got = {"overall": _status(out[pat]["overall"])}
        got.update({b["group_id"]: _status(b) for b in out[pat]["by_group"]})
        assert got == exp[pat], pat
    go = out["group_outcome"]
    got = {"overall": _status(go["overall"])}
    got.update({b["key"]: _status(b) for b in go["by_group"] + go["by_view"]})
    assert got == exp["group_outcome"]
    assert go["units"] == exp["units"] == []
    assert go["units_withheld"] == exp["units_withheld"] == 2
    # rolling stays ok with the reference numbers
    assert_subset(ref.EXPECTED_REF["rolling"]["overall"] | {"needed": 3},
                  out["rolling"]["overall"])


def test_gated_blocks_have_null_numbers_and_keep_counts():
    out = run(ref.SETTINGS_DEFAULT)
    g1 = out["exit_timing"]["by_group"][0]
    assert g1["status"] == "not_enough_history" and (g1["count"], g1["needed"]) == (4, 5)
    for k in ("fill_close", "held_to_expiry", "dte", "realised", "group_pnl_at_exit",
              "early_profit_taking", "expiry_day_close_count", "hold_to_expiry_count",
              "hold_to_expiry_share"):
        assert g1[k] is None, k
    assert g1["dte_buckets"] == []
    assert g1["rolled_closes_excluded"] == 4          # exclusion counter kept
    loss = out["loss_response"]["overall"]
    assert loss["by_action"] == [] and loss["actions_all"] is None
    assert loss["end_kinds"] is None and loss["ongoing"] is None and loss["cut_full"] is None
    assert loss["episodes_total"] == 3
    assert loss["unknown"] == {"gap_before_trigger": 1, "window_gap": 0, "started_red": 0}
    go = out["group_outcome"]["overall"]
    for k in ("wins", "losses", "breakeven", "win_rate", "pnl_at_close", "max_drawdown",
              "worst_pnl", "close_kinds", "mean_coverage"):
        assert go[k] is None, k
    assert (go["closed_total"], go["open_groups"], go["unknown_pnl"]) == (2, 0, 0)
    g2 = out["rolling"]["by_group"][1]
    assert g2["status"] == "no_history" and g2["by_leg"] == [] and g2["roll_effect"] is None


def test_units_listed_only_for_ok_groups():
    s = replace(ref.SETTINGS_REF, min_closed_groups=2)          # overall 2 ok, each group 1/2
    go = run(s)["group_outcome"]
    assert go["overall"]["status"] == "ok"
    assert [b["status"] for b in go["by_group"]] == ["not_enough_history"] * 2
    assert go["units"] == [] and go["units_withheld"] == 2


def test_tie_break_episode_c_ends_expired_not_recovered():
    loss = run()["loss_response"]["overall"]
    hold = next(a for a in loss["by_action"] if a["action"] == "hold")
    assert hold["recovered"] == 0
    assert hold["outcome_pnl"]["sum"] == 1500.0 and hold["outcome_change"]["sum"] == 1700.0
    assert loss["end_kinds"] == {"recovered": 1, "closed": 0, "expired": 1, "open": 0}


def test_shuffled_input_gives_identical_output():
    base = run()
    ev, rows = list(ref.EVENTS), list(ref.PNL_ROWS)
    for seed in (1, 2, 3):
        random.Random(seed).shuffle(ev)
        random.Random(seed + 10).shuffle(rows)
        assert run(events=ev, pnl_rows=rows) == base


# ── Empty / short history ─────────────────────────────────────────────────────

def test_empty_history_is_no_history_everywhere():
    out = run(ref.SETTINGS_DEFAULT, events=[], pnl_rows=[], groups=[])
    for pat in ("rolling", "exit_timing", "loss_response", "group_outcome"):
        assert out[pat]["overall"]["status"] == "no_history"
        assert out[pat]["overall"]["count"] == 0
        assert out[pat]["by_group"] == []
    src = out["source"]
    assert (src["event_count"], src["fill_event_count"], src["roll_count"]) == (0, 0, 0)
    assert src["first_event_date"] is None and src["pnl_history_last_date"] is None
    assert out["group_outcome"]["units"] == [] and out["group_outcome"]["units_withheld"] == 0


def test_short_history_is_not_enough_history_with_null_numbers():
    # R1 + R2 only, no pool events, P&L rows up to 12-10: 2 rolls, 4 exits (3 legs held to
    # expiry + g2 close), 1 classified loss episode (A), 2 closed groups of which 1 has a
    # known P&L at close (g1's 12-29 row is cut) — all below the defaults.
    ev = [e for e in ref.EVENTS if int(e.event_id[1:]) <= 13 and e.group_id is not None]
    rows = [r for r in ref.PNL_ROWS if r.date <= date(2026, 12, 10)]
    out = run(ref.SETTINGS_DEFAULT, events=ev, pnl_rows=rows)
    for pat in ("rolling", "exit_timing", "loss_response", "group_outcome"):
        b = out[pat]["overall"]
        assert b["status"] == "not_enough_history", pat
        assert 0 < b["count"] < b["needed"], pat
    assert out["rolling"]["overall"]["count"] == 2
    assert out["exit_timing"]["overall"]["count"] == 4
    assert out["loss_response"]["overall"]["count"] == 1
    assert out["rolling"]["overall"]["roll_effect"] is None
    assert out["exit_timing"]["overall"]["realised"] is None
    assert out["group_outcome"]["overall"]["win_rate"] is None
    assert out["group_outcome"]["units"] == []


@pytest.mark.parametrize("name,pattern,count", [
    ("min_rolls", "rolling", 4), ("min_exits", "exit_timing", 6),
    ("min_loss_episodes", "loss_response", 2), ("min_closed_groups", "group_outcome", 2),
])
def test_each_threshold_moves_its_gate(name, pattern, count):
    at = run(replace(ref.SETTINGS_REF, **{name: count}))[pattern]["overall"]
    above = run(replace(ref.SETTINGS_REF, **{name: count + 1}))[pattern]["overall"]
    assert at["status"] == "ok" and at["needed"] == count
    assert above["status"] == "not_enough_history" and above["needed"] == count + 1


def test_builder_has_no_literal_minimums():
    src = (ROOT / "src/rita/services/man_behaviour_builder.py").read_text(encoding="utf-8")
    for name in ("min_rolls", "min_exits", "min_loss_episodes", "min_closed_groups"):
        assert not re.search(rf"{name}\s*[:=]\s*\d", src), name
    assert "class BehaviourSettings" in src


# ── No estimation ─────────────────────────────────────────────────────────────

def test_all_realised_null_keeps_counts_and_drops_pnl():
    ev = [replace(e, realised_pnl=None) for e in ref.EVENTS]
    out = run(events=ev)
    r = out["rolling"]["overall"]
    assert (r["count"], r["up"], r["down"]) == (4, 1, 3)
    assert r["closed_leg_realised"] == {"n": 0, "n_unknown": 4, "sum": None, "mean": None,
                                        "median": None, "min": None, "max": None}
    x = out["exit_timing"]["overall"]
    assert x["count"] == 6 and x["dte"]["n"] == 6
    assert x["realised"]["n"] == 0 and x["realised"]["n_unknown"] == 6
    assert out["excluded"]["realised_null"] == 8               # closes without the note
    # group outcome uses man_pnl_history → unchanged
    assert out["group_outcome"]["overall"]["pnl_at_close"]["sum"] == 2400.0


def test_only_pool_and_split_events():
    ev = [replace(e, group_id=None, group_basis="split" if i % 2 else "pool")
          for i, e in enumerate(ref.EVENTS) if e.event_type != "roll"]
    out = run(events=ev, pnl_rows=[])
    ex = out["excluded"]
    assert ex["unattributed_pool"] + ex["unattributed_split"] == 18
    assert ex["unattributed_split"] > 0 and ex["unattributed_pool"] > 0
    for pat in ("rolling", "loss_response", "group_outcome"):
        assert out[pat]["overall"]["status"] == "no_history", pat
        assert out[pat]["by_group"] == []
    x = out["exit_timing"]
    assert x["overall"]["count"] == x["unattributed"] > 0
    assert x["by_group"] == []
    assert x["overall"]["group_pnl_at_exit"]["n"] == 0
    assert x["overall"]["group_pnl_at_exit"]["n_unknown"] == x["overall"]["count"]


def test_c5_duplicate_is_dropped_and_pnl_unknown():
    # e20 as the Console row (kept first), a Kite alias of the same trade (dropped)
    dup = replace(_ev(20), event_id="e99", fill_key="2026-12-17|NIFTY26DEC24300CE-ALIAS|t20",
                  instrument="NIFTY26DEC24300CE-ALIAS")
    ev = [replace(e, source="console_import") if e.event_id == "e20" else e for e in ref.EVENTS]
    out = run(events=ev + [dup])
    assert out["excluded"]["duplicate_suspect"] == 1
    assert out["source"]["event_count"] == 23
    r = out["rolling"]["overall"]
    assert r["new_leg_realised"]["n"] == 2 and r["new_leg_realised"]["n_unknown"] == 2  # R1 too
    g1 = out["exit_timing"]["by_group"][0]
    assert g1["count"] == 4 and g1["realised"]["n"] == 2


def test_position_mismatch_is_out_of_exits_and_pnl():
    ev = [replace(e, notes="position_mismatch") if e.event_id == "e22" else e
          for e in ref.EVENTS]
    out = run(events=ev)
    assert out["excluded"]["position_mismatch"] == 1
    assert out["exit_timing"]["overall"]["count"] == 5
    r = out["rolling"]["overall"]
    assert r["roll_effect"]["n"] == 1                          # R3 new leg now unknown


def test_missing_window_day_is_window_gap_not_hold():
    rows = [r for r in ref.PNL_ROWS if not (r.group_id == "g1" and r.date == date(2026, 12, 25))]
    loss = run(pnl_rows=rows)["loss_response"]["overall"]
    assert loss["unknown"]["window_gap"] == 1
    assert loss["count"] == 1
    assert [a["count"] for a in loss["by_action"]] == [0, 0, 1, 0, 0]


def test_unfinished_window_is_pending():
    today = date(2026, 12, 24)
    ev = [e for e in ref.EVENTS if e.event_date <= today]
    rows = [r for r in ref.PNL_ROWS if r.date <= today]
    out = run(events=ev, pnl_rows=rows, today=today)
    loss = out["loss_response"]["overall"]
    assert loss["pending"] == 1 and loss["count"] == 1
    assert loss["end_kinds"]["open"] == 0                     # pending is not classified
    assert out["group_outcome"]["overall"]["open_groups"] == 1  # g1 open, g2 flat


def test_null_spot_counts_unknown_side_and_basis():
    r = run()["rolling"]["overall"]
    assert r["side_unknown"] == 1
    assert r["spot_basis_counts"]["unknown"] == 1
    assert _ev(17).spot is None and _ev(17).spot_basis is None


def test_expiry_day_close_is_bucket_zero():
    ev = [replace(e, event_date=date(2026, 12, 29), dte=0,
                  event_ts=e.event_ts.replace(day=29)) if e.event_id == "e22" else e
          for e in ref.EVENTS]
    x = run(events=ev)["exit_timing"]["overall"]
    assert x["expiry_day_close_count"] == 1
    assert x["hold_to_expiry_count"] == 2
    assert x["dte_buckets"][0]["count"] == 2


def test_fut_roll_is_not_applicable():
    ev = []
    for e in ref.EVENTS:
        if e.event_id in ("e06", "e07", "e08"):
            e = replace(e, instrument_type="FUT", strike=None,
                        roll_strike_shift=None if e.event_type == "roll" else e.roll_strike_shift)
        ev.append(e)
    r = run(events=ev)["rolling"]["overall"]
    assert r["not_applicable"] == 1 and r["up"] == 0
    assert r["tested"] == 1                                  # R2 only (R1 now FUT)


def test_same_tile_another_year_is_a_separate_unit():
    prev = [replace(e, event_id="p" + e.event_id, fill_key="p" + e.fill_key,
                    expiry_ym="2025-12", expiry_date=date(2025, 12, 30),
                    event_date=e.event_date.replace(year=2025),
                    event_ts=e.event_ts.replace(year=2025),
                    roll_close_event_id=("p" + e.roll_close_event_id
                                         if e.roll_close_event_id else None),
                    roll_open_event_id=("p" + e.roll_open_event_id
                                        if e.roll_open_event_id else None))
            for e in ref.EVENTS if e.group_id == "g2"]
    out = run(events=list(ref.EVENTS) + prev, month=None)
    units = [(u["group_id"], u["ym"]) for u in out["group_outcome"]["units"]]
    assert ("g2", "2025-12") in units and ("g2", "2026-12") in units
    assert out["month"] is None


def test_unknown_contract_expiry_is_expired_date_unknown():
    ev = [replace(e, expiry_date=None) for e in ref.EVENTS if e.group_id == "g1"]
    rows = [r for r in ref.PNL_ROWS if r.group_id == "g1"]
    go = run(events=ev, pnl_rows=rows)["group_outcome"]["overall"]
    assert go["closed_total"] == 1 and go["unknown_pnl"] == 1
    assert go["count"] == 0 and go["status"] == "no_history"


def test_group_param_limits_by_group_and_units():
    out = run(group="g2")
    assert [b["group_id"] for b in out["rolling"]["by_group"]] == ["g2"]
    assert [u["group_id"] for u in out["group_outcome"]["units"]] == ["g2"]
    assert out["rolling"]["overall"]["count"] == 4             # overall unchanged


# ── D6 wording ────────────────────────────────────────────────────────────────

def _walk(obj, key=None, parent=None):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield ("key", k, obj)
            yield from _walk(v, k, obj)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, key, parent)
    elif isinstance(obj, str):
        yield ("value", key, (obj, parent))


def _user_text(key, parent) -> bool:
    return key in USER_TEXT or (key == "key" and (parent or {}).get("key_kind") == "view")


@pytest.mark.parametrize("settings,kw", [
    (ref.SETTINGS_REF, {}), (ref.SETTINGS_DEFAULT, {}),
    (ref.SETTINGS_DEFAULT, {"events": [], "pnl_rows": [], "groups": []}),
])
def test_no_banned_words_in_keys_or_values(settings, kw):
    for kind, key, payload in _walk(run(settings, **kw)):
        if kind == "key":
            assert not any(w in key.lower() for w in BANNED), key
            continue
        value, parent = payload
        if _user_text(key, parent):
            continue
        assert not any(w in value.lower() for w in BANNED), (key, value)


def test_every_other_string_is_a_date_id_or_code():
    codes = (set(bb.BASIS_CODES) | set(bb.LIMITATION_CODES) | set(bb.ACTIONS)
             | {"ok", "not_enough_history", "no_history", "flat", "expired", "overall",
                "group_id", "view", "market_data_cache", "weekday_fallback", "CE", "PE",
                "FUT", "long", "short", "unknown"})
    ids = {"NIFTY", "DEC", "2026-12", "g1", "g2"}
    iso = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    bucket = re.compile(r"^\d+(-\d+|\+)?$")
    for kind, key, payload in _walk(run()):
        if kind == "key":
            continue
        value, parent = payload
        if _user_text(key, parent):
            continue
        assert (value in codes or value in ids or iso.match(value)
                or (key == "label" and bucket.match(value))), (key, value)


def test_user_entered_names_are_returned_unchanged():
    rows = [replace(r, group_name="sell calls") if r.group_id == "g2" else r
            for r in ref.PNL_ROWS]
    out = run(pnl_rows=rows)
    g2 = out["group_outcome"]["by_group"][1]
    assert "sell calls" in g2["group_names"]


# ── Purity and contract ───────────────────────────────────────────────────────

def test_builder_is_pure():
    src = (ROOT / "src/rita/services/man_behaviour_builder.py").read_text(encoding="utf-8")
    for banned in ("import sqlalchemy", "from sqlalchemy", "rita.repositories", "datetime.now",
                   "date.today", "import logging", "structlog", "print(", "open(\"",
                   "open('", "Path("):
        assert banned not in src, banned


_DESIGN_FIELDS = {
    "BehaviourResult": {"und", "month", "ym", "group", "today", "source", "thresholds",
                        "excluded", "basis", "rolling", "exit_timing", "loss_response",
                        "group_outcome"},
    "SourceInfo": {"event_count", "fill_event_count", "roll_count", "first_event_date",
                   "last_event_date", "event_sources", "pnl_history_rows",
                   "pnl_history_first_date", "pnl_history_last_date", "calendar_basis"},
    "Excluded": {"unattributed_pool", "unattributed_split", "unknown_contract",
                 "position_mismatch", "duplicate_suspect", "opening_unknown", "realised_null",
                 "page_events", "limitations"},
    "RollingStats": {"group_id", "group_names", "status", "count", "needed", "up", "down",
                     "same_strike", "not_applicable", "by_leg", "tested", "untested",
                     "side_unknown", "closed_leg_win", "closed_leg_loss", "closed_leg_realised",
                     "new_leg_realised", "roll_effect", "tested_effect", "untested_effect",
                     "new_leg_open", "new_leg_settled_no_fill", "spot_basis_counts",
                     "window_basis_counts"},
    "ExitStats": {"group_id", "group_names", "status", "count", "needed", "fill_close",
                  "held_to_expiry", "rolled_closes_excluded", "exit_unknown_expiry", "dte",
                  "dte_buckets", "realised", "group_pnl_at_exit", "group_pnl_missing",
                  "early_profit_taking", "expiry_day_close_count", "hold_to_expiry_count",
                  "hold_to_expiry_share"},
    "LossStats": {"group_id", "group_names", "status", "count", "needed", "episodes_total",
                  "by_action", "actions_all", "cut_full", "unknown", "pending", "ongoing",
                  "end_kinds", "same_day_events"},
    "OutcomeStats": {"key_kind", "key", "group_names", "status", "count", "needed",
                     "closed_total", "open_groups", "unknown_pnl", "has_unattributed_fills",
                     "wins", "losses", "breakeven", "win_rate", "pnl_at_close", "max_drawdown",
                     "worst_pnl", "close_kinds", "mean_coverage"},
    "GroupUnitOut": {"und", "month", "ym", "group_id", "group_name", "view", "close_kind",
                     "close_date", "pnl_at_close", "pnl_at_close_date", "max_drawdown",
                     "worst_pnl", "pnl_days", "trading_days", "realised_fifo",
                     "realised_complete"},
    "OutcomeBlock": {"overall", "by_group", "by_view", "units", "units_withheld"},
    "ExitBlock": {"overall", "by_group", "unattributed"},
    "PnlStat": {"n", "n_unknown", "sum", "mean", "median", "min", "max"},
    "NumStat": {"n", "mean", "median", "min", "max"},
}


@pytest.mark.parametrize("name", sorted(_DESIGN_FIELDS))
def test_builder_and_schema_fields_match_the_design(name):
    from rita.schemas import man_behaviour as sch

    target = "ManBehaviourResponse" if name == "BehaviourResult" else name
    assert {f.name for f in fields(getattr(bb, name))} == _DESIGN_FIELDS[name]
    assert set(getattr(sch, target).model_fields) == _DESIGN_FIELDS[name]


def test_schema_validates_reference_default_and_empty():
    from rita.schemas.man_behaviour import ManBehaviourResponse

    for out in (run(), run(ref.SETTINGS_DEFAULT),
                run(ref.SETTINGS_DEFAULT, events=[], pnl_rows=[], groups=[])):
        assert ManBehaviourResponse.model_validate(out).model_dump() == out


# ── Helpers ───────────────────────────────────────────────────────────────────

def test_roll_side():
    assert bb.roll_side("CE", 24000, 24100, 0.01) == "tested"
    assert bb.roll_side("PE", 23500, 23600, 0.01) == "tested"
    assert bb.roll_side("CE", 24500, 23900, 0.01) == "untested"
    assert bb.roll_side("PE", 23000, None, 0.01) == "unknown"
    assert bb.roll_side("CE", None, 24000, 0.01) == "unknown"
    assert bb.roll_side("FUT", None, 24000, 0.01) == "not_applicable"


def test_direction_sign():
    assert bb.direction_sign("CE", "long") == 1 and bb.direction_sign("CE", "short") == -1
    assert bb.direction_sign("PE", "long") == -1 and bb.direction_sign("PE", "short") == 1
    assert bb.direction_sign("FUT", "long") == 1 and bb.direction_sign("FUT", "short") == -1
    assert bb.direction_sign(None, "long") is None and bb.direction_sign("CE", None) is None


@pytest.mark.parametrize("dte,label", [(0, "0"), (1, "1-2"), (2, "1-2"), (3, "3-7"),
                                       (7, "3-7"), (8, "8-14"), (14, "8-14"), (15, "15+"),
                                       (40, "15+")])
def test_dte_bucket(dte, label):
    assert bb.dte_bucket(dte, (0, 2, 7, 14)) == label


def test_drawdown_and_pnl_stat():
    assert bb.drawdown([]) == (None, None)
    assert bb.drawdown([100, 400, 900]) == (0, 100)
    assert bb.drawdown([500, -300, -800, 1500]) == (1300, -800)
    assert bb.drawdown([-200, -100]) == (200, -200)          # peak starts at 0
    s = bb.pnl_stat([1200, -2000, 300], 1)
    assert (s.n, s.n_unknown, s.sum, s.mean, s.median) == (3, 1, -500, -166.67, 300)
    assert bb.pnl_stat([], 2).mean is None


def test_add_trading_days_and_status():
    from rita.services.man_event_builder import TradingCalendar

    cal = TradingCalendar([])
    assert bb.add_trading_days(cal, date(2026, 12, 2), 5) == date(2026, 12, 9)
    assert bb.add_trading_days(cal, date(2026, 12, 22), 5) == date(2026, 12, 29)
    assert bb.status_of(0, 3) == "no_history"
    assert bb.status_of(2, 3) == "not_enough_history"
    assert bb.status_of(3, 3) == "ok"
