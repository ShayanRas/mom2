# src/leadsubmitter/metasource.py
"""Meta Graph API lead fetching: pure normalization, thin HTTP client,
poll cycle with per-form cursors, and the strike/alert fetcher loop.
Spec: docs/superpowers/specs/2026-06-12-meta-lead-source-design.md §4."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Iterator, Optional, Tuple

from .models import LeadRecord

TEST_EMAIL = "test@meta.com"
TEST_MARKER = "dummy data"           # Meta's testing tool stamps "<test lead: dummy data for X>"


def _field_map(field_data) -> dict:
    out = {}
    for f in field_data or []:
        name = (f.get("name") or "").strip().lower()
        vals = f.get("values") or []
        out[name] = (str(vals[0]) if vals and vals[0] is not None else "").strip()
    return out


def _pick(fields: dict, exact: str, contains: str) -> str:
    if fields.get(exact):
        return fields[exact]
    for k, v in fields.items():
        if contains in k and v:
            return v
    return ""


def is_test_lead(email: str, fields: dict) -> bool:
    if email.lower() == TEST_EMAIL:
        return True
    return any(TEST_MARKER in v.lower() for v in fields.values())


def classify_lead(lead_json: dict) -> Tuple[str, Optional[LeadRecord]]:
    """('ok', LeadRecord) | ('test', None) | ('bad', None)."""
    fields = _field_map(lead_json.get("field_data"))
    email = _pick(fields, "email", "email")
    if is_test_lead(email, fields):
        return "test", None
    if not email or "@" not in email:
        return "bad", None
    full_name = _pick(fields, "full_name", "name")
    parts = full_name.split()
    lead_id = lead_json.get("id")
    return "ok", LeadRecord(
        first_name=parts[0] if parts else "",
        email=email,
        consent=True,                           # submitting the Meta form IS the opt-in (spec §4.2)
        source_id=str(lead_id) if lead_id else None,
    )


def _parse_created(s) -> int:
    """Graph `created_time` ('2026-06-12T10:00:00+0000' or ISO with colon offset) -> epoch; 0 if unparseable."""
    if not s:
        return 0
    for parse in (datetime.fromisoformat,
                  lambda v: datetime.strptime(v, "%Y-%m-%dT%H:%M:%S%z")):
        try:
            return int(parse(s).timestamp())
        except (ValueError, TypeError):
            continue
    return 0


GRAPH_BASE = "https://graph.facebook.com"
RETRYABLE_GRAPH_CODES = {4, 17, 32, 613}      # Graph API throttling/transient codes
BACKOFF_SECONDS = (2, 4, 8)


class GraphError(Exception):
    def __init__(self, message, code=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status

    @property
    def is_token_error(self) -> bool:
        return self.code == 190                # OAuthException: token expired/revoked

    @property
    def is_retryable(self) -> bool:
        if self.is_token_error:
            return False
        return self.code in RETRYABLE_GRAPH_CODES or (self.http_status or 0) >= 500


class GraphClient:
    """Thin Graph API GET wrapper. `opener` (urllib.request.urlopen-shaped) and
    `sleep` are injectable for tests."""

    def __init__(self, token, api_version="v23.0", opener=None, sleep=time.sleep):
        self.token = token
        self.api_version = api_version
        # The default opener has a HARD timeout: a stalled TCP connection must raise
        # (and count a strike -> threshold alert) rather than hang the fetcher thread
        # forever with zero notification.
        self.opener = opener or (lambda url: urllib.request.urlopen(url, timeout=30))
        self.sleep = sleep

    def get(self, path_or_url: str, params: dict = None) -> dict:
        if path_or_url.startswith("http"):
            url = path_or_url                  # pagination 'next' link: token already embedded
        else:
            q = dict(params or {})
            q["access_token"] = self.token
            url = (f"{GRAPH_BASE}/{self.api_version}/{path_or_url.lstrip('/')}"
                   f"?{urllib.parse.urlencode(q)}")
        last_err = None
        for delay in (0,) + BACKOFF_SECONDS:
            if delay:
                self.sleep(delay)
            try:
                return self._get_once(url)
            except GraphError as e:
                last_err = e
                if not e.is_retryable:
                    raise
        raise last_err

    def _get_once(self, url: str) -> dict:
        try:
            with self.opener(url) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise self._graph_error(e) from e
        except urllib.error.URLError as e:
            raise GraphError(str(e), http_status=599) from e   # network: treat as retryable 5xx

    @staticmethod
    def _graph_error(e) -> "GraphError":
        try:
            err = json.loads(e.read().decode("utf-8")).get("error", {})
            return GraphError(err.get("message", str(e)), code=err.get("code"),
                              http_status=e.code)
        except Exception:
            return GraphError(str(e), http_status=e.code)

    def paginate(self, path: str, params: dict = None) -> "Iterator[dict]":
        page = self.get(path, params)
        while True:
            yield from page.get("data", [])
            nxt = page.get("paging", {}).get("next")
            if not nxt:
                return
            page = self.get(nxt)
