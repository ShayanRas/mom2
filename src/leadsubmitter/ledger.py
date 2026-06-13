# src/leadsubmitter/ledger.py
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional
from zoneinfo import ZoneInfo

from .models import LeadRecord, LeadStatus, Outcome, CanaryStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  email_norm  TEXT PRIMARY KEY,
  first_name  TEXT NOT NULL,
  email       TEXT NOT NULL,
  source_id   TEXT,
  status      TEXT NOT NULL,
  outcome     TEXT,
  first_seen  TEXT NOT NULL,
  last_attempt TEXT,
  attempts    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS canary_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  probe_email  TEXT NOT NULL,
  sent_at      TEXT NOT NULL,
  confirmed_at TEXT,
  status       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, email_norm TEXT, kind TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS service_state ( key TEXT PRIMARY KEY, value TEXT );
CREATE TABLE IF NOT EXISTS meta_cursors (
  form_id TEXT PRIMARY KEY,
  last_created_epoch INTEGER NOT NULL
);
"""


@dataclass
class LeadRow:
    email_norm: str
    first_name: str
    email: str
    source_id: Optional[str]
    status: LeadStatus


class Ledger:
    def __init__(self, db_path, clock: Callable[[], datetime] = None,
                 tz: str = "America/Toronto"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the submitter thread uses the Ledger built on the main
        # thread (sequential handoff — never used by two threads at once); the fetcher
        # thread gets its OWN Ledger instance. WAL + busy_timeout make the two
        # connections safe concurrent readers/writers.
        self.db = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.tz = ZoneInfo(tz)

    def _now_iso(self) -> str:
        return self.clock().astimezone(timezone.utc).isoformat()

    def record_event(self, kind: str, detail: str = "", email_norm: str = None):
        self.db.execute("INSERT INTO events(ts, email_norm, kind, detail) VALUES (?,?,?,?)",
                        (self._now_iso(), email_norm, kind, detail))
        self.db.commit()

    # ---- leads ----
    def add_lead(self, lead: LeadRecord) -> LeadStatus:
        status = LeadStatus.PENDING if lead.consent else LeadStatus.SKIPPED_NO_CONSENT
        cur = self.db.execute(
            "INSERT INTO leads(email_norm, first_name, email, source_id, status, first_seen)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(email_norm) DO NOTHING",
            (lead.email_norm, lead.first_name, lead.email, lead.source_id,
             status.value, self._now_iso()))
        self.db.commit()
        return status if cur.rowcount == 1 else LeadStatus.DUPLICATE

    def next_pending(self) -> Optional[LeadRow]:
        r = self.db.execute(
            "SELECT * FROM leads WHERE status=? ORDER BY first_seen, rowid LIMIT 1",
            (LeadStatus.PENDING.value,)).fetchone()
        if not r:
            return None
        return LeadRow(r["email_norm"], r["first_name"], r["email"],
                       r["source_id"], LeadStatus(r["status"]))

    def _set_status(self, email_norm: str, status: LeadStatus, outcome: Outcome = None,
                    bump_attempt: bool = False):
        if bump_attempt:
            self.db.execute(
                "UPDATE leads SET status=?, outcome=?, last_attempt=?, attempts=attempts+1"
                " WHERE email_norm=?",
                (status.value, outcome.value if outcome else None, self._now_iso(), email_norm))
        else:
            self.db.execute("UPDATE leads SET status=?, outcome=? WHERE email_norm=?",
                            (status.value, outcome.value if outcome else None, email_norm))
        self.db.commit()

    def mark_attempting(self, email_norm: str):
        self._set_status(email_norm, LeadStatus.ATTEMPTING, bump_attempt=True)

    def mark_submitted(self, email_norm: str, outcome: Outcome):
        self._set_status(email_norm, LeadStatus.SUBMITTED, outcome=outcome)

    def mark_failed(self, email_norm: str, outcome: Outcome, detail: str = ""):
        self._set_status(email_norm, LeadStatus.FAILED, outcome=outcome)
        self.record_event("submit_failed", detail, email_norm)

    def attempts_for(self, email_norm: str) -> int:
        r = self.db.execute("SELECT attempts FROM leads WHERE email_norm=?",
                            (email_norm,)).fetchone()
        return r["attempts"] if r else 0

    def requeue(self, email_norm: str, reset_attempts: bool = False):
        """Put a lead back to PENDING for another paced attempt. attempts is preserved so
        retries stay bounded (reset_attempts=True gives a manual re-queue a fresh budget)."""
        if reset_attempts:
            self.db.execute(
                "UPDATE leads SET status=?, outcome=NULL, attempts=0 WHERE email_norm=?",
                (LeadStatus.PENDING.value, email_norm))
            self.db.commit()
        else:
            self._set_status(email_norm, LeadStatus.PENDING)

    def recover_attempting(self) -> List[str]:
        rows = self.db.execute("SELECT email_norm FROM leads WHERE status=?",
                               (LeadStatus.ATTEMPTING.value,)).fetchall()
        emails = [r["email_norm"] for r in rows]
        for e in emails:
            self._set_status(e, LeadStatus.NEEDS_REVIEW)
            self.record_event("recovered_to_needs_review", "crash recovery", e)
        return emails

    def get_status(self, email_norm: str) -> Optional[LeadStatus]:
        r = self.db.execute("SELECT status FROM leads WHERE email_norm=?",
                            (email_norm,)).fetchone()
        return LeadStatus(r["status"]) if r else None

    def count_submitted_today(self) -> int:
        # Keyed off last_attempt (set at mark_attempting); attempt and submit happen in the same
        # tick, so for the daily-cap purpose this equals the submit day in all practical cases.
        today = self.clock().astimezone(self.tz).date().isoformat()
        rows = self.db.execute(
            "SELECT last_attempt FROM leads WHERE status=?",
            (LeadStatus.SUBMITTED.value,)).fetchall()
        n = 0
        for r in rows:
            if r["last_attempt"]:
                local_day = datetime.fromisoformat(r["last_attempt"]).astimezone(self.tz).date()
                if local_day.isoformat() == today:
                    n += 1
        return n

    def total_submitted(self) -> int:
        return self.db.execute("SELECT COUNT(*) c FROM leads WHERE status=?",
                               (LeadStatus.SUBMITTED.value,)).fetchone()["c"]

    def count_status(self, status) -> int:
        value = status.value if hasattr(status, "value") else status
        return self.db.execute("SELECT COUNT(*) c FROM leads WHERE status=?",
                               (value,)).fetchone()["c"]

    # ---- pause flag ----
    def set_paused(self, paused: bool, reason: str = ""):
        self.db.execute("INSERT INTO service_state(key, value) VALUES('paused', ?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ("1" if paused else "0",))
        self.db.commit()
        self.record_event("paused" if paused else "resumed", reason)

    def is_paused(self) -> bool:
        r = self.db.execute("SELECT value FROM service_state WHERE key='paused'").fetchone()
        return bool(r and r["value"] == "1")

    # ---- generic service state ----
    def get_state(self, key: str) -> Optional[str]:
        r = self.db.execute("SELECT value FROM service_state WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def set_state(self, key: str, value: str):
        self.db.execute("INSERT INTO service_state(key, value) VALUES (?,?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    # ---- meta fetch cursors ----
    def get_cursor(self, form_id: str) -> Optional[int]:
        r = self.db.execute("SELECT last_created_epoch FROM meta_cursors WHERE form_id=?",
                            (form_id,)).fetchone()
        return r["last_created_epoch"] if r else None

    def set_cursor(self, form_id: str, epoch: int):
        self.db.execute(
            "INSERT INTO meta_cursors(form_id, last_created_epoch) VALUES (?,?)"
            " ON CONFLICT(form_id) DO UPDATE SET last_created_epoch=excluded.last_created_epoch",
            (form_id, epoch))
        self.db.commit()

    # ---- canary ----
    def add_canary_run(self, probe_email: str) -> int:
        cur = self.db.execute(
            "INSERT INTO canary_runs(probe_email, sent_at, status) VALUES (?,?,?)",
            (probe_email, self._now_iso(), CanaryStatus.PENDING.value))
        self.db.commit()
        return cur.lastrowid

    def confirm_canary(self, probe_email: str):
        self.db.execute(
            "UPDATE canary_runs SET status=?, confirmed_at=? WHERE probe_email=? AND status=?",
            (CanaryStatus.CONFIRMED.value, self._now_iso(), probe_email,
             CanaryStatus.PENDING.value))
        self.db.commit()

    def mark_canary_missed(self, canary_id: int):
        self.db.execute("UPDATE canary_runs SET status=? WHERE id=?",
                        (CanaryStatus.MISSED.value, canary_id))
        self.db.commit()

    def get_canary_status(self, canary_id: int) -> Optional[CanaryStatus]:
        r = self.db.execute("SELECT status FROM canary_runs WHERE id=?",
                            (canary_id,)).fetchone()
        return CanaryStatus(r["status"]) if r else None

    def pending_canaries(self):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM canary_runs WHERE status=?", (CanaryStatus.PENDING.value,)).fetchall()]

    def consecutive_canary_misses(self) -> int:
        """Trailing 'missed' runs since the most recent 'confirmed' (pending ignored).
        Ordered by id (monotonic) so it's deterministic even when sent_at ties."""
        rows = self.db.execute(
            "SELECT status FROM canary_runs WHERE status IN (?, ?) ORDER BY id DESC",
            (CanaryStatus.MISSED.value, CanaryStatus.CONFIRMED.value)).fetchall()
        n = 0
        for r in rows:
            if r["status"] == CanaryStatus.MISSED.value:
                n += 1
            else:
                break
        return n
