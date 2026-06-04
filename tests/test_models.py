from leadsubmitter.models import LeadRecord, LeadStatus, Outcome, CanaryStatus, SubmitResult

def test_email_norm_lowercases_and_strips():
    lead = LeadRecord(first_name="Ada", email="  Ada@Example.COM ", consent=True)
    assert lead.email_norm == "ada@example.com"

def test_lead_defaults():
    lead = LeadRecord(first_name="Ada", email="a@b.com", consent=True)
    assert lead.source_id is None

def test_enums_have_string_values():
    assert LeadStatus.NEEDS_REVIEW.value == "needs_review"
    assert Outcome.FORM_ACCEPTED.value == "form_accepted"
    assert CanaryStatus.MISSED.value == "missed"

def test_submit_result_defaults():
    r = SubmitResult(outcome=Outcome.FORM_ACCEPTED, final_url="https://x/send?hash=1")
    assert r.detail == ""
