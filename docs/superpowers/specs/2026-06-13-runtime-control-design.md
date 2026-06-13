# Interactive Runtime Control (status panel) — Design Spec

**Date:** 2026-06-13
**Status:** Approved design (brainstormed with operator)
**Builds on:** the merged status checker (`status` subcommand + `status.py` + heartbeat).

## 1. Goal

Turn the read-only `status` view into an **interactive control panel** the operator drives from the console: browse the full lead list (paginated, beyond the 8 recent), and **re-submit** leads — specific email(s), the last N, or a whole status — selected at runtime with a show-then-confirm guard. Re-queued leads are picked up and re-submitted by the already-running daemon. Also fix the "Recent" timestamps to show **local time** (currently UTC).

## 2. The one command, three modes

- **`status` (default) — interactive panel.** Renders the dashboard + a numbered, paginated lead list, then a command prompt. Blocking input (press a key to act/refresh); not auto-refreshing.
- **`status --watch` — passive auto-refresh.** The current behavior (render + sleep 10s loop, no prompt). **Bahareh's desktop shortcut (`status.bat`) uses this** — simplest for a non-technical viewer.
- **`status --once` — one snapshot.** For scripts, the installer heartbeat check, and tests.

## 3. Interactive panel

```
  LEAD SUBMITTER STATUS        RUNNING        2026-06-13 16:42:10
  Submitted today : 37   In queue : 0   Needs review : 1   Paused : NO
  ------------------------------------------------------------
  Recent  (1-15 of 37)
    1) submitted     arp86a@gmail.com           16:29
    2) needs_review  abdulhadimahdani@gmail.com  14:48
    ...
   15) submitted     qader63@hotmail.com         13:25
  ------------------------------------------------------------
  [Enter] refresh   [m] more   [r] re-submit   [x] exit
  >
```

- Default page size **15** leads, ordered most-recent-activity first (`COALESCE(last_attempt, first_seen)` desc). Header shows `(start-end of total)`.
- **`m`** → next page (server-side via offset); wraps to page 1 after the last page.
- **`Enter`** (empty input) → refresh (re-read ledger, redraw current page).
- **`x`** → exit (does NOT stop the daemon).
- Timestamps rendered in the configured **local timezone**.
- Unknown command → reprint the menu.

## 4. Re-submit flow (`r`)

```
  > r
  Re-submit which?
    - emails:   type them space-separated   (e.g. a@x.com b@y.com)
    - last N:   type  last 5
    - a status: type  status needs_review   (pending|submitted|failed|needs_review|attempting)
    - blank to cancel
  > last 3
  These 3 lead(s) will be re-queued (the service will re-submit them):
    arp86a@gmail.com, abdulhadimahdani@gmail.com, mahmoodsalehi27600@gmail.com
  Type 'yes' to confirm:  yes
  Re-queued 3 lead(s).
```

- **Targeting** (`resolve_targets(ledger, text)` → list of `email_norm`):
  - One or more **emails** → validated against the ledger; unknown ones reported and excluded.
  - **`last N`** → the N most-recently-attempted leads (same ordering as the list).
  - **`status <name>`** → every lead in that status; `<name>` must be a valid `LeadStatus`.
  - Blank / unrecognized → cancel, no action.
- **Confirm guard:** always print the resolved leads + count, then require typing exactly `yes`. Anything else cancels. (Prevents an accidental `status submitted` mass re-blast.)
- **Action** (`requeue_targets(ledger, emails)`): calls the existing `ledger.requeue(email_norm, reset_attempts=True)` per lead (→ status `pending`, attempts reset for a fresh retry budget), records a `manual_requeue` event, returns the count. The running daemon's next tick picks them up.
- Re-submitting is **dedup-safe** (the funnel dedupes by email) and **WAL-safe** alongside the running daemon (single committed UPDATE per lead).

## 5. Components

- **`src/leadsubmitter/status.py`** (extend; all pure + unit-tested):
  - `collect_status(ledger, now_utc, stale_after_seconds=120, recent_limit=15, recent_offset=0)` — add paging; also return `total_leads` for the `(x-y of N)` header. `recent` becomes the offset/limit slice.
  - `render_status(s, now_local_str, tz, interactive=False)` — render Recent timestamps in **local** time via `tz`; in interactive mode show 1-based global indices, the `(start-end of total)` header, and the command menu line.
  - `resolve_targets(ledger, text)` → `{"emails": [...], "unknown": [...], "error": ""}` — parse emails / `last N` / `status X`; validate.
  - `requeue_targets(ledger, emails)` → `int` count; records `manual_requeue` event.
- **`src/leadsubmitter/__main__.py`** — `run_status` becomes the mode dispatcher: `--once` (snapshot, unchanged), `--watch` (passive loop, the old behavior), default (interactive loop calling the pure helpers with the confirm prompt). The interactive loop is thin glue (input/print) — manual-tested.
- **`installer/status.bat`** — change the launch to `status --watch config.toml` (passive view for the desktop shortcut).
- **`src/leadsubmitter/ledger.py`** — `requeue` already exists; no change. (Optionally a `recent(limit, offset)` + `total_leads()` helper if cleaner than raw SQL in status.py — implementer's call, keep it in one place.)

## 6. Testing

- **Unit (pure):** `collect_status` paging (offset/limit slice, total count, ordering); `render_status` local-time conversion + interactive header/menu + ASCII-only; `resolve_targets` for emails (incl. unknown), `last N` (incl. N>count), `status X` (valid + invalid name), blank/garbage; `requeue_targets` sets the leads to `pending`, resets attempts, records the event, returns the count; a re-queued lead becomes the daemon's `next_pending`.
- **Interactive loop:** thin glue, manual-tested (like the existing refresh loop). `--watch` and `--once` remain non-interactive and unit-testable.
- **Windows console is cp1252** — all rendered output stays **ASCII-only**.

## 7. Out of scope (YAGNI)

Separate `list` command (operator chose "extend status"), any GUI/web UI, auto-refresh *during* the interactive prompt (blocking input is fine), undo of a re-queue.
