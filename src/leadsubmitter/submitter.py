# src/leadsubmitter/submitter.py
from typing import Optional

from .models import LeadRecord, Outcome, SubmitResult

# Selectors confirmed by the 2026-06-03 spike (spikes/submit_test/RESULT.md)
FIRST_NAME_SEL = 'input[name="first_name"]'
EMAIL_SEL = 'input[name="email"]'
CONSENT_SEL = 'input[name="field[31]"]'
SUBMIT_SEL = 'form button[type="submit"]'
HONEYPOT_SEL = 'input[name="_name_"]'  # MUST be left empty — never filled


def classify_result(final_url: Optional[str], success_marker: str) -> Outcome:
    if final_url and success_marker in final_url:
        return Outcome.FORM_ACCEPTED
    return Outcome.REJECTED


def effective_name(first_name: str) -> str:
    """first_name is required by the form (spec §5); fall back rather than submit blank."""
    return first_name.strip() or "Friend"


def fill_plan(lead: LeadRecord) -> dict:
    """Pure description of what to fill — honeypot deliberately excluded."""
    return {
        "text_fields": {FIRST_NAME_SEL: effective_name(lead.first_name), EMAIL_SEL: lead.email},
        "consent_selector": CONSENT_SEL,
        "submit_selector": SUBMIT_SEL,
    }


class PatchrightSubmitter:
    """Drives native Windows Chrome through the proven submit flow.

    Thin IO glue around the pure logic above. Covered by the opt-in live test,
    not unit tests (we never spam the funnel in CI).
    """

    def __init__(self, config, rng):
        self.config = config
        self.rng = rng
        self._pw = None
        self._ctx = None
        self._submits_since_restart = 0

    def _launch_ctx(self):
        """Start Playwright and open the persistent Chrome context. Isolated so the
        self-heal logic in _ensure_browser is testable without a real browser."""
        from patchright.sync_api import sync_playwright
        pw = sync_playwright().start()
        ctx = pw.chromium.launch_persistent_context(
            self.config.paths.profile_dir, channel="chrome", headless=False,
            no_viewport=True,
            # Headful (real Chrome, real rendering) but parked off-screen so it never
            # grabs focus on her daily-use laptop. Window placement does not affect the
            # reCAPTCHA v3 score (validated by a live submit).
            args=["--window-position=-32000,-32000", "--window-size=1280,800"])
        return pw, ctx

    def _ensure_browser(self):
        # A non-None handle is NOT proof the browser is alive: if Chrome dies
        # externally (crash, Chrome self-update relaunch, the off-screen window
        # closed, or a 2nd daemon stealing the profile lock) the context is closed
        # but _ctx stays truthy. Without this liveness check the old guard skipped
        # relaunch, every tick raised on the dead handle at new_page(), and 3 in a
        # row tripped the auto-pause. Check is_closed() and rebuild from scratch.
        if self._ctx is not None and not self._ctx.is_closed():
            return
        if self._ctx is not None:
            self.close()            # tear down the dead handle (resets _ctx/_pw to None)
        self._pw, self._ctx = self._launch_ctx()

    def restart_browser(self):
        self.close()
        self._submits_since_restart = 0
        self._ensure_browser()

    def close(self):
        try:
            if self._ctx:
                self._ctx.close()
            if self._pw:
                self._pw.stop()
        finally:
            self._ctx = None
            self._pw = None

    def submit(self, lead: LeadRecord) -> SubmitResult:
        return self._submit_fields(lead.first_name, lead.email)

    def submit_raw(self, first_name: str, email: str) -> SubmitResult:
        """Used by the canary with a synthetic identity."""
        return self._submit_fields(first_name, email)

    def _human_type(self, page, selector: str, text: str):
        el = page.locator(selector).first
        el.click()
        el.type(text, delay=self.rng.randint(20, 55))

    def _detect_v2_challenge(self, page) -> bool:
        # Defensive: the spike found NO v2 fallback on this page, but if the v3 score drops a v2
        # challenge widget could appear. Best-effort visible-widget check (spec §6/§8).
        try:
            return page.locator(
                'iframe[src*="recaptcha"][src*="bframe"], iframe[title*="recaptcha challenge" i]'
            ).count() > 0
        except Exception:
            return False

    def _submit_fields(self, first_name: str, email: str) -> SubmitResult:
        self._ensure_browser()
        page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        try:
            page.goto(self.config.target_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(self.rng.randint(800, 1500))
            self._human_type(page, FIRST_NAME_SEL, effective_name(first_name))
            page.wait_for_timeout(self.rng.randint(250, 500))
            self._human_type(page, EMAIL_SEL, email)
            page.wait_for_timeout(self.rng.randint(200, 450))
            page.locator(CONSENT_SEL).first.check(force=True)
            # Honeypot is never touched.
            page.wait_for_timeout(self.rng.randint(300, 700))
            try:
                with page.expect_response(lambda r: "/submit/" in r.url, timeout=20000):
                    page.locator(SUBMIT_SEL).first.click()
            except Exception:
                pass
            # The redirect to the success page lags the POST 302 — actively wait for the
            # success URL rather than reading page.url once after a fixed sleep (a too-early
            # read marked real successes REJECTED). Returns the instant the redirect lands.
            try:
                page.wait_for_url(f"**{self.config.success_marker}**", timeout=15000)
            except Exception:
                pass
            final_url = page.url
            outcome = classify_result(final_url, self.config.success_marker)
            if outcome != Outcome.FORM_ACCEPTED and self._detect_v2_challenge(page):
                outcome = Outcome.V2_CHALLENGE
            result = SubmitResult(outcome=outcome, final_url=final_url)
        except Exception as exc:  # noqa: BLE001
            return SubmitResult(outcome=Outcome.ERROR, final_url=None, detail=str(exc))
        # Restart is OUTSIDE the submit try so a restart failure cannot mask a real result.
        self._submits_since_restart += 1
        if self._submits_since_restart >= self.config.pacing.browser_restart_every:
            try:
                self.restart_browser()
            except Exception:
                pass
        return result
