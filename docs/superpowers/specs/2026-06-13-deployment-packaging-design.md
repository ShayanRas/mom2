# Deployment Packaging + Status Checker — Design Spec

**Date:** 2026-06-13
**Status:** Approved design (brainstormed with operator)
**Builds on:** the merged leadsubmitter (Meta source + event-driven 24/7 service, live-validated).

## 1. Goal

Make the leadsubmitter trivial to deploy and keep alive on **Bahareh's own Windows laptop**, where it runs indefinitely, auto-restarts on crash/reboot, and is updatable by Shayan via `git pull`. Replace all alerting with **one simple double-click Status window** that either of them can open to see how the work is going.

Single tenant: Bahareh's funnel, her credentials, her machine. Shayan does the technical setup and updates.

## 2. Constraints carried forward (do not re-litigate)

- **Residential IP + real headful Chrome** is what beats reCAPTCHA v3 — runs on her home laptop, native Chrome, persistent profile. No cloud, no headless, no proxy.
- **Secrets never in git**: `.env` (Meta token) and `config.toml` (page_id, paths) live as local files on her machine only. Already gitignored.
- At-most-once submission, bounded auto-retry, SQLite ledger as source of truth — all unchanged.

## 3. Machine reality

Her **daily-use laptop**, left running overnight (lid may be closed). The app runs whenever the laptop is on; leads arriving while it's off queue and submit when it next runs (still inside the 5-day window). Chrome must run **minimized/background** so it doesn't grab focus while she works.

## 4. Components

### 4.1 `installer/install.ps1` (Shayan runs once, elevated)
Idempotent setup script:
1. **Prerequisites**: check for Python 3.11+ and Google Chrome; install via `winget` if missing. `pip install -e .` (pulls Patchright + openpyxl).
2. **Secrets/config**: verify `config.toml` and `.env` exist in the repo root (Shayan places them); refuse to continue with a clear message if absent. Never created in git.
3. **Task Scheduler job** (`schtasks` / `Register-ScheduledTask`): name `LeadSubmitter`; trigger **At log on** (the effective start, since we skip auto-logon and headful Chrome needs the interactive session); action runs `installer/run.bat`; settings: **restart on failure every 1 min, unlimited retries**, **no execution time limit**, **do not stop on battery/idle**, run only when the user is logged on. (An *At startup* trigger only helps if auto-logon is later enabled — omit for now.)
4. **Power**: `powercfg` — never sleep on AC, "do nothing on lid close" on AC, disk never off. So she can shut the lid and it keeps running overnight.
5. **Validation**: run one real test submit (or `--probe`-style check) and report success/failure before declaring done.
6. **Desktop shortcut**: create a "Lead Submitter Status" shortcut pointing at `installer/status.bat`.

### 4.2 `installer/run.bat`
One line: `<python> -m leadsubmitter config.toml` from the repo dir. This is what Task Scheduler launches.

### 4.3 `installer/update.ps1` (Shayan, later)
`git pull` then restart the scheduled task (`schtasks /End` + `/Run`, or `Stop-ScheduledTask`/`Start-ScheduledTask`). One command to ship a fix.

### 4.4 Status checker — `python -m leadsubmitter status config.toml` + `installer/status.bat`
A new `status` subcommand that prints a clean, human-readable dashboard from the ledger and loops to refresh; `status.bat` is the double-click wrapper (the desktop shortcut). Shows:
- **RUNNING ✓ / STOPPED ✗** — derived from a heartbeat (see 4.5): running if `last_heartbeat` is within ~2× the submit-tick interval.
- **Submitted today**, **total submitted**, **in queue (pending)**, **needs review**, **paused (YES/NO + reason)**.
- **Recent activity**: last ~8 leads with status + time, and any recent notable events (paused, retry_exhausted).
- Footer: "refreshes every 10s · close to exit".
Refresh loop sleeps ~10s; Ctrl-C / closing the window exits. Read-only (opens its own ledger connection; WAL-safe alongside the running daemon).

### 4.5 Heartbeat
`Service.tick()` writes `set_state("last_heartbeat", <iso utc>)` once per tick. Cheap, and it's the honest signal the Status tool uses to say RUNNING vs STOPPED (process-name matching is brittle; a heartbeat is definitive).

### 4.6 Minimized/background Chrome
Change `PatchrightSubmitter._ensure_browser` launch args: drop `--start-maximized`, add positioning so the window starts **off the active area / minimized** (e.g. `--window-position=-32000,-32000` or a small offscreen window) while staying **headful** (real rendering preserved). Validate with one live submit that it still reaches `/thankyou` (fingerprint/score unaffected by window placement).

### 4.7 Notifier
Stays `kind = "console"` → captured to `run.log` (Task Scheduler can redirect, or the app writes it) as a local paper trail. No external alerting. Problems surface in the Status window (paused flag, needs_review count, events).

## 5. Out of scope (YAGNI)

Canary mailbox, Telegram/email alerts, packaged EXE, auto-logon (skip — don't store her Windows password; she logs in daily and it auto-starts at logon), multi-tenant config, cloud/proxy.

## 6. Failure modes

| Scenario | Outcome |
|---|---|
| App crashes | Task Scheduler restarts it within 1 min; ledger state (cursors, pacing, at-most-once) intact. |
| Laptop reboots (Windows Update) | Auto-starts at her next logon (no auto-logon); startup recovery flags any interrupted submit. |
| Laptop off overnight | Leads queue on Meta; fetched + submitted when it next runs (within 5-day window). |
| She closes the lid | Keeps running (power config). |
| Someone wonders "is it working?" | Open the Status shortcut → RUNNING + counts, or STOPPED if the heartbeat is stale. |

## 7. Testing

- **`status` formatting + RUNNING/STOPPED logic**: unit-tested against a seeded ledger (counts, paused, stale-vs-fresh heartbeat, recent list). Pure formatter separated from the print/refresh loop.
- **Heartbeat**: unit test that `tick()` writes `last_heartbeat`.
- **install.ps1 / update.ps1 / status.bat**: manual (PowerShell, machine-specific) — documented runbook, not unit-tested.
- **Minimized Chrome**: one live submit confirms `/thankyou` still reached.

## 8. Operator runbook (README/ops delta)

- **First install (Shayan):** clone repo on her laptop → place `config.toml` + `.env` → run `installer/install.ps1` as admin → confirm test submit passes.
- **Update (Shayan):** `installer/update.ps1`.
- **Check status (either):** double-click the "Lead Submitter Status" desktop shortcut.
