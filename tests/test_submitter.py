# tests/test_submitter.py
from leadsubmitter.submitter import classify_result, fill_plan
from leadsubmitter.models import LeadRecord, Outcome

def test_classify_success_on_send_marker():
    r = classify_result("https://www.baharehvajed.ca/send?hash=abc", "/send?hash=")
    assert r == Outcome.FORM_ACCEPTED

def test_classify_rejected_when_no_marker():
    r = classify_result("https://www.baharehvajed.ca/", "/send?hash=")
    assert r == Outcome.REJECTED

def test_classify_rejected_on_none_url():
    assert classify_result(None, "/send?hash=") == Outcome.REJECTED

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
