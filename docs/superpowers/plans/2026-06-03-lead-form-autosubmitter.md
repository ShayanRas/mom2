# Lead-Form Auto-Submitter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a 24/7 Windows service that submits consented leads into the live Landingi form past invisible reCAPTCHA v3 (already validated), with at-most-once idempotency, human pacing, and a canary health monitor that auto-pauses + alerts when submissions stop landing.

**Architecture:** A single long-running Python process orchestrates isolated components behind clean seams: a `LeadSource` (file drop) feeds a SQLite `Ledger` (dedupe + state machine); a `Scheduler` gates submissions to human pace; a Patchright `Submitter` drives native Windows Chrome through the proven flow (fill `first_name`/`email`/consent, leave `_name_` honeypot empty, success = `302 → /send?hash=`); a `Canary` submits plain catch-all addresses and confirms delivery via IMAP, auto-pausing on misses; a `Notifier` sends Telegram/email alerts. Pure logic (state transitions, pacing, success-classification, address generation) is unit-tested; the thin browser glue is exercised by an opt-in live test.

**Tech Stack:** Python 3.11+ (3.13 validated on the operator's Windows box; `tomllib` requires ≥3.11), Patchright (`channel="chrome"`), SQLite (stdlib `sqlite3`), `tomllib`/`zoneinfo`/`imaplib`/`smtplib`/`urllib` (stdlib), pytest. Only third-party deps: `patchright`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-06-03-lead-form-autosubmitter-design.md`
**Validation:** `spikes/submit_test/RESULT.md` (live spike — approach proven end-to-end)

---

## File Structure

```
pyproject.toml                         # project metadata + deps + pytest config
config.example.toml                    # documented config template
.env.example                           # secrets template (gitignored when copied to .env)
README.md                              # setup + run instructions
src/leadsubmitter/
  __init__.py
  models.py        # LeadRecord, enums (LeadStatus/Outcome/CanaryStatus), SubmitResult
  config.py        # Config dataclass + load_config(toml + env secrets)
  leadsource.py    # LeadSource ABC + FileLeadSource (CSV/JSONL drop dir)
  ledger.py        # SQLite ledger: dedupe, state machine, canary rows, events, pause flag
  scheduler.py     # pure pacing decisions (active hours, jitter gap, daily cap)
  submitter.py     # classify_result/fill_plan (pure) + PatchrightSubmitter (browser glue)
  canary.py        # probe-address generation + InboxReader (IMAP) + Canary orchestration
  notifier.py      # Notifier ABC + Telegram/Email/Console impls + make_notifier
  service.py       # Service: startup recovery, ingest, tick, run loop, pause handling
  __main__.py      # entrypoint: python -m leadsubmitter
tests/
  test_models.py  test_config.py  test_leadsource.py  test_ledger.py
  test_scheduler.py  test_submitter.py  test_canary.py  test_notifier.py  test_service.py
  test_submitter_live.py             # opt-in (-m live) — hits the real form, off by default
docs/ops/windows-task-scheduler.md    # 24/7 service wiring
```

**Boundaries:** `submitter` knows nothing about leads' origin; `leadsource` knows nothing about browsers; only `canary` + `service` judge health. Every component is constructed with its dependencies injected (clock, rng, readers) so tests are deterministic.

---

## Conventions (apply to every task)

- **Clock & randomness are injected.** Components take `clock: Callable[[], datetime]` and `rng: random.Random`. Never call `datetime.now()` or module-level `random` inside logic. This keeps tests deterministic and matches the spec's resume-safety mindset.
- **Timestamps** are stored as ISO-8601 strings in UTC; "today" for the daily cap is computed in the configured timezone.
- **Run commands from the repo root.** Tests use `pytest`. Source is importable as `leadsubmitter` via `src/` layout (configured in `pyproject.toml`).
- **Commit after every task** with the message shown.

---

### Task 1: Project scaffold

**Files:**
- Create: `pyproject.toml`
- Create: `src/leadsubmitter/__init__.py`
- Create: `tests/test_smoke.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_smoke.py
def test_package_imports():
    import leadsubmitter
    assert leadsubmitter.__version__ == "0.1.0"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_smoke.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter'`

- [ ] **Step 3: Create the package and config**

```toml
# pyproject.toml
[project]
name = "leadsubmitter"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["patchright>=1.40"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
pythonpath = ["src"]
markers = ["live: hits the real Landingi form / external services (run explicitly)"]
addopts = "-m 'not live'"
```

```python
# src/leadsubmitter/__init__.py
__version__ = "0.1.0"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_smoke.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml src/leadsubmitter/__init__.py tests/test_smoke.py
git commit -m "chore: scaffold leadsubmitter package"
```

---

### Task 2: Domain models

**Files:**
- Create: `src/leadsubmitter/models.py`
- Test: `tests/test_models.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_models.py
from leadsubmitter.models import LeadRecord, LeadStatus, Outcome, CanaryStatus, SubmitResult

def test_email_norm_lowercases_and_strips():
    lead = LeadRecord(first_name="Ada", email="  Ada@Example.COM ", consent=True)
    assert lead.email_norm == "ada@example.com"

def test_lead_defaults():
    lead = LeadRecord(first_name="Ada", email="a@b.com", consent=True)
    assert lead.source_id is None

def test_enums_have_string_values():
    assert LeadStatus.NEEDS_REVIEW.value == "needs_review"
    assert Outcome.FORM_ACCEPTED.value == "form_accepted"
    assert CanaryStatus.MISSED.value == "missed"

def test_submit_result_defaults():
    r = SubmitResult(outcome=Outcome.FORM_ACCEPTED, final_url="https://x/send?hash=1")
    assert r.detail == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_models.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.models'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/models.py
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class LeadStatus(str, Enum):
    PENDING = "pending"
    ATTEMPTING = "attempting"
    SUBMITTED = "submitted"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"
    SKIPPED_NO_CONSENT = "skipped_no_consent"
    DUPLICATE = "duplicate"


class Outcome(str, Enum):
    FORM_ACCEPTED = "form_accepted"   # page-observed success (302 -> /send?hash=)
    REJECTED = "rejected"             # submitted but no success signal
    V2_CHALLENGE = "v2_challenge"     # unexpected visible challenge appeared
    ERROR = "error"                   # exception / timeout during submit


class CanaryStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    MISSED = "missed"


@dataclass
class LeadRecord:
    first_name: str
    email: str
    consent: bool
    source_id: Optional[str] = None

    @property
    def email_norm(self) -> str:
        return self.email.strip().lower()


@dataclass
class SubmitResult:
    outcome: Outcome
    final_url: Optional[str] = None
    detail: str = ""
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_models.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/models.py tests/test_models.py
git commit -m "feat: domain models and enums"
```

---

### Task 3: Config loader

**Files:**
- Create: `src/leadsubmitter/config.py`
- Create: `config.example.toml`
- Create: `.env.example`
- Test: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_config.py
import os
from pathlib import Path
from leadsubmitter.config import load_config

TOML = """
target_url = "https://www.baharehvajed.ca/"
success_marker = "/send?hash="
timezone = "America/Toronto"

[paths]
leads_dir = "data/leads"
processed_dir = "data/processed"
db_path = "data/ledger.sqlite3"
profile_dir = "data/chrome-profile"

[pacing]
active_start_hour = 9
active_end_hour = 21
daily_cap = 30
min_gap_seconds = 120
max_gap_seconds = 900
browser_restart_every = 10

[canary]
domain = "canary.example.com"
sender_match = "baharehvajed.com"
confirm_timeout_seconds = 600
every_n_leads = 8
imap_host = "imap.example.com"

[notifier]
kind = "console"
"""

def test_load_config_parses_and_reads_env_secrets(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    monkeypatch.setenv("LS_IMAP_USER", "inbox@example.com")
    monkeypatch.setenv("LS_IMAP_PASSWORD", "secret")
    monkeypatch.setenv("LS_TELEGRAM_TOKEN", "tok")
    monkeypatch.setenv("LS_TELEGRAM_CHAT_ID", "123")

    cfg = load_config(cfg_file)

    assert cfg.target_url == "https://www.baharehvajed.ca/"
    assert cfg.success_marker == "/send?hash="
    assert cfg.pacing.daily_cap == 30
    assert cfg.canary.domain == "canary.example.com"
    assert cfg.canary.imap_user == "inbox@example.com"
    assert cfg.canary.imap_password == "secret"
    assert cfg.notifier.telegram_token == "tok"
    assert cfg.notifier.telegram_chat_id == "123"

def test_missing_secret_is_empty_string(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert cfg.canary.imap_password == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_config.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.config'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/config.py
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Paths:
    leads_dir: str
    processed_dir: str
    db_path: str
    profile_dir: str


@dataclass
class Pacing:
    active_start_hour: int
    active_end_hour: int
    daily_cap: int
    min_gap_seconds: int
    max_gap_seconds: int
    browser_restart_every: int


@dataclass
class CanaryCfg:
    domain: str
    sender_match: str
    confirm_timeout_seconds: int
    every_n_leads: int
    imap_host: str
    miss_threshold: int = 2                 # consecutive misses before auto-pause (spec §7)
    folders: tuple = ("INBOX", "Junk")      # search Inbox AND Junk to avoid false misses
    imap_user: str = ""
    imap_password: str = ""


@dataclass
class NotifierCfg:
    kind: str                       # "console" | "telegram" | "email"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_to: str = ""


@dataclass
class Config:
    target_url: str
    success_marker: str
    timezone: str
    paths: Paths
    pacing: Pacing
    canary: CanaryCfg
    notifier: NotifierCfg


def load_config(path: Path) -> Config:
    data = tomllib.loads(Path(path).read_text())
    p = data["paths"]
    pac = data["pacing"]
    can = data["canary"]
    notif = data.get("notifier", {"kind": "console"})
    return Config(
        target_url=data["target_url"],
        success_marker=data.get("success_marker", "/send?hash="),
        timezone=data.get("timezone", "America/Toronto"),
        paths=Paths(p["leads_dir"], p["processed_dir"], p["db_path"], p["profile_dir"]),
        pacing=Pacing(pac["active_start_hour"], pac["active_end_hour"], pac["daily_cap"],
                      pac["min_gap_seconds"], pac["max_gap_seconds"], pac["browser_restart_every"]),
        canary=CanaryCfg(
            domain=can["domain"], sender_match=can["sender_match"],
            confirm_timeout_seconds=can["confirm_timeout_seconds"],
            every_n_leads=can["every_n_leads"], imap_host=can["imap_host"],
            miss_threshold=can.get("miss_threshold", 2),
            folders=tuple(can.get("folders", ["INBOX", "Junk"])),
            imap_user=os.environ.get("LS_IMAP_USER", ""),
            imap_password=os.environ.get("LS_IMAP_PASSWORD", ""),
        ),
        notifier=NotifierCfg(
            kind=notif.get("kind", "console"),
            telegram_token=os.environ.get("LS_TELEGRAM_TOKEN", ""),
            telegram_chat_id=os.environ.get("LS_TELEGRAM_CHAT_ID", ""),
            smtp_host=notif.get("smtp_host", ""),
            smtp_port=notif.get("smtp_port", 587),
            smtp_user=os.environ.get("LS_SMTP_USER", ""),
            smtp_password=os.environ.get("LS_SMTP_PASSWORD", ""),
            email_to=notif.get("email_to", ""),
        ),
    )
```

- [ ] **Step 4: Create the example templates**

```toml
# config.example.toml  (copy to config.toml and edit)
target_url = "https://www.baharehvajed.ca/"
success_marker = "/send?hash="
timezone = "America/Toronto"

[paths]
leads_dir = "data/leads"            # drop CSV/JSONL lead files here
processed_dir = "data/processed"    # consumed files are moved here
db_path = "data/ledger.sqlite3"
profile_dir = "data/chrome-profile" # persistent warmed Chrome profile

[pacing]
active_start_hour = 9               # only submit 09:00–21:00 local
active_end_hour = 21
daily_cap = 30
min_gap_seconds = 120              # human gap between leads
max_gap_seconds = 900
browser_restart_every = 10         # restart Chrome every N submits

[canary]
domain = "canary.yourdomain.com"   # catch-all -> one inbox; PLAIN local-parts only
sender_match = "baharehvajed.com"  # funnel sender (info@baharehvajed.com — note .com)
confirm_timeout_seconds = 1200     # ~20 min; measure real funnel latency and tune
every_n_leads = 8                  # run a canary roughly every N real submits
miss_threshold = 2                 # consecutive misses before auto-pause (1 miss = warning)
folders = ["INBOX", "Junk"]        # search both so a spam-foldered email still PASSES
imap_host = "imap.yourmail.com"    # the DESTINATION mailbox the catch-all forwards to

[notifier]
kind = "telegram"                  # console | telegram | email
```

```bash
# .env.example  (copy to .env — secrets only; never commit .env)
LS_IMAP_USER=inbox@yourdomain.com
LS_IMAP_PASSWORD=app-password-here
LS_TELEGRAM_TOKEN=123456:abc
LS_TELEGRAM_CHAT_ID=123456789
# LS_SMTP_USER / LS_SMTP_PASSWORD only if notifier.kind = "email"
```

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_config.py -v`
Expected: PASS (2 tests)

- [ ] **Step 6: Commit**

```bash
git add src/leadsubmitter/config.py config.example.toml .env.example tests/test_config.py
git commit -m "feat: config loader with env-backed secrets"
```

---

### Task 4: LeadSource interface + file drop

**Files:**
- Create: `src/leadsubmitter/leadsource.py`
- Test: `tests/test_leadsource.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_leadsource.py
from pathlib import Path
from leadsubmitter.leadsource import FileLeadSource

def test_reads_csv_and_jsonl_and_normalizes(tmp_path):
    leads_dir = tmp_path / "leads"
    processed = tmp_path / "processed"
    leads_dir.mkdir()
    (leads_dir / "a.csv").write_text(
        "first_name,email,consent\nAda,Ada@Example.com,true\nBob,bob@x.com,false\n"
    )
    (leads_dir / "b.jsonl").write_text(
        '{"first_name": "Cy", "email": "cy@x.com", "consent": true, "source_id": "meta-9"}\n'
    )
    src = FileLeadSource(leads_dir, processed)

    leads = list(src.fetch())

    emails = sorted(l.email_norm for l in leads)
    assert emails == ["ada@example.com", "bob@x.com", "cy@x.com"]
    cy = next(l for l in leads if l.email_norm == "cy@x.com")
    assert cy.source_id == "meta-9" and cy.consent is True
    bob = next(l for l in leads if l.email_norm == "bob@x.com")
    assert bob.consent is False

def test_consumed_files_move_to_processed(tmp_path):
    leads_dir = tmp_path / "leads"; processed = tmp_path / "processed"
    leads_dir.mkdir()
    (leads_dir / "a.csv").write_text("first_name,email,consent\nAda,a@b.com,true\n")
    src = FileLeadSource(leads_dir, processed)

    list(src.fetch())

    assert not (leads_dir / "a.csv").exists()
    assert (processed / "a.csv").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_leadsource.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.leadsource'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/leadsource.py
import csv
import json
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator

from .models import LeadRecord


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


class LeadSource(ABC):
    @abstractmethod
    def fetch(self) -> Iterator[LeadRecord]:
        """Yield normalized lead records. Implementations must not raise on a single bad row."""


class FileLeadSource(LeadSource):
    """Reads *.csv and *.jsonl from a drop directory, then moves consumed files aside."""

    def __init__(self, leads_dir, processed_dir):
        self.leads_dir = Path(leads_dir)
        self.processed_dir = Path(processed_dir)

    def fetch(self) -> Iterator[LeadRecord]:
        self.processed_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(self.leads_dir.glob("*")):
            if path.suffix.lower() not in {".csv", ".jsonl"}:
                continue
            yield from self._read_file(path)
            shutil.move(str(path), str(self.processed_dir / path.name))

    def _read_file(self, path: Path) -> Iterator[LeadRecord]:
        if path.suffix.lower() == ".csv":
            for row in csv.DictReader(path.open(newline="", encoding="utf-8-sig")):
                yield LeadRecord(
                    first_name=(row.get("first_name") or "").strip(),
                    email=(row.get("email") or "").strip(),
                    consent=_as_bool(row.get("consent")),
                    source_id=(row.get("source_id") or None),
                )
        else:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                yield LeadRecord(
                    first_name=(obj.get("first_name") or "").strip(),
                    email=(obj.get("email") or "").strip(),
                    consent=_as_bool(obj.get("consent")),
                    source_id=obj.get("source_id"),
                )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_leadsource.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/leadsource.py tests/test_leadsource.py
git commit -m "feat: file-drop LeadSource (CSV/JSONL)"
```

---

### Task 5: SQLite Ledger (state machine + idempotency)

**Files:**
- Create: `src/leadsubmitter/ledger.py`
- Test: `tests/test_ledger.py`

- [ ] **Step 1: Write the failing test**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_ledger.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.ledger'`

- [ ] **Step 3: Write minimal implementation**

```python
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
        self.db = sqlite3.connect(str(db_path))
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
        existing = self.db.execute(
            "SELECT status FROM leads WHERE email_norm=?", (lead.email_norm,)).fetchone()
        if existing:
            return LeadStatus.DUPLICATE
        status = LeadStatus.PENDING if lead.consent else LeadStatus.SKIPPED_NO_CONSENT
        self.db.execute(
            "INSERT INTO leads(email_norm, first_name, email, source_id, status, first_seen)"
            " VALUES (?,?,?,?,?,?)",
            (lead.email_norm, lead.first_name, lead.email, lead.source_id,
             status.value, self._now_iso()))
        self.db.commit()
        return status

    def next_pending(self) -> Optional[LeadRow]:
        r = self.db.execute(
            "SELECT * FROM leads WHERE status=? ORDER BY first_seen LIMIT 1",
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_ledger.py -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/ledger.py tests/test_ledger.py
git commit -m "feat: SQLite ledger with at-most-once state machine"
```

---

### Task 6: Scheduler (human pacing — pure logic)

**Files:**
- Create: `src/leadsubmitter/scheduler.py`
- Test: `tests/test_scheduler.py`

- [ ] **Step 1: Write the failing test**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.scheduler'`

- [ ] **Step 3: Write minimal implementation**

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_scheduler.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/scheduler.py tests/test_scheduler.py
git commit -m "feat: pure human-pacing scheduler logic"
```

---

### Task 7: Submitter (pure classification + Patchright glue)

**Files:**
- Create: `src/leadsubmitter/submitter.py`
- Test: `tests/test_submitter.py`
- Test: `tests/test_submitter_live.py`

- [ ] **Step 1: Write the failing test (pure logic only)**

```python
# tests/test_submitter.py
from leadsubmitter.submitter import classify_result, fill_plan
from leadsubmitter.models import LeadRecord, Outcome

def test_classify_success_on_send_marker():
    r = classify_result("https://www.baharehvajed.ca/send?hash=abc", "/send?hash=")
    assert r == Outcome.FORM_ACCEPTED

def test_classify_rejected_when_no_marker():
    r = classify_result("https://www.baharehvajed.ca/", "/send?hash=")
    assert r == Outcome.REJECTED

def test_classify_rejected_on_none_url():
    assert classify_result(None, "/send?hash=") == Outcome.REJECTED

def test_fill_plan_excludes_honeypot_and_includes_fields():
    lead = LeadRecord("Ada Lovelace", "ada@x.com", True)
    plan = fill_plan(lead)
    assert plan["text_fields"]['input[name="first_name"]'] == "Ada Lovelace"
    assert plan["text_fields"]['input[name="email"]'] == "ada@x.com"
    assert plan["consent_selector"] == 'input[name="field[31]"]'
    # honeypot must never be in the plan
    assert all("_name_" not in sel for sel in plan["text_fields"])

def test_fill_plan_defaults_blank_name_to_friend():
    # spec §5: first_name is required; empty/missing -> neutral default, never a blank field
    plan = fill_plan(LeadRecord("   ", "ada@x.com", True))
    assert plan["text_fields"]['input[name="first_name"]'] == "Friend"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_submitter.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.submitter'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/submitter.py
import time
from typing import Optional

from .models import LeadRecord, Outcome, SubmitResult

# Selectors confirmed by the 2026-06-03 spike (spikes/submit_test/RESULT.md)
FIRST_NAME_SEL = 'input[name="first_name"]'
EMAIL_SEL = 'input[name="email"]'
CONSENT_SEL = 'input[name="field[31]"]'
SUBMIT_SEL = 'form button[type="submit"]'
HONEYPOT_SEL = 'input[name="_name_"]'  # MUST be left empty — never filled


def classify_result(final_url: Optional[str], success_marker: str) -> Outcome:
    if final_url and success_marker in final_url:
        return Outcome.FORM_ACCEPTED
    return Outcome.REJECTED


def effective_name(first_name: str) -> str:
    """first_name is required by the form (spec §5); fall back rather than submit blank."""
    return first_name.strip() or "Friend"


def fill_plan(lead: LeadRecord) -> dict:
    """Pure description of what to fill — honeypot deliberately excluded."""
    return {
        "text_fields": {FIRST_NAME_SEL: effective_name(lead.first_name), EMAIL_SEL: lead.email},
        "consent_selector": CONSENT_SEL,
        "submit_selector": SUBMIT_SEL,
    }


class PatchrightSubmitter:
    """Drives native Windows Chrome through the proven submit flow.

    Thin IO glue around the pure logic above. Covered by the opt-in live test,
    not unit tests (we never spam the funnel in CI).
    """

    def __init__(self, config, rng):
        self.config = config
        self.rng = rng
        self._pw = None
        self._ctx = None
        self._submits_since_restart = 0

    def _ensure_browser(self):
        if self._ctx is not None:
            return
        from patchright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            self.config.paths.profile_dir, channel="chrome", headless=False,
            no_viewport=True, args=["--start-maximized"])

    def restart_browser(self):
        self.close()
        self._submits_since_restart = 0
        self._ensure_browser()

    def close(self):
        try:
            if self._ctx:
                self._ctx.close()
            if self._pw:
                self._pw.stop()
        finally:
            self._ctx = None
            self._pw = None

    def submit(self, lead: LeadRecord) -> SubmitResult:
        return self._submit_fields(lead.first_name, lead.email)

    def submit_raw(self, first_name: str, email: str) -> SubmitResult:
        """Used by the canary with a synthetic identity."""
        return self._submit_fields(first_name, email)

    def _human_type(self, page, selector: str, text: str):
        el = page.locator(selector).first
        el.click()
        el.type(text, delay=self.rng.randint(90, 160))

    def _detect_v2_challenge(self, page) -> bool:
        # Defensive: the spike found NO v2 fallback on this page, but if the v3 score drops a v2
        # challenge widget could appear. Best-effort visible-widget check (spec §6/§8).
        try:
            return page.locator(
                'iframe[src*="recaptcha"][src*="bframe"], iframe[title*="recaptcha challenge" i]'
            ).count() > 0
        except Exception:
            return False

    def _submit_fields(self, first_name: str, email: str) -> SubmitResult:
        self._ensure_browser()
        page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        try:
            page.goto(self.config.target_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(self.rng.randint(2500, 4500))
            self._human_type(page, FIRST_NAME_SEL, effective_name(first_name))
            page.wait_for_timeout(self.rng.randint(600, 1200))
            self._human_type(page, EMAIL_SEL, email)
            page.wait_for_timeout(self.rng.randint(500, 1000))
            page.locator(CONSENT_SEL).first.check(force=True)
            # Honeypot is never touched.
            page.wait_for_timeout(self.rng.randint(800, 1500))
            try:
                with page.expect_response(lambda r: "/submit/" in r.url, timeout=20000):
                    page.locator(SUBMIT_SEL).first.click()
            except Exception:
                pass
            page.wait_for_timeout(5000)
            final_url = page.url
            outcome = classify_result(final_url, self.config.success_marker)
            if outcome != Outcome.FORM_ACCEPTED and self._detect_v2_challenge(page):
                outcome = Outcome.V2_CHALLENGE
            result = SubmitResult(outcome=outcome, final_url=final_url)
        except Exception as exc:  # noqa: BLE001
            return SubmitResult(outcome=Outcome.ERROR, final_url=None, detail=str(exc))
        # Restart is OUTSIDE the submit try so a restart failure cannot mask a real result.
        self._submits_since_restart += 1
        if self._submits_since_restart >= self.config.pacing.browser_restart_every:
            try:
                self.restart_browser()
            except Exception:
                pass
        return result
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_submitter.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Write the opt-in live test (skipped by default)**

```python
# tests/test_submitter_live.py
import os
import random
import pytest
from leadsubmitter.config import load_config
from leadsubmitter.submitter import PatchrightSubmitter
from leadsubmitter.models import Outcome

pytestmark = pytest.mark.live

def test_live_submit_lands_a_canary(tmp_path):
    """Run explicitly:  pytest -m live tests/test_submitter_live.py
    Requires config.toml and a valid LS_LIVE_EMAIL you can watch land in the dashboard."""
    cfg = load_config("config.toml")
    email = os.environ["LS_LIVE_EMAIL"]            # a real, plain address you control
    sub = PatchrightSubmitter(cfg, random.Random())
    try:
        result = sub.submit_raw("Live Test", email)
    finally:
        sub.close()
    assert result.outcome == Outcome.FORM_ACCEPTED
    print("final_url:", result.final_url, "-> now verify it appears in the dashboard")
```

- [ ] **Step 6: Commit**

```bash
git add src/leadsubmitter/submitter.py tests/test_submitter.py tests/test_submitter_live.py
git commit -m "feat: Patchright submitter with pure success-classification"
```

---

### Task 8: Canary (address generation + IMAP confirm)

**Files:**
- Create: `src/leadsubmitter/canary.py`
- Test: `tests/test_canary.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_canary.py
import random
from leadsubmitter.canary import generate_probe_email, Canary
from leadsubmitter.models import Outcome, SubmitResult


def test_probe_email_is_plain_and_unique():
    rng = random.Random(1)
    a = generate_probe_email("canary.example.com", rng)
    b = generate_probe_email("canary.example.com", rng)
    assert a.endswith("@canary.example.com")
    assert "+" not in a                      # NEVER plus-addressing (spec §0)
    assert a != b


class FakeSubmitter:
    def __init__(self, outcome): self.calls = []; self.outcome = outcome
    def submit_raw(self, first_name, email):
        self.calls.append((first_name, email))
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")


class FakeInbox:
    def __init__(self, deliver_to=None): self.deliver_to = deliver_to or set()
    def has_message_for(self, address, sender_match): return address in self.deliver_to


def test_send_probe_records_pending(tmp_path):
    from leadsubmitter.ledger import Ledger
    L = Ledger(tmp_path / "l.db")
    sub = FakeSubmitter(Outcome.FORM_ACCEPTED)
    canary = Canary(cfg_domain="canary.example.com", sender_match="x.com",
                    submitter=sub, inbox=FakeInbox(), ledger=L, rng=random.Random(2))
    probe = canary.send_probe()
    assert probe.endswith("@canary.example.com")
    assert len(L.pending_canaries()) == 1
    assert sub.calls and sub.calls[0][1] == probe


def test_poll_confirms_when_email_arrives(tmp_path):
    from leadsubmitter.ledger import Ledger
    from leadsubmitter.models import CanaryStatus
    L = Ledger(tmp_path / "l.db")
    inbox = FakeInbox()
    canary = Canary("canary.example.com", "x.com", FakeSubmitter(Outcome.FORM_ACCEPTED),
                    inbox, L, random.Random(3))
    probe = canary.send_probe()
    cid = L.pending_canaries()[0]["id"]
    assert canary.poll_once() == []                      # not delivered yet
    inbox.deliver_to.add(probe)
    confirmed = canary.poll_once()                       # now delivered
    assert confirmed == [probe]
    assert L.get_canary_status(cid) == CanaryStatus.CONFIRMED
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_canary.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.canary'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/canary.py
import imaplib
import random
from typing import List, Protocol


def generate_probe_email(domain: str, rng: random.Random) -> str:
    """Plain, unique local-part on a catch-all domain. NEVER plus-addressing (spec §0)."""
    token = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
    return f"canary-{token}@{domain}"


class InboxReader(Protocol):
    def has_message_for(self, address: str, sender_match: str) -> bool: ...


class ImapInboxReader:
    """Reads a catch-all destination mailbox over IMAP and checks for a funnel email to `address`.

    Searches multiple folders (Inbox AND Junk) so a spam-foldered confirmation still counts as a
    PASS — otherwise the canary would false-pause the pipeline (spec §7 / review I2).
    """

    def __init__(self, host: str, user: str, password: str, folders=("INBOX", "Junk")):
        self.host, self.user, self.password = host, user, password
        self.folders = folders

    def has_message_for(self, address: str, sender_match: str) -> bool:
        conn = imaplib.IMAP4_SSL(self.host)
        try:
            conn.login(self.user, self.password)
            for folder in self.folders:
                typ, _ = conn.select(folder)
                if typ != "OK":
                    continue                      # folder may not exist on this provider
                typ, data = conn.search(None, "TO", address, "FROM", sender_match)
                if typ == "OK" and data and data[0].split():
                    return True
            return False
        finally:
            try:
                conn.logout()
            except Exception:
                pass


class Canary:
    def __init__(self, cfg_domain, sender_match, submitter, inbox, ledger, rng):
        self.domain = cfg_domain
        self.sender_match = sender_match
        self.submitter = submitter
        self.inbox = inbox
        self.ledger = ledger
        self.rng = rng

    def send_probe(self) -> str:
        probe = generate_probe_email(self.domain, self.rng)
        self.ledger.add_canary_run(probe)
        self.submitter.submit_raw("Canary Probe", probe)
        self.ledger.record_event("canary_sent", probe)
        return probe

    def poll_once(self) -> List[str]:
        """Confirm any pending canaries whose funnel email has now arrived."""
        confirmed = []
        for run in self.ledger.pending_canaries():
            if self.inbox.has_message_for(run["probe_email"], self.sender_match):
                self.ledger.confirm_canary(run["probe_email"])
                confirmed.append(run["probe_email"])
        return confirmed
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_canary.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/canary.py tests/test_canary.py
git commit -m "feat: canary with plain catch-all addressing + IMAP confirm"
```

---

### Task 9: Notifier (Telegram / Email / Console)

**Files:**
- Create: `src/leadsubmitter/notifier.py`
- Test: `tests/test_notifier.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_notifier.py
from leadsubmitter.notifier import ConsoleNotifier, TelegramNotifier, make_notifier
from leadsubmitter.config import NotifierCfg


def test_console_notifier_collects_messages():
    n = ConsoleNotifier()
    n.alert("pause: canary missed")
    n.summary({"submitted": 5})
    assert any("canary missed" in m for m in n.sent)


def test_telegram_notifier_builds_request(monkeypatch):
    captured = {}
    def fake_post(url, data):
        captured["url"] = url
        captured["data"] = data
    n = TelegramNotifier("TOK", "CHAT", _post=fake_post)
    n.alert("hello")
    assert "botTOK/sendMessage" in captured["url"]
    assert captured["data"]["chat_id"] == "CHAT"
    assert captured["data"]["text"] == "hello"


def test_make_notifier_selects_kind():
    assert isinstance(make_notifier(NotifierCfg(kind="console")), ConsoleNotifier)
    assert isinstance(
        make_notifier(NotifierCfg(kind="telegram", telegram_token="t", telegram_chat_id="c")),
        TelegramNotifier)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_notifier.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.notifier'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/notifier.py
import json
import smtplib
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from email.message import EmailMessage


class Notifier(ABC):
    @abstractmethod
    def alert(self, message: str): ...
    @abstractmethod
    def summary(self, stats: dict): ...


class ConsoleNotifier(Notifier):
    def __init__(self):
        self.sent = []
    def alert(self, message: str):
        self.sent.append(message); print(f"[ALERT] {message}", flush=True)
    def summary(self, stats: dict):
        line = "[SUMMARY] " + ", ".join(f"{k}={v}" for k, v in stats.items())
        self.sent.append(line); print(line, flush=True)


def _http_post(url: str, data: dict):
    body = urllib.parse.urlencode(data).encode()
    urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=15)


class TelegramNotifier(Notifier):
    def __init__(self, token: str, chat_id: str, _post=_http_post):
        self.token, self.chat_id, self._post = token, chat_id, _post
    def _send(self, text: str):
        self._post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                   {"chat_id": self.chat_id, "text": text})
    def alert(self, message: str):
        self._send(message)
    def summary(self, stats: dict):
        self._send("Daily summary: " + ", ".join(f"{k}={v}" for k, v in stats.items()))


class EmailNotifier(Notifier):
    def __init__(self, host, port, user, password, to_addr):
        self.host, self.port, self.user, self.password, self.to_addr = (
            host, port, user, password, to_addr)
    def _send(self, subject: str, text: str):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.user, self.to_addr, subject
        msg.set_content(text)
        with smtplib.SMTP(self.host, self.port) as s:
            s.starttls(); s.login(self.user, self.password); s.send_message(msg)
    def alert(self, message: str):
        self._send("[leadsubmitter] ALERT", message)
    def summary(self, stats: dict):
        self._send("[leadsubmitter] daily summary",
                   ", ".join(f"{k}={v}" for k, v in stats.items()))


def make_notifier(cfg) -> Notifier:
    if cfg.kind == "telegram":
        return TelegramNotifier(cfg.telegram_token, cfg.telegram_chat_id)
    if cfg.kind == "email":
        return EmailNotifier(cfg.smtp_host, cfg.smtp_port, cfg.smtp_user,
                             cfg.smtp_password, cfg.email_to)
    return ConsoleNotifier()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_notifier.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/notifier.py tests/test_notifier.py
git commit -m "feat: notifier (console/telegram/email)"
```

---

### Task 10: Service orchestrator (the loop + pause handling)

**Files:**
- Create: `src/leadsubmitter/service.py`
- Test: `tests/test_service.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_service.py
import random
from datetime import datetime, timezone
from leadsubmitter.service import Service
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, Outcome, LeadStatus, SubmitResult

T = datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)  # 10:00 Toronto (active)


class FakeSubmitter:
    def __init__(self, outcome=Outcome.FORM_ACCEPTED):
        self.outcome = outcome; self.submitted = []
    def submit(self, lead):
        self.submitted.append(lead.email_norm)
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")
    def submit_raw(self, first_name, email):
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")
    def close(self): pass


class FakeCanary:
    def __init__(self): self.sent = 0; self.confirm = True
    def send_probe(self): self.sent += 1; return "canary-x@d.com"
    def poll_once(self): return ["canary-x@d.com"] if self.confirm else []


def build(tmp_path, submitter, canary, leads=(), clock=lambda: T):
    L = Ledger(tmp_path / "l.db", clock=clock, tz="America/Toronto")
    for lead in leads:
        L.add_lead(lead)
    class Cfg:  # minimal shape used by Service
        timezone = "America/Toronto"
        class pacing: active_start_hour=9; active_end_hour=21; daily_cap=30; \
            min_gap_seconds=1; max_gap_seconds=1; browser_restart_every=10
        class canary: every_n_leads = 2; miss_threshold = 2; confirm_timeout_seconds = 1200
    svc = Service(config=Cfg, ledger=L, leadsource=None, submitter=submitter,
                  canary=canary, notifier=_Recorder(), clock=clock,
                  rng=random.Random(0))
    return svc, L


class _Recorder:
    def __init__(self): self.alerts=[]; self.summaries=[]
    def alert(self, m): self.alerts.append(m)
    def summary(self, s): self.summaries.append(s)


def test_tick_submits_pending_and_marks_submitted(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    assert L.get_status("a@x.com") == LeadStatus.SUBMITTED


def test_tick_does_nothing_when_paused(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    L.set_paused(True, "test")
    svc.tick()
    assert sub.submitted == []
    assert L.get_status("a@x.com") == LeadStatus.PENDING


def test_tick_skips_outside_local_active_hours(tmp_path):
    # 06:00 UTC == 02:00 America/Toronto -> outside the 9–21 window even though it's daytime UTC.
    # This locks in that the gate uses LOCAL time, not the UTC clock.
    early = datetime(2026, 6, 3, 6, 0, tzinfo=timezone.utc)
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True)], clock=lambda: early)
    svc.tick()
    assert sub.submitted == []
    assert L.get_status("a@x.com") == LeadStatus.PENDING


def test_v2_challenge_pauses_and_alerts(tmp_path):
    sub = FakeSubmitter(outcome=Outcome.V2_CHALLENGE)
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()
    assert L.get_status("a@x.com") == LeadStatus.FAILED
    assert L.is_paused() is True
    assert any("v2" in a.lower() for a in svc.notifier.alerts)


def test_single_canary_miss_warns_but_does_not_pause(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    L.add_canary_run("canary-1@d.com")               # one overdue probe
    svc.evaluate_canary_timeouts(timeout_seconds=0)
    assert L.is_paused() is False                     # below threshold (2) -> warn only
    assert any("warning" in a.lower() for a in svc.notifier.alerts)


def test_two_consecutive_canary_misses_pause_and_alert(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    L.add_canary_run("canary-1@d.com")
    svc.evaluate_canary_timeouts(timeout_seconds=0)   # miss #1 -> warn
    L.add_canary_run("canary-2@d.com")
    svc.evaluate_canary_timeouts(timeout_seconds=0)   # miss #2 -> pause
    assert L.is_paused() is True
    assert any("paused" in a.lower() for a in svc.notifier.alerts)


def test_startup_recovery_flags_attempting(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    L.mark_attempting("a@x.com")
    svc.startup_recovery()
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    assert any("needs_review" in a.lower() or "recover" in a.lower() for a in svc.notifier.alerts)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_service.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.service'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/leadsubmitter/service.py
import time
from zoneinfo import ZoneInfo
from .models import Outcome
from .scheduler import can_submit_now, next_gap_seconds


class Service:
    def __init__(self, config, ledger, leadsource, submitter, canary, notifier, clock, rng):
        self.config = config
        self.ledger = ledger
        self.leadsource = leadsource
        self.submitter = submitter
        self.canary = canary
        self.notifier = notifier
        self.clock = clock
        self.rng = rng
        self._submits_since_canary = 0

    def startup_recovery(self):
        recovered = self.ledger.recover_attempting()
        if recovered:
            self.notifier.alert(
                f"Startup recovery: {len(recovered)} lead(s) moved to needs_review "
                f"(interrupted mid-submit, NOT auto-resubmitted): {', '.join(recovered)}")

    def ingest(self):
        if not self.leadsource:
            return
        for lead in self.leadsource.fetch():
            self.ledger.add_lead(lead)

    def tick(self):
        # Active-hours/daily-cap must be evaluated in the configured LOCAL timezone, not UTC
        # (the injected clock returns UTC). Convert before the gate.
        now_local = self.clock().astimezone(ZoneInfo(self.config.timezone))
        count_today = self.ledger.count_submitted_today()
        if not can_submit_now(now_local, count_today, self.config.pacing.daily_cap,
                              self.config.pacing.active_start_hour,
                              self.config.pacing.active_end_hour, self.ledger.is_paused()):
            return
        row = self.ledger.next_pending()
        if row is None:
            return
        self.ledger.mark_attempting(row.email_norm)     # committed BEFORE submit (at-most-once)
        from .models import LeadRecord
        result = self.submitter.submit(
            LeadRecord(row.first_name, row.email, True, row.source_id))
        if result.outcome == Outcome.FORM_ACCEPTED:
            self.ledger.mark_submitted(row.email_norm, result.outcome)
        else:
            self.ledger.mark_failed(row.email_norm, result.outcome, result.detail)
            if result.outcome == Outcome.V2_CHALLENGE:
                # A visible v2 challenge means the score dropped — fail safe (spec §6/§8).
                self.ledger.set_paused(True, "v2 challenge appeared")
                self.notifier.alert(
                    "PAUSED: a reCAPTCHA v2 challenge appeared — v3 score likely dropped. "
                    "Investigate before resuming.")
        # Canary cadence uses an in-memory counter (resets on restart — an accepted simplification;
        # at worst it advances/delays one probe after a rare restart, which is immaterial).
        self._submits_since_canary += 1
        if self._submits_since_canary >= self.config.canary.every_n_leads:
            self._submits_since_canary = 0
            self.canary.send_probe()

    def evaluate_canary_timeouts(self, timeout_seconds: int):
        """Mark overdue pending probes as missed; pause only after >=miss_threshold
        CONSECUTIVE misses (a single miss is likely transient email delay — spec §7)."""
        from datetime import datetime, timezone
        now = self.clock().astimezone(timezone.utc)
        newly_missed = False
        for run in self.ledger.pending_canaries():
            sent = datetime.fromisoformat(run["sent_at"])
            if (now - sent).total_seconds() >= timeout_seconds:
                self.ledger.mark_canary_missed(run["id"])
                newly_missed = True
        if not newly_missed:
            return
        misses = self.ledger.consecutive_canary_misses()
        threshold = self.config.canary.miss_threshold
        if misses >= threshold:
            self.ledger.set_paused(True, f"canary missed x{misses}")
            self.notifier.alert(
                f"PAUSED after {misses} consecutive canary misses — submissions may be silently "
                f"dropped. Investigate before resuming.")
        else:
            self.notifier.alert(
                f"WARNING: canary miss {misses}/{threshold} (possibly transient email delay). "
                f"Will auto-pause at {threshold}.")

    def run_forever(self, sleep=time.sleep):
        self.startup_recovery()
        while True:
            self.ingest()
            self.canary.poll_once()
            self.evaluate_canary_timeouts(self.config.canary.confirm_timeout_seconds)
            self.tick()
            sleep(next_gap_seconds(self.rng, self.config.pacing.min_gap_seconds,
                                   self.config.pacing.max_gap_seconds))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_service.py -v`
Expected: PASS (7 tests — submit, paused, outside-hours, v2-pause, single-miss-warn, two-miss-pause, recovery)

> Note: the canary timeout/threshold evaluator (`evaluate_canary_timeouts`) is defined here in
> Task 10 (it's exercised by the two miss tests above) and wired into `run_forever`. Task 11 is
> only the entrypoint.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/service.py tests/test_service.py
git commit -m "feat: service orchestrator with threshold pause + recovery"
```

---

### Task 11: Entrypoint & Rung-1 go-live probe mode

**Files:**
- Create: `src/leadsubmitter/__main__.py`

- [ ] **Step 1: Write the entrypoint (default run loop + `--probe` go-live gate)**

The `--probe` mode is the **Rung-1 go-live gate** (spec §7): before real leads ever flow, send one
canary from the production profile and block until it lands (or times out), so we re-confirm the
exact shipping config works. Glue/IO — exercised manually in Task 12, not unit-tested.

```python
# src/leadsubmitter/__main__.py
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .ledger import Ledger
from .leadsource import FileLeadSource
from .submitter import PatchrightSubmitter
from .canary import Canary, ImapInboxReader
from .notifier import make_notifier
from .service import Service


def _build(cfg):
    def clock():
        return datetime.now(timezone.utc)
    rng = random.Random()
    ledger = Ledger(cfg.paths.db_path, clock=clock, tz=cfg.timezone)
    leadsource = FileLeadSource(cfg.paths.leads_dir, cfg.paths.processed_dir)
    submitter = PatchrightSubmitter(cfg, rng)
    notifier = make_notifier(cfg.notifier)
    inbox = ImapInboxReader(cfg.canary.imap_host, cfg.canary.imap_user,
                            cfg.canary.imap_password, folders=cfg.canary.folders)
    canary = Canary(cfg.canary.domain, cfg.canary.sender_match, submitter, inbox, ledger, rng)
    service = Service(cfg, ledger, leadsource, submitter, canary, notifier, clock, rng)
    return service, submitter, canary, cfg


def run_probe(cfg, canary, poll_every=30) -> int:
    """Rung-1 go-live gate: one probe, wait for IMAP confirmation, return 0 (pass) / 1 (fail)."""
    probe = canary.send_probe()
    print(f"[probe] sent {probe}; waiting up to {cfg.canary.confirm_timeout_seconds}s ...")
    deadline = time.time() + cfg.canary.confirm_timeout_seconds
    while time.time() < deadline:
        if canary.poll_once():
            print(f"[probe] GO-LIVE GATE PASSED — {probe} landed in the funnel.")
            return 0
        time.sleep(poll_every)
    print(f"[probe] GO-LIVE GATE FAILED — {probe} never arrived. Do NOT submit real leads; "
          f"investigate or climb the trust ladder (spec §3.5).")
    return 1


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    probe_mode = "--probe" in argv
    argv = [a for a in argv if a != "--probe"]
    config_path = argv[0] if argv else "config.toml"
    cfg = load_config(Path(config_path))

    service, submitter, canary, cfg = _build(cfg)
    try:
        if probe_mode:
            return run_probe(cfg, canary)
        service.run_forever()
    finally:
        submitter.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: Verify it imports cleanly (no run)**

Run: `python -c "from leadsubmitter.__main__ import main, run_probe; print('ok')"`
Expected: prints `ok` (no import errors; we do not start the loop here)

- [ ] **Step 3: Commit**

```bash
git add src/leadsubmitter/__main__.py
git commit -m "feat: entrypoint with Rung-1 --probe go-live gate"
```

---

### Task 12: Operations — README + Windows Task Scheduler + manual live validation

**Files:**
- Create: `README.md`
- Create: `docs/ops/windows-task-scheduler.md`
- Modify: `.gitignore` (ignore `data/`, `.env`, `config.toml`)

- [ ] **Step 1: Write `.gitignore` additions**

```gitignore
# runtime data & secrets
data/
.env
config.toml
```

- [ ] **Step 2: Write the README**

```markdown
# leadsubmitter

Submits consented leads into the Landingi funnel form past invisible reCAPTCHA v3,
on the operator's Windows laptop, 24/7, with canary-based health monitoring.

## Setup (Windows + Python 3.11+ [3.13 on the operator's box] + Google Chrome already installed)
1. `python -m venv .venv && .venv\Scripts\activate`
2. `pip install -e .[dev]`
3. `copy config.example.toml config.toml`  and edit it.
4. `copy .env.example .env`  and fill in secrets (IMAP, Telegram).
5. Create the lead drop dir: `mkdir data\leads`

## Run
- **Go-live gate (run first, once):** `python -m leadsubmitter --probe config.toml` — sends one
  canary and blocks until it lands; only start the service after **GO-LIVE GATE PASSED**.
- Foreground (testing): `python -m leadsubmitter config.toml`
- 24/7 service: see `docs/ops/windows-task-scheduler.md` (incl. required unattended-desktop setup)

## Lead input
Drop `*.csv` (`first_name,email,consent`) or `*.jsonl` files into `data\leads\`.
Consumed files move to `data\processed\`. Emails are deduped forever; only `consent=true`
rows are submitted. **Do not use plus-addressed emails** — the funnel rejects them.

## Health
A canary submits a plain unique address on your catch-all domain every few leads and
confirms the funnel email via IMAP. If it stops arriving, the service **auto-pauses and
alerts** you. Resume by fixing the issue and clearing the pause (`paused=0` is set by a
successful canary, or restart after investigation).

## Tests
- `pytest`                 # unit tests (no browser, no network)
- `pytest -m live`         # opt-in: submits a real lead (set LS_LIVE_EMAIL first)
```

- [ ] **Step 3: Write the Windows Task Scheduler guide**

```markdown
# Running 24/7 via Windows Task Scheduler

Goal: start `leadsubmitter` at logon, keep it running, restart on failure.

## Option A — Task Scheduler GUI
1. Open **Task Scheduler** → **Create Task** (not Basic).
2. **General:** name `leadsubmitter`; "Run only when user is logged on" (a real desktop
   session is required for headful Chrome); check "Run with highest privileges".
3. **Triggers:** New → "At log on" (your user).
4. **Actions:** New → Start a program:
   - Program/script: `C:\Users\<you>\Github_projects\mom2\.venv\Scripts\python.exe`
   - Arguments: `-m leadsubmitter config.toml`
   - Start in: `C:\Users\<you>\Github_projects\mom2`
5. **Settings:** check "If the task fails, restart every 1 minute" (up to 3 times);
   uncheck "Stop the task if it runs longer than".

## Option B — one-liner (PowerShell, run as your user)
```powershell
$repo = "C:\Users\<you>\Github_projects\mom2"
$action  = New-ScheduledTaskAction -Execute "$repo\.venv\Scripts\python.exe" `
           -Argument "-m leadsubmitter config.toml" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -RestartInterval (New-TimeSpan -Minutes 1) `
            -RestartCount 3 -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "leadsubmitter" -Action $action -Trigger $trigger `
            -Settings $settings -RunLevel Highest
```

## Unattended-desktop prerequisites (REQUIRED — headful Chrome needs a live interactive session)
"Run at logon" only fires if someone logs on, and headful Chrome dies at a lock screen. So:
1. **Auto-logon on boot:** `netplwiz` → uncheck "Users must enter a user name and password" →
   enter the account password (or set `DefaultUserName`/`DefaultPassword`/`AutoAdminLogon` under
   `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon`). This makes the interactive
   session exist after an unattended reboot.
2. **Never lock / sleep / blank the display on AC:**
   - Settings → Accounts → Sign-in options → "If you've been away…": **Never**.
   - Settings → System → Power → Screen & sleep → on AC: Screen **Never**, Sleep **Never**.
   - Belt-and-suspenders: `powercfg /change monitor-timeout-ac 0` and
     `powercfg /change standby-timeout-ac 0`.
   - Disable the lock-screen screensaver, or set screensaver "On resume, display logon screen" OFF.
3. **Defer forced Windows Update reboots:** set **active hours** to span your day, and pause
   updates / set the metered-connection or group-policy deferral so the box doesn't reboot to a
   locked state unattended.
4. **Task runs in the interactive session:** keep "**Run only when user is logged on**" (NOT
   "whether logged on or not" — that runs in Session 0 with no desktop and breaks headful Chrome).

## Notes
- The **canary will detect** a stranded/locked session (probes stop landing → auto-pause + alert),
  but the steps above are the *prevention*; rely on detection only as the backstop.
- Logs print to stdout; to capture them, switch the action to
  `cmd /c "<repo>\.venv\Scripts\python.exe -m leadsubmitter config.toml > logs\out.txt 2>&1"`.
```

- [ ] **Step 4: Run the Rung-1 go-live gate (one time, before enabling real leads)**

Spec §7 gate — re-confirm the *shipping* profile beats v3 today, using the canary path end-to-end:

1. Ensure `config.toml` + `.env` (IMAP creds for the catch-all destination mailbox) are set.
2. Run: `python -m leadsubmitter --probe config.toml`
3. Watch Chrome open and submit a `canary-xxxx@<your-domain>` probe; the command blocks, polling
   IMAP, and prints **GO-LIVE GATE PASSED** when the funnel email lands (Inbox or Junk).
4. If it prints **GO-LIVE GATE FAILED**, do NOT proceed — investigate or climb the trust ladder
   (spec §3.5). Only start the real service after a PASS.

- [ ] **Step 5: Run the manual live validation (one time, eyes-on)**

A manual checklist (not an automated test) re-confirming a real lead flows through the finished service:

1. Put one row in `data\leads\test.csv`:
   `first_name,email,consent` then `Service Test,<a-plain-address-you-watch>,true`
2. Temporarily set `pacing.min_gap_seconds = 1`, `max_gap_seconds = 2`, `active_*` to span now.
3. Run `python -m leadsubmitter config.toml`. Watch Chrome open and submit.
4. Confirm in the dashboard that the contact landed; confirm the ledger shows `submitted`:
   `python -c "import sqlite3;print(sqlite3.connect('data/ledger.sqlite3').execute('select status,outcome from leads').fetchall())"`
5. Restore pacing settings. Delete the test contact from the funnel.

- [ ] **Step 6: Commit**

```bash
git add README.md docs/ops/windows-task-scheduler.md .gitignore
git commit -m "docs: ops guide, README, runtime gitignore"
```

---

## Self-Review

**Spec coverage** — every spec section maps to a task:
- §0/§3 validated approach (Rung-1, no Google login), warmed persistent profile → Task 7 (`launch_persistent_context`, `profile_dir`); Rung-1 **go-live gate** → Task 11 `--probe`.
- §4 components / boundaries → Tasks 4–10 (one component each, dependencies injected).
- §5 lead contract + `first_name` required + "Friend" fallback → Tasks 2, 7 (`effective_name`); ledger states + idempotency (`pending/attempting/submitted/needs_review`) → Tasks 2, 5; recovery → Task 10.
- §6 submit flow + success = `/send?hash=` + honeypot empty → Task 7.
- §7 stability: canary (plain catch-all addr, Inbox+Junk IMAP, pinned sender) → Task 8; **≥2-consecutive-miss** auto-pause → Task 10 (`evaluate_canary_timeouts` + `consecutive_canary_misses`); pacing **in configured local tz** (`tick` converts before the active-hours gate) → Tasks 6, 10; recovery/pause/observability → Tasks 9, 10; unattended-desktop + Task Scheduler → Task 12.
- §8 failure modes: silent drop→canary threshold pause (Tasks 8/10), **`v2_challenge`→detect (Task 7 `_detect_v2_challenge`) + pause+alert (Task 10)**, error→`mark_failed` (Tasks 7/10), crash window→recovery (Task 10), dedupe/consent (Task 5).
- §9 stack: Windows + native Chrome + SQLite + Telegram/email → Tasks 3, 7, 9, 12.
- §10 confirmed selectors/keys → Task 7 constants.
- §3 decision 6 canary plain catch-all addressing (no plus) → Task 8 (`generate_probe_email`, asserted in test).

**Placeholder scan:** no TBD/TODO; every code step contains complete, runnable code.

**Type/name consistency:** `LeadStatus`/`Outcome`/`CanaryStatus`/`SubmitResult`/`LeadRecord` (Task 2) are used identically downstream; `submit`/`submit_raw`/`close` on the submitter match the fakes in Tasks 8 and 10; `effective_name` (Task 7) is applied in both `fill_plan` and `_submit_fields`; `add_canary_run`/`confirm_canary`/`pending_canaries`/`mark_canary_missed`/`consecutive_canary_misses` (Task 5) match Canary (Task 8) and Service `evaluate_canary_timeouts` (Task 10); `can_submit_now`/`next_gap_seconds`/`within_active_hours` (Task 6) match Service usage; config attribute paths (`config.pacing.*`, `config.canary.miss_threshold/folders/confirm_timeout_seconds`, `config.paths.*`) match the dataclasses in Task 3. The canary-timeout evaluator is defined and tested in Task 10 (not Task 11), so no test references a not-yet-defined method.

**Known intentional simplifications (YAGNI):** daily summary scheduling and resume-from-pause UX are minimal (manual investigation per spec §7 escalation); a single profile is used (spec's identity "trust ladder" rung-1, no Google login), with rung-2/3 left as documented future work, not built; `--probe` go-live gate and the live submit test are IO glue verified manually, not unit-tested (we never spam the funnel in CI).
