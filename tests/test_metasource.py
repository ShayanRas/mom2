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


from datetime import datetime, timezone
from pathlib import Path
from leadsubmitter.metasource import MetaLeadSource
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadStatus

T = datetime(2026, 6, 12, 15, 0, tzinfo=timezone.utc)


class FakeGraph:
    """paginate() served from a dict: key -> list of items."""
    def __init__(self, pages): self.pages = pages; self.requests = []
    def paginate(self, path, params=None):
        self.requests.append((path, params or {}))
        return iter(self.pages.get(path, []))


def build_source(tmp_path, pages):
    ledger = Ledger(tmp_path / "l.db", clock=lambda: T)
    src = MetaLeadSource(FakeGraph(pages), page_id="PAGE", ledger=ledger,
                         archive_dir=tmp_path / "raw", clock=lambda: T,
                         tz="America/Toronto")
    return src, ledger


def test_poll_discovers_forms_and_enqueues_new_leads(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1", "name": "form", "status": "ACTIVE"}],
        "F1/leads": [lead_json(email="new@x.com", lead_id="L9")],
    }
    src, ledger = build_source(tmp_path, pages)
    stats = src.poll_once()
    assert stats == {"forms": 1, "new": 1, "duplicate": 0, "test": 0, "bad": 0}
    assert ledger.get_status("new@x.com") == LeadStatus.PENDING
    # raw archive written under local-date filename (15:00 UTC -> 11:00 Toronto, same date)
    archived = (tmp_path / "raw" / "2026-06-12.jsonl").read_text().strip().splitlines()
    assert _json.loads(archived[0])["id"] == "L9"


def test_poll_advances_cursor_and_filters_with_overlap(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [lead_json()],          # created 2026-06-12T10:00:00+0000
    }
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    assert ledger.get_cursor("F1") == 1781258400
    src.poll_once()                          # second cycle sends filtering with cursor-1
    leads_reqs = [r for r in src.client.requests if r[0] == "F1/leads"]
    assert "filtering" not in leads_reqs[0][1]                  # first run: full fetch
    filt = _json.loads(leads_reqs[1][1]["filtering"])
    assert filt == [{"field": "time_created", "operator": "GREATER_THAN",
                     "value": 1781258400 - 1}]


def test_poll_dedupes_test_and_bad_rows(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [
            lead_json(email="a@x.com", lead_id="1"),
            lead_json(email="a@x.com", lead_id="1-again"),       # same email -> duplicate
            lead_json(email="test@meta.com", lead_id="2"),       # test lead
            {"id": "3", "field_data": []},                       # bad: no email
        ],
    }
    src, ledger = build_source(tmp_path, pages)
    stats = src.poll_once()
    assert stats == {"forms": 1, "new": 1, "duplicate": 1, "test": 1, "bad": 1}


def test_cursor_not_advanced_when_no_leads(tmp_path):
    pages = {"PAGE/leadgen_forms": [{"id": "F1"}], "F1/leads": []}
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    assert ledger.get_cursor("F1") is None


def test_boundary_repoll_has_no_side_effects(tmp_path):
    # The 1s overlap re-serves the newest lead every cycle until a newer one arrives;
    # archive/events/stats must not grow on the re-fetch.
    pages = {"PAGE/leadgen_forms": [{"id": "F1"}],
             "F1/leads": [lead_json(email="a@x.com", lead_id="L1"),
                          lead_json(email="test@meta.com", lead_id="L2")]}
    src, ledger = build_source(tmp_path, pages)
    src.poll_once()
    archive = tmp_path / "raw" / "2026-06-12.jsonl"
    size1 = archive.stat().st_size
    events1 = ledger.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
    stats2 = src.poll_once()                     # same page re-served by FakeGraph
    assert stats2 == {"forms": 1, "new": 0, "duplicate": 0, "test": 0, "bad": 0}
    assert archive.stat().st_size == size1       # no duplicate archive lines
    assert ledger.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] == events1


from leadsubmitter.metasource import FetcherLoop, GraphError


class FlakySource:
    def __init__(self, errors): self.errors = list(errors); self.polls = 0
    def poll_once(self):
        self.polls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {}


class Recorder:
    def __init__(self): self.alerts = []
    def alert(self, m): self.alerts.append(m)


def make_loop(tmp_path, errors, threshold=3):
    ledger = Ledger(tmp_path / "l.db")
    n = Recorder()
    fl = FetcherLoop(FlakySource(errors), ledger, n, failure_alert_threshold=threshold,
                     poll_seconds=60)
    return fl, n, ledger


def test_alert_fires_once_at_threshold_then_recovery(tmp_path):
    fl, n, ledger = make_loop(tmp_path, [GraphError("x", http_status=500)] * 4, threshold=3)
    for _ in range(4):
        fl.tick()
    assert len(n.alerts) == 1 and "consecutive" in n.alerts[0]   # only one alert
    fl.tick()                                                     # success
    assert len(n.alerts) == 2 and "recovered" in n.alerts[1].lower()
    fl.tick()                                                     # still healthy -> quiet
    assert len(n.alerts) == 2


def test_token_error_alerts_immediately(tmp_path):
    fl, n, _ = make_loop(tmp_path, [GraphError("dead", code=190)], threshold=5)
    fl.tick()
    assert len(n.alerts) == 1 and "token" in n.alerts[0].lower()


def test_unexpected_exception_counts_and_never_propagates(tmp_path):
    fl, n, ledger = make_loop(tmp_path, [ValueError("weird payload")] * 3, threshold=3)
    for _ in range(3):
        fl.tick()                                # must not raise
    assert len(n.alerts) == 1
    events = ledger.db.execute("SELECT kind FROM events").fetchall()
    assert all(e["kind"] == "meta_fetch_error" for e in events) and len(events) == 3


# ---- Page-token derivation + initial lookback window ----
from leadsubmitter.metasource import resolve_page_token, _parse_created


def test_resolve_page_token_exchanges_for_page_token():
    op = FakeOpener([{"access_token": "PAGE-TOK", "id": "PID"}])
    c = GraphClient("USER-TOK", opener=op, sleep=lambda s: None)
    assert resolve_page_token(c, "PID") == "PAGE-TOK"
    assert "/PID?" in op.calls[0]
    assert "access_token=USER-TOK" in op.calls[0]   # exchange is done with the configured token


def test_resolve_page_token_falls_back_when_exchange_errors():
    op = FakeOpener([http_error(400, code=190)])
    c = GraphClient("ALREADY-A-PAGE-TOK", opener=op, sleep=lambda s: None)
    assert resolve_page_token(c, "PID") == "ALREADY-A-PAGE-TOK"


def test_resolve_page_token_falls_back_when_no_token_field():
    op = FakeOpener([{"id": "PID"}])                # response lacks access_token
    c = GraphClient("ORIG", opener=op, sleep=lambda s: None)
    assert resolve_page_token(c, "PID") == "ORIG"


class FilteringFakeGraph:
    """Like FakeGraph but honors the time_created GREATER_THAN filter server-side,
    the way the real Graph API does — so lookback floor behavior is faithfully tested."""
    def __init__(self, pages): self.pages = pages; self.requests = []
    def paginate(self, path, params=None):
        params = params or {}
        self.requests.append((path, params))
        items = self.pages.get(path, [])
        filt = params.get("filtering")
        if filt:
            floor = _json.loads(filt)[0]["value"]
            items = [i for i in items if _parse_created(i.get("created_time")) > floor]
        return iter(items)


def lead_at(ts, email, lead_id):
    j = lead_json(email=email, lead_id=lead_id)
    j["created_time"] = ts
    return j


def _lookback_source(tmp_path, pages, days):
    ledger = Ledger(tmp_path / "l.db", clock=lambda: T)
    src = MetaLeadSource(FilteringFakeGraph(pages), page_id="PAGE", ledger=ledger,
                         archive_dir=tmp_path / "raw", clock=lambda: T,
                         tz="America/Toronto", initial_lookback_days=days)
    return src, ledger


def test_initial_lookback_floors_first_fetch(tmp_path):
    # T = 2026-06-12 15:00 UTC; 5-day window cutoff ~2026-06-07 15:00
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [
            lead_at("2026-06-01T12:00:00+0000", "old@x.com", "OLD"),    # outside window
            lead_at("2026-06-11T12:00:00+0000", "new@x.com", "NEW"),    # inside window
        ],
    }
    src, ledger = _lookback_source(tmp_path, pages, days=5)
    stats = src.poll_once()
    assert stats["new"] == 1
    assert ledger.get_status("new@x.com") == LeadStatus.PENDING
    assert ledger.get_status("old@x.com") is None                       # baselined, never enqueued
    cutoff = int(T.timestamp()) - 5 * 86400
    req = [r for r in src.client.requests if r[0] == "F1/leads"][0]
    filt = _json.loads(req[1]["filtering"])
    assert filt == [{"field": "time_created", "operator": "GREATER_THAN", "value": cutoff - 1}]


def test_initial_lookback_locks_window_as_cursor_when_no_in_window_leads(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [lead_at("2026-06-01T12:00:00+0000", "old@x.com", "OLD")],  # all outside
    }
    src, ledger = _lookback_source(tmp_path, pages, days=5)
    src.poll_once()
    cutoff = int(T.timestamp()) - 5 * 86400
    assert ledger.get_cursor("F1") == cutoff                            # floor persisted as cursor
    assert ledger.get_status("old@x.com") is None


def test_no_lookback_fetches_all_history(tmp_path):
    pages = {
        "PAGE/leadgen_forms": [{"id": "F1"}],
        "F1/leads": [lead_at("2024-01-01T12:00:00+0000", "old@x.com", "OLD")],
    }
    src, ledger = _lookback_source(tmp_path, pages, days=0)             # 0 = all history
    stats = src.poll_once()
    assert stats["new"] == 1
    assert ledger.get_status("old@x.com") == LeadStatus.PENDING
    req = [r for r in src.client.requests if r[0] == "F1/leads"][0]
    assert "filtering" not in req[1]
