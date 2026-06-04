# Spike 1 — Target Recon Findings (2026-06-03)

Source: static HTML of https://www.baharehvajed.ca/ (curl, 45 KB). Throwaway recon.

## Form structure (CONFIRMED)
- **Endpoint:** `POST /submit/2a452871fc3c7cb556a5` (Landingi), `multipart/form-data`.
- **Visible fields:**
  - `first_name` — text, placeholder "Your Name Here"  ← **a name field DOES exist** (earlier WebFetch missed it)
  - `email` — email, placeholder "Your Email Address"
  - consent checkbox — `field[31]`
- **Hidden fields:** `field[13|16|17|18]`, `list[2]`, `tags`, `form`, `_uid`, `_lead_uuid`, and a
  honeypot **`_name_`** (value empty).

## Anti-bot reality (IMPORTANT — differs from our assumption)
- **No reCAPTCHA in the static markup.** No `grecaptcha`, no `data-sitekey`, no
  `google.com/recaptcha/api.js`, no Turnstile/hCaptcha. The only anti-bot visible statically is:
  - **Honeypot** `_name_` (must be left EMPTY — filling it flags us as a bot).
  - Likely Landingi **server-side** spam/IP filtering on `/submit`.
  - `_lead_uuid` / `_uid` hidden tokens — probably populated by JS at runtime (an HTTP-replay would
    have to reproduce these; a real browser gets them for free).
- **Therefore the "2026 CAPTCHA" is either (a) injected by Landingi JS only at submit/when the
  risk engine flags a session (adaptive), or (b) not a visible reCAPTCHA at all — the Playwright
  break may have been the honeypot + server-side bot scoring.** This cannot be resolved from static
  HTML; it requires **runtime observation in a real browser** (Spike 2/3).
- Landingi form JS: `scripts.assets-landingi.com/landend/141025/new_landend.js` (Oct 2025) handles
  submission and is the likely place a challenge would be injected dynamically.

## Funnel backend (NEW — confirms a spec fix)
- Field naming `field[NN]`, `list[2]`, `tags`, `_name_` is the **ActiveCampaign** form signature.
  The funnel is almost certainly ActiveCampaign automation triggered by list subscription.
- **ActiveCampaign dedupes contacts by email** → this **confirms** the canary must use a *fresh
  unique address per run* (spec §3.6). Re-using one canary address would only ever email us once.

## Implications for the design
1. Spec §10 "name field?" → **resolved: yes, `first_name` exists.** Keep it in the contract.
2. The submitter MUST leave `_name_` empty (honeypot) and let JS populate `_lead_uuid`/`_uid` (favors
   the real-browser approach over HTTP-replay — another point for Approach A).
3. The CAPTCHA question is now **"what fires at submit time?"** — the must-answer for Spike 2/3.
4. Net risk: possibly *lower* than feared (honeypot + server-side scoring is easier to pass with a
   real residential browser than a hard reCAPTCHA v3) — but unconfirmed until we observe a live submit.

## Open (needs runtime browser)
- Does `new_landend.js` inject reCAPTCHA/Turnstile at submit? Adaptive or always?
- What does `/submit` return on success vs. a flagged session? (200 + thank-you? challenge? silent drop?)
- Token-mint timing if a captcha exists.
