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

def test_wal_mode_and_cross_thread(tmp_path):
    import threading
    L = Ledger(tmp_path / "l.db")
    mode = L.db.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    # a second connection (as the fetcher thread will have) sees the first's commit
    L.add_lead(LeadRecord("A", "a@x.com", True))
    L2 = Ledger(tmp_path / "l.db")
    assert L2.get_status("a@x.com") == LeadStatus.PENDING
    # the connection is usable from another thread (submitter thread uses main's Ledger)
    err = []
    def use():
        try:
            L.get_status("a@x.com")
        except Exception as e:
            err.append(e)
    t = threading.Thread(target=use); t.start(); t.join()
    assert err == []


def test_meta_cursor_roundtrip(tmp_path):
    L = Ledger(tmp_path / "l.db")
    assert L.get_cursor("form1") is None
    L.set_cursor("form1", 1750000000)
    assert L.get_cursor("form1") == 1750000000
    L.set_cursor("form1", 1750000099)          # upsert
    assert L.get_cursor("form1") == 1750000099


def test_add_lead_upsert_dedupes(tmp_path):
    L = Ledger(tmp_path / "l.db")
    assert L.add_lead(LeadRecord("A", "a2@x.com", True)) == LeadStatus.PENDING
    assert L.add_lead(LeadRecord("A", "a2@x.com", True)) == LeadStatus.DUPLICATE
    assert L.add_lead(LeadRecord("B", "b2@x.com", False)) == LeadStatus.SKIPPED_NO_CONSENT


def test_service_state_roundtrip(tmp_path):
    L = Ledger(tmp_path / "l.db")
    assert L.get_state("next_allowed_submit_at") is None
    L.set_state("next_allowed_submit_at", "2026-06-12T10:00:00+00:00")
    assert L.get_state("next_allowed_submit_at") == "2026-06-12T10:00:00+00:00"


def test_existing_v1_db_gains_meta_cursors_without_data_loss(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    raw = sqlite3.connect(db)
    raw.executescript("""
      CREATE TABLE leads (email_norm TEXT PRIMARY KEY, first_name TEXT NOT NULL,
        email TEXT NOT NULL, source_id TEXT, status TEXT NOT NULL, outcome TEXT,
        first_seen TEXT NOT NULL, last_attempt TEXT, attempts INTEGER NOT NULL DEFAULT 0);
      INSERT INTO leads VALUES ('a@x.com','A','a@x.com',NULL,'submitted',NULL,'2026-06-01',NULL,1);
    """)
    raw.commit(); raw.close()
    L = Ledger(db)
    assert L.get_status("a@x.com") == LeadStatus.SUBMITTED   # old data intact
    L.set_cursor("f", 1)                                      # new table exists
    assert L.get_cursor("f") == 1
