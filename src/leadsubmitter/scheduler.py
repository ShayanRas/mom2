# src/leadsubmitter/scheduler.py
import random


def next_gap_seconds(rng: random.Random, min_seconds: int, max_seconds: int) -> float:
    """A human-ish randomized gap between consecutive submissions (burst pacing)."""
    return rng.uniform(min_seconds, max_seconds)


def can_submit_now(count_today: int, daily_cap: int, paused: bool) -> bool:
    """24/7 submission: only the pause flag and the daily safety cap gate a submit.
    (The 9-21 active-hours window was removed by the 2026-06-12 spec — a single
    signup at 1 a.m. is human-plausible, and the funnel email must feel instant.)"""
    if paused:
        return False
    return count_today < daily_cap
