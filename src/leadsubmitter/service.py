# src/leadsubmitter/service.py
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .models import Outcome, LeadStatus, LeadRecord
from .scheduler import can_submit_now, next_gap_seconds

SUBMIT_TICK_SECONDS = 5       # submitter thread cadence: cheap read-only gates
CANARY_POLL_SECONDS = 60      # IMAP poll throttle inside the tick loop
SUBMIT_RAISE_PAUSE_THRESHOLD = 3   # consecutive submit() raises before auto-pause


class _LoopThread:
    """Daemon thread that calls fn() every `interval` seconds until `stop` is set.
    Exceptions are alerted and swallowed — a loop must never die silently. The
    optional finalizer runs ON this thread when the loop exits (the Playwright sync
    API is thread-bound, so the submitter thread must close its own browser)."""

    def __init__(self, name, fn, interval, stop, notifier, finalizer=None):
        self.name = name
        self.fn = fn
        self.interval = interval
        self.stop = stop
        self.notifier = notifier
        self.finalizer = finalizer
        self.thread = None

    def _run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.fn()
                    self._erroring = False
                except Exception as e:
                    # Alert ONCE per error streak (a 5 s loop must not page every 5 s —
                    # e.g. a malformed file in data/leads raises identically every tick).
                    if not self._erroring:
                        self._erroring = True
                        self.notifier.alert(
                            f"{self.name} loop error (will keep running; alerting once "
                            f"until recovery): {e!r}")
                self.stop.wait(self.interval)
        finally:
            if self.finalizer:
                try:
                    self.finalizer()
                except Exception:
                    pass

    def start(self):
        self._erroring = False
        self.thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self.thread.start()

    def ensure_alive(self):
        if self.thread and not self.thread.is_alive() and not self.stop.is_set():
            self.restarts = getattr(self, "restarts", 0) + 1
            self.notifier.alert(f"{self.name} thread died — restarting it "
                                f"(restart #{self.restarts}).")
            self.stop.wait(min(30, 2 ** self.restarts))   # backoff, abortable on shutdown
            if not self.stop.is_set():
                self.start()

    def join(self, timeout=None):
        if self.thread:
            self.thread.join(timeout)


class Service:
    def __init__(self, config, ledger, leadsource, submitter, canary, notifier, clock, rng):
        self.config = config
        self.ledger = ledger
        self.leadsource = leadsource
        self.submitter = submitter
        self.canary = canary
        self.notifier = notifier
        self.clock = clock
        self.rng = rng
        self._submits_since_canary = 0
        self._last_summary_day = None
        self._last_canary_poll = None
        self._cap_alert_day = None
        self._consecutive_submit_raises = 0
        self._canary_poll_erroring = False
        self._ingest_erroring = False

    def startup_recovery(self):
        recovered = self.ledger.recover_attempting()
        if recovered:
            self.notifier.alert(
                f"Startup recovery: {len(recovered)} lead(s) moved to needs_review "
                f"(interrupted mid-submit, NOT auto-resubmitted): {', '.join(recovered)}")

    def ingest(self):
        if not self.leadsource:
            return
        for lead in self.leadsource.fetch():
            self.ledger.add_lead(lead)

    def _maybe_ingest(self):
        """Isolate file-drop ingest from the submit path (like _maybe_poll_canary):
        a persistently-raising drop file (malformed JSONL) must not stall Meta-queue
        submissions every tick. Alert once per error streak, never propagate."""
        try:
            self.ingest()
            self._ingest_erroring = False
        except Exception as e:
            if not self._ingest_erroring:
                self._ingest_erroring = True
                self.notifier.alert(
                    f"file-drop ingest error — alerting once until recovery: {e!r}")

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
        paused = self.ledger.is_paused()
        count_today = self.ledger.count_submitted_today()
        if not can_submit_now(count_today, self.config.pacing.daily_cap, paused):
            if not paused and count_today >= self.config.pacing.daily_cap:
                self._maybe_alert_cap(now_local)
            return
        if not self._pacing_allows(now):
            return
        self._submit_one(row, now)

    def _submit_one(self, row, now):
        self.ledger.mark_attempting(row.email_norm)     # committed BEFORE submit (at-most-once)
        try:
            result = self.submitter.submit(
                LeadRecord(row.first_name, row.email, True, row.source_id))
            if result.outcome == Outcome.FORM_ACCEPTED:
                self.ledger.mark_submitted(row.email_norm, result.outcome)
            elif result.outcome == Outcome.V2_CHALLENGE:
                # A visible v2 challenge means the score dropped — fail safe (spec §6/§8).
                # Terminal: pause the whole service, do NOT retry this lead.
                self.ledger.mark_failed(row.email_norm, result.outcome, result.detail)
                self.ledger.set_paused(True, "v2 challenge appeared")
                self.notifier.alert(
                    "PAUSED: a reCAPTCHA v2 challenge appeared — v3 score likely dropped. "
                    "Investigate before resuming.")
            else:
                # REJECTED / ERROR: retry up to max_attempts (the funnel dedupes by email, so
                # retrying a lead that secretly DID land is harmless). Each retry is paced by
                # the stamp set in `finally`. Exhausted -> needs_review (surfaced to operator).
                attempts = self.ledger.attempts_for(row.email_norm)
                limit = self.config.pacing.max_attempts
                if attempts < limit:
                    self.ledger.requeue(row.email_norm)
                    self.ledger.record_event(
                        "retry_scheduled",
                        f"attempt {attempts}/{limit}: {result.outcome.value}", row.email_norm)
                else:
                    self.ledger.mark_failed(row.email_norm, result.outcome, result.detail)
                    self.ledger._set_status(row.email_norm, LeadStatus.NEEDS_REVIEW)
                    self.ledger.record_event(
                        "retry_exhausted",
                        f"{attempts} attempts, last={result.outcome.value}", row.email_norm)
                    self.notifier.alert(
                        f"Lead {row.email_norm} failed {attempts}x "
                        f"(last: {result.outcome.value}) -> needs_review.")
        except Exception as e:
            # A raising submit (e.g. broken browser) must still pace, or the next tick
            # drains the NEXT pending lead into ATTEMPTING (queue bleed). Pause after a
            # short streak — at-most-once means each raise burns a lead into needs_review.
            # Move the burned lead there NOW (same transition recover_attempting applies
            # at startup — interrupted mid-submit, ambiguous, never auto-resubmitted);
            # otherwise it sits stranded in ATTEMPTING, invisible to the daily summary,
            # and --resume after the pause alert would never surface it. Using the
            # ledger's private _set_status is deliberate: same package, mirrors
            # recover_attempting, and ledger.py is frozen.
            self.ledger._set_status(row.email_norm, LeadStatus.NEEDS_REVIEW)
            self.ledger.record_event("raise_to_needs_review", repr(e)[:200],
                                     row.email_norm)
            self._consecutive_submit_raises += 1
            n = self._consecutive_submit_raises
            if n >= SUBMIT_RAISE_PAUSE_THRESHOLD:
                self.ledger.set_paused(True, f"submitter raised {n}x consecutively")
                self.notifier.alert(
                    f"PAUSED: submitter raised {n}x consecutively — investigate "
                    f"(browser/profile?) then run --resume.")
            raise                                       # _LoopThread still alerts once/streak
        else:
            self._consecutive_submit_raises = 0
        finally:
            # Pace the NEXT submission regardless of outcome — every attempt drove the browser.
            gap = next_gap_seconds(self.rng, self.config.pacing.min_gap_seconds,
                                   self.config.pacing.max_gap_seconds)
            self.ledger.set_state("next_allowed_submit_at",
                                  (now + timedelta(seconds=gap)).isoformat())
        # Canary cadence uses an in-memory counter (resets on restart — an accepted
        # simplification; at worst it advances/delays one probe after a rare restart).
        # Only reached on non-raising attempts: a raise never advances the cadence.
        if self.config.canary.enabled:
            self._submits_since_canary += 1
            if self._submits_since_canary >= self.config.canary.every_n_leads:
                self._submits_since_canary = 0
                self.canary.send_probe()

    def _pacing_allows(self, now) -> bool:
        stamp = self.ledger.get_state("next_allowed_submit_at")
        return (not stamp) or now >= datetime.fromisoformat(stamp)

    def _maybe_poll_canary(self, now):
        if not self.config.canary.enabled:
            return                          # canary monitoring disabled (e.g. bring-up before
                                            # the catch-all mailbox exists) — no IMAP, no probes
        if (self._last_canary_poll
                and (now - self._last_canary_poll).total_seconds() < CANARY_POLL_SECONDS):
            return
        self._last_canary_poll = now
        try:
            self.canary.poll_once()
            self.evaluate_canary_timeouts(self.config.canary.confirm_timeout_seconds)
            self._canary_poll_erroring = False
        except Exception as e:
            # Never let an IMAP outage kill the tick (the submit path is independent),
            # and alert once per error streak — the 60 s poll cadence would otherwise
            # page every minute via _LoopThread's streak reset on each successful tick.
            if not self._canary_poll_erroring:
                self._canary_poll_erroring = True
                self.notifier.alert(
                    f"canary poll error — alerting once until recovery: {e!r}")

    def _maybe_alert_cap(self, now_local):
        day = now_local.date().isoformat()
        if self._cap_alert_day == day:
            return
        self._cap_alert_day = day
        queued = self.ledger.count_status(LeadStatus.PENDING)
        self.ledger.record_event("cap_hit", f"queued={queued}")
        self.notifier.alert(
            f"Daily cap ({self.config.pacing.daily_cap}) hit — {queued} pending lead(s) "
            f"queued until tomorrow.")

    def evaluate_canary_timeouts(self, timeout_seconds: int):
        """Mark overdue pending probes as missed; pause only after >=miss_threshold
        CONSECUTIVE misses (a single miss is likely transient email delay — spec §7)."""
        from datetime import datetime, timezone
        now = self.clock().astimezone(timezone.utc)
        newly_missed = False
        for run in self.ledger.pending_canaries():
            sent = datetime.fromisoformat(run["sent_at"])
            if (now - sent).total_seconds() >= timeout_seconds:
                self.ledger.mark_canary_missed(run["id"])
                newly_missed = True
        if not newly_missed:
            return
        misses = self.ledger.consecutive_canary_misses()
        threshold = self.config.canary.miss_threshold
        if misses >= threshold:
            self.ledger.set_paused(True, f"canary missed x{misses}")
            self.notifier.alert(
                f"PAUSED after {misses} consecutive canary misses — submissions may be silently "
                f"dropped. Investigate before resuming.")
        else:
            self.notifier.alert(
                f"WARNING: canary miss {misses}/{threshold} (possibly transient email delay). "
                f"Will auto-pause at {threshold}.")

    def maybe_send_daily_summary(self, now_local):
        day = now_local.date().isoformat()
        if self._last_summary_day == day:
            return
        self._last_summary_day = day
        self.notifier.summary({
            "submitted_today": self.ledger.count_submitted_today(),
            "total_submitted": self.ledger.total_submitted(),
            "pending": self.ledger.count_status(LeadStatus.PENDING),
            "needs_review": self.ledger.count_status(LeadStatus.NEEDS_REVIEW),
            "paused": self.ledger.is_paused(),
        })

    def run_forever(self, fetcher_loop=None, stop_event=None, sleep=time.sleep):
        """Supervisor: starts the submitter loop (and the Meta fetcher loop when
        configured), restarts a dead thread, and shuts both down on stop/Ctrl-C."""
        self.startup_recovery()
        stop = stop_event or threading.Event()
        loops = [_LoopThread("submitter", self.tick, SUBMIT_TICK_SECONDS, stop,
                             self.notifier, finalizer=self.submitter.close)]
        if fetcher_loop is not None:
            loops.append(_LoopThread("meta-fetcher", fetcher_loop.tick,
                                     fetcher_loop.poll_seconds, stop, self.notifier))
        for lt in loops:
            lt.start()
        try:
            while not stop.is_set():
                sleep(1)
                for lt in loops:
                    lt.ensure_alive()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            for lt in loops:
                # Longer than a worst-case human-paced submit (~90 s): the submitter
                # thread must finish its in-flight submit and run its browser finalizer
                # BEFORE the main thread's fallback submitter.close() in __main__.
                lt.join(timeout=120)
