"""Unit tests — F47 Phase 2: behaviour thresholds on ``settings.manoeuvre_history`` (Q3)."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from rita.config import ManoeuvreHistorySettings


def test_defaults():
    s = ManoeuvreHistorySettings()
    assert (s.min_rolls, s.min_exits, s.min_loss_episodes, s.min_closed_groups) == (3, 5, 3, 5)
    assert s.roll_tested_band_pct == 0.01
    assert s.exit_dte_buckets == [0, 2, 7, 14]
    assert s.early_exit_min_dte == 3
    assert s.loss_trigger_pnl == 0.0
    assert s.loss_response_window_trading_days == 5
    assert s.close_pnl_max_gap_trading_days == 0
    assert s.roll_window_trading_days == 5          # Phase 1, unchanged


@pytest.mark.parametrize("field,value", [
    ("min_rolls", 0), ("min_exits", 0), ("min_loss_episodes", 0), ("min_closed_groups", 0),
    ("roll_tested_band_pct", -0.01), ("roll_tested_band_pct", 0.21),
    ("early_exit_min_dte", -1), ("loss_trigger_pnl", -1.0),
    ("loss_response_window_trading_days", 0), ("loss_response_window_trading_days", 31),
    ("close_pnl_max_gap_trading_days", -1), ("close_pnl_max_gap_trading_days", 6),
])
def test_bounds(field, value):
    with pytest.raises(ValidationError):
        ManoeuvreHistorySettings(**{field: value})


@pytest.mark.parametrize("buckets", [[], [2, 2], [7, 2], [-1, 2], list(range(11))])
def test_bucket_validator_rejects(buckets):
    with pytest.raises(ValidationError):
        ManoeuvreHistorySettings(exit_dte_buckets=buckets)


def test_bucket_validator_accepts_ascending():
    assert ManoeuvreHistorySettings(exit_dte_buckets=[1, 5, 30]).exit_dte_buckets == [1, 5, 30]


def test_extra_keys_still_forbidden():
    with pytest.raises(ValidationError):
        ManoeuvreHistorySettings(min_roll=3)


def test_service_maps_every_setting():
    from rita.services.man_behaviour_builder import BehaviourSettings
    from rita.services.man_behaviour_service import behaviour_settings

    s = behaviour_settings()
    assert isinstance(s, BehaviourSettings)
    cfg = ManoeuvreHistorySettings()
    for name in BehaviourSettings.__dataclass_fields__:
        got = getattr(s, name)
        want = getattr(cfg, name)
        assert (list(got) if isinstance(got, tuple) else got) == want, name
