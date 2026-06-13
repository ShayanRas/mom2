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
from pathlib import Path
from typing import Iterator, Optional, Tuple
from zoneinfo import ZoneInfo

from .models import LeadRecord, LeadStatus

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


def resolve_page_token(client, page_id):
    """Reading leads requires a PAGE access token. The operator configures a System User
    token (the natural, non-expiring credential); we exchange it for the Page token via
    /{page_id}?fields=access_token. A Page token derived from a System User token also never
    expires. If the exchange fails — the configured token is ALREADY a Page token, or lacks
    permission to read it — fall back to using it as-is.

    Resolved once at fetcher startup (not retried until restart): a transient failure here
    falls back to the configured token, which then 190s on the first poll and trips the
    FetcherLoop's loud token alert — surfaced, not silent."""
    try:
        data = client.get(page_id, {"fields": "access_token"})
        return data.get("access_token") or client.token
    except GraphError:
        return client.token


class MetaLeadSource:
    """One poll cycle over all leadgen forms of a Page (spec §4.2)."""

    def __init__(self, client, page_id, ledger, archive_dir, clock, tz,
                 initial_lookback_days=0):
        self.client = client
        self.page_id = page_id
        self.ledger = ledger
        self.archive_dir = Path(archive_dir)
        self.clock = clock
        self.tz = ZoneInfo(tz)
        self.initial_lookback_days = initial_lookback_days

    def poll_once(self) -> dict:
        stats = {"forms": 0, "new": 0, "duplicate": 0, "test": 0, "bad": 0}
        for form in self.client.paginate(f"{self.page_id}/leadgen_forms",
                                         {"fields": "id,name,status"}):
            stats["forms"] += 1
            self._poll_form(form["id"], stats)
        return stats

    def _poll_form(self, form_id: str, stats: dict):
        cursor = self.ledger.get_cursor(form_id)
        # On FIRST sight of a form (no cursor) with a lookback window configured, floor the
        # fetch at now - N days rather than pulling all history — otherwise the service would
        # backfill years of old leads into the funnel. The floor is persisted as the cursor
        # (below) so the window sticks even across a DB wipe / restart.
        if cursor is None and self.initial_lookback_days > 0:
            floor = int(self.clock().timestamp()) - self.initial_lookback_days * 86400
        else:
            floor = cursor
        params = {"fields": "id,created_time,field_data"}
        if floor is not None:
            # 1 s overlap: GREATER_THAN on the exact max could skip a same-second lead
            # that arrived after our fetch; the ledger dedupe absorbs the re-fetch.
            params["filtering"] = json.dumps(
                [{"field": "time_created", "operator": "GREATER_THAN", "value": floor - 1}])
        max_epoch = floor or 0
        for lead in self.client.paginate(f"{form_id}/leads", params):
            epoch = _parse_created(lead.get("created_time"))
            max_epoch = max(max_epoch, epoch)
            # The 1 s overlap window re-fetches boundary-second leads every cycle until a
            # newer lead arrives. Side effects (archive, events, stats) must fire only on
            # FIRST sight, or an idle form spams ~1,440 duplicate lines/events per day.
            first_sight = floor is None or epoch > floor
            kind, rec = classify_lead(lead)
            if kind == "ok":
                status = self.ledger.add_lead(rec)          # idempotent: safe on re-fetch
                if status == LeadStatus.PENDING:
                    stats["new"] += 1
                    self._archive(lead)
                elif first_sight:
                    stats["duplicate"] += 1
                    self._archive(lead)   # new leadgen event, known email — keep the audit trail (spec §4.2.7)
            elif first_sight:
                stats[kind] += 1
                if kind == "test":
                    self.ledger.record_event("meta_test_skipped", str(lead.get("id") or ""))
                else:
                    self.ledger.record_event("meta_bad_lead", json.dumps(lead)[:500])
                self._archive(lead)
        # cursor advances only AFTER the page's leads are added + archived (spec §4.2.8)
        if max_epoch and max_epoch != (cursor or 0):
            self.ledger.set_cursor(form_id, max_epoch)

    def _archive(self, lead_json: dict):
        day = self.clock().astimezone(self.tz).date().isoformat()
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        with open(self.archive_dir / f"{day}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(lead_json, ensure_ascii=False) + "\n")


class FetcherLoop:
    """Wraps MetaLeadSource.poll_once with strike counting and alert-once semantics
    (spec §4.3). Runs on the fetcher thread; must never let an exception escape."""

    def __init__(self, source, ledger, notifier, failure_alert_threshold=5, poll_seconds=60):
        self.source = source
        self.ledger = ledger
        self.notifier = notifier
        self.threshold = failure_alert_threshold
        self.poll_seconds = poll_seconds
        self.strikes = 0
        self.alerted = False

    def tick(self):
        try:
            self.source.poll_once()
        except Exception as e:
            self.strikes += 1
            try:
                self.ledger.record_event("meta_fetch_error", repr(e)[:500])
            except Exception:
                pass                                # event logging must not kill the loop
            token_dead = isinstance(e, GraphError) and e.is_token_error
            if not self.alerted and (token_dead or self.strikes >= self.threshold):
                self.alerted = True
                if token_dead:
                    self.notifier.alert(
                        "Meta token expired/revoked (Graph error 190) — regenerate the "
                        "System User token and update META_ACCESS_TOKEN in .env.")
                else:
                    self.notifier.alert(
                        f"Meta fetch failing for {self.strikes} consecutive cycles "
                        f"(~{self.strikes * self.poll_seconds // 60} min dark): {e!r}")
            return
        if self.alerted:
            self.notifier.alert("Meta fetch recovered — lead polling is healthy again.")
        self.strikes = 0
        self.alerted = False
