# Spike 2/3 — Live CAPTCHA Validation Result (2026-06-03)

**Setup:** native **Windows Chrome** driven by **Patchright** (`channel="chrome"`, headful),
from the home **Bell Canada residential IP** (184.147.229.5). One live submission. Human-paced
typing. Honeypot left empty.

## VERDICT: ✅ CONFIRMED END-TO-END — lead landed in the funnel dashboard.

- **Run 2** (`srastgou@gmail.com`): **LANDED** in the operator's dashboard. reCAPTCHA v3 passed,
  contact created, funnel triggered. The approach works end-to-end.
- **Run 1** (`srastgou+captchatest1@appficiencyinc.com`): did NOT land. Same page-level 302/thank-you,
  but no contact. **Cause = email validity, not the captcha** — the plus-alias was rejected/filtered.
- **Design constraint surfaced:** the canary (and any synthetic address) must use **plain** unique
  local-parts on a catch-all domain (`canary-ab12@domain`), **never plus-addressing**. Real Meta
  leads are normal addresses, so they're unaffected.

## Confirmed facts (use these in the spec / build)
- **Anti-bot = Google reCAPTCHA v3, invisible.**
  - Site key: `6LdKrHsjAAAAABdQ3WpMFH24cXPVkm1YA-KQWjW-`
  - Loaded `size=invisible`; token delivered via hidden input **`g-recaptchav3-token`**.
  - Token is minted **at submit** (saw `recaptcha/api2/reload` POST on click) → token-expiry/dwell
    risk is LOW (no long-lived load-time token to expire).
  - **No v2 fallback / no visible challenge appeared.**
- **Honeypot:** `_name_` must stay empty (verified empty at submit). Other hidden fields:
  `_lead_uuid` (empty), `_uid`, `_redirect` (empty), `list[2]`, `form`, `tags`, `field[13/16/17/18]`.
- **Submit + success signal:**
  - `POST /submit/2a452871fc3c7cb556a5` → **HTTP 302** → redirect to **`/send?hash=<...>`**.
  - Post-submit page text: *"Thank you! … Your invitation was just sent to you from
    info@baharehvajed.com …"* (single opt-in — no confirmation click).
  - **Robust `form_accepted` detector = navigation to `/send?hash=`** (better than scraping text).
- **Funnel backend = ActiveCampaign** (field[NN]/list[2]/tags signature) → dedupes by email →
  confirms the fresh-canary-address requirement (spec §3.6).

## What this validates / changes
- ✅ Approach A is sound; reCAPTCHA v3 is beatable here with a real residential browser at human
  pace — **no paid solver or proxy needed** at this volume.
- ✅ Spec §10 unknowns resolved: name field exists; captcha = v3 (key above); token minted on
  submit; success = `/send?hash=` redirect.
- ⚠️ **Open question for production hardware:** this passed on **native Windows Chrome** (canonical,
  highest-trust fingerprint). The spec assumed a **Linux N100** running Linux Chrome. Before
  committing to Linux, either (a) re-run this spike on Linux Chrome to confirm parity, or (b) run
  production on a **Windows** box / this machine to match the validated fingerprint exactly.

## Artifacts
- `out/report.json` — full network/event log
- `out/01_loaded.png`, `out/02_filled.png`, `out/03_after.png` — before/fill/after screenshots

## Confirmation (operator-verified)
Page-level success (302 → funnel send page) is only strong *evidence*; the authoritative signal is
the operator's **dashboard**. The operator **confirmed** that Run 2 (`srastgou@gmail.com`) appeared
as a new contact and the funnel triggered. Run 1 (the `+alias`) did **not** appear → email-validity
gate, not a captcha failure. End-to-end path is therefore verified.

## Identity config used by the spike (for the trust ladder)
The browser used the Chrome **binary** (`channel="chrome"`) with a **fresh dedicated `userdata/`
profile that was NOT logged into any Google account** (and not warmed) — i.e. essentially **Rung 1**
of the spec's trust ladder. Submitting `srastgou@gmail.com` as a *lead value* does not log the
browser into Google. So the shipping default (Rung 1, no Google login) is what passed.
