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


import io
import json as _json
import urllib.error
from leadsubmitter.metasource import GraphClient, GraphError


class FakeResponse:
    def __init__(self, payload): self.payload = payload
    def read(self): return _json.dumps(self.payload).encode()
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakeOpener:
    """Maps URL substring -> list of responses/exceptions served in order."""
    def __init__(self, script): self.script = list(script); self.calls = []
    def __call__(self, url):
        self.calls.append(url)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)


def http_error(status, code=None):
    body = _json.dumps({"error": {"message": "boom", "code": code}}).encode()
    return urllib.error.HTTPError("u", status, "err", {}, io.BytesIO(body))


def test_get_builds_url_with_token_and_version():
    op = FakeOpener([{"data": []}])
    c = GraphClient("TOK", api_version="v23.0", opener=op, sleep=lambda s: None)
    c.get("123/leads", {"fields": "id"})
    assert op.calls[0].startswith("https://graph.facebook.com/v23.0/123/leads?")
    assert "access_token=TOK" in op.calls[0] and "fields=id" in op.calls[0]


def test_paginate_follows_next_links_verbatim():
    op = FakeOpener([
        {"data": [{"id": "1"}], "paging": {"next": "https://graph.facebook.com/next-page"}},
        {"data": [{"id": "2"}]},
    ])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    items = list(c.paginate("123/leads"))
    assert [i["id"] for i in items] == ["1", "2"]
    assert op.calls[1] == "https://graph.facebook.com/next-page"   # next used as-is


def test_retryable_errors_back_off_then_succeed():
    slept = []
    op = FakeOpener([http_error(500), http_error(500), {"data": [{"id": "1"}]}])
    c = GraphClient("TOK", opener=op, sleep=slept.append)
    assert c.get("x")["data"][0]["id"] == "1"
    assert slept == [2, 4]                       # backoff schedule


def test_rate_limit_code_is_retryable():
    op = FakeOpener([http_error(400, code=4), {"data": []}])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    assert c.get("x") == {"data": []}


def test_token_error_190_raises_immediately_no_retry():
    op = FakeOpener([http_error(400, code=190)])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    try:
        c.get("x")
        assert False, "should raise"
    except GraphError as e:
        assert e.is_token_error and not e.is_retryable
    assert len(op.calls) == 1


def test_exhausted_retries_raise_last_error():
    op = FakeOpener([http_error(500)] * 4)
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    try:
        c.get("x")
        assert False, "should raise"
    except GraphError as e:
        assert e.http_status == 500
    assert len(op.calls) == 4                    # 1 try + 3 retries


def test_network_error_is_retryable():
    op = FakeOpener([urllib.error.URLError("conn refused"), {"data": []}])
    c = GraphClient("TOK", opener=op, sleep=lambda s: None)
    assert c.get("x") == {"data": []}
