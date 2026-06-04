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
active_start_hour = 9
active_end_hour = 21
daily_cap = 30
min_gap_seconds = 120
max_gap_seconds = 900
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
