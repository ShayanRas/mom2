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

## Health
A canary submits a plain unique address on your catch-all domain every few leads and
confirms the funnel email via IMAP. If it stops arriving, the service **auto-pauses and alerts**
you. **Resume is manual** (operator-in-the-loop): after investigating, run
`python -m leadsubmitter --resume config.toml` to clear the pause.

## Tests
- `pytest`                 # unit tests (no browser, no network)
- `pytest -m live`         # opt-in: submits a real lead (set LS_LIVE_EMAIL first)
