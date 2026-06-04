# tests/test_ledger.py
from datetime import datetime, timezone
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, LeadStatus, Outcome, CanaryStatus

T0 = datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)

def make_ledger(tmp_path, now=T0):
    return Ledger(tmp_path / "l.sqlite3", clock=lambda: now, tz="America/Toronto")

def test_add_lead_dedupe_and_consent(tmp_path):
    L = make_ledger(tmp_path)
    assert L.add_lead(LeadRecord("Ada", "Ada@x.com", True)) == LeadStatus.PENDING
    assert L.add_lead(LeadRecord("Ada", "ada@x.com", True)) == LeadStatus.DUPLICATE  # same norm
    assert L.add_lead(LeadRecord("Bob", "b@x.com", False)) == LeadStatus.SKIPPED_NO_CONSENT

def test_attempting_and_submitted_flow(tmp_path):
    L = make_ledger(tmp_path)
    L.add_lead(LeadRecord("Ada", "a@x.com", True))
    row = L.next_pending()
    assert row.email_norm == "a@x.com"
    L.mark_attempting("a@x.com")
    assert L.next_pending() is None                      # no longer pending
    L.mark_submitted("a@x.com", Outcome.FORM_ACCEPTED)
    assert L.get_status("a@x.com") == LeadStatus.SUBMITTED

def test_recover_attempting_to_needs_review(tmp_path):
    L = make_ledger(tmp_path)
    L.add_lead(LeadRecord("Ada", "a@x.com", True))
    L.mark_attempting("a@x.com")
    recovered = L.recover_attempting()                   # simulate crash + restart
    assert recovered == ["a@x.com"]
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    assert L.next_pending() is None                      # never auto-resubmitted

def test_count_submitted_today_uses_local_day(tmp_path):
    L = make_ledger(tmp_path)
    L.add_lead(LeadRecord("Ada", "a@x.com", True))
    L.mark_attempting("a@x.com"); L.mark_submitted("a@x.com", Outcome.FORM_ACCEPTED)
    assert L.count_submitted_today() == 1

def test_pause_flag_roundtrip(tmp_path):
    L = make_ledger(tmp_path)
    assert L.is_paused() is False
    L.set_paused(True, reason="canary missed")
    assert L.is_paused() is True
    L.set_paused(False)
    assert L.is_paused() is False

def test_canary_lifecycle(tmp_path):
    L = make_ledger(tmp_path)
    cid = L.add_canary_run("canary-ab12@d.com")
    assert L.get_canary_status(cid) == CanaryStatus.PENDING
    L.confirm_canary("canary-ab12@d.com")
    assert L.get_canary_status(cid) == CanaryStatus.CONFIRMED

def test_submitted_since_count_for_canary_cadence(tmp_path):
    L = make_ledger(tmp_path)
    for e in ["a@x.com", "b@x.com"]:
        L.add_lead(LeadRecord("N", e, True)); L.mark_attempting(e)
        L.mark_submitted(e, Outcome.FORM_ACCEPTED)
    assert L.total_submitted() == 2

def test_consecutive_canary_misses_counts_trailing_misses(tmp_path):
    L = make_ledger(tmp_path)
    L.add_canary_run("a@d.com"); L.confirm_canary("a@d.com")
    c2 = L.add_canary_run("b@d.com"); L.mark_canary_missed(c2)
    c3 = L.add_canary_run("c@d.com"); L.mark_canary_missed(c3)
    assert L.consecutive_canary_misses() == 2
    L.add_canary_run("d@d.com"); L.confirm_canary("d@d.com")   # a confirm resets the streak
    assert L.consecutive_canary_misses() == 0

def test_count_status(tmp_path):
    L = make_ledger(tmp_path)
    L.add_lead(LeadRecord("A", "a@x.com", True))
    L.add_lead(LeadRecord("B", "b@x.com", True))
    assert L.count_status(LeadStatus.PENDING) == 2
    L.mark_attempting("a@x.com"); L.mark_submitted("a@x.com", Outcome.FORM_ACCEPTED)
    assert L.count_status(LeadStatus.PENDING) == 1
    assert L.count_status(LeadStatus.SUBMITTED) == 1
