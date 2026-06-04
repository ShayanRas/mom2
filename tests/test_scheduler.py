# tests/test_scheduler.py
import random
from datetime import datetime
from zoneinfo import ZoneInfo
from leadsubmitter.scheduler import within_active_hours, next_gap_seconds, can_submit_now

TZ = ZoneInfo("America/Toronto")

def at(hour):
    return datetime(2026, 6, 3, hour, 0, tzinfo=TZ)

def test_active_hours():
    assert within_active_hours(at(9), 9, 21) is True
    assert within_active_hours(at(20), 9, 21) is True
    assert within_active_hours(at(8), 9, 21) is False
    assert within_active_hours(at(21), 9, 21) is False   # end exclusive

def test_next_gap_is_within_bounds_and_deterministic_with_seed():
    rng = random.Random(42)
    g = next_gap_seconds(rng, 120, 900)
    assert 120 <= g <= 900
    assert next_gap_seconds(random.Random(42), 120, 900) == g

def test_can_submit_now_combines_rules():
    # within hours, under cap, not paused -> True
    assert can_submit_now(now=at(10), count_today=5, daily_cap=30,
                          active_start=9, active_end=21, paused=False) is True
    # over cap -> False
    assert can_submit_now(now=at(10), count_today=30, daily_cap=30,
                          active_start=9, active_end=21, paused=False) is False
    # paused -> False
    assert can_submit_now(now=at(10), count_today=0, daily_cap=30,
                          active_start=9, active_end=21, paused=True) is False
    # outside hours -> False
    assert can_submit_now(now=at(3), count_today=0, daily_cap=30,
                          active_start=9, active_end=21, paused=False) is False
