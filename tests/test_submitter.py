# tests/test_submitter.py
from leadsubmitter.submitter import classify_result, fill_plan, PatchrightSubmitter
from leadsubmitter.models import LeadRecord, Outcome


class _FakePw:
    def __init__(self): self.stopped = False
    def stop(self): self.stopped = True


class _FakeCtx:
    """Stands in for a persistent BrowserContext; can be marked dead."""
    def __init__(self): self._closed = False
    def is_closed(self): return self._closed
    def close(self): self._closed = True


class _RecordingSubmitter(PatchrightSubmitter):
    """Overrides the real Chrome launch with a fake so we can test the
    self-heal decision in _ensure_browser without driving a browser."""
    def __init__(self):
        super().__init__(config=None, rng=None)
        self.launches = 0
    def _launch_ctx(self):
        self.launches += 1
        return _FakePw(), _FakeCtx()


def test_ensure_browser_launches_once_then_reuses_live_context():
    s = _RecordingSubmitter()
    s._ensure_browser()
    assert s.launches == 1
    s._ensure_browser()               # context still alive -> no relaunch
    assert s.launches == 1


def test_ensure_browser_relaunches_a_dead_context():
    # Regression: a browser that dies externally (crash / profile-lock stolen /
    # off-screen window closed) leaves a stale non-None _ctx. _ensure_browser must
    # notice it is closed and relaunch, instead of handing back a dead handle whose
    # next new_page() raises and trips the 3x auto-pause.
    s = _RecordingSubmitter()
    s._ensure_browser()
    assert s.launches == 1
    s._ctx._closed = True             # simulate external browser death
    s._ensure_browser()
    assert s.launches == 2            # self-healed
    assert not s._ctx.is_closed()     # handed back a live context

def test_classify_success_on_marker():
    r = classify_result("https://www.baharehvajed.ca/thankyou", "/thankyou")
    assert r == Outcome.FORM_ACCEPTED

def test_classify_rejected_when_no_marker():
    r = classify_result("https://www.baharehvajed.ca/", "/thankyou")
    assert r == Outcome.REJECTED

def test_classify_rejected_on_none_url():
    assert classify_result(None, "/thankyou") == Outcome.REJECTED

def test_fill_plan_excludes_honeypot_and_includes_fields():
    lead = LeadRecord("Ada Lovelace", "ada@x.com", True)
    plan = fill_plan(lead)
    assert plan["text_fields"]['input[name="first_name"]'] == "Ada Lovelace"
    assert plan["text_fields"]['input[name="email"]'] == "ada@x.com"
    assert plan["consent_selector"] == 'input[name="field[31]"]'
    # honeypot must never be in the plan
    assert all("_name_" not in sel for sel in plan["text_fields"])

def test_fill_plan_defaults_blank_name_to_friend():
    # spec §5: first_name is required; empty/missing -> neutral default, never a blank field
    plan = fill_plan(LeadRecord("   ", "ada@x.com", True))
    assert plan["text_fields"]['input[name="first_name"]'] == "Friend"
