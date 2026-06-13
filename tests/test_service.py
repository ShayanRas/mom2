# tests/test_service.py
import random
import pytest
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from leadsubmitter.service import Service
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, Outcome, LeadStatus, SubmitResult

T = datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)  # 10:00 Toronto (active)


class FakeSubmitter:
    def __init__(self, outcome=Outcome.FORM_ACCEPTED):
        self.outcome = outcome; self.submitted = []
    def submit(self, lead):
        self.submitted.append(lead.email_norm)
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")
    def submit_raw(self, first_name, email):
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")
    def close(self): pass


class FakeCanary:
    def __init__(self): self.sent = 0; self.confirm = True; self.polled = 0
    def send_probe(self): self.sent += 1; return "canary-x@d.com"
    def poll_once(self):
        self.polled += 1
        return ["canary-x@d.com"] if self.confirm else []


def build(tmp_path, submitter, canary, leads=(), clock=lambda: T, daily_cap=30):
    L = Ledger(tmp_path / "l.db", clock=clock, tz="America/Toronto")
    for lead in leads:
        L.add_lead(lead)
    class Cfg:  # minimal shape used by Service
        timezone = "America/Toronto"
        class pacing: daily_cap=30; min_gap_seconds=60; max_gap_seconds=120; \
            browser_restart_every=10; max_attempts=3
        class canary: every_n_leads = 2; miss_threshold = 2; confirm_timeout_seconds = 1200; \
            enabled = True
    Cfg.pacing.daily_cap = daily_cap
    svc = Service(config=Cfg, ledger=L, leadsource=None, submitter=submitter,
                  canary=canary, notifier=_Recorder(), clock=clock,
                  rng=random.Random(0))
    return svc, L


class _Recorder:
    def __init__(self): self.alerts=[]; self.summaries=[]
    def alert(self, m): self.alerts.append(m)
    def summary(self, s): self.summaries.append(s)


def test_tick_submits_pending_and_marks_submitted(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    assert L.get_status("a@x.com") == LeadStatus.SUBMITTED


def test_tick_does_nothing_when_paused(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    L.set_paused(True, "test")
    svc.tick()
    assert sub.submitted == []
    assert L.get_status("a@x.com") == LeadStatus.PENDING


def test_tick_submits_at_night_24_7(tmp_path):
    # 06:00 UTC == 02:00 America/Toronto. The active-hours gate is GONE (spec 2026-06-12 §5):
    # a night lead must trigger the funnel immediately.
    early = datetime(2026, 6, 3, 6, 0, tzinfo=timezone.utc)
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True)], clock=lambda: early)
    svc.tick()
    assert sub.submitted == ["a@x.com"]


def test_v2_challenge_pauses_and_alerts(tmp_path):
    sub = FakeSubmitter(outcome=Outcome.V2_CHALLENGE)
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()
    assert L.get_status("a@x.com") == LeadStatus.FAILED
    assert L.is_paused() is True
    assert any("v2" in a.lower() for a in svc.notifier.alerts)


def test_single_canary_miss_warns_but_does_not_pause(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    L.add_canary_run("canary-1@d.com")               # one overdue probe
    svc.evaluate_canary_timeouts(timeout_seconds=0)
    assert L.is_paused() is False                     # below threshold (2) -> warn only
    assert any("warning" in a.lower() for a in svc.notifier.alerts)


def test_two_consecutive_canary_misses_pause_and_alert(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    L.add_canary_run("canary-1@d.com")
    svc.evaluate_canary_timeouts(timeout_seconds=0)   # miss #1 -> warn
    L.add_canary_run("canary-2@d.com")
    svc.evaluate_canary_timeouts(timeout_seconds=0)   # miss #2 -> pause
    assert L.is_paused() is True
    assert any("paused" in a.lower() for a in svc.notifier.alerts)


def test_startup_recovery_flags_attempting(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    L.mark_attempting("a@x.com")
    svc.startup_recovery()
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    assert any("needs_review" in a.lower() or "recover" in a.lower() for a in svc.notifier.alerts)


def test_daily_summary_sent_once_per_local_day(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    d1 = datetime(2026, 6, 3, 10, tzinfo=ZoneInfo("America/Toronto"))
    svc.maybe_send_daily_summary(d1)
    svc.maybe_send_daily_summary(d1)                 # same day -> no second summary
    assert len(svc.notifier.summaries) == 1
    d2 = datetime(2026, 6, 4, 10, tzinfo=ZoneInfo("America/Toronto"))
    svc.maybe_send_daily_summary(d2)                 # new day -> another summary
    assert len(svc.notifier.summaries) == 2


def test_burst_pacing_gap_between_consecutive_submits(tmp_path):
    now = {"t": T}
    clock = lambda: now["t"]
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=clock,
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    svc.tick()                                       # same instant: gap not elapsed
    assert sub.submitted == ["a@x.com"]
    stamp = datetime.fromisoformat(L.get_state("next_allowed_submit_at"))
    assert T + timedelta(seconds=60) <= stamp <= T + timedelta(seconds=120)
    now["t"] = T + timedelta(seconds=121)            # past max gap
    svc.tick()
    assert sub.submitted == ["a@x.com", "b@x.com"]


def test_pacing_stamp_survives_restart(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()
    assert sub.submitted == ["a@x.com"]
    sub2 = FakeSubmitter()
    # "restart": a fresh Service over the SAME ledger (same db file)
    svc2 = Service(config=svc.config, ledger=L, leadsource=None, submitter=sub2,
                   canary=FakeCanary(), notifier=_Recorder(), clock=lambda: T,
                   rng=random.Random(0))
    svc2.tick()                                      # restart can't enable instant double-submit
    assert sub2.submitted == []


def test_cap_hit_alerts_once_per_day_and_queues(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), daily_cap=1,
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.tick()                                       # submits A (cap reached)
    later = T + timedelta(seconds=200)
    svc.clock = lambda: later
    svc.tick()                                       # B blocked by cap -> one alert
    svc.tick()                                       # still blocked -> no second alert
    assert sub.submitted == ["a@x.com"]
    cap_alerts = [a for a in svc.notifier.alerts if "cap" in a.lower()]
    assert len(cap_alerts) == 1
    assert L.get_status("b@x.com") == LeadStatus.PENDING


def test_canary_poll_throttled_to_once_per_minute(tmp_path):
    sub = FakeSubmitter()
    can = FakeCanary()
    now = {"t": T}
    svc, L = build(tmp_path, sub, can, clock=lambda: now["t"])
    svc.tick(); svc.tick(); svc.tick()               # same instant
    assert can.polled == 1
    now["t"] = T + timedelta(seconds=61)
    svc.tick()
    assert can.polled == 2


import threading
import time as _time


def test_run_forever_smoke_submits_on_thread_and_closes_browser(tmp_path):
    sub = FakeSubmitter()
    closed = []
    sub.close = lambda: closed.append(True)
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    stop = threading.Event()
    t = threading.Thread(target=svc.run_forever,
                         kwargs={"stop_event": stop, "sleep": lambda s: _time.sleep(0.01)})
    t.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and not sub.submitted:
        _time.sleep(0.05)
    stop.set()
    t.join(15)
    assert not t.is_alive()
    assert sub.submitted == ["a@x.com"]
    assert closed == [True]          # browser closed ON the submitter thread (finalizer)


def test_run_forever_runs_fetcher_loop_when_provided(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())
    ticks = []
    class FakeFetcher:
        poll_seconds = 0.01
        def tick(self): ticks.append(1)
    stop = threading.Event()
    t = threading.Thread(target=svc.run_forever,
                         kwargs={"fetcher_loop": FakeFetcher(), "stop_event": stop,
                                 "sleep": lambda s: _time.sleep(0.01)})
    t.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and len(ticks) < 2:
        _time.sleep(0.05)
    stop.set()
    t.join(15)
    assert len(ticks) >= 2


class RaisingSubmitter(FakeSubmitter):
    """submit() raises (e.g. browser launch failure) while self.fail is True."""
    def __init__(self):
        super().__init__(); self.fail = True; self.calls = 0
    def submit(self, lead):
        self.calls += 1
        if self.fail:
            raise RuntimeError("browser broke")
        return super().submit(lead)


class RaisingCanary(FakeCanary):
    """poll_once() raises (e.g. IMAP outage) while self.fail is True."""
    def __init__(self):
        super().__init__(); self.fail = True
    def poll_once(self):
        if self.fail:
            raise RuntimeError("imap down")
        return super().poll_once()


def test_raising_submit_still_paces_and_blocks_next_lead(tmp_path):
    sub = RaisingSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    with pytest.raises(RuntimeError):
        svc.tick()                                   # submit raises -> re-raised to the loop
    # The burned lead must NOT stay stranded in ATTEMPTING (invisible to the daily
    # summary): a raise mid-submit is ambiguous, so it lands in NEEDS_REVIEW.
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    assert L.get_state("next_allowed_submit_at") is not None  # pacing stamp WAS written
    svc.tick()                                       # same instant: stamp blocks the NEXT lead
    assert sub.calls == 1                            # no second attempt -> no queue bleed
    assert L.get_status("b@x.com") == LeadStatus.PENDING


def test_raising_submit_moves_lead_to_needs_review_with_event(tmp_path):
    sub = RaisingSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    with pytest.raises(RuntimeError):
        svc.tick()
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    rows = L.db.execute(
        "SELECT detail FROM events WHERE kind='raise_to_needs_review' "
        "AND email_norm='a@x.com'").fetchall()
    assert len(rows) == 1
    assert "browser broke" in rows[0][0]


class RaisingLeadSource:
    """fetch() raises (e.g. malformed JSONL drop file) while self.fail is True."""
    def __init__(self):
        self.fail = True
    def fetch(self):
        if self.fail:
            raise RuntimeError("malformed drop file")
        return []


def test_raising_ingest_alerts_once_and_does_not_block_submits(tmp_path):
    now = {"t": T}
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=lambda: now["t"],
                   leads=[LeadRecord("A", "a@x.com", True),
                          LeadRecord("B", "b@x.com", True)])
    src = RaisingLeadSource()
    svc.leadsource = src
    svc.tick()                                       # ingest raises -> isolated, ONE alert
    assert sub.submitted == ["a@x.com"]              # the pre-queued lead still submits
    ingest_alerts = lambda: [a for a in svc.notifier.alerts if "ingest" in a.lower()]
    assert len(ingest_alerts()) == 1
    now["t"] = T + timedelta(seconds=121)
    svc.tick()                                       # still failing -> NO second alert
    assert len(ingest_alerts()) == 1
    assert sub.submitted == ["a@x.com", "b@x.com"]   # submissions keep flowing
    src.fail = False
    now["t"] = T + timedelta(seconds=242)
    svc.tick()                                       # recovery -> streak flag resets
    src.fail = True
    now["t"] = T + timedelta(seconds=363)
    svc.tick()                                       # NEW failure streak -> alerts again
    assert len(ingest_alerts()) == 2


def test_three_consecutive_submit_raises_pause_service(tmp_path):
    now = {"t": T}
    sub = RaisingSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=lambda: now["t"],
                   leads=[LeadRecord(n, f"{n.lower()}@x.com", True)
                          for n in ("A", "B", "C", "D")])
    for _ in range(3):
        with pytest.raises(RuntimeError):
            svc.tick()
        now["t"] = now["t"] + timedelta(seconds=121)  # past max gap
    assert L.is_paused() is True
    assert any("PAUSED" in a for a in svc.notifier.alerts)
    svc.tick()                                       # 4th tick: paused -> submits nothing
    assert sub.calls == 3
    assert L.get_status("d@x.com") == LeadStatus.PENDING


def test_submit_raise_counter_resets_on_success(tmp_path):
    now = {"t": T}
    sub = RaisingSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=lambda: now["t"],
                   leads=[LeadRecord(n, f"{n.lower()}@x.com", True)
                          for n in ("A", "B", "C", "D")])
    with pytest.raises(RuntimeError):
        svc.tick()                                   # raise #1
    now["t"] = now["t"] + timedelta(seconds=121)
    sub.fail = False
    svc.tick()                                       # success -> counter reset
    assert sub.submitted == ["b@x.com"]
    now["t"] = now["t"] + timedelta(seconds=121)
    sub.fail = True
    with pytest.raises(RuntimeError):
        svc.tick()                                   # raise #1 of a NEW streak
    now["t"] = now["t"] + timedelta(seconds=121)
    with pytest.raises(RuntimeError):
        svc.tick()                                   # raise #2 -> still below threshold
    assert L.is_paused() is False


def test_canary_poll_error_alerts_once_per_streak_and_keeps_ticking(tmp_path):
    now = {"t": T}
    sub = FakeSubmitter()
    can = RaisingCanary()
    svc, L = build(tmp_path, sub, can, clock=lambda: now["t"],
                   leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()                                       # first failing poll -> ONE alert
    assert sub.submitted == ["a@x.com"]              # tick survived: lead still submitted
    poll_alerts = [a for a in svc.notifier.alerts if "canary poll" in a.lower()]
    assert len(poll_alerts) == 1
    now["t"] = T + timedelta(seconds=61)
    svc.tick()                                       # second failing poll -> NO second alert
    assert len([a for a in svc.notifier.alerts if "canary poll" in a.lower()]) == 1
    can.fail = False
    now["t"] = T + timedelta(seconds=122)
    svc.tick()                                       # recovery -> streak flag resets
    can.fail = True
    now["t"] = T + timedelta(seconds=183)
    svc.tick()                                       # new failure streak -> alerts AGAIN
    assert len([a for a in svc.notifier.alerts if "canary poll" in a.lower()]) == 2


def test_loop_thread_survives_exceptions_and_alerts_once_per_streak(tmp_path):
    from leadsubmitter.service import _LoopThread
    rec = _Recorder()
    calls = []
    def flaky():
        calls.append(1)
        if len(calls) <= 2:                       # two consecutive errors -> ONE alert
            raise RuntimeError("boom")
    stop = threading.Event()
    lt = _LoopThread("test", flaky, interval=0.01, stop=stop, notifier=rec)
    lt.start()
    deadline = _time.time() + 10
    while _time.time() < deadline and len(calls) < 3:
        _time.sleep(0.02)
    stop.set()
    lt.join(5)
    assert len(calls) >= 3                            # kept ticking after the exceptions
    assert len([a for a in rec.alerts if "boom" in a]) == 1   # one alert per error streak


def test_canary_disabled_skips_poll_and_probe(tmp_path):
    # enabled=False (bring-up before the catch-all mailbox exists): no IMAP poll, and no
    # canary probes are submitted even after every_n_leads real submits.
    sub = FakeSubmitter()
    can = FakeCanary()
    svc, L = build(tmp_path, sub, can,
                   leads=[LeadRecord("A", "a@x.com", True), LeadRecord("B", "b@x.com", True)])
    svc.config.canary.enabled = False
    now = {"t": T}
    svc.clock = lambda: now["t"]
    svc.tick()                                   # submit A
    now["t"] = T + timedelta(seconds=121)
    svc.tick()                                   # submit B (every_n_leads=2 reached)
    assert sub.submitted == ["a@x.com", "b@x.com"]
    assert can.polled == 0                       # no IMAP poll
    assert can.sent == 0                         # no canary probe injected into the funnel


def test_rejected_lead_retries_then_needs_review(tmp_path):
    # REJECTED is retried up to max_attempts (3), each paced, then -> needs_review.
    now = {"t": T}
    sub = FakeSubmitter(outcome=Outcome.REJECTED)
    svc, L = build(tmp_path, sub, FakeCanary(), clock=lambda: now["t"],
                   leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()                                        # attempt 1 -> requeue
    assert L.get_status("a@x.com") == LeadStatus.PENDING
    now["t"] = T + timedelta(seconds=200); svc.tick() # attempt 2 -> requeue
    assert L.get_status("a@x.com") == LeadStatus.PENDING
    now["t"] = T + timedelta(seconds=400); svc.tick() # attempt 3 -> exhausted
    assert L.get_status("a@x.com") == LeadStatus.NEEDS_REVIEW
    assert len(sub.submitted) == 3                    # genuinely retried 3 times
    assert any("needs_review" in a.lower() for a in svc.notifier.alerts)


def test_rejected_then_accepted_on_retry_submits(tmp_path):
    # A transient reject that succeeds on retry ends SUBMITTED, not parked.
    now = {"t": T}
    class FlipSubmitter:
        def __init__(self): self.calls = 0; self.submitted = []
        def submit(self, lead):
            self.calls += 1; self.submitted.append(lead.email_norm)
            oc = Outcome.REJECTED if self.calls == 1 else Outcome.FORM_ACCEPTED
            return SubmitResult(outcome=oc, final_url="https://x/thankyou")
        def close(self): pass
    sub = FlipSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(), clock=lambda: now["t"],
                   leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()                                        # reject -> requeue
    assert L.get_status("a@x.com") == LeadStatus.PENDING
    now["t"] = T + timedelta(seconds=200); svc.tick() # accepted
    assert L.get_status("a@x.com") == LeadStatus.SUBMITTED


def test_v2_challenge_is_terminal_no_retry(tmp_path):
    sub = FakeSubmitter(outcome=Outcome.V2_CHALLENGE)
    svc, L = build(tmp_path, sub, FakeCanary(), leads=[LeadRecord("A", "a@x.com", True)])
    svc.tick()
    assert L.get_status("a@x.com") == LeadStatus.FAILED   # terminal, not requeued
    assert L.is_paused() is True


def test_tick_writes_heartbeat(tmp_path):
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary())          # no pending leads
    assert L.get_state("last_heartbeat") is None
    svc.tick()                                           # nothing to submit, but must heartbeat
    hb = L.get_state("last_heartbeat")
    assert hb is not None
    assert datetime.fromisoformat(hb) == T               # written from the injected clock (UTC)
