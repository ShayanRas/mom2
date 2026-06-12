# tests/test_reconcile.py
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadRecord, LeadStatus
from leadsubmitter.reconcile import parse_sheet, row_to_lead, reconcile

HEADER = ["id", "created_time", "ad_id", "ad_name", "form_id", "email",
          "full_name", "phone_number", "lead_status"]
ROWS = [
    ["l:111", "2026-04-27T09:37:46-05:00", "", "", "f:5823", "test@meta.com",
     "<test lead: dummy data for full_name>", "p:000", "confirmed"],
    ["l:222", "2026-04-28T15:08:04-05:00", "ag:1", "Ad", "f:5823", "haleh@x.com",
     "Haleh", "p:416", "CREATED"],
    ["l:333", "2026-05-03T10:28:26-05:00", "ag:2", "Ad", "f:5823", "shery@x.com",
     "Shery Aghdasi", "p:437", "CREATED"],
    ["l:444", "2026-05-03T10:28:26-05:00", "ag:2", "Ad", "f:5823", "",
     "No Email", "", "CREATED"],
]


def make_csv(path):
    import csv
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(ROWS)


def make_xlsx(path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(HEADER)
    for r in ROWS:
        ws.append(r)
    wb.save(path)


def test_row_to_lead_strips_l_prefix_and_splits_name():
    kind, rec = row_to_lead({"id": "l:333", "email": "shery@x.com",
                             "full_name": "Shery Aghdasi"})
    assert kind == "ok"
    assert rec.source_id == "333" and rec.first_name == "Shery" and rec.consent is True


def test_row_to_lead_classifies_test_and_bad():
    assert row_to_lead({"id": "l:1", "email": "test@meta.com", "full_name": "X"})[0] == "test"
    assert row_to_lead({"id": "l:1", "email": "x",
                        "full_name": "<test lead: dummy data for full_name>"})[0] == "test"
    assert row_to_lead({"id": "l:1", "email": "", "full_name": "X"})[0] == "bad"
    assert row_to_lead({"id": "l:1", "email": "not-an-email", "full_name": "X"})[0] == "bad"


def test_parse_sheet_csv_and_xlsx_agree(tmp_path):
    make_csv(tmp_path / "s.csv")
    make_xlsx(tmp_path / "s.xlsx")
    rows_csv = list(parse_sheet(tmp_path / "s.csv"))
    rows_xlsx = list(parse_sheet(tmp_path / "s.xlsx"))
    assert len(rows_csv) == len(rows_xlsx) == 4
    assert rows_csv[1]["email"] == rows_xlsx[1]["email"] == "haleh@x.com"


def test_reconcile_enqueues_only_missing(tmp_path):
    make_csv(tmp_path / "s.csv")
    L = Ledger(tmp_path / "l.db")
    L.add_lead(LeadRecord("Haleh", "haleh@x.com", True))         # already known
    report = reconcile(L, parse_sheet(tmp_path / "s.csv"))
    assert report == {"rows": 4, "new_enqueued": 1, "already_known": 1,
                      "test_skipped": 1, "bad_rows": 1}
    assert L.get_status("shery@x.com") == LeadStatus.PENDING
    events = L.db.execute("SELECT kind FROM events WHERE kind='reconcile'").fetchall()
    assert len(events) == 1


def test_reconcile_dry_run_writes_nothing(tmp_path):
    make_csv(tmp_path / "s.csv")
    L = Ledger(tmp_path / "l.db")
    report = reconcile(L, parse_sheet(tmp_path / "s.csv"), dry_run=True)
    assert report["new_enqueued"] == 2
    assert L.get_status("shery@x.com") is None                   # nothing written
    assert L.db.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] == 0
