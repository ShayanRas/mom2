# tests/test_config.py
import os
from pathlib import Path
from leadsubmitter.config import load_config

TOML = """
target_url = "https://www.baharehvajed.ca/"
success_marker = "/send?hash="
timezone = "America/Toronto"

[paths]
leads_dir = "data/leads"
processed_dir = "data/processed"
db_path = "data/ledger.sqlite3"
profile_dir = "data/chrome-profile"

[pacing]
daily_cap = 30
min_gap_seconds = 120
max_gap_seconds = 300
browser_restart_every = 10

[canary]
domain = "canary.example.com"
sender_match = "baharehvajed.com"
confirm_timeout_seconds = 600
every_n_leads = 8
imap_host = "imap.example.com"

[notifier]
kind = "console"
"""

def test_load_config_parses_and_reads_env_secrets(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    monkeypatch.setenv("LS_IMAP_USER", "inbox@example.com")
    monkeypatch.setenv("LS_IMAP_PASSWORD", "secret")
    monkeypatch.setenv("LS_TELEGRAM_TOKEN", "tok")
    monkeypatch.setenv("LS_TELEGRAM_CHAT_ID", "123")

    cfg = load_config(cfg_file)

    assert cfg.target_url == "https://www.baharehvajed.ca/"
    assert cfg.success_marker == "/send?hash="
    assert cfg.pacing.daily_cap == 30
    assert cfg.canary.domain == "canary.example.com"
    assert cfg.canary.imap_user == "inbox@example.com"
    assert cfg.canary.imap_password == "secret"
    assert cfg.notifier.telegram_token == "tok"
    assert cfg.notifier.telegram_chat_id == "123"

def test_missing_secret_is_empty_string(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert cfg.canary.imap_password == ""

def test_load_env_file_sets_missing_vars(tmp_path, monkeypatch):
    from leadsubmitter.config import load_env_file
    monkeypatch.delenv("LS_TEST_SECRET", raising=False)
    monkeypatch.delenv("LS_OTHER", raising=False)
    env = tmp_path / ".env"
    env.write_text('LS_TEST_SECRET="hunter2"\n# a comment\n\nLS_OTHER=plain\n')
    load_env_file(env)
    assert os.environ["LS_TEST_SECRET"] == "hunter2"
    assert os.environ["LS_OTHER"] == "plain"

def test_load_env_file_does_not_override_real_env(tmp_path, monkeypatch):
    from leadsubmitter.config import load_env_file
    monkeypatch.setenv("LS_TEST_SECRET2", "real")
    env = tmp_path / ".env"
    env.write_text("LS_TEST_SECRET2=fromfile\n")
    load_env_file(env)
    assert os.environ["LS_TEST_SECRET2"] == "real"

META_TOML = TOML + """
[meta]
page_id = "123456789"
poll_seconds = 30
"""

def test_meta_section_parsed_with_defaults_and_env_token(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(META_TOML)
    monkeypatch.setenv("META_ACCESS_TOKEN", "tok-123")
    cfg = load_config(cfg_file)
    assert cfg.meta.page_id == "123456789"
    assert cfg.meta.poll_seconds == 30
    assert cfg.meta.api_version == "v23.0"            # default
    assert cfg.meta.failure_alert_threshold == 5      # default
    assert cfg.meta.access_token == "tok-123"

def test_meta_section_absent_means_none(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert cfg.meta is None

def test_pacing_has_no_active_hours(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(TOML)
    cfg = load_config(cfg_file)
    assert not hasattr(cfg.pacing, "active_start_hour")
    assert cfg.paths.meta_raw_dir == "data/meta_raw"  # default when key absent
