# Meta Lead Source + Event-Driven Service Rework — Design Spec

**Date:** 2026-06-12
**Status:** Approved design (brainstormed with operator)
**Builds on:** `2026-06-03-lead-form-autosubmitter-design.md` (the submitter is built, merged, live-validated)

## 1. Goal

Close the loop: leads captured by Meta lead-form ads must trigger the Landingi/funnel signup
**within ~2 minutes** of arrival, automatically, 24/7. The person who just tapped the Meta form
expects "immediate messaging" — the funnel email must feel instant.

Two ingestion paths:

1. **Meta Graph API poller** (primary, automatic): poll every 60 s, enqueue new leads, submit
   immediately.
2. **`reconcile` command** (manual trigger): operator snapshots the OneDrive lead sheet to a local
   file; the command dedupes it against the ledger and enqueues anything missing. Safety net for
   poller gaps/outages and historical backfill.

Out of scope: OneDrive automated download (share link returns 401 to non-browser clients —
operator downloads the file manually), Meta webhooks (needs public endpoint), phone numbers
(the Landingi form has no phone field; raw payloads are archived instead).

## 2. Validated constraints carried forward (do not re-litigate)

- Submitter (`PatchrightSubmitter`) is live-validated end-to-end and stays as-is: native Chrome,
  Rung-1 warmed profile, honeypot untouched, success = `/send?hash=`.
- At-most-once submission semantics are inviolable: `pending → attempting → submitted/failed`;
  interrupted mid-submit → `needs_review`, never auto-resubmitted.
- Canary system unchanged (plain catch-all addresses, no plus-addressing, ≥2 consecutive misses
  → pause).
- Pause semantics: v2 challenge or canary misses pause **submission only**. Fetching continues;
  the queue accumulates safely.
- Email dedupe lives in the ledger (`add_lead` returns `DUPLICATE` on known `email_norm`); the
  funnel backend (ActiveCampaign) also dedupes by email, so a rare double-enqueue is harmless.

## 3. Architecture

One process, one Windows Task Scheduler entry, **two threads** sharing the SQLite ledger
(WAL mode) as the durable queue:

```
┌────────────────────────── leadsubmitter process ──────────────────────────┐
│                                                                           │
│  Fetcher thread (every 60 s)              Submitter thread (tick ~5 s)    │
│  ─ poll Meta Graph API                    ─ drain file drops (CSV/JSONL)  │
│  ─ normalize → LeadRecord                 ─ next_pending → submit NOW if  │
│  ─ ledger.add_lead (INSERT only)            pacing allows (burst gaps)    │
│  ─ archive raw JSON                       ─ canary cadence + timeouts     │
│  ─ backoff + alerts on failure            ─ pause flag, daily summary     │
│                                                                           │
│            └────────── SQLite ledger (WAL) = the queue ──────────┘        │
└───────────────────────────────────────────────────────────────────────────┘
```

- **Thread roles are write-disjoint:** the fetcher only INSERTs new leads and updates its own
  cursor table; the submitter only transitions lead statuses. No shared in-memory state besides
  the ledger handle pattern (each thread opens its own SQLite connection; WAL allows concurrent
  reader/writer).
- A fetcher crash is caught, logged, alerted, and retried — it never takes down the submitter,
  and vice versa. The main thread supervises both and restarts a dead thread loop with backoff.
- `FileLeadSource` (the `data/leads/` drop dir) remains a secondary ingest path, drained by the
  submitter thread each tick (cheap directory glob).

## 4. Meta Graph API fetcher

### 4.1 Auth & operator setup (one-time, documented in ops guide)

- Operator creates a Meta app (Business type) in their Business Manager, adds a **System User**,
  grants it the Page, and generates a **System User access token** with
  `leads_retrieval`, `pages_show_list`, `pages_read_engagement`, `pages_manage_ads`.
  System-user tokens do not expire — no refresh flow needed.
- App stays in dev mode; that is sufficient for reading leads of a Page the app's business owns
  (no App Review required).
- Secrets: `META_ACCESS_TOKEN` in `.env` (gitignored). `page_id`, `api_version`, `poll_seconds`
  in `config.toml [meta]`.

### 4.2 Fetch cycle (every `poll_seconds`, default 60)

1. `GET /{page_id}/leadgen_forms?fields=id,name,status` — paginated; discover **all** forms so
   new ad campaigns work with zero config.
2. Per form: `GET /{form_id}/leads?fields=id,created_time,field_data&filtering=[{"field":"time_created","operator":"GREATER_THAN","value":<cursor_epoch>}]`
   — paginated. Cursor = max `created_time` seen for that form, persisted in a new ledger table
   `meta_cursors(form_id TEXT PRIMARY KEY, last_created_epoch INTEGER)`. The filter value sent is
   `last_created_epoch - 1` (1 s overlap window): `GREATER_THAN` on the exact max could skip a
   lead created in the same second that arrived after our fetch; the overlap re-fetches a sliver
   and the ledger dedupe absorbs it.
3. First-ever run of a form (no cursor): fetch everything; the operator decision is
   **"submit everything missing"** — historical unknown leads are enqueued for real submission.
4. Map each lead → `LeadRecord`:
   - `field_data` is a list of `{name, values}`; take `email` and `full_name` entries
     case-insensitively (fall back to any field whose name contains `email` / `name`).
   - `first_name` = first whitespace-separated token of `full_name`; `effective_name()` in the
     submitter already handles empty names.
   - `consent = True` (operator decision: submitting the Meta form *is* the opt-in).
   - `source_id` = Meta `leadgen_id`.
5. **Test-lead filter:** skip rows that match Meta's testing-tool pattern (email
   `test@meta.com` or any field value containing `dummy data`); record a `meta_test_skipped`
   event. (The live API serves test leads too, not just the sheet.)
6. `ledger.add_lead(record)` — returns `PENDING` (new) or `DUPLICATE` (already known; harmless
   on cursor overlap).
7. Archive the raw lead JSON (one line per lead) to `data/meta_raw/YYYY-MM-DD.jsonl` — audit
   trail, keeps phone numbers and campaign metadata without widening `LeadRecord`.
8. Advance the cursor **only after** the page of leads has been added + archived (crash between
   fetch and cursor-write re-fetches at most one window; dedupe absorbs it).

### 4.3 Failure handling

| Failure | Behavior |
|---|---|
| HTTP 5xx / network error / rate limit (code 4, 17, 32, 613) | Exponential backoff within the cycle (2 s, 4 s, 8 s, give up until next cycle). Counts a consecutive-failure strike. |
| `OAuthException` code 190 (token dead) | Specific alert: "Meta token expired/revoked — regenerate System User token." Strikes count as above. |
| ≥ `meta.failure_alert_threshold` (default 5) consecutive failed cycles (~5 min dark) | One alert (not one per cycle); another alert on recovery. Fetcher keeps retrying forever. |
| Malformed lead (no email) | Skip row, `record_event("meta_bad_lead", ...)`, continue. Never abort the batch for one row. |
| Fetcher thread dies (unexpected exception escaping the loop) | Supervisor restarts it with backoff; alert on each restart. |

Strike counting and alerting state live in memory (reset on restart — acceptable; worst case one
extra alert after a restart).

## 5. Submission pacing rework (the breaking change)

The old model — `run_forever` sleeps a random 2–15 min between cycles, with a 9–21 active-hours
gate — contradicts the immediacy goal. New model:

- **Tick loop every ~5 s** (constant short sleep; cheap — all gates are reads).
- **Submit immediately when idle:** if a pending lead exists and `now >= next_allowed_submit_at`,
  submit it on this tick.
- **Burst pacing:** after each submission, set
  `next_allowed_submit_at = now + uniform(pacing.min_gap_seconds, pacing.max_gap_seconds)`
  (config default tightened to **120–300 s**). A burst of N pending leads drains with random
  2–5 min gaps — human-plausible for v3, fast enough for the funnel.
  Persisted in `service_state` so a restart can't enable an instant double-submit.
- **24/7:** the active-hours gate is **removed** for real leads (operator decision — a single
  signup at 1 a.m. is perfectly human; the funnel email must go out at night too).
  `active_start_hour`/`active_end_hour` config keys are deleted; `can_submit_now` drops the
  hour parameters.
- **Daily cap stays** (default 30) as a safety valve, evaluated in the configured local timezone.
  When the cap blocks a pending lead for the first time that day → one alert ("cap hit, N leads
  queued until midnight"); leads roll over.
- Canary cadence (`every_n_leads`) and canary timeout evaluation run in the same tick loop,
  unchanged in logic.

Latency budget (lead arrives at Meta → funnel triggered): ≤60 s poll + ≤5 s tick + ~30–60 s
human-paced form fill ≈ **1.5–2.5 min worst case** when idle.

## 6. `reconcile` command (manual trigger)

```
python -m leadsubmitter reconcile <file.xlsx|file.csv> config.toml [--dry-run]
```

- Operator downloads the OneDrive lead sheet (kept current in near-real-time by their existing
  sync) and points the command at it. No OneDrive auth anywhere in the system.
- Parses the known sheet schema: columns `id`, `created_time`, `email`, `full_name` (+ campaign
  metadata, ignored). `id` values look like `l:2456142348190119` — strip the `l:` prefix for
  `source_id`. `.xlsx` via `openpyxl` (new dependency), `.csv` via stdlib.
- Same normalization + test-lead filter as the fetcher (shared function).
- For each row: `ledger.add_lead` → counts new vs duplicate. **Everything missing is enqueued
  for real submission** (operator decision); the running service drains it with burst pacing.
  If the service isn't running, rows wait as `pending`.
- Report to stdout (and a `reconcile` event in the ledger):
  `rows=… new_enqueued=… already_known=… test_skipped=… bad_rows=…`.
- `--dry-run` prints the report without writing.
- Safe to run anytime, repeatedly, while the service is running (WAL + INSERT-only).

## 7. Data model & config changes

**Ledger (additive):**
- New table `meta_cursors(form_id TEXT PRIMARY KEY, last_created_epoch INTEGER NOT NULL)`.
- New event kinds: `meta_fetch_error`, `meta_test_skipped`, `meta_bad_lead`, `reconcile`,
  `cap_hit`.
- `service_state` gains key `next_allowed_submit_at` (ISO timestamp).
- Existing `leads` table unchanged (`source_id` already exists and carries `leadgen_id`).

**`config.toml`:**
```toml
[meta]
page_id = "..."
api_version = "v23.0"
poll_seconds = 60
failure_alert_threshold = 5

[pacing]
daily_cap = 30
min_gap_seconds = 120      # now: min gap BETWEEN consecutive submissions (burst pacing)
max_gap_seconds = 300
browser_restart_every = 10
# active_start_hour / active_end_hour REMOVED
```

**`.env`:** adds `META_ACCESS_TOKEN`.

**Modules:**
- New `src/leadsubmitter/metasource.py` — `GraphClient` (thin HTTP wrapper, injectable for
  tests) + `MetaLeadSource` (fetch cycle, normalization, cursor logic, test-lead filter).
- New `src/leadsubmitter/reconcile.py` — sheet parsing + reconcile report.
- `service.py` — reworked: `Service.tick()` becomes the 5 s submitter tick (gate → submit →
  pacing stamp); new `FetcherLoop` tickable; `run_forever` becomes thread supervisor.
- `scheduler.py` — `can_submit_now` loses hour gating; new `next_allowed_at(rng, now, min, max)`.
- `__main__.py` — subcommands: `run` (default), `--probe` (unchanged go-live gate), `reconcile`.

## 8. Failure modes (system level)

| Scenario | Outcome |
|---|---|
| Meta API down 1 h | Strikes → one alert; leads fetched on recovery (cursor catches up). Funnel emails late — reconcile available as manual catch-up. |
| Laptop reboots | Task Scheduler restarts the process; startup recovery handles `attempting` rows; cursors + pacing stamp persisted → no double-submit, no re-fetch storm. |
| Submission paused (v2 / canary) | Queue grows; alert already fired; on operator resume, burst pacing drains the backlog under the daily cap. |
| Same person submits two Meta forms | Same email → ledger `DUPLICATE` → one submission ever. |
| Sheet and API overlap (reconcile after normal fetching) | All duplicates; reconcile reports `already_known`, enqueues nothing. |
| Token revoked silently | Code-190 alert within ~5 min; manual fix; reconcile bridges the gap. |

## 9. Testing strategy

TDD throughout, mirroring the existing suite's discipline (injected `clock`/`rng`, no real I/O):

- `FakeGraphClient` returning canned form/lead pages → unit tests for pagination, cursor
  advance/persistence, field mapping (incl. case-insensitive fallback), test-lead filter,
  malformed rows, backoff/strike/alert logic, code-190 path.
- Pacing tests: immediate submit when idle; burst gaps within bounds; pacing stamp persisted
  across simulated restart; daily-cap alert fires once.
- Thread supervisor tested via tickable functions (loops take `should_stop`/`sleep` injectables);
  one real-thread smoke test with a fake source.
- Reconcile tests against a fixture `.xlsx` + `.csv` (real `openpyxl` parse of the known schema,
  incl. the `l:`-prefix strip and the `test@meta.com` row).
- One deselected `live` test hitting the real Graph API with the operator's token (run manually).
- Migration test: opening an existing v1 ledger adds `meta_cursors` without touching data.

## 10. Operator runbook deltas (to add to README/ops guide)

1. Create Meta app + System User token (§4.1) → `.env`.
2. Fill `[meta]` in `config.toml`.
3. `python -m leadsubmitter --probe config.toml` still gates go-live.
4. Reconcile any historical sheet once the service is up:
   `python -m leadsubmitter reconcile leads.xlsx config.toml --dry-run` → review → run for real.
5. Expect funnel triggers ≈1–2.5 min after a lead arrives, 24/7.
