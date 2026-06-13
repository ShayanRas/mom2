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
- Resume after a pause: `python -m leadsubmitter --resume config.toml`
- 24/7 service: see `docs/ops/windows-task-scheduler.md` (incl. required unattended-desktop setup)

## Lead input
Drop `*.csv` (`first_name,email,consent`) or `*.jsonl` files into `data\leads\`.
Consumed files move to `data\processed\`. Emails are deduped forever; only `consent=true`
rows are submitted. **Do not use plus-addressed emails** — the funnel rejects them.

## Meta lead source
With a `[meta]` section in `config.toml`, the service polls the Page's lead-form ads
every `poll_seconds` and submits new leads as they arrive — expect **~1–2.5 min** from
form submit to funnel signup. Submission is **24/7** (no active-hours window); the
`min_gap_seconds`–`max_gap_seconds` pacing applies only **between consecutive
submissions** (burst pacing) — an idle queue submits immediately.

**Token (System User — does not expire):** Business Settings → System Users → Add →
assign the Facebook Page as an asset → Generate New Token with `leads_retrieval`,
`pages_show_list`, `pages_read_engagement`, `pages_manage_ads`. Put it in `.env` as
`META_ACCESS_TOKEN`.

**Config:**
```toml
[meta]
page_id = "YOUR_FACEBOOK_PAGE_ID"
api_version = "v23.0"
poll_seconds = 60
failure_alert_threshold = 5
```

**Migrating an existing `config.toml`:** delete `active_start_hour`/`active_end_hour`,
set `max_gap_seconds = 300`, add the `[meta]` section.

**Reconcile (safety net):** download the lead sheet (CSV/XLSX export) yourself, then:
```
python -m leadsubmitter reconcile leads.xlsx config.toml --dry-run   # preview
python -m leadsubmitter reconcile leads.xlsx config.toml             # enqueue missing
```
Already-known emails are skipped; missing leads are enqueued for the running service.

## Health
A canary submits a plain unique address on your catch-all domain every few leads and
confirms the funnel email via IMAP. If it stops arriving, the service **auto-pauses and alerts**
you. **Resume is manual** (operator-in-the-loop): after investigating, run
`python -m leadsubmitter --resume config.toml` to clear the pause.

## Tests
- `pytest`                 # unit tests (no browser, no network)
- `pytest -m live`         # opt-in: submits a real lead (set LS_LIVE_EMAIL first)
- `pytest -m live tests/test_metasource_live.py`  # opt-in: real Graph API
  (set META_ACCESS_TOKEN and LS_META_PAGE_ID first)

## Known limitations
- `ImapInboxReader` opens `IMAP4_SSL` without a socket timeout — a stalled IMAP
  connection could hang the submitter thread until the connection drops.

## Deploy on the operator's laptop (always-on)

One-time (you, in an elevated PowerShell):
  1. git clone the repo on her laptop
  2. place her `config.toml` and `.env` in the repo root (never committed)
  3. run:  installer\install.ps1
     - installs Python/Chrome if missing, registers a Task Scheduler job that
       starts at logon and restarts on crash, sets power to never-sleep, and
       creates a "Lead Submitter Status" desktop shortcut.

Check status / control (you, in a terminal):  python -m leadsubmitter status config.toml
  - interactive panel: [Enter] refresh, [m] more (page the list), [r] re-submit, [x] exit
  - re-submit picks targets at runtime: emails, "last N", or "status <name>" (e.g. needs_review),
    always shown + confirmed before it re-queues; the running service then re-submits them.

Bahareh's "Lead Submitter Status" desktop shortcut opens the passive auto-refresh view
(`status --watch`) - read-only, nothing to click.

Update later (you): installer\update.ps1   (git pull + restart)

Notes:
  - Runs whenever the laptop is on; if it sleeps/off, leads queue and submit when it next runs.
  - Chrome runs off-screen (headful) so it doesn't grab focus.
  - No auto-logon: after a reboot it starts at the next logon.
