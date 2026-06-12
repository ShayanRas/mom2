# src/leadsubmitter/reconcile.py
"""Manual reconcile: dedupe a lead-sheet snapshot (OneDrive export) against the
ledger and enqueue whatever is missing (spec §6). The operator downloads the
sheet themselves — no OneDrive auth lives in this system."""
import csv
import json
from pathlib import Path
from typing import Iterator, Optional, Tuple

from .models import LeadRecord, LeadStatus
from .metasource import TEST_EMAIL, TEST_MARKER


def parse_sheet(path) -> Iterator[dict]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from _rows_from_csv(path)
    elif suffix == ".xlsx":
        yield from _rows_from_xlsx(path)
    else:
        raise ValueError(f"unsupported sheet type: {path.name} (use .csv or .xlsx)")


def _rows_from_csv(path: Path) -> Iterator[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            yield {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}


def _rows_from_xlsx(path: Path) -> Iterator[dict]:
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True)
    try:
        rows = wb.active.iter_rows(values_only=True)
        header = [str(h).strip().lower() if h is not None else "" for h in next(rows)]
        for r in rows:
            yield dict(zip(header, ["" if v is None else str(v).strip() for v in r]))
    finally:
        wb.close()


def row_to_lead(row: dict) -> Tuple[str, Optional[LeadRecord]]:
    """('ok', LeadRecord) | ('test', None) | ('bad', None) for one sheet row."""
    email = (row.get("email") or "").strip()
    full_name = (row.get("full_name") or "").strip()
    if email.lower() == TEST_EMAIL or TEST_MARKER in f"{email} {full_name}".lower():
        return "test", None
    if not email or "@" not in email:
        return "bad", None
    sid = (row.get("id") or "").strip()
    if sid.startswith("l:"):
        sid = sid[2:]
    parts = full_name.split()
    return "ok", LeadRecord(first_name=parts[0] if parts else "", email=email,
                            consent=True, source_id=sid or None)


def reconcile(ledger, rows, dry_run: bool = False) -> dict:
    report = {"rows": 0, "new_enqueued": 0, "already_known": 0,
              "test_skipped": 0, "bad_rows": 0}
    seen = set()        # in-sheet duplicate emails: dry-run must match the real run
    for row in rows:
        report["rows"] += 1
        kind, rec = row_to_lead(row)
        if kind == "test":
            report["test_skipped"] += 1
            continue
        if kind == "bad":
            report["bad_rows"] += 1
            continue
        if dry_run:
            known = rec.email_norm in seen or ledger.get_status(rec.email_norm) is not None
            seen.add(rec.email_norm)
            report["already_known" if known else "new_enqueued"] += 1
        else:
            status = ledger.add_lead(rec)
            report["new_enqueued" if status == LeadStatus.PENDING else "already_known"] += 1
    if not dry_run:
        ledger.record_event("reconcile", json.dumps(report))
    return report
