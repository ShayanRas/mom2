# Deployment Packaging + Status Checker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the leadsubmitter deploy + stay alive on Bahareh's Windows laptop with one install script, update via `git pull`, and give both operators a simple double-click "Status" window — plus run Chrome minimized so it doesn't grab focus.

**Architecture:** A `status` viewer reads the SQLite ledger (single source of truth) and reports RUNNING/STOPPED from a heartbeat the service writes each tick. PowerShell/batch scripts under `installer/` register a Windows Task Scheduler job (auto-start at logon, auto-restart on crash, no-sleep power) and handle updates. A one-line submitter tweak launches Chrome off-screen.

**Tech Stack:** Python 3.11+ (native Windows on her machine), stdlib `sqlite3`/`os`/`time`, pytest, PowerShell + batch (Task Scheduler, `powercfg`), existing Patchright submitter.

**Spec:** `docs/superpowers/specs/2026-06-13-deployment-packaging-design.md` — read it before starting.

**Branch:** work on `feat/deployment-packaging` off `main`.

**Test command (always this form — Windows Python from WSL):**
```bash
python.exe -m pytest -q 2>&1 | tr -d '\r'
```
Baseline before Task 1: `104 passed, 2 deselected`.

**Conventions that bind every task:**
- TDD: failing test first, then minimal implementation. Injected `clock` (aware-UTC) — never `datetime.now()` inside logic.
- **Windows console is cp1252** — the Status output and any `print` it does must be **ASCII-only** (no ✓/✗/emoji; a non-encodable char crashes the live console, as seen earlier). Lead emails are ASCII.
- Do NOT modify `canary.py`. The PowerShell/batch scripts target *her native Windows* (`python`), while the pytest tests run in our WSL dev env (`python.exe`).
- Commit only the files named in each task — never `git add -A` (gitignored `config.toml`/`data/` hold secrets).

---

### Task 1: Heartbeat — the service proves it's alive

**Files:**
- Modify: `src/leadsubmitter/service.py`
- Test: `tests/test_service.py` (append)

- [ ] **Step 1: Write the failing test** — append to `tests/test_service.py`:

```python
def test_tick_writes_heartbeat(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())          # no pending leads
    assert L.get_state("last_heartbeat") is None
    svc.tick()                                           # nothing to submit, but must heartbeat
    hb = L.get_state("last_heartbeat")
    assert hb is not None
    assert datetime.fromisoformat(hb) == T               # written from the injected clock (UTC)
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_service.py::test_tick_writes_heartbeat -q 2>&1 | tr -d '\r'`
Expected: FAIL — `last_heartbeat` is None after tick.

- [ ] **Step 3: Implement.** In `src/leadsubmitter/service.py`, in `tick()`, write the heartbeat as the very first action (so it happens even on the early `return` when nothing is pending). Change the top of `tick()`:

```python
    def tick(self):
        """One submitter-side pass (runs every SUBMIT_TICK_SECONDS on the submitter
        thread). Submits IMMEDIATELY when a lead is pending and pacing allows —
        randomized gaps apply only BETWEEN consecutive submissions (spec §5)."""
        now = self.clock().astimezone(timezone.utc)
        self.ledger.set_state("last_heartbeat", now.isoformat())   # liveness for the status tool
        now_local = now.astimezone(ZoneInfo(self.config.timezone))
        self.maybe_send_daily_summary(now_local)
        self._maybe_ingest()
        self._maybe_poll_canary(now)
        row = self.ledger.next_pending()
        if row is None:
            return
```

(The rest of `tick()` is unchanged.)

- [ ] **Step 4: Run to verify pass**

Run: `python.exe -m pytest tests/test_service.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/service.py tests/test_service.py
git commit -m "feat: service writes a heartbeat each tick for the status checker"
```

---

### Task 2: Status module — collect + render (pure, testable)

**Files:**
- Create: `src/leadsubmitter/status.py`
- Create: `tests/test_status.py`

- [ ] **Step 1: Write failing tests** — create `tests/test_status.py`:

```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — `ModuleNotFoundError: No module named 'leadsubmitter.status'`.

- [ ] **Step 3: Create `src/leadsubmitter/status.py`:**

```python
# src/leadsubmitter/status.py
"""Read-only status view over the ledger for the double-click Status window.
ASCII-only output: the Windows console is cp1252 and non-encodable chars crash it."""
from datetime import datetime
from .models import LeadStatus

BAR = "=" * 60
DASH = "-" * 60


def _last_event_detail(ledger, kind: str) -> str:
    r = ledger.db.execute("SELECT detail FROM events WHERE kind=? ORDER BY id DESC LIMIT 1",
                          (kind,)).fetchone()
    return (r["detail"] or "") if r else ""


def _recent_leads(ledger, limit: int):
    rows = ledger.db.execute(
        "SELECT email, status, COALESCE(last_attempt, first_seen) AS ts FROM leads "
        "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [(r["ts"], r["status"], r["email"]) for r in rows]


def collect_status(ledger, now_utc, stale_after_seconds: int = 120) -> dict:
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
        "recent": _recent_leads(ledger, 8),
    }


def render_status(s: dict, now_local_str: str) -> str:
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
        "  Recent:",
    ]
    if s["recent"]:
        for ts, st, em in s["recent"]:
            stamp = (ts or "")[11:19] or (ts or "")[:10]
            lines.append("   %-8s  %-11s %s" % (stamp, st, em))
    else:
        lines.append("   (no leads yet)")
    lines += [BAR, "  refreshes every 10s - close this window to stop watching"]
    return "\n".join(lines)
```

- [ ] **Step 4: Run to verify pass**

Run: `python.exe -m pytest tests/test_status.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/leadsubmitter/status.py tests/test_status.py
git commit -m "feat: status module - collect ledger state and render an ASCII dashboard"
```

---

### Task 3: `status` + `selftest` subcommands in the entrypoint

**Files:**
- Modify: `src/leadsubmitter/__main__.py`
- Test: `tests/test_main.py` (append)

- [ ] **Step 1: Write failing tests** — append to `tests/test_main.py` (the existing `write_config`/`CONFIG` helpers are reused):

```python
def test_status_once_prints_dashboard(tmp_path, capsys):
    cfg = write_config(tmp_path)
    # seed the ledger the config points at
    from leadsubmitter.ledger import Ledger
    from leadsubmitter.models import LeadRecord
    L = Ledger(tmp_path / "ledger.sqlite3", tz="America/Toronto")
    L.add_lead(LeadRecord("A", "a@x.com", True))
    rc = main(["status", "--once", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "LEAD SUBMITTER STATUS" in out
    assert "In queue (pending) : 1" in out


def test_status_once_on_empty_ledger_is_stopped(tmp_path, capsys):
    cfg = write_config(tmp_path)
    rc = main(["status", "--once", str(cfg)])
    assert rc == 0
    assert "STOPPED" in capsys.readouterr().out
```

- [ ] **Step 2: Run to verify failure**

Run: `python.exe -m pytest tests/test_main.py -q 2>&1 | tr -d '\r'`
Expected: FAIL — with no `status` route, `"status"` is treated as the config path → `load_config(Path("status"))` raises `FileNotFoundError`.

- [ ] **Step 3: Implement.** In `src/leadsubmitter/__main__.py`, add a `run_status` function and route both new subcommands. Add after `run_reconcile`:

```python
def run_status(args) -> int:
    import os
    import time as _time
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from .status import collect_status, render_status
    once = "--once" in args
    args = [a for a in args if a != "--once"]
    config_path = args[0] if args else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    ledger = Ledger(cfg.paths.db_path, tz=cfg.timezone)
    while True:
        now = datetime.now(timezone.utc)
        s = collect_status(ledger, now)
        local = now.astimezone(ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d %H:%M:%S")
        text = render_status(s, local)
        if not once:
            os.system("cls" if os.name == "nt" else "clear")
        print(text)
        if once:
            return 0
        _time.sleep(10)


def run_selftest(args) -> int:
    """Install-time check: confirm the Meta token resolves to a Page token and one poll
    works — WITHOUT submitting anything. Prints PASS/FAIL with a clear reason."""
    config_path = args[0] if args else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    if cfg.meta is None or not cfg.meta.access_token:
        print("[selftest] FAIL - [meta] not configured or META_ACCESS_TOKEN missing in .env")
        return 1
    from .metasource import GraphClient, resolve_page_token
    try:
        page_token = resolve_page_token(
            GraphClient(cfg.meta.access_token, cfg.meta.api_version), cfg.meta.page_id)
        forms = list(GraphClient(page_token, cfg.meta.api_version)
                     .paginate(f"{cfg.meta.page_id}/leadgen_forms", {"fields": "id"}))
        print(f"[selftest] PASS - Meta token OK, {len(forms)} lead form(s) reachable.")
        return 0
    except Exception as e:                                # noqa: BLE001
        print(f"[selftest] FAIL - Meta check errored: {e!r}")
        return 1
```

Then in `main`, route them right after the `reconcile` route:

```python
    if argv and argv[0] == "reconcile":
        return run_reconcile(argv[1:])
    if argv and argv[0] == "status":
        return run_status(argv[1:])
    if argv and argv[0] == "selftest":
        return run_selftest(argv[1:])
```

- [ ] **Step 4: Run to verify pass**

Run: `python.exe -m pytest tests/test_main.py -q 2>&1 | tr -d '\r'`
Expected: all pass.

- [ ] **Step 5: Full suite + commit**

Run: `python.exe -m pytest -q 2>&1 | tr -d '\r'` — expected: all pass.
```bash
git add src/leadsubmitter/__main__.py tests/test_main.py
git commit -m "feat: status (live dashboard) and selftest subcommands"
```

---

### Task 4: Chrome launches minimized / off the active area

**Files:**
- Modify: `src/leadsubmitter/submitter.py`

- [ ] **Step 1: Implement.** In `src/leadsubmitter/submitter.py`, change `_ensure_browser` so the window starts off the visible area instead of maximized (stays **headful** — real rendering, just not in her face). Replace the launch call:

```python
        self._ctx = self._pw.chromium.launch_persistent_context(
            self.config.paths.profile_dir, channel="chrome", headless=False,
            no_viewport=True,
            # Headful (real Chrome, real rendering) but parked off-screen so it never
            # grabs focus on her daily-use laptop. Window placement does not affect the
            # reCAPTCHA v3 score (validated by a live submit).
            args=["--window-position=-32000,-32000", "--window-size=1280,800"])
```

- [ ] **Step 2: Validate live (MANDATORY before commit — not skippable).**

Off-screen placement could in principle affect the reCAPTCHA score, so this must be confirmed against the real funnel, not assumed. First the unit suite (no logic changed):
```bash
python.exe -m pytest -q 2>&1 | tr -d '\r'
```
Then the existing live harness (`tests/test_submitter_live.py`, `submit_raw` → real submit; dedup-safe):
```bash
LS_LIVE_EMAIL=srastgou@gmail.com python.exe -m pytest -m live tests/test_submitter_live.py -v 2>&1 | tr -d '\r'
```
Expected: `form_accepted` (the window is off-screen/invisible but the submit still lands at `/thankyou`). **If it comes back `rejected`, the off-screen window hurt the score** — fall back to `args=["--start-minimized"]` (on-screen but minimized) and re-run the live test until it lands. Do not commit until a live `form_accepted` is observed.

- [ ] **Step 3: Commit**

```bash
git add src/leadsubmitter/submitter.py
git commit -m "feat: launch Chrome off-screen so it doesn't grab focus (still headful)"
```

---

### Task 5: Installer scripts (Task Scheduler, power, update, status shortcut)

**Files:**
- Create: `installer/run.bat`
- Create: `installer/status.bat`
- Create: `installer/install.ps1`
- Create: `installer/update.ps1`

These run on **Bahareh's native Windows** (`python` on PATH). They are validated manually on a Windows machine, not by pytest.

- [ ] **Step 1: Create `installer/run.bat`** (what Task Scheduler launches):

```bat
@echo off
REM Launched by Task Scheduler. Runs the service from the repo root, logging to data\run.log.
cd /d "%~dp0.."
if not exist data mkdir data
python -m leadsubmitter config.toml >> data\run.log 2>&1
```

- [ ] **Step 2: Create `installer/status.bat`** (the double-click Status window):

```bat
@echo off
title Lead Submitter Status
cd /d "%~dp0.."
python -m leadsubmitter status config.toml
echo.
echo (status viewer exited)
pause
```

- [ ] **Step 3: Create `installer/install.ps1`** (Shayan runs once, elevated):

```powershell
# install.ps1 - one-time setup on Bahareh's laptop. Run in an ELEVATED PowerShell.
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $repo
Write-Host "Repo: $repo"

# 1. Prerequisites (Python + Chrome) via winget if missing.
#    winget does NOT refresh the current shell's PATH, so re-read it after each install,
#    and fail loudly (don't silently abort mid-script) if python still isn't visible.
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
              [Environment]::GetEnvironmentVariable("Path","User")
}
function Need($cmd) { return -not (Get-Command $cmd -ErrorAction SilentlyContinue) }
if (Need python) {
  Write-Host "Installing Python..."
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
  Refresh-Path
}
if (Need python) {
  throw "Python was installed but isn't on PATH in this shell. Close this window, open a NEW elevated PowerShell, and re-run install.ps1."
}
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
if (-not (Test-Path $chrome)) {
  Write-Host "Installing Google Chrome..."
  winget install -e --id Google.Chrome --accept-source-agreements --accept-package-agreements
  Refresh-Path
}
if (-not (Test-Path $chrome)) {
  throw "Google Chrome not found at $chrome after install. Install Chrome, then re-run install.ps1."
}

# 2. Secrets/config must already exist (never created here, never in git)
foreach ($f in @("config.toml", ".env")) {
  if (-not (Test-Path (Join-Path $repo $f))) { throw "Missing $f in $repo - place it before installing." }
}

# 3. Python deps
python -m pip install --upgrade pip
python -m pip install -e .

# 4. Meta token / config self-check (no submit)
python -m leadsubmitter selftest config.toml
if ($LASTEXITCODE -ne 0) { throw "selftest failed - fix config/.env before continuing." }

# 5. Task Scheduler job: auto-start at logon, restart on crash, never time out
$action  = New-ScheduledTaskAction -Execute "$repo\installer\run.bat"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -DontStopOnIdleEnd -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
# -RunLevel Limited (normal user): headful Chrome needs the interactive desktop SESSION,
# not admin. Highest can spawn a separately-rendered elevated session — wrong for our case.
Register-ScheduledTask -TaskName "LeadSubmitter" -Action $action -Trigger $trigger `
  -Settings $settings -RunLevel Limited -Force | Out-Null
Write-Host "Scheduled task 'LeadSubmitter' registered (starts at logon, restarts on crash)."

# 6. Power (on AC): never sleep, screen-off allowed (harmless for headful Chrome), disk never off,
#    lid close = do nothing so she can shut the lid overnight and it keeps running.
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /change disk-timeout-ac 0
# SUB_BUTTONS / LIDACTION friendly aliases; GUIDs (4f971e89-... / 5ca83367-...) if aliases fail on some SKUs.
powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /SETACTIVE SCHEME_CURRENT

# 7. Desktop shortcut to the Status window
$desktop = [Environment]::GetFolderPath("Desktop")
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut("$desktop\Lead Submitter Status.lnk")
$sc.TargetPath = "$repo\installer\status.bat"; $sc.WorkingDirectory = $repo; $sc.Save()
Write-Host "Desktop shortcut 'Lead Submitter Status' created."

# 8. Start it now and wait for a FRESH heartbeat before showing status (cold Chrome launch +
#    page-token exchange can take a while on a fresh laptop — a fixed sleep can show a false STOPPED).
#    Poll the status command's own RUNNING/STOPPED verdict (single source of truth — same
#    collect_status logic the operator sees), so there is no second copy of the freshness rule.
Start-ScheduledTask -TaskName "LeadSubmitter"
Write-Host "Starting service and waiting for it to come alive (up to 90s)..."
$alive = $false
foreach ($i in 1..18) {
  Start-Sleep -Seconds 5
  $out = (python -m leadsubmitter status --once config.toml 2>&1 | Out-String)
  # case-SENSITIVE: the STOPPED line contains lowercase "running"; only the uppercase flag means alive
  if ($out -cmatch "RUNNING") { $alive = $true; break }
}
python -m leadsubmitter status --once config.toml
if (-not $alive) { Write-Warning "Service did not report a heartbeat yet - check data\run.log." }
Write-Host "`nInstall complete. It will now run at every logon and restart itself if it crashes."
```

- [ ] **Step 4: Create `installer/update.ps1`** (ship a fix later):

```powershell
# update.ps1 - pull the latest code and restart the service.
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $repo
git pull
python -m pip install -e .
if ($LASTEXITCODE -ne 0) { throw "pip install failed during update - NOT restarting (old version stays live)." }
Stop-ScheduledTask -TaskName "LeadSubmitter" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName "LeadSubmitter"
Write-Host "Updated and restarted. Current status:"
Start-Sleep -Seconds 15
python -m leadsubmitter status --once config.toml
```

- [ ] **Step 5: Commit**

```bash
git add installer/run.bat installer/status.bat installer/install.ps1 installer/update.ps1
git commit -m "feat: Windows installer/update/run/status scripts (Task Scheduler + power + shortcut)"
```

---

### Task 6: Docs — operator runbook

**Files:**
- Modify: `README.md`
- Modify: `docs/ops/windows-task-scheduler.md`

- [ ] **Step 1: Update `README.md`** — add a "Deploy on the operator's laptop" section:

```
## Deploy on the operator's laptop (always-on)

One-time (you, in an elevated PowerShell):
  1. git clone the repo on her laptop
  2. place her `config.toml` and `.env` in the repo root (never committed)
  3. run:  installer\install.ps1
     - installs Python/Chrome if missing, registers a Task Scheduler job that
       starts at logon and restarts on crash, sets power to never-sleep, and
       creates a "Lead Submitter Status" desktop shortcut.

Check status (either of you): double-click "Lead Submitter Status" on the desktop.
  - RUNNING = alive; STOPPED = not running. Shows submitted today, queue size,
    needs-review, and paused state. Refreshes every 10s; close the window to stop watching.

Update later (you): installer\update.ps1   (git pull + restart)

Notes:
  - Runs whenever the laptop is on; if it sleeps/off, leads queue and submit when it next runs.
  - Chrome runs off-screen (headful) so it doesn't grab focus.
  - No auto-logon: after a reboot it starts at the next logon.
```

- [ ] **Step 2: Update `docs/ops/windows-task-scheduler.md`** — add a pointer at the top AND reconcile the privilege level (the doc's manual steps use `-RunLevel Highest`; `install.ps1` deliberately uses `Limited`):

```
> The `installer/install.ps1` script now automates everything below (task registration,
> power settings, status shortcut). This document remains as the manual reference.
>
> NOTE: install.ps1 registers the task with -RunLevel **Limited** (normal user), not Highest.
> Headful Chrome needs the interactive desktop session, NOT admin rights; "highest privileges"
> can launch a separately-rendered elevated session. If you register the task by hand, prefer
> Limited / leave "Run with highest privileges" UNchecked.
```

- [ ] **Step 3: Commit**

```bash
git add README.md docs/ops/windows-task-scheduler.md
git commit -m "docs: operator deploy runbook (install/update/status)"
```

---

## Final verification (after all tasks)

1. `python.exe -m pytest -q 2>&1 | tr -d '\r'` — everything passes (112 passed, 2 deselected: 104 baseline + 1 heartbeat + 5 status + 2 main).
2. Live (MANDATORY — Task 4 gate): `LS_LIVE_EMAIL=<address> python.exe -m pytest -m live tests/test_submitter_live.py -v` — off-screen Chrome still lands `form_accepted`. Must pass before merge.
3. Code review (requesting-code-review) against this plan + spec — iterate until ALL GREEN.
4. Merge `feat/deployment-packaging` -> `main` (finishing-a-development-branch).
