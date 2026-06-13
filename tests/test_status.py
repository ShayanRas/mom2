# tests/test_status.py
from datetime import datetime, timezone, timedelta
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, LeadStatus, Outcome
from leadsubmitter.status import collect_status, render_status

T = datetime(2026, 6, 13, 18, 0, tzinfo=timezone.utc)


def seed(tmp_path, beat_age_seconds=None):
    L = Ledger(tmp_path / "l.db", clock=lambda: T, tz="America/Toronto")
    L.add_lead(LeadRecord("A", "a@x.com", True))
    L.add_lead(LeadRecord("B", "b@x.com", True))
    L.mark_attempting("a@x.com"); L.mark_submitted("a@x.com", Outcome.FORM_ACCEPTED)
    if beat_age_seconds is not None:
        beat = T - timedelta(seconds=beat_age_seconds)
        L.set_state("last_heartbeat", beat.isoformat())
    return L


def test_collect_running_when_heartbeat_fresh(tmp_path):
    L = seed(tmp_path, beat_age_seconds=10)
    s = collect_status(L, now_utc=T, stale_after_seconds=120)
    assert s["running"] is True
    assert s["submitted_today"] == 1
    assert s["total_submitted"] == 1
    assert s["pending"] == 1                 # b@x.com still pending
    assert s["needs_review"] == 0
    assert s["paused"] is False
    assert any(em == "a@x.com" and st == "submitted" for _, st, em in s["recent"])


def test_collect_stopped_when_heartbeat_stale_or_missing(tmp_path):
    assert collect_status(seed(tmp_path, beat_age_seconds=600),
                          now_utc=T, stale_after_seconds=120)["running"] is False
    assert collect_status(seed(tmp_path, beat_age_seconds=None),
                          now_utc=T, stale_after_seconds=120)["running"] is False


def test_collect_reports_pause_reason(tmp_path):
    L = seed(tmp_path, beat_age_seconds=10)
    L.set_paused(True, "v2 challenge appeared")
    s = collect_status(L, now_utc=T, stale_after_seconds=120)
    assert s["paused"] is True
    assert "v2 challenge" in s["paused_reason"]


def test_render_is_ascii_only_and_shows_key_facts(tmp_path):
    L = seed(tmp_path, beat_age_seconds=10)
    s = collect_status(L, now_utc=T, stale_after_seconds=120)
    out = render_status(s, now_local_str="2026-06-13 14:00:00")
    out.encode("ascii")                      # must NOT raise (cp1252-safe console)
    assert "RUNNING" in out
    assert "Submitted today : 1" in out
    assert "a@x.com" in out


def test_render_shows_stopped_and_paused(tmp_path):
    L = seed(tmp_path, beat_age_seconds=600)
    L.set_paused(True, "canary missed x2")
    s = collect_status(L, now_utc=T, stale_after_seconds=120)
    out = render_status(s, now_local_str="2026-06-13 14:00:00")
    assert "STOPPED" in out
    assert "YES" in out and "canary missed" in out
