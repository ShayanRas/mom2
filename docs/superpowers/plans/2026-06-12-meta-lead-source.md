# Meta Lead Source + Event-Driven Service Rework — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Leads from Meta lead-form ads trigger the Landingi funnel signup within ~2 minutes, 24/7, with a manual `reconcile` command as a safety net.

**Architecture:** One process, two threads sharing the SQLite ledger (WAL) as the queue: a fetcher thread polls the Meta Graph API every 60 s and INSERTs pending leads; the submitter thread ticks every 5 s and submits immediately when pacing allows (randomized gaps only within bursts; active-hours gate removed). A `reconcile <file>` subcommand dedupes a sheet snapshot against the ledger.

**Tech Stack:** Python 3.11+ (Windows native), stdlib `urllib`/`sqlite3`/`threading`, `openpyxl` (new dep, xlsx parsing), pytest, existing Patchright submitter (untouched).

**Spec:** `docs/superpowers/specs/2026-06-12-meta-lead-source-design.md` — read it before starting.

**Branch:** work on `feat/meta-lead-source` off `main`.

**Test command (always this form — Windows Python from WSL):**
```bash
python.exe -m pytest -q 2>&1 | tr -d '\r'
```
Baseline before Task 1: `42 passed, 1 deselected`.

**Conventions that bind every task:**
- **Red-suite window:** Tasks 2–7 intentionally leave the FULL suite red (`test_service.py`
  still tests the old gates until Task 8 reworks it). During Tasks 2–7 run only the test
  file(s) named in the task; full-suite green is restored at Task 8 Step 5 and required
  from then on. Do not patch `service.py` before Task 8 to silence failures.
- **Documented spec deviations (intentional):** spec §7 mentions a `next_allowed_at()`
  helper in `scheduler.py` — it is inlined in `service.py` instead; spec §3 says "each
  thread opens its own SQLite connection" — the fetcher does, while the submitter thread
  reuses the main thread's Ledger via sequential handoff (safe: never used by two threads
  at once; documented in Task 1's code comment).
- TDD: failing test first, then minimal implementation.
- Injected `clock` (returns aware-UTC datetime) and `rng` — never `datetime.now()`/`random` module calls inside logic.
- No real network/IMAP/browser in unit tests; the `live` marker is for opt-in tests only.
- The Patchright submitter, canary logic, and at-most-once state machine are validated — do not modify `submitter.py` or `canary.py`.

---

### Task 1: Ledger — WAL + cross-thread + `meta_cursors` + generic state

**Files:**
- Modify: `src/leadsubmitter/ledger.py`
- Test: `tests/test_ledger.py` (append)

- [ ] **Step 1: Write the failing tests** — append to `tests/test_ledger.py`:

```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_ledger.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `AttributeError: 'Ledger' object has no attribute 'get_cursor'` (and journal_mode assert).

- [ ] **Step 3: Implement.** In `src/leadsubmitter/ledger.py`:

Append to `SCHEMA` (inside the same triple-quoted string):
```sql
CREATE TABLE IF NOT EXISTS meta_cursors (
  form_id TEXT PRIMARY KEY,
  last_created_epoch INTEGER NOT NULL
);
```

Replace the `self.db = sqlite3.connect(str(db_path))` line in `__init__` with:
```python
        # check_same_thread=False: the submitter thread uses the Ledger built on the main
        # thread (sequential handoff — never used by two threads at once); the fetcher
        # thread gets its OWN Ledger instance. WAL + busy_timeout make the two
        # connections safe concurrent readers/writers.
        self.db = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
```

Replace `add_lead` with an ATOMIC upsert — three concurrent writers now exist (fetcher
thread, submitter-thread ingest, and the reconcile CLI in a separate process); the old
SELECT-then-INSERT races and the loser crashes with `IntegrityError`:
```python
    def add_lead(self, lead: LeadRecord) -> LeadStatus:
        status = LeadStatus.PENDING if lead.consent else LeadStatus.SKIPPED_NO_CONSENT
        cur = self.db.execute(
            "INSERT INTO leads(email_norm, first_name, email, source_id, status, first_seen)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(email_norm) DO NOTHING",
            (lead.email_norm, lead.first_name, lead.email, lead.source_id,
             status.value, self._now_iso()))
        self.db.commit()
        return status if cur.rowcount == 1 else LeadStatus.DUPLICATE
```
(Existing dedupe tests in `test_ledger.py` keep passing — same observable behavior,
now race-free.)

Also make `next_pending` deterministic on `first_seen` ties (frozen-clock tests insert
several leads in the same instant) — change its ORDER BY to:
```python
            "SELECT * FROM leads WHERE status=? ORDER BY first_seen, rowid LIMIT 1",
```

Add methods (after the pause-flag section):
```python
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
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_ledger.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Full suite, then commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'` — expected: all pass (46+).
```bash
git add src/leadsubmitter/ledger.py tests/test_ledger.py
git commit -m "feat: ledger WAL mode, meta cursors, generic service state"
```

---

### Task 2: Scheduler — drop the active-hours gate

**Files:**
- Modify: `src/leadsubmitter/scheduler.py`
- Modify: `tests/test_scheduler.py`

- [ ] **Step 1: Rewrite `tests/test_scheduler.py` entirely:**

```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_scheduler.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `TypeError` (unexpected/missing args on `can_submit_now`).

- [ ] **Step 3: Rewrite `src/leadsubmitter/scheduler.py`:**

```python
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
```

`within_active_hours` is deleted; `test_service.py` still exercises the old behavior — fixing it is **Task 8's** job, so the FULL suite stays red from here until Task 8 (by design — see "Conventions" at the top). Only run `tests/test_scheduler.py` here; do NOT "helpfully" patch `service.py` early.

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_scheduler.py -q 2>&1 | tr -d '\r'`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/scheduler.py tests/test_scheduler.py
git commit -m "feat: 24/7 scheduling - drop active-hours gate"
```

---

### Task 3: Config — `[meta]` section, pacing without hours, archive dir

**Files:**
- Modify: `src/leadsubmitter/config.py`
- Modify: `tests/test_config.py`

- [ ] **Step 1: Write failing tests.** In `tests/test_config.py`: in the `TOML` constant, delete the `active_start_hour = 9` and `active_end_hour = 21` lines and change `max_gap_seconds = 900` to `max_gap_seconds = 300`; delete the `assert cfg.pacing.daily_cap == 30` line's neighbors only if they reference hours (they don't — leave the rest). Then append:

```python
META_TOML = TOML + """
[meta]
page_id = "123456789"
poll_seconds = 30
"""

def test_meta_section_parsed_with_defaults_and_env_token(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(META_TOML)
    monkeypatch.setenv("META_ACCESS_TOKEN", "tok-123")
    cfg = load_config(cfg_file)
    assert cfg.meta.page_id == "123456789"
    assert cfg.meta.poll_seconds == 30
    assert cfg.meta.api_version == "v23.0"            # default
    assert cfg.meta.failure_alert_threshold == 5      # default
    assert cfg.meta.access_token == "tok-123"

def test_meta_section_absent_means_none(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert cfg.meta is None

def test_pacing_has_no_active_hours(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert not hasattr(cfg.pacing, "active_start_hour")
    assert cfg.paths.meta_raw_dir == "data/meta_raw"  # default when key absent
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_config.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `KeyError: 'active_start_hour'` (load_config still reads it) and missing `meta`.

- [ ] **Step 3: Implement.** In `src/leadsubmitter/config.py`:

Replace the `Paths` and `Pacing` dataclasses and add `MetaCfg`:
```python
@dataclass
class Paths:
    leads_dir: str
    processed_dir: str
    db_path: str
    profile_dir: str
    meta_raw_dir: str = "data/meta_raw"


@dataclass
class Pacing:
    daily_cap: int
    min_gap_seconds: int
    max_gap_seconds: int
    browser_restart_every: int


@dataclass
class MetaCfg:
    page_id: str
    api_version: str = "v23.0"
    poll_seconds: int = 60
    failure_alert_threshold: int = 5
    access_token: str = ""
```

In `Config` add the field (with the import `from typing import Optional` at top):
```python
    meta: Optional["MetaCfg"] = None
```

In `load_config`, replace the `Paths(...)` and `Pacing(...)` construction and add meta parsing before `return`:
```python
    meta = None
    if "meta" in data:
        m = data["meta"]
        meta = MetaCfg(
            page_id=str(m["page_id"]),
            api_version=m.get("api_version", "v23.0"),
            poll_seconds=int(m.get("poll_seconds", 60)),
            failure_alert_threshold=int(m.get("failure_alert_threshold", 5)),
            access_token=os.environ.get("META_ACCESS_TOKEN", ""),
        )
```
```python
        paths=Paths(p["leads_dir"], p["processed_dir"], p["db_path"], p["profile_dir"],
                    meta_raw_dir=p.get("meta_raw_dir", "data/meta_raw")),
        pacing=Pacing(pac["daily_cap"], pac["min_gap_seconds"], pac["max_gap_seconds"],
                      pac["browser_restart_every"]),
```
and pass `meta=meta` to `Config(...)`. Old configs containing `active_start_hour`/`active_end_hour` still load — the keys are simply ignored.

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_config.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/config.py tests/test_config.py
git commit -m "feat: [meta] config section; drop active-hours pacing keys"
```

---

### Task 4: `metasource.py` — pure functions: classify, parse, field-map

**Files:**
- Create: `src/leadsubmitter/metasource.py`
- Create: `tests/test_metasource.py`

- [ ] **Step 1: Write failing tests** — create `tests/test_metasource.py`:

```python
# tests/test_metasource.py
from leadsubmitter.metasource import classify_lead, _parse_created


def lead_json(email="jane@x.com", full_name="Jane Q Doe", lead_id="111", extra=None):
    fd = [{"name": "email", "values": [email]},
          {"name": "full_name", "values": [full_name]}]
    if extra:
        fd.append(extra)
    return {"id": lead_id, "created_time": "2026-06-12T10:00:00+0000", "field_data": fd}


def test_classify_ok_maps_first_token_and_source_id():
    kind, rec = classify_lead(lead_json())
    assert kind == "ok"
    assert rec.first_name == "Jane"
    assert rec.email == "jane@x.com"
    assert rec.consent is True
    assert rec.source_id == "111"


def test_classify_case_insensitive_and_contains_fallback():
    j = {"id": "1", "field_data": [
        {"name": "EMAIL_ADDRESS", "values": ["a@b.com"]},
        {"name": "Your Name", "values": ["Bob Lee"]}]}
    kind, rec = classify_lead(j)
    assert kind == "ok" and rec.email == "a@b.com" and rec.first_name == "Bob"


def test_classify_test_lead_by_email_and_by_dummy_marker():
    assert classify_lead(lead_json(email="test@meta.com"))[0] == "test"
    assert classify_lead(lead_json(
        full_name="<test lead: dummy data for full_name>"))[0] == "test"


def test_classify_missing_email_is_bad():
    j = {"id": "1", "field_data": [{"name": "full_name", "values": ["X"]}]}
    assert classify_lead(j)[0] == "bad"


def test_classify_empty_name_is_ok_with_blank_first_name():
    j = {"id": "1", "field_data": [{"name": "email", "values": ["a@b.com"]}]}
    kind, rec = classify_lead(j)
    assert kind == "ok" and rec.first_name == ""


def test_parse_created_handles_graph_and_iso_offsets():
    assert _parse_created("2026-06-12T10:00:00+0000") == 1781258400
    assert _parse_created("2026-06-12T05:00:00-05:00") == 1781258400
    assert _parse_created(None) == 0
    assert _parse_created("garbage") == 0
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.metasource'`.

- [ ] **Step 3: Create `src/leadsubmitter/metasource.py`:**

```python
# src/leadsubmitter/metasource.py
"""Meta Graph API lead fetching: pure normalization, thin HTTP client,
poll cycle with per-form cursors, and the strike/alert fetcher loop.
Spec: docs/superpowers/specs/2026-06-12-meta-lead-source-design.md §4."""
import json
from datetime import datetime
from typing import Optional, Tuple

from .models import LeadRecord

TEST_EMAIL = "test@meta.com"
TEST_MARKER = "dummy data"           # Meta's testing tool stamps "<test lead: dummy data for X>"


def _field_map(field_data) -> dict:
    out = {}
    for f in field_data or []:
        name = (f.get("name") or "").strip().lower()
        vals = f.get("values") or []
        out[name] = (str(vals[0]) if vals and vals[0] is not None else "").strip()
    return out


def _pick(fields: dict, exact: str, contains: str) -> str:
    if fields.get(exact):
        return fields[exact]
    for k, v in fields.items():
        if contains in k and v:
            return v
    return ""


def is_test_lead(email: str, fields: dict) -> bool:
    if email.lower() == TEST_EMAIL:
        return True
    return any(TEST_MARKER in v.lower() for v in fields.values())


def classify_lead(lead_json: dict) -> Tuple[str, Optional[LeadRecord]]:
    """('ok', LeadRecord) | ('test', None) | ('bad', None)."""
    fields = _field_map(lead_json.get("field_data"))
    email = _pick(fields, "email", "email")
    if is_test_lead(email, fields):
        return "test", None
    if not email or "@" not in email:
        return "bad", None
    full_name = _pick(fields, "full_name", "name")
    parts = full_name.split()
    lead_id = lead_json.get("id")
    return "ok", LeadRecord(
        first_name=parts[0] if parts else "",
        email=email,
        consent=True,                           # submitting the Meta form IS the opt-in (spec §4.2)
        source_id=str(lead_id) if lead_id else None,
    )


def _parse_created(s) -> int:
    """Graph `created_time` ('2026-06-12T10:00:00+0000' or ISO with colon offset) -> epoch; 0 if unparseable."""
    if not s:
        return 0
    for parse in (datetime.fromisoformat,
                  lambda v: datetime.strptime(v, "%Y-%m-%dT%H:%M:%S%z")):
        try:
            return int(parse(s).timestamp())
        except (ValueError, TypeError):
            continue
    return 0
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/metasource.py tests/test_metasource.py
git commit -m "feat: meta lead classification and created_time parsing"
```

---

### Task 5: `GraphClient` — GET, pagination, retry/backoff, error taxonomy

**Files:**
- Modify: `src/leadsubmitter/metasource.py`
- Modify: `tests/test_metasource.py`

- [ ] **Step 1: Write failing tests** — append to `tests/test_metasource.py`:

```python
import io
import json as _json
import urllib.error
from leadsubmitter.metasource import GraphClient, GraphError


class FakeResponse:
    def __init__(self, payload): self.payload = payload
    def read(self): return _json.dumps(self.payload).encode()
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakeOpener:
    """Maps URL substring -> list of responses/exceptions served in order."""
    def __init__(self, script): self.script = list(script); self.calls = []
    def __call__(self, url):
        self.calls.append(url)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)


def http_error(status, code=None):
    body = _json.dumps({"error": {"message": "boom", "code": code}}).encode()
    return urllib.error.HTTPError("u", status, "err", {}, io.BytesIO(body))


def test_get_builds_url_with_token_and_version():
    op = FakeOpener([{"data": []}])
    c = GraphClient("TOK", api_version="v23.0", opener=op, sleep=lambda s: None)
    c.get("123/leads", {"fields": "id"})
    assert op.calls[0].startswith("https://graph.facebook.com/v23.0/123/leads?")
    assert "access_token=TOK" in op.calls[0] and "fields=id" in op.calls[0]


def test_paginate_follows_next_links_verbatim():
    op = FakeOpener([
        {"data": [{"id": "1"}], "paging": {"next": "https://graph.facebook.com/next-page"}},
        {"data": [{"id": "2"}]},
    ])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    items = list(c.paginate("123/leads"))
    assert [i["id"] for i in items] == ["1", "2"]
    assert op.calls[1] == "https://graph.facebook.com/next-page"   # next used as-is


def test_retryable_errors_back_off_then_succeed():
    slept = []
    op = FakeOpener([http_error(500), http_error(500), {"data": [{"id": "1"}]}])
    c = GraphClient("TOK", opener=op, sleep=slept.append)
    assert c.get("x")["data"][0]["id"] == "1"
    assert slept == [2, 4]                       # backoff schedule


def test_rate_limit_code_is_retryable():
    op = FakeOpener([http_error(400, code=4), {"data": []}])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    assert c.get("x") == {"data": []}


def test_token_error_190_raises_immediately_no_retry():
    op = FakeOpener([http_error(400, code=190)])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    try:
        c.get("x")
        assert False, "should raise"
    except GraphError as e:
        assert e.is_token_error and not e.is_retryable
    assert len(op.calls) == 1


def test_exhausted_retries_raise_last_error():
    op = FakeOpener([http_error(500)] * 4)
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    try:
        c.get("x")
        assert False, "should raise"
    except GraphError as e:
        assert e.http_status == 500
    assert len(op.calls) == 4                    # 1 try + 3 retries


def test_network_error_is_retryable():
    op = FakeOpener([urllib.error.URLError("conn refused"), {"data": []}])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    assert c.get("x") == {"data": []}
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ImportError: cannot import name 'GraphClient'`.

- [ ] **Step 3: Implement** — add to `src/leadsubmitter/metasource.py` (new imports at top: `import time`, `import urllib.error`, `import urllib.parse`, `import urllib.request`, and `Iterator` to the typing import):

```python
GRAPH_BASE = "https://graph.facebook.com"
RETRYABLE_GRAPH_CODES = {4, 17, 32, 613}      # Graph API throttling/transient codes
BACKOFF_SECONDS = (2, 4, 8)


class GraphError(Exception):
    def __init__(self, message, code=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status

    @property
    def is_token_error(self) -> bool:
        return self.code == 190                # OAuthException: token expired/revoked

    @property
    def is_retryable(self) -> bool:
        if self.is_token_error:
            return False
        return self.code in RETRYABLE_GRAPH_CODES or (self.http_status or 0) >= 500


class GraphClient:
    """Thin Graph API GET wrapper. `opener` (urllib.request.urlopen-shaped) and
    `sleep` are injectable for tests."""

    def __init__(self, token, api_version="v23.0", opener=None, sleep=time.sleep):
        self.token = token
        self.api_version = api_version
        # The default opener has a HARD timeout: a stalled TCP connection must raise
        # (and count a strike -> threshold alert) rather than hang the fetcher thread
        # forever with zero notification.
        self.opener = opener or (lambda url: urllib.request.urlopen(url, timeout=30))
        self.sleep = sleep

    def get(self, path_or_url: str, params: dict = None) -> dict:
        if path_or_url.startswith("http"):
            url = path_or_url                  # pagination 'next' link: token already embedded
        else:
            q = dict(params or {})
            q["access_token"] = self.token
            url = (f"{GRAPH_BASE}/{self.api_version}/{path_or_url.lstrip('/')}"
                   f"?{urllib.parse.urlencode(q)}")
        last_err = None
        for delay in (0,) + BACKOFF_SECONDS:
            if delay:
                self.sleep(delay)
            try:
                return self._get_once(url)
            except GraphError as e:
                last_err = e
                if not e.is_retryable:
                    raise
        raise last_err

    def _get_once(self, url: str) -> dict:
        try:
            with self.opener(url) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise self._graph_error(e) from e
        except urllib.error.URLError as e:
            raise GraphError(str(e), http_status=599) from e   # network: treat as retryable 5xx

    @staticmethod
    def _graph_error(e) -> "GraphError":
        try:
            err = json.loads(e.read().decode("utf-8")).get("error", {})
            return GraphError(err.get("message", str(e)), code=err.get("code"),
                              http_status=e.code)
        except Exception:
            return GraphError(str(e), http_status=e.code)

    def paginate(self, path: str, params: dict = None) -> "Iterator[dict]":
        page = self.get(path, params)
        while True:
            yield from page.get("data", [])
            nxt = page.get("paging", {}).get("next")
            if not nxt:
                return
            page = self.get(nxt)
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/metasource.py tests/test_metasource.py
git commit -m "feat: GraphClient with pagination, backoff, error taxonomy"
```

---

### Task 6: `MetaLeadSource.poll_once` — forms, cursors, archive, dedupe

**Files:**
- Modify: `src/leadsubmitter/metasource.py`
- Modify: `tests/test_metasource.py`

- [ ] **Step 1: Write failing tests** — append to `tests/test_metasource.py`:

```python
from datetime import datetime, timezone
from pathlib import Path
from leadsubmitter.metasource import MetaLeadSource
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadStatus

T = datetime(2026, 6, 12, 15, 0, tzinfo=timezone.utc)


class FakeGraph:
    """paginate() served from a dict: key -> list of items."""
    def __init__(self, pages): self.pages = pages; self.requests = []
    def paginate(self, path, params=None):
        self.requests.append((path, params or {}))
        return iter(self.pages.get(path, []))


def build_source(tmp_path, pages):
    ledger = Ledger(tmp_path / "l.db", clock=lambda: T)
    src = MetaLeadSource(FakeGraph(pages), page_id="PAGE", ledger=ledger,
                         archive_dir=tmp_path / "raw", clock=lambda: T,
                         tz="America/Toronto")
    return src, ledger


def test_poll_discovers_forms_and_enqueues_new_leads(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1", "name": "form", "status": "ACTIVE"}],
        "F1/leads": [lead_json(email="new@x.com", lead_id="L9")],
    }
    src, ledger = build_source(tmp_path, pages)
    stats = src.poll_once()
    assert stats == {"forms": 1, "new": 1, "duplicate": 0, "test": 0, "bad": 0}
    assert ledger.get_status("new@x.com") == LeadStatus.PENDING
    # raw archive written under local-date filename (15:00 UTC -> 11:00 Toronto, same date)
    archived = (tmp_path / "raw" / "2026-06-12.jsonl").read_text().strip().splitlines()
    assert _json.loads(archived[0])["id"] == "L9"


def test_poll_advances_cursor_and_filters_with_overlap(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [lead_json()],          # created 2026-06-12T10:00:00+0000
    }
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    assert ledger.get_cursor("F1") == 1781258400
    src.poll_once()                          # second cycle sends filtering with cursor-1
    leads_reqs = [r for r in src.client.requests if r[0] == "F1/leads"]
    assert "filtering" not in leads_reqs[0][1]                  # first run: full fetch
    filt = _json.loads(leads_reqs[1][1]["filtering"])
    assert filt == [{"field": "time_created", "operator": "GREATER_THAN",
                     "value": 1781258400 - 1}]


def test_poll_dedupes_test_and_bad_rows(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [
            lead_json(email="a@x.com", lead_id="1"),
            lead_json(email="a@x.com", lead_id="1-again"),       # same email -> duplicate
            lead_json(email="test@meta.com", lead_id="2"),       # test lead
            {"id": "3", "field_data": []},                       # bad: no email
        ],
    }
    src, ledger = build_source(tmp_path, pages)
    stats = src.poll_once()
    assert stats == {"forms": 1, "new": 1, "duplicate": 1, "test": 1, "bad": 1}


def test_cursor_not_advanced_when_no_leads(tmp_path):
    pages = {"PAGE/leadgen_forms": [{"id": "F1"}], "F1/leads": []}
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    assert ledger.get_cursor("F1") is None


def test_boundary_repoll_has_no_side_effects(tmp_path):
    # The 1s overlap re-serves the newest lead every cycle until a newer one arrives;
    # archive/events/stats must not grow on the re-fetch.
    pages = {"PAGE/leadgen_forms": [{"id": "F1"}],
             "F1/leads": [lead_json(email="a@x.com", lead_id="L1"),
                          lead_json(email="test@meta.com", lead_id="L2")]}
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    archive = tmp_path / "raw" / "2026-06-12.jsonl"
    size1 = archive.stat().st_size
    events1 = ledger.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
    stats2 = src.poll_once()                     # same page re-served by FakeGraph
    assert stats2 == {"forms": 1, "new": 0, "duplicate": 0, "test": 0, "bad": 0}
    assert archive.stat().st_size == size1       # no duplicate archive lines
    assert ledger.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] == events1
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ImportError: cannot import name 'MetaLeadSource'`.

- [ ] **Step 3: Implement** — add to `src/leadsubmitter/metasource.py` (new imports: `from pathlib import Path`, `from zoneinfo import ZoneInfo`, `from .models import LeadRecord, LeadStatus`):

```python
class MetaLeadSource:
    """One poll cycle over all leadgen forms of a Page (spec §4.2)."""

    def __init__(self, client, page_id, ledger, archive_dir, clock, tz):
        self.client = client
        self.page_id = page_id
        self.ledger = ledger
        self.archive_dir = Path(archive_dir)
        self.clock = clock
        self.tz = ZoneInfo(tz)

    def poll_once(self) -> dict:
        stats = {"forms": 0, "new": 0, "duplicate": 0, "test": 0, "bad": 0}
        for form in self.client.paginate(f"{self.page_id}/leadgen_forms",
                                         {"fields": "id,name,status"}):
            stats["forms"] += 1
            self._poll_form(form["id"], stats)
        return stats

    def _poll_form(self, form_id: str, stats: dict):
        cursor = self.ledger.get_cursor(form_id)
        params = {"fields": "id,created_time,field_data"}
        if cursor is not None:
            # 1 s overlap: GREATER_THAN on the exact max could skip a same-second lead
            # that arrived after our fetch; the ledger dedupe absorbs the re-fetch.
            params["filtering"] = json.dumps(
                [{"field": "time_created", "operator": "GREATER_THAN", "value": cursor - 1}])
        max_epoch = cursor or 0
        for lead in self.client.paginate(f"{form_id}/leads", params):
            epoch = _parse_created(lead.get("created_time"))
            max_epoch = max(max_epoch, epoch)
            # The 1 s overlap window re-fetches boundary-second leads every cycle until a
            # newer lead arrives. Side effects (archive, events, stats) must fire only on
            # FIRST sight, or an idle form spams ~1,440 duplicate lines/events per day.
            first_sight = cursor is None or epoch > cursor
            kind, rec = classify_lead(lead)
            if kind == "ok":
                status = self.ledger.add_lead(rec)          # idempotent: safe on re-fetch
                if status == LeadStatus.PENDING:
                    stats["new"] += 1
                    self._archive(lead)
                elif first_sight:
                    stats["duplicate"] += 1
                    self._archive(lead)   # new leadgen event, known email — keep the audit trail (spec §4.2.7)
            elif first_sight:
                stats[kind] += 1
                if kind == "test":
                    self.ledger.record_event("meta_test_skipped", str(lead.get("id") or ""))
                else:
                    self.ledger.record_event("meta_bad_lead", json.dumps(lead)[:500])
                self._archive(lead)
        # cursor advances only AFTER the page's leads are added + archived (spec §4.2.8)
        if max_epoch and max_epoch != (cursor or 0):
            self.ledger.set_cursor(form_id, max_epoch)

    def _archive(self, lead_json: dict):
        day = self.clock().astimezone(self.tz).date().isoformat()
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        with open(self.archive_dir / f"{day}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(lead_json, ensure_ascii=False) + "\n")
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/metasource.py tests/test_metasource.py
git commit -m "feat: MetaLeadSource poll cycle with cursors and raw archive"
```

---

### Task 7: `FetcherLoop` — strikes, alert-once, token alert, recovery

**Files:**
- Modify: `src/leadsubmitter/metasource.py`
- Modify: `tests/test_metasource.py`

- [ ] **Step 1: Write failing tests** — append to `tests/test_metasource.py`:

```python
from leadsubmitter.metasource import FetcherLoop, GraphError


class FlakySource:
    def __init__(self, errors): self.errors = list(errors); self.polls = 0
    def poll_once(self):
        self.polls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {}


class Recorder:
    def __init__(self): self.alerts = []
    def alert(self, m): self.alerts.append(m)


def make_loop(tmp_path, errors, threshold=3):
    ledger = Ledger(tmp_path / "l.db")
    n = Recorder()
    fl = FetcherLoop(FlakySource(errors), ledger, n, failure_alert_threshold=threshold,
                     poll_seconds=60)
    return fl, n, ledger


def test_alert_fires_once_at_threshold_then_recovery(tmp_path):
    fl, n, ledger = make_loop(tmp_path, [GraphError("x", http_status=500)] * 4, threshold=3)
    for _ in range(4):
        fl.tick()
    assert len(n.alerts) == 1 and "consecutive" in n.alerts[0]   # only one alert
    fl.tick()                                                     # success
    assert len(n.alerts) == 2 and "recovered" in n.alerts[1].lower()
    fl.tick()                                                     # still healthy -> quiet
    assert len(n.alerts) == 2


def test_token_error_alerts_immediately(tmp_path):
    fl, n, _ = make_loop(tmp_path, [GraphError("dead", code=190)], threshold=5)
    fl.tick()
    assert len(n.alerts) == 1 and "token" in n.alerts[0].lower()


def test_unexpected_exception_counts_and_never_propagates(tmp_path):
    fl, n, ledger = make_loop(tmp_path, [ValueError("weird payload")] * 3, threshold=3)
    for _ in range(3):
        fl.tick()                                # must not raise
    assert len(n.alerts) == 1
    events = ledger.db.execute("SELECT kind FROM events").fetchall()
    assert all(e["kind"] == "meta_fetch_error" for e in events) and len(events) == 3
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ImportError: cannot import name 'FetcherLoop'`.

- [ ] **Step 3: Implement** — add to `src/leadsubmitter/metasource.py`:

```python
class FetcherLoop:
    """Wraps MetaLeadSource.poll_once with strike counting and alert-once semantics
    (spec §4.3). Runs on the fetcher thread; must never let an exception escape."""

    def __init__(self, source, ledger, notifier, failure_alert_threshold=5, poll_seconds=60):
        self.source = source
        self.ledger = ledger
        self.notifier = notifier
        self.threshold = failure_alert_threshold
        self.poll_seconds = poll_seconds
        self.strikes = 0
        self.alerted = False

    def tick(self):
        try:
            self.source.poll_once()
        except Exception as e:
            self.strikes += 1
            try:
                self.ledger.record_event("meta_fetch_error", repr(e)[:500])
            except Exception:
                pass                                # event logging must not kill the loop
            token_dead = isinstance(e, GraphError) and e.is_token_error
            if not self.alerted and (token_dead or self.strikes >= self.threshold):
                self.alerted = True
                if token_dead:
                    self.notifier.alert(
                        "Meta token expired/revoked (Graph error 190) — regenerate the "
                        "System User token and update META_ACCESS_TOKEN in .env.")
                else:
                    self.notifier.alert(
                        f"Meta fetch failing for {self.strikes} consecutive cycles "
                        f"(~{self.strikes * self.poll_seconds // 60} min dark): {e!r}")
            return
        if self.alerted:
            self.notifier.alert("Meta fetch recovered — lead polling is healthy again.")
        self.strikes = 0
        self.alerted = False
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_metasource.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/metasource.py tests/test_metasource.py
git commit -m "feat: FetcherLoop strike counting with alert-once and recovery"
```

---

### Task 8: Service tick rework — immediate submit, persisted burst pacing, cap alert, canary throttle

**Files:**
- Modify: `src/leadsubmitter/service.py`
- Modify: `tests/test_service.py`

- [ ] **Step 1: Update `tests/test_service.py`.** In `build()`: change the `Cfg` inner classes to drop active hours and allow a cap override; delete `test_tick_skips_outside_local_active_hours`; add the new tests. The changed `build` and new/changed tests:

```python
def build(tmp_path, submitter, canary, leads=(), clock=lambda: T, daily_cap=30):
    L = Ledger(tmp_path / "l.db", clock=clock, tz="America/Toronto")
    for lead in leads:
        L.add_lead(lead)
    class Cfg:  # minimal shape used by Service
        timezone = "America/Toronto"
        class pacing: daily_cap=30; min_gap_seconds=60; max_gap_seconds=120; \
            browser_restart_every=10
        class canary: every_n_leads = 2; miss_threshold = 2; confirm_timeout_seconds = 1200
    Cfg.pacing.daily_cap = daily_cap
    svc = Service(config=Cfg, ledger=L, leadsource=None, submitter=submitter,
                  canary=canary, notifier=_Recorder(), clock=clock,
                  rng=random.Random(0))
    return svc, L
```

Replace `test_tick_skips_outside_local_active_hours` with:

```python
def test_tick_submits_at_night_24_7(tmp_path):
    # 06:00 UTC == 02:00 America/Toronto. The active-hours gate is GONE (spec 2026-06-12 §5):
    # a night lead must trigger the funnel immediately.
    early = datetime(2026, 6, 3, 6, 0, tzinfo=timezone.utc)
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True)], clock=lambda: early)
    svc.tick()
    assert sub.submitted == ["a@x.com"]
```

Append:

```python
def test_burst_pacing_gap_between_consecutive_submits(tmp_path):
    now = {"t": T}
    clock = lambda: now["t"]
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=clock,
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    svc.tick()                                       # same instant: gap not elapsed
    assert sub.submitted == ["a@x.com"]
    stamp = datetime.fromisoformat(L.get_state("next_allowed_submit_at"))
    assert T + timedelta(seconds=60) <= stamp <= T + timedelta(seconds=120)
    now["t"] = T + timedelta(seconds=121)            # past max gap
    svc.tick()
    assert sub.submitted == ["a@x.com", "b@x.com"]


def test_pacing_stamp_survives_restart(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    sub2 = FakeSubmitter()
    # "restart": a fresh Service over the SAME ledger (same db file)
    svc2 = Service(config=svc.config, ledger=L, leadsource=None, submitter=sub2,
                   canary=FakeCanary(), notifier=_Recorder(), clock=lambda: T,
                   rng=random.Random(0))
    svc2.tick()                                      # restart can't enable instant double-submit
    assert sub2.submitted == []


def test_cap_hit_alerts_once_per_day_and_queues(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), daily_cap=1,
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()                                       # submits A (cap reached)
    later = T + timedelta(seconds=200)
    svc.clock = lambda: later
    svc.tick()                                       # B blocked by cap -> one alert
    svc.tick()                                       # still blocked -> no second alert
    assert sub.submitted == ["a@x.com"]
    cap_alerts = [a for a in svc.notifier.alerts if "cap" in a.lower()]
    assert len(cap_alerts) == 1
    assert L.get_status("b@x.com") == LeadStatus.PENDING


def test_canary_poll_throttled_to_once_per_minute(tmp_path):
    sub = FakeSubmitter()
    can = FakeCanary()
    now = {"t": T}
    svc, L = build(tmp_path, sub, can, clock=lambda: now["t"])
    svc.tick(); svc.tick(); svc.tick()               # same instant
    assert can.polled == 1
    now["t"] = T + timedelta(seconds=61)
    svc.tick()
    assert can.polled == 2
```

Also extend `FakeCanary` with a poll counter (replace the class):

```python
class FakeCanary:
    def __init__(self): self.sent = 0; self.confirm = True; self.polled = 0
    def send_probe(self): self.sent += 1; return "canary-x@d.com"
    def poll_once(self):
        self.polled += 1
        return ["canary-x@d.com"] if self.confirm else []
```

And add `from datetime import datetime, timezone, timedelta` to the imports (timedelta is new).

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_service.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — old `tick()` ignores pacing stamp/cap alert/throttle (`ImportError`/`TypeError` from `can_submit_now` signature change is the first failure).

- [ ] **Step 3: Rework `src/leadsubmitter/service.py`.** Replace `tick()` and add helpers; keep `startup_recovery`, `ingest`, `evaluate_canary_timeouts`, `maybe_send_daily_summary` exactly as they are. New/changed code:

```python
# new module-level constants and imports at top of service.py
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .models import Outcome, LeadStatus, LeadRecord
from .scheduler import can_submit_now, next_gap_seconds

SUBMIT_TICK_SECONDS = 5       # submitter thread cadence: cheap read-only gates
CANARY_POLL_SECONDS = 60      # IMAP poll throttle inside the tick loop
```

In `__init__`, add:
```python
        self._last_canary_poll = None
        self._cap_alert_day = None
```

Replace `tick()`:
```python
    def tick(self):
        """One submitter-side pass (runs every SUBMIT_TICK_SECONDS on the submitter
        thread). Submits IMMEDIATELY when a lead is pending and pacing allows —
        randomized gaps apply only BETWEEN consecutive submissions (spec §5)."""
        now = self.clock().astimezone(timezone.utc)
        now_local = now.astimezone(ZoneInfo(self.config.timezone))
        self.maybe_send_daily_summary(now_local)
        self.ingest()
        self._maybe_poll_canary(now)
        row = self.ledger.next_pending()
        if row is None:
            return
        paused = self.ledger.is_paused()
        count_today = self.ledger.count_submitted_today()
        if not can_submit_now(count_today, self.config.pacing.daily_cap, paused):
            if not paused and count_today >= self.config.pacing.daily_cap:
                self._maybe_alert_cap(now_local)
            return
        if not self._pacing_allows(now):
            return
        self._submit_one(row, now)

    def _submit_one(self, row, now):
        self.ledger.mark_attempting(row.email_norm)     # committed BEFORE submit (at-most-once)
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
        # Pace the NEXT submission regardless of outcome — every attempt drove the browser.
        gap = next_gap_seconds(self.rng, self.config.pacing.min_gap_seconds,
                               self.config.pacing.max_gap_seconds)
        self.ledger.set_state("next_allowed_submit_at",
                              (now + timedelta(seconds=gap)).isoformat())
        # Canary cadence uses an in-memory counter (resets on restart — an accepted
        # simplification; at worst it advances/delays one probe after a rare restart).
        self._submits_since_canary += 1
        if self._submits_since_canary >= self.config.canary.every_n_leads:
            self._submits_since_canary = 0
            self.canary.send_probe()

    def _pacing_allows(self, now) -> bool:
        stamp = self.ledger.get_state("next_allowed_submit_at")
        return (not stamp) or now >= datetime.fromisoformat(stamp)

    def _maybe_poll_canary(self, now):
        if (self._last_canary_poll
                and (now - self._last_canary_poll).total_seconds() < CANARY_POLL_SECONDS):
            return
        self._last_canary_poll = now
        self.canary.poll_once()
        self.evaluate_canary_timeouts(self.config.canary.confirm_timeout_seconds)

    def _maybe_alert_cap(self, now_local):
        day = now_local.date().isoformat()
        if self._cap_alert_day == day:
            return
        self._cap_alert_day = day
        queued = self.ledger.count_status(LeadStatus.PENDING)
        self.ledger.record_event("cap_hit", f"queued={queued}")
        self.notifier.alert(
            f"Daily cap ({self.config.pacing.daily_cap}) hit — {queued} pending lead(s) "
            f"queued until tomorrow.")
```

Leave `run_forever` broken for now (it still calls the old gates) — it is replaced in Task 9. Delete the old `from .scheduler import can_submit_now, next_gap_seconds` line if duplicated and the old `import time` if duplicated.

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_service.py -q 2>&1 | tr -d '\r'`
Expected: all pass (the old `run_forever` is not exercised by tests).

- [ ] **Step 5: Full suite, commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'` — expected: all pass.
```bash
git add src/leadsubmitter/service.py tests/test_service.py
git commit -m "feat: immediate-submit tick with persisted burst pacing, cap alert, canary throttle"
```

---

### Task 9: Threaded `run_forever` — supervisor + loop threads + finalizer

**Files:**
- Modify: `src/leadsubmitter/service.py`
- Modify: `tests/test_service.py`

- [ ] **Step 1: Write failing tests** — append to `tests/test_service.py`:

```python
import threading
import time as _time


def test_run_forever_smoke_submits_on_thread_and_closes_browser(tmp_path):
    sub = FakeSubmitter()
    closed = []
    sub.close = lambda: closed.append(True)
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    stop = threading.Event()
    t = threading.Thread(target=svc.run_forever,
                         kwargs={"stop_event": stop, "sleep": lambda s: _time.sleep(0.01)})
    t.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and not sub.submitted:
        _time.sleep(0.05)
    stop.set()
    t.join(15)
    assert not t.is_alive()
    assert sub.submitted == ["a@x.com"]
    assert closed == [True]          # browser closed ON the submitter thread (finalizer)


def test_run_forever_runs_fetcher_loop_when_provided(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    ticks = []
    class FakeFetcher:
        poll_seconds = 0.01
        def tick(self): ticks.append(1)
    stop = threading.Event()
    t = threading.Thread(target=svc.run_forever,
                         kwargs={"fetcher_loop": FakeFetcher(), "stop_event": stop,
                                 "sleep": lambda s: _time.sleep(0.01)})
    t.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and len(ticks) < 2:
        _time.sleep(0.05)
    stop.set()
    t.join(15)
    assert len(ticks) >= 2


def test_loop_thread_survives_exceptions_and_alerts_once_per_streak(tmp_path):
    from leadsubmitter.service import _LoopThread
    rec = _Recorder()
    calls = []
    def flaky():
        calls.append(1)
        if len(calls) <= 2:                       # two consecutive errors -> ONE alert
            raise RuntimeError("boom")
    stop = threading.Event()
    lt = _LoopThread("test", flaky, interval=0.01, stop=stop, notifier=rec)
    lt.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and len(calls) < 3:
        _time.sleep(0.02)
    stop.set()
    lt.join(5)
    assert len(calls) >= 3                            # kept ticking after the exceptions
    assert len([a for a in rec.alerts if "boom" in a]) == 1   # one alert per error streak
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_service.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ImportError: cannot import name '_LoopThread'` / old `run_forever` signature.

- [ ] **Step 3: Implement** — in `src/leadsubmitter/service.py`, add `import threading` at top, add `_LoopThread`, and replace `run_forever`:

```python
class _LoopThread:
    """Daemon thread that calls fn() every `interval` seconds until `stop` is set.
    Exceptions are alerted and swallowed — a loop must never die silently. The
    optional finalizer runs ON this thread when the loop exits (the Playwright sync
    API is thread-bound, so the submitter thread must close its own browser)."""

    def __init__(self, name, fn, interval, stop, notifier, finalizer=None):
        self.name = name
        self.fn = fn
        self.interval = interval
        self.stop = stop
        self.notifier = notifier
        self.finalizer = finalizer
        self.thread = None

    def _run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.fn()
                    self._erroring = False
                except Exception as e:
                    # Alert ONCE per error streak (a 5 s loop must not page every 5 s —
                    # e.g. a malformed file in data/leads raises identically every tick).
                    if not self._erroring:
                        self._erroring = True
                        self.notifier.alert(
                            f"{self.name} loop error (will keep running; alerting once "
                            f"until recovery): {e!r}")
                self.stop.wait(self.interval)
        finally:
            if self.finalizer:
                try:
                    self.finalizer()
                except Exception:
                    pass

    def start(self):
        self._erroring = False
        self.thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self.thread.start()

    def ensure_alive(self):
        if self.thread and not self.thread.is_alive() and not self.stop.is_set():
            self.restarts = getattr(self, "restarts", 0) + 1
            self.notifier.alert(f"{self.name} thread died — restarting it "
                                f"(restart #{self.restarts}).")
            self.stop.wait(min(30, 2 ** self.restarts))   # backoff, abortable on shutdown
            if not self.stop.is_set():
                self.start()

    def join(self, timeout=None):
        if self.thread:
            self.thread.join(timeout)
```

```python
    def run_forever(self, fetcher_loop=None, stop_event=None, sleep=time.sleep):
        """Supervisor: starts the submitter loop (and the Meta fetcher loop when
        configured), restarts a dead thread, and shuts both down on stop/Ctrl-C."""
        self.startup_recovery()
        stop = stop_event or threading.Event()
        loops = [_LoopThread("submitter", self.tick, SUBMIT_TICK_SECONDS, stop,
                             self.notifier, finalizer=self.submitter.close)]
        if fetcher_loop is not None:
            loops.append(_LoopThread("meta-fetcher", fetcher_loop.tick,
                                     fetcher_loop.poll_seconds, stop, self.notifier))
        for lt in loops:
            lt.start()
        try:
            while not stop.is_set():
                sleep(1)
                for lt in loops:
                    lt.ensure_alive()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            for lt in loops:
                # Longer than a worst-case human-paced submit (~90 s): the submitter
                # thread must finish its in-flight submit and run its browser finalizer
                # BEFORE the main thread's fallback submitter.close() in __main__.
                lt.join(timeout=120)
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_service.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Full suite, commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'` — expected: all pass.
```bash
git add src/leadsubmitter/service.py tests/test_service.py
git commit -m "feat: threaded run_forever with supervisor and thread-local browser close"
```

---

### Task 10: `reconcile.py` — sheet parsing + ledger reconcile

**Files:**
- Create: `src/leadsubmitter/reconcile.py`
- Create: `tests/test_reconcile.py`
- Modify: `pyproject.toml` (add openpyxl)

- [ ] **Step 1: Install the new dependency**

Run: `python.exe -m pip install openpyxl 2>&1 | tr -d '\r' | tail -1`
In `pyproject.toml`, change the dependencies line to:
```toml
dependencies = ["patchright>=1.40", "openpyxl>=3.1"]
```

- [ ] **Step 2: Write failing tests** — create `tests/test_reconcile.py`:

```python
# tests/test_reconcile.py
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, LeadStatus
from leadsubmitter.reconcile import parse_sheet, row_to_lead, reconcile

HEADER = ["id", "created_time", "ad_id", "ad_name", "form_id", "email",
          "full_name", "phone_number", "lead_status"]
ROWS = [
    ["l:111", "2026-04-27T09:37:46-05:00", "", "", "f:5823", "test@meta.com",
     "<test lead: dummy data for full_name>", "p:000", "confirmed"],
    ["l:222", "2026-04-28T15:08:04-05:00", "ag:1", "Ad", "f:5823", "haleh@x.com",
     "Haleh", "p:416", "CREATED"],
    ["l:333", "2026-05-03T10:28:26-05:00", "ag:2", "Ad", "f:5823", "shery@x.com",
     "Shery Aghdasi", "p:437", "CREATED"],
    ["l:444", "2026-05-03T10:28:26-05:00", "ag:2", "Ad", "f:5823", "",
     "No Email", "", "CREATED"],
]


def make_csv(path):
    import csv
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(ROWS)


def make_xlsx(path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(HEADER)
    for r in ROWS:
        ws.append(r)
    wb.save(path)


def test_row_to_lead_strips_l_prefix_and_splits_name():
    kind, rec = row_to_lead({"id": "l:333", "email": "shery@x.com",
                             "full_name": "Shery Aghdasi"})
    assert kind == "ok"
    assert rec.source_id == "333" and rec.first_name == "Shery" and rec.consent is True


def test_row_to_lead_classifies_test_and_bad():
    assert row_to_lead({"id": "l:1", "email": "test@meta.com", "full_name": "X"})[0] == "test"
    assert row_to_lead({"id": "l:1", "email": "x",
                        "full_name": "<test lead: dummy data for full_name>"})[0] == "test"
    assert row_to_lead({"id": "l:1", "email": "", "full_name": "X"})[0] == "bad"
    assert row_to_lead({"id": "l:1", "email": "not-an-email", "full_name": "X"})[0] == "bad"


def test_parse_sheet_csv_and_xlsx_agree(tmp_path):
    make_csv(tmp_path / "s.csv")
    make_xlsx(tmp_path / "s.xlsx")
    rows_csv = list(parse_sheet(tmp_path / "s.csv"))
    rows_xlsx = list(parse_sheet(tmp_path / "s.xlsx"))
    assert len(rows_csv) == len(rows_xlsx) == 4
    assert rows_csv[1]["email"] == rows_xlsx[1]["email"] == "haleh@x.com"


def test_reconcile_enqueues_only_missing(tmp_path):
    make_csv(tmp_path / "s.csv")
    L = Ledger(tmp_path / "l.db")
    L.add_lead(LeadRecord("Haleh", "haleh@x.com", True))         # already known
    report = reconcile(L, parse_sheet(tmp_path / "s.csv"))
    assert report == {"rows": 4, "new_enqueued": 1, "already_known": 1,
                      "test_skipped": 1, "bad_rows": 1}
    assert L.get_status("shery@x.com") == LeadStatus.PENDING
    events = L.db.execute("SELECT kind FROM events WHERE kind='reconcile'").fetchall()
    assert len(events) == 1


def test_reconcile_dry_run_writes_nothing(tmp_path):
    make_csv(tmp_path / "s.csv")
    L = Ledger(tmp_path / "l.db")
    report = reconcile(L, parse_sheet(tmp_path / "s.csv"), dry_run=True)
    assert report["new_enqueued"] == 2
    assert L.get_status("shery@x.com") is None                   # nothing written
    assert L.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] == 0
```

- [ ] **Step 3: Run to verify failure**

Run: `python.exe -m pytest tests/test_reconcile.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.reconcile'`.

- [ ] **Step 4: Create `src/leadsubmitter/reconcile.py`:**

```python
# src/leadsubmitter/reconcile.py
"""Manual reconcile: dedupe a lead-sheet snapshot (OneDrive export) against the
ledger and enqueue whatever is missing (spec §6). The operator downloads the
sheet themselves — no OneDrive auth lives in this system."""
import csv
import json
from pathlib import Path
from typing import Iterator, Optional, Tuple

from .models import LeadRecord, LeadStatus
from .metasource import TEST_EMAIL, TEST_MARKER


def parse_sheet(path) -> Iterator[dict]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from _rows_from_csv(path)
    elif suffix == ".xlsx":
        yield from _rows_from_xlsx(path)
    else:
        raise ValueError(f"unsupported sheet type: {path.name} (use .csv or .xlsx)")


def _rows_from_csv(path: Path) -> Iterator[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            yield {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}


def _rows_from_xlsx(path: Path) -> Iterator[dict]:
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True)
    try:
        rows = wb.active.iter_rows(values_only=True)
        header = [str(h).strip().lower() if h is not None else "" for h in next(rows)]
        for r in rows:
            yield dict(zip(header, ["" if v is None else str(v).strip() for v in r]))
    finally:
        wb.close()


def row_to_lead(row: dict) -> Tuple[str, Optional[LeadRecord]]:
    """('ok', LeadRecord) | ('test', None) | ('bad', None) for one sheet row."""
    email = (row.get("email") or "").strip()
    full_name = (row.get("full_name") or "").strip()
    if email.lower() == TEST_EMAIL or TEST_MARKER in f"{email} {full_name}".lower():
        return "test", None
    if not email or "@" not in email:
        return "bad", None
    sid = (row.get("id") or "").strip()
    if sid.startswith("l:"):
        sid = sid[2:]
    parts = full_name.split()
    return "ok", LeadRecord(first_name=parts[0] if parts else "", email=email,
                            consent=True, source_id=sid or None)


def reconcile(ledger, rows, dry_run: bool = False) -> dict:
    report = {"rows": 0, "new_enqueued": 0, "already_known": 0,
              "test_skipped": 0, "bad_rows": 0}
    seen = set()        # in-sheet duplicate emails: dry-run must match the real run
    for row in rows:
        report["rows"] += 1
        kind, rec = row_to_lead(row)
        if kind == "test":
            report["test_skipped"] += 1
            continue
        if kind == "bad":
            report["bad_rows"] += 1
            continue
        if dry_run:
            known = rec.email_norm in seen or ledger.get_status(rec.email_norm) is not None
            seen.add(rec.email_norm)
            report["already_known" if known else "new_enqueued"] += 1
        else:
            status = ledger.add_lead(rec)
            report["new_enqueued" if status == LeadStatus.PENDING else "already_known"] += 1
    if not dry_run:
        ledger.record_event("reconcile", json.dumps(report))
    return report
```

- [ ] **Step 5: Run tests**

Run: `python.exe -m pytest tests/test_reconcile.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/leadsubmitter/reconcile.py tests/test_reconcile.py pyproject.toml
git commit -m "feat: reconcile command core - sheet parsing and ledger dedupe"
```

---### Task 11: `__main__` wiring — subcommands + Meta fetcher construction

**Files:**
- Modify: `src/leadsubmitter/__main__.py`
- Create: `tests/test_main.py`

- [ ] **Step 1: Write failing tests** — create `tests/test_main.py`:

```python
# tests/test_main.py
import csv
from pathlib import Path
from leadsubmitter.__main__ import main
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadStatus

CONFIG = """
target_url = "https://example.com/"
timezone = "America/Toronto"
[paths]
leads_dir = "{d}/leads"
processed_dir = "{d}/processed"
db_path = "{d}/ledger.sqlite3"
profile_dir = "{d}/profile"
[pacing]
daily_cap = 30
min_gap_seconds = 120
max_gap_seconds = 300
browser_restart_every = 10
[canary]
domain = "c.example.com"
sender_match = "example.com"
confirm_timeout_seconds = 600
every_n_leads = 8
imap_host = "imap.example.com"
"""


def write_config(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.format(d=tmp_path.as_posix()))
    return cfg


def test_reconcile_subcommand_end_to_end(tmp_path, capsys):
    cfg = write_config(tmp_path)
    sheet = tmp_path / "s.csv"
    with open(sheet, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "email", "full_name"])
        w.writerow(["l:1", "new@x.com", "New Person"])
    rc = main(["reconcile", str(sheet), str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "new_enqueued=1" in out
    L = Ledger(tmp_path / "ledger.sqlite3")
    assert L.get_status("new@x.com") == LeadStatus.PENDING


def test_reconcile_dry_run_writes_nothing(tmp_path, capsys):
    cfg = write_config(tmp_path)
    sheet = tmp_path / "s.csv"
    with open(sheet, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "email", "full_name"])
        w.writerow(["l:1", "new@x.com", "New Person"])
    rc = main(["reconcile", str(sheet), str(cfg), "--dry-run"])
    assert rc == 0
    L = Ledger(tmp_path / "ledger.sqlite3")
    assert L.get_status("new@x.com") is None


def test_reconcile_without_file_prints_usage(capsys):
    rc = main(["reconcile"])
    assert rc == 2
    assert "usage" in capsys.readouterr().out.lower()
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_main.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — reconcile argv treated as config path (`FileNotFoundError`) or similar.

- [ ] **Step 3: Rework `src/leadsubmitter/__main__.py`.** Full new content:

```python
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config, load_env_file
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
    fetcher_loop = _build_fetcher(cfg, notifier, clock)
    return service, submitter, canary, cfg, fetcher_loop


def _build_fetcher(cfg, notifier, clock):
    """The fetcher thread gets its OWN Ledger connection (sqlite + threads)."""
    if cfg.meta is None:
        return None
    if not cfg.meta.access_token:
        print("[warn] [meta] configured but META_ACCESS_TOKEN missing — Meta fetching DISABLED.")
        return None
    from .metasource import GraphClient, MetaLeadSource, FetcherLoop
    fetch_ledger = Ledger(cfg.paths.db_path, clock=clock, tz=cfg.timezone)
    client = GraphClient(cfg.meta.access_token, cfg.meta.api_version)
    source = MetaLeadSource(client, cfg.meta.page_id, fetch_ledger,
                            cfg.paths.meta_raw_dir, clock, cfg.timezone)
    return FetcherLoop(source, fetch_ledger, notifier,
                       failure_alert_threshold=cfg.meta.failure_alert_threshold,
                       poll_seconds=cfg.meta.poll_seconds)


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


def run_reconcile(args) -> int:
    from .reconcile import parse_sheet, reconcile
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if not args:
        print("usage: python -m leadsubmitter reconcile <file.xlsx|file.csv> "
              "[config.toml] [--dry-run]")
        return 2
    sheet = Path(args[0])
    config_path = args[1] if len(args) > 1 else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    ledger = Ledger(cfg.paths.db_path, tz=cfg.timezone)
    report = reconcile(ledger, parse_sheet(sheet), dry_run=dry)
    label = " (dry-run)" if dry else ""
    print(f"[reconcile]{label} " + " ".join(f"{k}={v}" for k, v in report.items()))
    return 0


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    if argv and argv[0] == "reconcile":
        return run_reconcile(argv[1:])
    probe_mode = "--probe" in argv
    resume_mode = "--resume" in argv
    argv = [a for a in argv if a not in ("--probe", "--resume")]
    config_path = argv[0] if argv else "config.toml"
    load_env_file()                      # load .env secrets BEFORE reading config
    cfg = load_config(Path(config_path))

    service, submitter, canary, cfg, fetcher_loop = _build(cfg)
    try:
        if resume_mode:
            service.ledger.set_paused(False, "manual resume")
            print("[resume] pause cleared — real submissions will resume on the next tick.")
            return 0
        if probe_mode:
            return run_probe(cfg, canary)
        service.run_forever(fetcher_loop=fetcher_loop)
    finally:
        try:
            # No-op after the submitter thread's finalizer ran. If the 120 s join timed
            # out mid-submit, this cross-thread close would raise (Playwright sync API
            # is thread-bound) — swallow it; the process is exiting anyway.
            submitter.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run tests**

Run: `python.exe -m pytest tests/test_main.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Full suite, commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'` — expected: all pass.
```bash
git add src/leadsubmitter/__main__.py tests/test_main.py
git commit -m "feat: reconcile subcommand and Meta fetcher wiring in entrypoint"
```

---

### Task 12: Live test, config examples, docs

**Files:**
- Create: `tests/test_metasource_live.py`
- Modify: `config.example.toml`, `.env.example`, `README.md`, `docs/ops/windows-task-scheduler.md`

- [ ] **Step 1: Create `tests/test_metasource_live.py`** (deselected by default via the `live` marker):

```python
# tests/test_metasource_live.py
"""Opt-in: hits the real Meta Graph API. Run manually:
    META_ACCESS_TOKEN=... LS_META_PAGE_ID=... python.exe -m pytest -m live tests/test_metasource_live.py -v
"""
import os
import pytest
from leadsubmitter.metasource import GraphClient

pytestmark = pytest.mark.live


@pytest.mark.skipif(not os.environ.get("META_ACCESS_TOKEN")
                    or not os.environ.get("LS_META_PAGE_ID"),
                    reason="META_ACCESS_TOKEN / LS_META_PAGE_ID not set")
def test_can_list_leadgen_forms_for_real():
    client = GraphClient(os.environ["META_ACCESS_TOKEN"])
    forms = list(client.paginate(f"{os.environ['LS_META_PAGE_ID']}/leadgen_forms",
                                 {"fields": "id,name,status"}))
    assert isinstance(forms, list)        # token + permissions work; forms may be empty
    for f in forms:
        assert "id" in f
```

- [ ] **Step 2: Update `config.example.toml`** — remove `active_start_hour`/`active_end_hour`, change `max_gap_seconds` to 300, add:

```toml
[meta]
page_id = "YOUR_FACEBOOK_PAGE_ID"
api_version = "v23.0"
poll_seconds = 60
failure_alert_threshold = 5
```
and a comment on `[pacing]`: `# gaps apply BETWEEN consecutive submissions (burst pacing); idle leads submit immediately, 24/7`.

- [ ] **Step 3: Update `.env.example`** — add:

```
# Meta Graph API — System User token from Business Manager (does not expire).
# Needs: leads_retrieval, pages_show_list, pages_read_engagement, pages_manage_ads
META_ACCESS_TOKEN=
```

- [ ] **Step 4: Update `README.md`** — add a "Meta lead source" section: System-User token creation steps (Business Settings → System Users → Add → assign Page → Generate token with the four permissions), `[meta]` config, the ~1–2.5 min latency expectation, and the `reconcile` usage:

```
python -m leadsubmitter reconcile leads.xlsx config.toml --dry-run   # preview
python -m leadsubmitter reconcile leads.xlsx config.toml             # enqueue missing
```
State that the active-hours window is gone (24/7 submission) and that pacing now means gaps between consecutive submissions only. Add an explicit migration line for the operator's existing `config.toml`: *delete `active_start_hour`/`active_end_hour`, set `max_gap_seconds = 300`, add the `[meta]` section.*

`docs/ops/windows-task-scheduler.md` needs **no change** — its only "active hours" mention is *Windows Update* active hours (a reboot-deferral setting), which must stay. Do not touch it.

Known follow-up (out of scope — `canary.py` is frozen): `ImapInboxReader` opens `IMAP4_SSL` without a socket timeout; a stalled IMAP connection could hang the submitter thread. Note it in README under "Known limitations".

- [ ] **Step 5: Full suite + commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'`
Expected: all pass, 2 deselected (`test_submitter_live.py`, `test_metasource_live.py`).
```bash
git add tests/test_metasource_live.py config.example.toml .env.example README.md docs/ops/windows-task-scheduler.md
git commit -m "docs: meta source setup, reconcile usage, live API test"
```

---

## Final verification (after all tasks)

1. `python.exe -m pytest -q 2>&1 | tr -d '\r'` — everything passes.
2. `python.exe -m pytest -m live tests/test_metasource_live.py -v` with the operator's real token — Graph access proven (operator-dependent; skip if token not yet provisioned).
3. Code review (requesting-code-review skill) against this plan + the spec — iterate until ALL GREEN.
4. Merge `feat/meta-lead-source` → `main` (finishing-a-development-branch skill).
