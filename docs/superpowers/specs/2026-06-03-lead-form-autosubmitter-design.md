# Lead-Form Auto-Submitter — Design Spec

**Date:** 2026-06-03
**Status:** Approved for planning — **core approach VALIDATED by live spike (2026-06-03)**
**Owner:** srastgou@appficiencyinc.com (Enagic "Dream Team" group)

---

## 0. Validation status (live spike, 2026-06-03)

The riskiest assumption was tested end-to-end before planning. See
`spikes/submit_test/RESULT.md` and `spikes/recon/FINDINGS.md`.

- ✅ **reCAPTCHA v3 passed end-to-end:** a lead submitted via **native Windows Chrome (Patchright,
  `channel="chrome"`, headful)** from the home **Bell residential IP**, at human typing pace,
  **landed as a real contact in the funnel dashboard** (operator-confirmed) — no solver, no proxy,
  first try.
- ℹ️ **What identity the spike actually used (important for the trust ladder, §3.5):** the Chrome
  *binary* was used with a **fresh, dedicated `userdata/` profile that was NOT logged into any
  Google account** — i.e. essentially **Rung 1**, and not even warmed. (Submitting the value
  `srastgou@gmail.com` as a *lead* is just a form field; it does not log the browser into Google.)
  So the shipping default (Rung 1, no Google login) is the configuration that was validated — and
  it passed even unwarmed, which is encouraging. Warming is upside, not a precondition. A one-time
  **Rung-1 go-live canary gate** (§7) re-confirms this from the production profile before real
  leads flow.
- ✅ **Confirmed mechanics:** invisible reCAPTCHA v3, site key
  `6LdKrHsjAAAAABdQ3WpMFH24cXPVkm1YA-KQWjW-`, token via hidden input `g-recaptchav3-token` minted
  **at submit**; honeypot `_name_` must stay empty; success = **`302 → /send?hash=…`**; funnel
  backend = **ActiveCampaign** (dedupes by email).
- ✅ **Email-validity gate found:** a `+alias` address was rejected (no contact created); a plain
  address worked. → No plus-addressing anywhere, including the canary (use plain local-parts on a
  catch-all domain). Real Meta-lead addresses are normal, so unaffected.
- ✅ **Runtime decided:** runs on the operator's **Windows laptop** (the exact validated
  environment) — no special hardware for now; Linux/N100 deferred (would need a parity re-test).

---

## 1. Goal

Automate what the operator could do by hand: take leads that already exist (name + email,
sourced from cheap Meta lead-form ads) and submit them into the public Landingi landing-page
form at `https://www.baharehvajed.ca/` so that each submission triggers the downstream
Enagic-managed funnel. The funnel only starts when a name/email is submitted through that form,
and the form is protected by Google reCAPTCHA v3. The objective is to do this **reliably, 24/7,
cheaply, and faithfully to how a human would do it** — and, critically, to **detect within the
canary's confirm window (≈tens of minutes, see §7) when it stops working** so no ad spend is wasted
submitting into a black hole.

### Why this exists (business context)
Meta lead-form leads are far cheaper than website-conversion leads. The funnel won't start
without a form submission. Automating the submission lets the operator use the cheap lead source
while still triggering the funnel. The operator has **no access** to the Landingi workspace or the
funnel config — it is a fully "done-for-you" managed service. The only available surface is the
public page.

### Authorization & risk acknowledgement
- The leads, the funnel, and the business are the operator's own; the leads opted in via Meta.
- Because the site/funnel is operated by a managed service, automated submission **may conflict
  with that provider's terms** (a contractual risk **the operator owns and explicitly accepts**,
  not a legal/third-party issue). No engineering action follows from this; it is acknowledgement
  only.
- This is automation of an authorized, first-party business process with consented leads.

---

## 2. Scope

### In scope
- A long-running submitter service that consumes normalized lead records and submits them through
  the live Landingi form past reCAPTCHA v3.
- Deduplication, human-like pacing, persistence across restarts.
- A canary-based health monitor that provides the only available end-to-end success signal, with
  auto-pause and alerting on failure.

### Out of scope (for now)
- **The lead source.** Treated as a defined interface. The operator's existing pipeline supplies
  normalized records via the `LeadSource` contract; a simple file-drop stub is the default
  implementation. Wiring the real Meta source is deferred and isolated behind that seam.
- High-volume throughput (design targets **≤ ~30 leads/day**).
- Paid CAPTCHA-solver services and residential-proxy rotation (documented as future upgrades, off
  by default).

---

## 3. Key decisions (and the reasoning behind them)

These were settled during brainstorming; recording the *why* so they aren't relitigated blindly.

1. **Approach: real stealth browser at human pace, not HTTP-replay, not a CUA.**
   At ≤30/day on a residential IP, a genuine browser making a genuine pageview generates a
   *legitimate* high-scoring v3 token. HTTP-replay + paid solver is overkill and more fragile;
   a vision-driven CUA is robust but expensive/slow as a daily workhorse. The CUA idea survives
   only as an *optional* self-healing fallback (see §8).

2. **One persistent, warmed identity — NOT a fresh identity per lead.**
   *Working hypothesis (reCAPTCHA v3 internals are undocumented; the canary validates this):* v3
   rewards *established trust* carried in the browser cookie/profile, so a fresh identity per lead
   presents as an unknown client every time and scores **lower**, while a single warmed, cookied,
   real-Chrome profile is a high-trust repeat client. This also faithfully mirrors "one trusted
   human submitting their own leads from their own browser," which is the simplest system. Per-lead
   fingerprint/IP rotation was explicitly considered and rejected as both more complex and likely
   *lower*-scoring. If the canary ever shows this hypothesis is wrong for this site, the pluggable
   engine/identity design (decisions 4–5) lets us change course without rearchitecting.

3. **Single home residential IP.** Matches the manual behavior, maximizes per-session trust.
   The one residual long-term risk (one client repeatedly submitting one form) is monitored by the
   canary; residential-proxy rotation is the documented break-glass upgrade if it ever degrades.

4. **Browser engine: Patchright (patched real Chrome) as default**, persistent warmed profile.
   We want *maximum reCAPTCHA trust* (Google's own browser + warm cookies), not fingerprint
   *variation*. The engine is pluggable (Camoufox/Firefox is the alternative); the **canary's
   pass-rate data decides empirically** — we do not assert a winner a priori.

5. **Identity "trust ladder" — never use the operator's primary Google account.**
   Logging in with a real, aged Google account yields the *highest* v3 score but the *worst*
   risk-adjusted outcome: it hands Google ground truth to detect the automation against the
   operator's real identity, and a flag/suspension would take out their entire Google life — a
   catastrophic, irreversible price for marginal score headroom they likely don't need. Staged
   policy instead:
   - **Rung 1 (start):** warmed persistent Chrome profile, **no Google login.** Measure pass-rate.
   - **Rung 2 (only if needed):** add a **dedicated, warmed, throwaway** Google account (isolated
     blast radius; rotate in minutes if flagged).
   - **Rung 3 (genuine last resort, likely never):** primary account, dedicated profile, eyes open.
   Use the least trust that clears the threshold; climb only if canary data forces it.

6. **Monitoring is a first-class component, not an afterthought.**
   The funnel's confirmation email goes to *the lead's* inbox, which the operator cannot read.
   Therefore **individual real leads can never be confirmed** — per lead, this is "submit and
   trust." The canary (an address the operator owns, submitted alongside real traffic) is the
   *only* readable end-to-end probe. This is why the canary + auto-pause + alerting exist.
   **Each canary run MUST use a fresh, unique address** (a catch-all domain → one inbox), because
   the funnel almost certainly dedupes contacts by email: re-submitting the *same* canary address
   would trigger a funnel email only on the *first* run and report false "missed" alarms forever
   after. A fresh address per probe guarantees each check is a genuinely new contact.

7. **v3 score-drop is SILENT — the canary is the only reliable detector.**
   On a pure reCAPTCHA v3 page, a low score does **not** produce a visible challenge; the page
   shows its normal thank-you state and the lead is discarded server-side. So `form_accepted`
   (page-observed) is never proof of acceptance, and "a v2 challenge appeared" is **not** a
   dependable trip-wire — it only fires if the site has a v2 fallback configured (a build-time
   check, §10). The canary is the primary and authoritative health signal; everything else is
   secondary.

---

## 4. Architecture

A single long-running Python service on the operator's **Windows laptop** (home residential
network), kept alive by **Windows Task Scheduler**, structured as isolated parts behind clean seams.

```
┌───────────────────────────────────────────────────────────────────────┐
│  Windows laptop (home residential IP) — Task Scheduler, auto-restart    │
│                                                                        │
│  [LeadSource]──▶[Ledger]──▶[Scheduler]──▶[Submitter]──▶ Landingi form   │
│   interface     SQLite      human-pace    Patchright    (reCAPTCHA v3)  │
│   (your pipe)   dedupe +     gate         native Chrome,                │
│                 attempts +                warmed profile,               │
│                 outcomes                  headful (real desktop)        │
│                                                                        │
│              [Canary + Monitor]            [Notifier]                   │
│              submit owned address          Telegram / email            │
│              → IMAP confirm email          alerts + daily summary       │
│              → auto-pause on miss                                       │
└───────────────────────────────────────────────────────────────────────┘
```

### Components (each independently testable)
- **LeadSource (interface).** Yields normalized lead records. Default impl: read a dropped
  CSV/JSONL file. The operator's real pipeline implements the same interface later. Knows nothing
  about browsers.
- **Ledger (SQLite).** Source of truth. Dedupes by email, records every attempt and outcome,
  survives restarts/power loss. Knows nothing about Meta or browsers.
- **Scheduler.** The "be human" gate: active daytime hours only, jittered inter-lead gaps, soft
  daily cap, day-to-day variance. Decides *when* the next lead goes and interleaves canary runs.
- **Submitter.** The core. Drives the warmed real-Chrome profile to load the live page, interact
  like a human, let the page mint its own v3 token, submit, and detect the outcome. Knows nothing
  about Meta or the funnel.
- **Canary + Monitor.** Submits an operator-owned address on a schedule, watches that inbox via
  IMAP for the funnel email, and on a miss past threshold **auto-pauses real sends and alerts.**
- **Notifier.** Sends alerts and a daily summary (Telegram webhook or email).

**Design principle:** the Submitter knows nothing about Meta; the LeadSource knows nothing about
browsers; the Monitor is the only part that judges success. Boundaries are narrow and explicit.

---

## 5. Data model & interfaces

### Lead record (the `LeadSource` contract)
```
LeadRecord {
  first_name: string        # REQUIRED — the form has a first_name field (confirmed by spike, §10)
  email:      string        # required; normalized + lowercased for dedupe; NO plus-addressing (§0)
  consent:    boolean       # MUST be true to submit — reflects the lead's real opt-in in Meta
  source_id:  string?       # optional upstream id for traceability
}
```
- Only `consent == true` records are eligible (the form has a consent checkbox; we honor the real
  opt-in).
- `first_name` is **required for submission.** If an incoming lead has an empty/missing name, the
  Submitter falls back to a neutral default (`"Friend"`) rather than submitting a blank name — a
  blank name field could fail validation or create a junk-looking contact. (Real Meta lead-form
  leads carry a name, so this is an edge guard, not the norm.)
- Dedupe key: normalized email. A given email is submitted **at most once, ever**.

### Ledger (SQLite) — tables (indicative)
- `leads(email_norm PK, first_name, source_id, status, first_seen, last_attempt, attempts,
  last_outcome)`
  - `status` ∈ {`pending`, `attempting`, `submitted`, `failed`, `needs_review`,
    `skipped_no_consent`, `duplicate`}
  - `last_outcome` ∈ {`form_accepted`, `rejected`, `v2_challenge`, `error`} — the **page-observed
    result of the last submit attempt** (distinct from `status`, the lead's lifecycle state, and
    from the system-wide `paused` flag, which lives in a separate `service_state` row, not here)
- `canary_runs(id PK, sent_at, probe_email, confirmed_at, status)`
  - `probe_email` is **unique per run** (fresh catch-all address — see §3.6), never reused
  - `status` ∈ {`pending`, `confirmed`, `missed`}
- `events(id PK, ts, lead_email_norm?, kind, detail)` — append-only audit log.

### Idempotency & the crash window (at-most-once, honestly)
Exactly-once delivery is impossible across the browser-submit → DB-write boundary, so we engineer
for **at-most-once** and never silently re-submit:
- Before clicking submit, the lead is moved `pending → attempting` and committed.
- On clean success: `attempting → submitted`.
- On restart/crash recovery, a lead still in `attempting` is **ambiguous** (it may have reached
  the funnel before the crash). It is moved to `needs_review` and surfaced to the operator — it is
  **never auto-resubmitted**, because a duplicate submit could double-trigger the funnel and annoy
  the lead. Only `pending` leads are eligible for automatic submission.
- A given normalized email is submitted **at most once ever**; `needs_review` requires a human
  decision to clear.

> Note: `form_accepted` means the page showed the thank-you/redirect state. It is **not** proof of
> backend acceptance (v3 can silently discard server-side). Backend health is judged only by the
> canary.

### Config / secrets (local, gitignored `.env` + `config.toml`)
- Target URL, `success_marker` (`/send?hash=`), field selectors (resilient, by name/type),
  active-hours window, daily cap, pacing jitter ranges, browser-restart interval.
- Canary: catch-all `domain`, **`sender_match` (default `baharehvajed.com`)**, IMAP host + the
  **destination-mailbox** user/password (note: a Cloudflare-Email-Routing catch-all *forwards* to a
  real mailbox such as Gmail/Fastmail — the IMAP creds are for *that* mailbox), folders to search
  (**Inbox + Junk**), `confirm_timeout_seconds` (≈1200), `every_n_leads` (≈8), and
  `miss_threshold` (≈2 consecutive misses before auto-pause).
- Notifier: Telegram bot token + chat id (or SMTP creds).
- Identity rung (1/2/3) and, if rung 2/3, the Google profile reference.

---

## 6. Core submission flow (per lead)

All steps run from the home residential IP using the **single warmed Chrome profile**.

1. **Eligibility & dedupe.** Pull next eligible lead (consent true, not already in ledger as
   submitted/duplicate). Mark `attempting` (committed before submit — see §5 idempotency).
2. **Open the warmed profile context.** Persistent user-data-dir (cookies/history intact),
   Patchright + **native Windows Chrome** (`channel="chrome"`), **headful on the real desktop**
   (headless is detectable; no Xvfb needed on Windows).
3. **Real page load.** Navigate to the live Landingi URL so the page's own `grecaptcha.execute()`
   mints a legitimate v3 token tied to a real pageview. Tokens are never forged.
4. **Human interaction.** Move to the field, dwell, type the email at a human cadence (jittered
   keystrokes, occasional correction), tick the consent box (`field[31]`), pause "to read," click
   the form's `button[type="submit"]`. Fill `first_name` (confirmed present) + `email`. **Leave the
   `_name_` honeypot empty.** Use only **valid, plain** email addresses (no plus-addressing — §0).
   *Token freshness is a non-issue here:* the spike confirmed the v3 token is minted **at submit**
   (no long-lived load-time token to expire).
5. **Outcome detection.** Success signal (confirmed by spike) = **navigation to `/send?hash=…`**
   (HTTP `302` from `POST /submit/…`) → record `form_accepted`. Treat this as *page-observed only,
   NOT proof of acceptance*: a low v3 score is discarded **silently** with a similar thank-you
   state. The authoritative health signal is the canary (§7), not this step. No v2 fallback was
   observed; if one ever appears, record `v2_challenge`, **pause real sends, and alert** (do not
   auto-solve by default).
6. **Record & pace.** Write outcome to the ledger; the Scheduler waits a jittered human gap before
   the next lead. The browser is restarted every N leads to avoid memory leaks.

### Why this clears v3 without a paid solver
Real browser + real residential IP + real pageview + human behavior + a *trusted, warmed* identity
is, to Google's scorer, indistinguishable from a genuine high-trust returning visitor — because
every individual signal genuinely *is* real. The only non-real aspect (the operator, not the lead,
is driving) is not a signal v3 can observe when behavior is human-paced.

---

## 7. Stability & monitoring ("production-ready 24/7")

- **Rung-1 go-live gate (one-time, before any real lead).** From the *production* Chrome profile
  (fresh, no Google login — the validated Rung-1 config, §0/§3.5), run a single canary probe and
  confirm it lands via IMAP. Only then does real-lead submission begin. If it fails, do NOT submit
  real leads — climb the trust ladder (§3.5) or investigate. This closes the gap between "the spike
  proved the mechanism" and "the shipping profile works today."
- **Profile warm-up.** Before going live and periodically, the profile browses normally so it
  carries real cookies/history → higher v3 trust. (Spike showed even an *unwarmed* Rung-1 profile
  passed, so warm-up is upside, not a precondition. Rung-2 adds a dedicated Google login.)
- **Canary.** Interleaved with real traffic, submit a **fresh unique** operator-owned address
  (catch-all domain → one inbox; see §3.6) — a **plain** unique local-part, NEVER plus-addressing
  (§0) — so every probe is a net-new, accepted funnel contact. An IMAP watcher confirms the funnel
  email arrives.
  - **Sender match:** the funnel invitation comes from **`info@baharehvajed.com`** (note `.com`,
    even though the site is `.ca` — confirmed by spike). Match on that sender.
  - **Search Inbox AND Junk/Spam.** A delivered-but-spam-foldered email must count as a PASS, or
    the canary will false-pause the whole pipeline. (Whitelisting the sender in the catch-all
    mailbox is the belt-and-suspenders fix.)
  - **Defaults (all config-overridable, §5):** cadence ≈ every **8 real submits**;
    `confirm_timeout` ≈ **20 min** (measure real funnel latency on first runs and tune);
    **auto-pause only after ≥2 consecutive canary misses** — a single miss can be transient email
    delay, so one miss alerts (warning) and the second consecutive miss pauses. This balances
    "detect within minutes" against false pauses and funnel pollution (each canary = one junk
    contact, so cadence stays modest).
- **Idempotency.** SQLite ledger dedupes by email; state survives restarts and power cuts. A lead
  interrupted mid-submit (`attempting`) is moved to `needs_review` on recovery and **never
  auto-resubmitted** (§5) — at-most-once, by design.
- **Human pacing.** Active daytime hours only, jittered inter-lead gaps, soft daily cap,
  day-to-day variance (never exactly N at the same clock times).
- **Unattended Windows desktop (required for headful Chrome).** Headful Chrome needs a *live
  interactive desktop session*, so the laptop must: (a) **auto-logon** the operator's user on boot;
  (b) **never lock / sleep / turn off the display** on AC power (Settings → Power, and
  `powercfg /change` for monitor/standby = 0); (c) defer forced **Windows Update** reboots
  (configure active hours / pause). The Task Scheduler action runs **in the interactive session**
  ("run only when user is logged on"), NOT Session 0 ("run whether logged on or not" has no
  desktop and breaks headful Chrome). Without this, a reboot strands Windows at the lock screen
  and the service silently stops — the canary would catch it, but prevention is the point.
- **Auto-recovery.** Windows Task Scheduler keeps the service alive across crashes (restart on
  failure) and re-launches at logon after a reboot (paired with auto-logon above); transient errors
  (network, timeout, selector miss) retry with capped backoff; browser restarts every N leads.
- **Resilience to outages.** On internet drop or reboot, the service resumes from the ledger;
  no `pending` lead is lost and no `submitted`/`attempting` lead is auto-resent. Power loss
  mid-submit → the lead is `attempting` → becomes `needs_review` for a human decision.
- **Score-drift is operator-in-the-loop, not self-healing.** If v3 trust gradually decays below
  threshold, the canary trips and the system **fails safe by pausing and alerting** — it then
  *waits for a human* to climb the trust ladder / reset the profile / enable a fallback (§8). The
  conservative standing throttle (daily cap ≪ any real limit, long human gaps) is cheap insurance
  given the tiny volume. This is acceptable but explicit: no silent self-remediation.
- **Observability.** Local rotating logs + a daily summary to the Notifier (eligible / submitted /
  form_accepted / canary status / pauses).
- **Escalation policy.** `v2_challenge` or repeated canary misses → auto-pause + alert. Operator
  decides whether to climb the trust ladder, reset the profile, or enable a fallback.

---

## 8. Failure modes & handling

| Failure | Detection | Response |
|---|---|---|
| v3 score drops, silent backend discard | **Canary email never arrives** (primary, authoritative) | Auto-pause real sends, alert; consider trust-ladder climb |
| reCAPTCHA v2 challenge shown | Submitter sees challenge widget — *only if a v2 fallback is configured*; absent that, low score is silent (see canary row) | Record `v2_challenge`, pause, alert (optional solver/CUA fallback, off by default) |
| v3 token expired before submit | Submission fails / no `/send?hash=` redirect after a long dwell | Low risk — spike confirmed the token is minted **at submit** (§6 step 4); defensively keep dwell well under the reCAPTCHA v3 token TTL (~120 s) |
| Crash between submit and DB write | Lead left in `attempting` on restart | Move to `needs_review`; never auto-resubmit (§5) |
| Landingi DOM/form change | Selector miss / no thank-you state | Retry w/ resilient selectors; if persistent, alert; optional vision fallback to self-heal |
| Profile flagged/burned | Canary misses despite real browser | Reset to fresh warmed profile (one command); climb ladder if needed |
| Internet drop / reboot / power loss | Service restart | Resume from ledger; no double-send |
| Memory leak over long runs | N/A (preventive) | Restart browser every N leads |
| Duplicate lead from source | Ledger dedupe by email | Skip, mark `duplicate` |
| Lead without consent | Contract flag | Skip, mark `skipped_no_consent` |

**Optional fallbacks (off by default, documented for if/when the canary forces escalation):**
paid CAPTCHA-solver (CapSolver/2Captcha) for v2; vision-driven CUA submit for self-healing against
layout changes; residential-proxy rotation for IP-pattern mitigation.

---

## 9. Tech stack & hardware

- **Hardware/runtime (VALIDATED):** the operator's **Windows laptop, running 24/7** — the exact
  environment the spike passed in. No special hardware for now.
  - **OS:** Windows 11; **browser: native Google Chrome** via Patchright `channel="chrome"`,
    **headful** (real desktop — no Xvfb needed). This is the canonical, highest-trust fingerprint
    and is what we proved works.
  - **Service/scheduling:** run as a background service via **Windows Task Scheduler** (run at
    logon/boot, restart on failure) or NSSM — the Windows equivalent of the earlier systemd plan.
  - *Deferred:* a dedicated always-on box (e.g. N100 mini-PC). If moved off the laptop, prefer
    **Windows + Chrome** to keep the validated fingerprint; a Linux/N100 move would require a
    parity re-test of the spike first.
- **Language:** Python (matches the spike; best stealth/automation ecosystem).
- **Browser engine:** **Patchright + native Chrome (`channel="chrome"`)** — validated. Engine stays
  pluggable behind a `Submitter` interface (Camoufox as a documented alternative), but native
  Chrome is the proven default.
- **Persistence:** SQLite (file-based, crash-safe, zero ops).
- **Notifications:** Telegram bot webhook (simple) or SMTP email.
- **Canary inbox:** an operator-owned **catch-all domain → one mailbox**, read over IMAP; probes use
  **plain** unique local-parts (NO plus-addressing — see §0).

---

## 10. Build-time verifications — RESOLVED by the 2026-06-03 spike

All previously-open items were answered live (`spikes/submit_test/RESULT.md`):

- **Form fields:** ✅ `first_name` (text) + `email` + consent `field[31]`; honeypot `_name_` (keep
  empty); hidden `_lead_uuid`/`_uid`/`_redirect`/`list[2]`/`form`/`tags`/`field[13|16|17|18]`.
- **CAPTCHA:** ✅ reCAPTCHA **v3 invisible**, site key `6LdKrHsjAAAAABdQ3WpMFH24cXPVkm1YA-KQWjW-`,
  token via hidden input `g-recaptchav3-token`. **No v2 fallback** observed.
- **Token-mint timing:** ✅ minted **at submit** → no dwell/expiry risk.
- **Submit mechanism & success signal:** ✅ `POST /submit/2a452871fc3c7cb556a5` → **`302` →
  `/send?hash=…`** is the `form_accepted` signal.
- **Funnel dedup / email validity:** ✅ ActiveCampaign dedupes by email; **plus-addressed addresses
  are rejected** → canary uses plain catch-all local-parts.
- **Selectors:** use field `name`/`type` (`input[name="first_name"|"email"|"field[31]"]`,
  `form button[type="submit"]`), not brittle generated IDs.

*(Re-verify only if the page is later redesigned; the canary will flag functional drift regardless.)*

---

## 11. Future upgrades (explicitly deferred)

- Real Meta lead-source connector behind the `LeadSource` interface (CSV / Google Sheet / Meta API).
- Residential-proxy rotation if single-IP repetition ever degrades (canary-triggered).
- Paid solver and/or vision-CUA fallback if v2 challenges become routine.
- A tiny local status dashboard (beyond the daily Telegram summary).

---

## 12. Success criteria

- Eligible, consented leads are submitted at human pace, deduped, with state durable across
  restarts and power loss.
- The canary reliably confirms backend acceptance end-to-end and **auto-pauses + alerts within the
  confirm window** (≈tens of minutes, after ≥2 consecutive misses — §7) when acceptance stops.
- The system runs unattended 24/7 on the operator's Windows laptop, recovering automatically from
  crashes, reboots, and connectivity blips.
- No paid **anti-bot** services required at the target volume (solver/proxy remain optional
  break-glass). The only standing infra cost is a cheap catch-all domain/mailbox for the canary
  (~$10–15/yr; e.g. Cloudflare Email Routing → one inbox); the laptop is already owned.
- Default operation **never uses the operator's primary Google account.** It is reachable only by
  an explicit, eyes-open opt-in to trust-ladder rung 3 (§3.5), which the staging is designed to
  avoid ever needing.
