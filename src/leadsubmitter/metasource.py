# src/leadsubmitter/metasource.py
"""Meta Graph API lead fetching: pure normalization, thin HTTP client,
poll cycle with per-form cursors, and the strike/alert fetcher loop.
Spec: docs/superpowers/specs/2026-06-12-meta-lead-source-design.md §4."""
import json
from datetime import datetime
from typing import Optional, Tuple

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
