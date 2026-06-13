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


from zoneinfo import ZoneInfo


def seed_many(tmp_path, n, beat_age_seconds=10):
    L = Ledger(tmp_path / "l.db", clock=lambda: T, tz="America/Toronto")
    for i in range(n):
        L.add_lead(LeadRecord(f"N{i}", f"u{i}@x.com", True))
        L.mark_attempting(f"u{i}@x.com")               # gives each a last_attempt = T
    L.set_state("last_heartbeat", (T - timedelta(seconds=beat_age_seconds)).isoformat())
    return L


def test_collect_status_paging_slices_and_counts(tmp_path):
    L = seed_many(tmp_path, 20)
    s0 = collect_status(L, now_utc=T, recent_limit=15, recent_offset=0)
    assert s0["total_leads"] == 20
    assert len(s0["recent"]) == 15
    s1 = collect_status(L, now_utc=T, recent_limit=15, recent_offset=15)
    assert len(s1["recent"]) == 5                       # last page has the remainder
    # no overlap between page 0 and page 1
    p0 = {em for _, _, em in s0["recent"]}
    p1 = {em for _, _, em in s1["recent"]}
    assert p0.isdisjoint(p1)


def test_collect_status_default_recent_limit_is_15(tmp_path):
    L = seed_many(tmp_path, 20)
    assert len(collect_status(L, now_utc=T)["recent"]) == 15


def test_render_recent_timestamps_in_local_time(tmp_path):
    # T = 2026-06-13 18:00 UTC == 14:00 America/Toronto (EDT, -4)
    L = seed_many(tmp_path, 1)
    s = collect_status(L, now_utc=T, recent_limit=15, recent_offset=0)
    out = render_status(s, "2026-06-13 14:00:00", tz=ZoneInfo("America/Toronto"))
    out.encode("ascii")
    assert "14:00" in out                                # local, not the 18:00 UTC stamp
    assert "18:00" not in out


def test_render_interactive_shows_indices_range_and_menu(tmp_path):
    L = seed_many(tmp_path, 20)
    s = collect_status(L, now_utc=T, recent_limit=15, recent_offset=0)
    out = render_status(s, "2026-06-13 14:00:00", tz=ZoneInfo("America/Toronto"), interactive=True)
    assert "(1-15 of 20)" in out
    assert "1)" in out and "15)" in out
    assert "[Enter] refresh" in out and "[r] re-submit" in out and "[x] exit" in out
    # second page numbers continue globally
    s2 = collect_status(L, now_utc=T, recent_limit=15, recent_offset=15)
    out2 = render_status(s2, "2026-06-13 14:00:00", tz=ZoneInfo("America/Toronto"), interactive=True)
    assert "(16-20 of 20)" in out2
    assert "16)" in out2 and "20)" in out2


from leadsubmitter.status import resolve_targets, requeue_targets


def test_resolve_targets_by_emails_flags_unknown(tmp_path):
    L = seed_many(tmp_path, 3)                           # u0,u1,u2@x.com
    r = resolve_targets(L, "u0@x.com  NOPE@x.com  u2@x.com")
    assert r["emails"] == ["u0@x.com", "u2@x.com"]
    assert r["unknown"] == ["nope@x.com"]
    assert r["error"] == ""


def test_resolve_targets_last_n(tmp_path):
    L = seed_many(tmp_path, 5)                           # all attempted at T; tie-break by rowid desc
    r = resolve_targets(L, "last 3")
    assert len(r["emails"]) == 3
    assert r["error"] == ""


def test_resolve_targets_last_n_caps_at_count(tmp_path):
    L = seed_many(tmp_path, 2)
    r = resolve_targets(L, "last 10")
    assert len(r["emails"]) == 2                          # cannot exceed total


def test_resolve_targets_by_status(tmp_path):
    L = seed_many(tmp_path, 3)
    L.mark_submitted("u1@x.com", Outcome.FORM_ACCEPTED)
    r = resolve_targets(L, "status submitted")
    assert r["emails"] == ["u1@x.com"]


def test_resolve_targets_invalid_status_errors(tmp_path):
    L = seed_many(tmp_path, 1)
    r = resolve_targets(L, "status bogus")
    assert r["emails"] == [] and "bogus" in r["error"]


def test_resolve_targets_blank_or_garbage_is_empty(tmp_path):
    L = seed_many(tmp_path, 1)
    assert resolve_targets(L, "")["emails"] == []
    assert resolve_targets(L, "last")["error"] != ""     # 'last' with no number is an error


def test_requeue_targets_sets_pending_resets_attempts_and_counts(tmp_path):
    L = seed_many(tmp_path, 2)
    L.mark_submitted("u0@x.com", Outcome.FORM_ACCEPTED)
    L.mark_failed("u1@x.com", Outcome.REJECTED)
    assert L.attempts_for("u0@x.com") >= 1
    n = requeue_targets(L, ["u0@x.com", "u1@x.com"])
    assert n == 2
    assert L.get_status("u0@x.com") == LeadStatus.PENDING
    assert L.get_status("u1@x.com") == LeadStatus.PENDING
    assert L.attempts_for("u0@x.com") == 0               # fresh retry budget
    # event recorded
    ev = L.db.execute("SELECT COUNT(*) c FROM events WHERE kind='manual_requeue'").fetchone()["c"]
    assert ev == 2
    # a re-queued lead is now eligible for the daemon
    assert L.next_pending() is not None
