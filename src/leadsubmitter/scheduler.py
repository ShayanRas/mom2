# src/leadsubmitter/scheduler.py
import random
from datetime import datetime


def within_active_hours(now: datetime, active_start: int, active_end: int) -> bool:
    """True if local hour is in [active_start, active_end)."""
    return active_start <= now.hour < active_end


def next_gap_seconds(rng: random.Random, min_seconds: int, max_seconds: int) -> float:
    """A human-ish randomized gap before the next submission."""
    return rng.uniform(min_seconds, max_seconds)


def can_submit_now(now: datetime, count_today: int, daily_cap: int,
                   active_start: int, active_end: int, paused: bool) -> bool:
    if paused:
        return False
    if count_today >= daily_cap:
        return False
    return within_active_hours(now, active_start, active_end)
