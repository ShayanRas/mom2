# tests/test_leadsource.py
from pathlib import Path
from leadsubmitter.leadsource import FileLeadSource

def test_reads_csv_and_jsonl_and_normalizes(tmp_path):
    leads_dir = tmp_path / "leads"
    processed = tmp_path / "processed"
    leads_dir.mkdir()
    (leads_dir / "a.csv").write_text(
        "first_name,email,consent\nAda,Ada@Example.com,true\nBob,bob@x.com,false\n"
    )
    (leads_dir / "b.jsonl").write_text(
        '{"first_name": "Cy", "email": "cy@x.com", "consent": true, "source_id": "meta-9"}\n'
    )
    src = FileLeadSource(leads_dir, processed)

    leads = list(src.fetch())

    emails = sorted(l.email_norm for l in leads)
    assert emails == ["ada@example.com", "bob@x.com", "cy@x.com"]
    cy = next(l for l in leads if l.email_norm == "cy@x.com")
    assert cy.source_id == "meta-9" and cy.consent is True
    bob = next(l for l in leads if l.email_norm == "bob@x.com")
    assert bob.consent is False

def test_consumed_files_move_to_processed(tmp_path):
    leads_dir = tmp_path / "leads"; processed = tmp_path / "processed"
    leads_dir.mkdir()
    (leads_dir / "a.csv").write_text("first_name,email,consent\nAda,a@b.com,true\n")
    src = FileLeadSource(leads_dir, processed)

    list(src.fetch())

    assert not (leads_dir / "a.csv").exists()
    assert (processed / "a.csv").exists()
