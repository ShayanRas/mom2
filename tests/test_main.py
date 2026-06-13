# tests/test_main.py
import csv
from pathlib import Path
from leadsubmitter.__main__ import main
from leadsubmitter.ledger import Ledger
from leadsubmitter.models import LeadStatus

CONFIG = """
target_url = "https://example.com/"
timezone = "America/Toronto"
[paths]
leads_dir = "{d}/leads"
processed_dir = "{d}/processed"
db_path = "{d}/ledger.sqlite3"
profile_dir = "{d}/profile"
[pacing]
daily_cap = 30
min_gap_seconds = 120
max_gap_seconds = 300
browser_restart_every = 10
[canary]
domain = "c.example.com"
sender_match = "example.com"
confirm_timeout_seconds = 600
every_n_leads = 8
imap_host = "imap.example.com"
"""


def write_config(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.format(d=tmp_path.as_posix()))
    return cfg


def test_reconcile_subcommand_end_to_end(tmp_path, capsys):
    cfg = write_config(tmp_path)
    sheet = tmp_path / "s.csv"
    with open(sheet, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "email", "full_name"])
        w.writerow(["l:1", "new@x.com", "New Person"])
    rc = main(["reconcile", str(sheet), str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "new_enqueued=1" in out
    L = Ledger(tmp_path / "ledger.sqlite3")
    assert L.get_status("new@x.com") == LeadStatus.PENDING


def test_reconcile_dry_run_writes_nothing(tmp_path, capsys):
    cfg = write_config(tmp_path)
    sheet = tmp_path / "s.csv"
    with open(sheet, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "email", "full_name"])
        w.writerow(["l:1", "new@x.com", "New Person"])
    rc = main(["reconcile", str(sheet), str(cfg), "--dry-run"])
    assert rc == 0
    L = Ledger(tmp_path / "ledger.sqlite3")
    assert L.get_status("new@x.com") is None


def test_reconcile_without_file_prints_usage(capsys):
    rc = main(["reconcile"])
    assert rc == 2
    assert "usage" in capsys.readouterr().out.lower()


def test_reconcile_missing_sheet_file_friendly_error(tmp_path, capsys):
    cfg = write_config(tmp_path)
    rc = main(["reconcile", str(tmp_path / "nope.csv"), str(cfg)])
    assert rc == 2
    out = capsys.readouterr().out
    assert "not found" in out.lower()
    assert "Traceback" not in out


def test_reconcile_unsupported_extension_friendly_error(tmp_path, capsys):
    cfg = write_config(tmp_path)
    sheet = tmp_path / "s.txt"
    sheet.write_text("id,email,full_name\n")
    rc = main(["reconcile", str(sheet), str(cfg)])
    assert rc == 2
    out = capsys.readouterr().out
    assert ".csv or .xlsx" in out
    assert "Traceback" not in out


def test_resume_does_not_build_meta_fetcher(tmp_path, monkeypatch):
    # --resume / --probe are recovery levers; they must NOT trigger the fetcher's live
    # page-token network call. Monkeypatch _build_fetcher to explode if reached.
    import leadsubmitter.__main__ as m
    cfg = write_config(tmp_path)
    def boom(*a, **k):
        raise AssertionError("_build_fetcher must not run on --resume")
    monkeypatch.setattr(m, "_build_fetcher", boom)
    rc = m.main(["--resume", str(cfg)])
    assert rc == 0


def test_status_once_prints_dashboard(tmp_path, capsys):
    cfg = write_config(tmp_path)
    # seed the ledger the config points at
    from leadsubmitter.ledger import Ledger
    from leadsubmitter.models import LeadRecord
    L = Ledger(tmp_path / "ledger.sqlite3", tz="America/Toronto")
    L.add_lead(LeadRecord("A", "a@x.com", True))
    rc = main(["status", "--once", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "LEAD SUBMITTER STATUS" in out
    assert "In queue (pending) : 1" in out


def test_status_once_on_empty_ledger_is_stopped(tmp_path, capsys):
    cfg = write_config(tmp_path)
    rc = main(["status", "--once", str(cfg)])
    assert rc == 0
    assert "STOPPED" in capsys.readouterr().out
