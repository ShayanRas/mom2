# Interactive Runtime Control (status panel) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `status` an interactive control panel: paginated lead list (local-time stamps) plus a show-then-confirm re-submit of specific emails / last N / a whole status; keep `--watch` (passive auto-refresh) and `--once` (snapshot).

**Architecture:** All decision logic stays in pure, unit-tested functions in `status.py` (paging, local-time render, target resolution, requeue action). `run_status` becomes a thin mode dispatcher: `--once`/`--watch` are non-interactive (testable); the default interactive loop is thin input/print glue calling the pure helpers. Re-queue uses the existing `ledger.requeue(..., reset_attempts=True)`; the running daemon re-submits.

**Tech Stack:** Python 3.11+ (native Windows), stdlib `sqlite3`/`zoneinfo`, pytest, existing ledger/daemon.

**Spec:** `docs/superpowers/specs/2026-06-13-runtime-control-design.md` — read it before starting.

**Branch:** work on `feat/runtime-control` off `main`.

**Test command (always this form — Windows Python from WSL):**
```bash
python.exe -m pytest -q 2>&1 | tr -d '\r'
```
Baseline before Task 1: `112 passed, 2 deselected`.

**Conventions that bind every task:**
- TDD: failing test first, then minimal implementation. Injected `clock`/`now` — never `datetime.now()` inside the pure helpers.
- **Windows console is cp1252** → all rendered output must be **ASCII-only**.
- Do NOT modify `submitter.py`, `canary.py`, `service.py`, `metasource.py`. Only `status.py`, `__main__.py`, `installer/status.bat`, and tests change. `ledger.requeue` already exists — do not change ledger.py.
- Commit only the files named in each task — never `git add -A` (gitignored `config.toml`/`data/` hold secrets).

---

### Task 1: Paginated `collect_status` + local-time render

**Files:**
- Modify: `src/leadsubmitter/status.py`
- Modify: `tests/test_status.py`

- [ ] **Step 1: Update the existing tests + add new ones.** In `tests/test_status.py`, the existing `test_render_is_ascii_only_and_shows_key_facts` and `test_render_shows_stopped_and_paused` call `render_status(s, now_local_str="...")` — that still works (new params default). Append:

```python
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
```

(Add `from datetime import timedelta` to the imports at the top of `tests/test_status.py` if not already present — the existing file imports `datetime, timezone, timedelta`.)

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `collect_status() got an unexpected keyword argument 'recent_limit'` (and missing `total_leads`).

- [ ] **Step 3: Implement.** In `src/leadsubmitter/status.py` (no new imports needed — `datetime` is already imported; `tz` is passed in). Replace `_recent_leads`, `collect_status`, and `render_status`:

```python
def _recent_leads(ledger, limit: int, offset: int):
    # rowid DESC tiebreak makes OFFSET paging deterministic when timestamps tie
    # (e.g. a burst of leads attempted in the same instant) — without it, pages could overlap.
    rows = ledger.db.execute(
        "SELECT email, status, COALESCE(last_attempt, first_seen) AS ts FROM leads "
        "ORDER BY ts DESC, rowid DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    return [(r["ts"], r["status"], r["email"]) for r in rows]


def _total_leads(ledger) -> int:
    return ledger.db.execute("SELECT COUNT(*) c FROM leads").fetchone()["c"]


def collect_status(ledger, now_utc, stale_after_seconds: int = 120,
                   recent_limit: int = 15, recent_offset: int = 0) -> dict:
    hb = ledger.get_state("last_heartbeat")
    running = False
    if hb:
        running = (now_utc - datetime.fromisoformat(hb)).total_seconds() <= stale_after_seconds
    paused = ledger.is_paused()
    return {
        "running": running,
        "last_heartbeat": hb,
        "submitted_today": ledger.count_submitted_today(),
        "total_submitted": ledger.total_submitted(),
        "pending": ledger.count_status(LeadStatus.PENDING),
        "needs_review": ledger.count_status(LeadStatus.NEEDS_REVIEW),
        "paused": paused,
        "paused_reason": _last_event_detail(ledger, "paused") if paused else "",
        "recent": _recent_leads(ledger, recent_limit, recent_offset),
        "recent_offset": recent_offset,
        "total_leads": _total_leads(ledger),
    }


def _local_hm(ts: str, tz) -> str:
    """UTC ISO timestamp -> local HH:MM (tz=None keeps the raw HH:MM:SS slice)."""
    if not ts:
        return ""
    if tz is None:
        return ts[11:19] or ts[:10]
    try:
        return datetime.fromisoformat(ts).astimezone(tz).strftime("%H:%M")
    except ValueError:
        return ts[11:19] or ts[:10]


def render_status(s: dict, now_local_str: str, tz=None, interactive: bool = False) -> str:
    flag = "RUNNING" if s["running"] else "STOPPED - app is not running"
    paused = "NO"
    if s["paused"]:
        paused = "YES - " + (s["paused_reason"] or "paused")
    lines = [
        BAR,
        "  LEAD SUBMITTER STATUS        " + flag,
        "  " + now_local_str,
        BAR,
        "  Submitted today : %-6d  In queue (pending) : %d" % (s["submitted_today"], s["pending"]),
        "  Total submitted : %-6d  Needs review       : %d" % (s["total_submitted"], s["needs_review"]),
        "  Paused          : " + paused,
        DASH,
    ]
    offset = s.get("recent_offset", 0)
    if interactive and s["recent"]:
        start = offset + 1
        end = offset + len(s["recent"])
        lines.append("  Recent  (%d-%d of %d)" % (start, end, s.get("total_leads", end)))
    else:
        lines.append("  Recent:")
    if s["recent"]:
        for i, (ts, st, em) in enumerate(s["recent"]):
            if interactive:
                lines.append("  %3d) %-12s %-30s %s" % (offset + i + 1, st, em, _local_hm(ts, tz)))
            else:
                lines.append("   %-8s  %-11s %s" % (_local_hm(ts, tz), st, em))
    else:
        lines.append("   (no leads yet)")
    lines.append(BAR)
    if interactive:
        lines.append("  [Enter] refresh   [m] more   [r] re-submit   [x] exit")
    else:
        lines.append("  refreshes every 10s - close this window to stop watching")
    return "\n".join(lines)
```

- [ ] **Step 4: Run to verify pass**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: all pass (existing + new).

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/status.py tests/test_status.py
git commit -m "feat: paginated status (offset/limit + total) and local-time recent stamps"
```

---

### Task 2: `resolve_targets` + `requeue_targets`

**Files:**
- Modify: `src/leadsubmitter/status.py`
- Modify: `tests/test_status.py`

- [ ] **Step 1: Write failing tests** — append to `tests/test_status.py`:

```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ImportError: cannot import name 'resolve_targets'`.

- [ ] **Step 3: Implement.** Append to `src/leadsubmitter/status.py`:

```python
def resolve_targets(ledger, text: str) -> dict:
    """Parse a re-submit target spec into concrete email_norms.
    Forms: '<email> <email>...' | 'last N' | 'status <name>'. Returns
    {emails: [...], unknown: [...], error: str}."""
    # Returns display `email` values; these equal `email_norm` by the LeadRecord invariant
    # (email_norm = email.strip().lower()), and requeue_targets re-normalizes defensively.
    out = {"emails": [], "unknown": [], "error": ""}
    text = (text or "").strip()
    if not text:
        return out
    parts = text.split()
    head = parts[0].lower()

    if head == "last":
        if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
            out["error"] = "usage: last <positive number>"
            return out
        n = int(parts[1])
        rows = ledger.db.execute(
            "SELECT email FROM leads ORDER BY COALESCE(last_attempt, first_seen) DESC, rowid DESC "
            "LIMIT ?", (n,)).fetchall()
        out["emails"] = [r["email"] for r in rows]
        return out

    if head == "status":
        if len(parts) != 2:
            out["error"] = "usage: status <name>"
            return out
        valid = {s.value for s in LeadStatus}
        name = parts[1].lower()
        if name not in valid:
            out["error"] = f"unknown status '{parts[1]}' (valid: {', '.join(sorted(valid))})"
            return out
        rows = ledger.db.execute(
            "SELECT email FROM leads WHERE status=? ORDER BY COALESCE(last_attempt, first_seen) DESC",
            (name,)).fetchall()
        out["emails"] = [r["email"] for r in rows]
        return out

    # otherwise: treat every token as an email; validate against the ledger by email_norm
    for tok in parts:
        norm = tok.strip().lower()
        row = ledger.db.execute(
            "SELECT email FROM leads WHERE email_norm=?", (norm,)).fetchone()
        if row:
            out["emails"].append(row["email"])
        else:
            out["unknown"].append(norm)
    return out


def requeue_targets(ledger, emails) -> int:
    """Re-queue each lead (by displayed email) to PENDING with a fresh retry budget;
    record a manual_requeue event. Returns the count re-queued."""
    n = 0
    for em in emails:
        ledger.requeue(em.strip().lower(), reset_attempts=True)
        ledger.record_event("manual_requeue", "operator re-submit", em.strip().lower())
        n += 1
    return n
```

- [ ] **Step 4: Run to verify pass**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/status.py tests/test_status.py
git commit -m "feat: resolve_targets (emails/last N/status) + requeue_targets re-submit action"
```

---

### Task 3: Interactive `run_status` (default) + `--watch`/`--once`

**Files:**
- Modify: `src/leadsubmitter/__main__.py`
- Modify: `installer/status.bat`

- [ ] **Step 1: Rewrite `run_status` in `src/leadsubmitter/__main__.py`.** Replace the whole function with a mode dispatcher. `--once` and `--watch` are non-interactive (the old loop); the default is the interactive panel.

```python
def run_status(args) -> int:
    import os
    import time as _time
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from .status import (collect_status, render_status, resolve_targets, requeue_targets)
    once = "--once" in args
    watch = "--watch" in args
    args = [a for a in args if a not in ("--once", "--watch")]
    config_path = args[0] if args else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    ledger = Ledger(cfg.paths.db_path, tz=cfg.timezone)
    tz = ZoneInfo(cfg.timezone)

    def snapshot(offset=0, interactive=False):
        now = datetime.now(timezone.utc)
        s = collect_status(ledger, now, recent_offset=offset)
        local = now.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
        return render_status(s, local, tz=tz, interactive=interactive), s

    # --once: one snapshot
    if once:
        text, _ = snapshot()
        print(text)
        return 0

    # --watch: passive auto-refresh (Bahareh's desktop shortcut)
    if watch:
        while True:
            text, _ = snapshot()
            os.system("cls" if os.name == "nt" else "clear")
            print(text)
            _time.sleep(10)

    # default: interactive control panel
    offset = 0
    while True:
        text, s = snapshot(offset=offset, interactive=True)
        os.system("cls" if os.name == "nt" else "clear")
        print(text)
        try:
            cmd = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        low = cmd.lower()
        if low in ("x", "q", "quit", "exit"):
            return 0
        if low == "m":
            offset += 15
            if offset >= s["total_leads"]:
                offset = 0
            continue
        if low == "r":
            _interactive_resubmit(ledger, resolve_targets, requeue_targets)
            continue
        # Enter / anything else -> refresh
        continue


def _interactive_resubmit(ledger, resolve_targets, requeue_targets):
    print("  Re-submit which?")
    print("    - emails:   space-separated   (e.g. a@x.com b@y.com)")
    print("    - last N:   e.g.  last 5")
    print("    - a status: e.g.  status needs_review")
    print("    - blank to cancel")
    try:
        spec = input("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not spec:
        return
    r = resolve_targets(ledger, spec)
    if r["error"]:
        print("  ! " + r["error"]); input("  (enter to continue) "); return
    if r["unknown"]:
        print("  ! not found (skipped): " + ", ".join(r["unknown"]))
    if not r["emails"]:
        print("  nothing to re-submit."); input("  (enter to continue) "); return
    print(f"  These {len(r['emails'])} lead(s) will be re-queued:")
    print("    " + ", ".join(r["emails"][:20]) + (" ..." if len(r["emails"]) > 20 else ""))
    try:
        confirm = input("  Type 'yes' to confirm: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if confirm != "yes":
        print("  cancelled."); input("  (enter to continue) "); return
    n = requeue_targets(ledger, r["emails"])
    print(f"  Re-queued {n} lead(s). The service will re-submit them shortly.")
    input("  (enter to continue) ")
```

- [ ] **Step 2: Update `installer/status.bat`** so the desktop shortcut opens the passive watch view (not the interactive prompt). Replace the `python -m leadsubmitter status config.toml` line with:

```bat
python -m leadsubmitter status --watch config.toml
```

- [ ] **Step 3: Verify existing tests still pass + manual check.**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'`
Expected: all pass — the test suite uses `status --once` (test_main), which is unchanged behavior. The interactive default and `--watch` are loops (not unit-tested), so no test exercises them.

Manual smoke (optional, on this machine — interactive needs a TTY): `python.exe -m leadsubmitter status --once config.toml` prints a snapshot; `echo x | python.exe -m leadsubmitter status config.toml` enters the interactive loop and exits on `x`.

- [ ] **Step 4: Commit**

```bash
git add src/leadsubmitter/__main__.py installer/status.bat
git commit -m "feat: interactive status control panel (default) + --watch/--once; shortcut uses --watch"
```

---

### Task 4: Docs

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Update the README status section** — replace the "Check status" lines in the deploy section with:

```
Check status / control (you, in a terminal):  python -m leadsubmitter status config.toml
  - interactive panel: [Enter] refresh, [m] more (page the list), [r] re-submit, [x] exit
  - re-submit picks targets at runtime: emails, "last N", or "status <name>" (e.g. needs_review),
    always shown + confirmed before it re-queues; the running service then re-submits them.

Bahareh's "Lead Submitter Status" desktop shortcut opens the passive auto-refresh view
(`status --watch`) - read-only, nothing to click.
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: status control panel usage (interactive vs --watch)"
```

---

## Final verification (after all tasks)

1. `python.exe -m pytest -q 2>&1 | tr -d '\r'` — all pass (≈124 passed: 112 + ~4 Task1 + ~7 Task2; exact number is fine as long as green, 2 deselected).
2. Manual: `echo -e "m\nr\nlast 1\nyes\nx" | python.exe -m leadsubmitter status config.toml` walks page → re-submit last 1 → confirm → then exits cleanly on end-of-input (the trailing `x` is absorbed by the "enter to continue" prompt; the loop returns 0 on EOF). Re-queue is dedup-safe.
3. Code review (requesting-code-review) against this plan + spec — iterate until ALL GREEN.
4. Merge `feat/runtime-control` -> `main` (finishing-a-development-branch) and push.
