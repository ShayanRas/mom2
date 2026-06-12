# tests/test_scheduler.py
import random
from leadsubmitter.scheduler import next_gap_seconds, can_submit_now


def test_next_gap_is_within_bounds_and_deterministic_with_seed():
    rng = random.Random(42)
    g = next_gap_seconds(rng, 120, 300)
    assert 120 <= g <= 300
    assert next_gap_seconds(random.Random(42), 120, 300) == g


def test_can_submit_now_is_24_7_cap_and_pause_only():
    assert can_submit_now(count_today=5, daily_cap=30, paused=False) is True
    assert can_submit_now(count_today=30, daily_cap=30, paused=False) is False  # cap
    assert can_submit_now(count_today=0, daily_cap=30, paused=True) is False    # paused
