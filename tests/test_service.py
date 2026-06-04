# tests/test_service.py
import random
from datetime import datetime, timezone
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
    def __init__(self): self.sent = 0; self.confirm = True
    def send_probe(self): self.sent += 1; return "canary-x@d.com"
    def poll_once(self): return ["canary-x@d.com"] if self.confirm else []


def build(tmp_path, submitter, canary, leads=(), clock=lambda: T):
    L = Ledger(tmp_path / "l.db", clock=clock, tz="America/Toronto")
    for lead in leads:
        L.add_lead(lead)
    class Cfg:  # minimal shape used by Service
        timezone = "America/Toronto"
        class pacing: active_start_hour=9; active_end_hour=21; daily_cap=30; \
            min_gap_seconds=1; max_gap_seconds=1; browser_restart_every=10
        class canary: every_n_leads = 2; miss_threshold = 2; confirm_timeout_seconds = 1200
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


def test_tick_skips_outside_local_active_hours(tmp_path):
    # 06:00 UTC == 02:00 America/Toronto -> outside the 9–21 window even though it's daytime UTC.
    # This locks in that the gate uses LOCAL time, not the UTC clock.
    early = datetime(2026, 6, 3, 6, 0, tzinfo=timezone.utc)
    sub = FakeSubmitter()
    svc, L = build(tmp_path, sub, FakeCanary(),
                   leads=[LeadRecord("A", "a@x.com", True)], clock=lambda: early)
    svc.tick()
    assert sub.submitted == []
    assert L.get_status("a@x.com") == LeadStatus.PENDING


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
