# tests/test_metasource.py
from leadsubmitter.metasource import classify_lead, _parse_created


def lead_json(email="jane@x.com", full_name="Jane Q Doe", lead_id="111", extra=None):
    fd = [{"name": "email", "values": [email]},
          {"name": "full_name", "values": [full_name]}]
    if extra:
        fd.append(extra)
    return {"id": lead_id, "created_time": "2026-06-12T10:00:00+0000", "field_data": fd}


def test_classify_ok_maps_first_token_and_source_id():
    kind, rec = classify_lead(lead_json())
    assert kind == "ok"
    assert rec.first_name == "Jane"
    assert rec.email == "jane@x.com"
    assert rec.consent is True
    assert rec.source_id == "111"


def test_classify_case_insensitive_and_contains_fallback():
    j = {"id": "1", "field_data": [
        {"name": "EMAIL_ADDRESS", "values": ["a@b.com"]},
        {"name": "Your Name", "values": ["Bob Lee"]}]}
    kind, rec = classify_lead(j)
    assert kind == "ok" and rec.email == "a@b.com" and rec.first_name == "Bob"


def test_classify_test_lead_by_email_and_by_dummy_marker():
    assert classify_lead(lead_json(email="test@meta.com"))[0] == "test"
    assert classify_lead(lead_json(
        full_name="<test lead: dummy data for full_name>"))[0] == "test"


def test_classify_missing_email_is_bad():
    j = {"id": "1", "field_data": [{"name": "full_name", "values": ["X"]}]}
    assert classify_lead(j)[0] == "bad"


def test_classify_empty_name_is_ok_with_blank_first_name():
    j = {"id": "1", "field_data": [{"name": "email", "values": ["a@b.com"]}]}
    kind, rec = classify_lead(j)
    assert kind == "ok" and rec.first_name == ""


def test_parse_created_handles_graph_and_iso_offsets():
    assert _parse_created("2026-06-12T10:00:00+0000") == 1781258400
    assert _parse_created("2026-06-12T05:00:00-05:00") == 1781258400
    assert _parse_created(None) == 0
    assert _parse_created("garbage") == 0
