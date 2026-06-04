# src/leadsubmitter/config.py
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Paths:
    leads_dir: str
    processed_dir: str
    db_path: str
    profile_dir: str


@dataclass
class Pacing:
    active_start_hour: int
    active_end_hour: int
    daily_cap: int
    min_gap_seconds: int
    max_gap_seconds: int
    browser_restart_every: int


@dataclass
class CanaryCfg:
    domain: str
    sender_match: str
    confirm_timeout_seconds: int
    every_n_leads: int
    imap_host: str
    miss_threshold: int = 2                 # consecutive misses before auto-pause (spec §7)
    folders: tuple = ("INBOX", "Junk")      # search Inbox AND Junk to avoid false misses
    imap_user: str = ""
    imap_password: str = ""


@dataclass
class NotifierCfg:
    kind: str                       # "console" | "telegram" | "email"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_to: str = ""


@dataclass
class Config:
    target_url: str
    success_marker: str
    timezone: str
    paths: Paths
    pacing: Pacing
    canary: CanaryCfg
    notifier: NotifierCfg


def load_env_file(path=".env") -> None:
    """Minimal .env loader (no third-party dep): set KEY=VALUE lines into os.environ
    without overriding variables already present in the real environment."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def load_config(path: Path) -> Config:
    data = tomllib.loads(Path(path).read_text())
    p = data["paths"]
    pac = data["pacing"]
    can = data["canary"]
    notif = data.get("notifier", {"kind": "console"})
    return Config(
        target_url=data["target_url"],
        success_marker=data.get("success_marker", "/send?hash="),
        timezone=data.get("timezone", "America/Toronto"),
        paths=Paths(p["leads_dir"], p["processed_dir"], p["db_path"], p["profile_dir"]),
        pacing=Pacing(pac["active_start_hour"], pac["active_end_hour"], pac["daily_cap"],
                      pac["min_gap_seconds"], pac["max_gap_seconds"], pac["browser_restart_every"]),
        canary=CanaryCfg(
            domain=can["domain"], sender_match=can["sender_match"],
            confirm_timeout_seconds=can["confirm_timeout_seconds"],
            every_n_leads=can["every_n_leads"], imap_host=can["imap_host"],
            miss_threshold=can.get("miss_threshold", 2),
            folders=tuple(can.get("folders", ["INBOX", "Junk"])),
            imap_user=os.environ.get("LS_IMAP_USER", ""),
            imap_password=os.environ.get("LS_IMAP_PASSWORD", ""),
        ),
        notifier=NotifierCfg(
            kind=notif.get("kind", "console"),
            telegram_token=os.environ.get("LS_TELEGRAM_TOKEN", ""),
            telegram_chat_id=os.environ.get("LS_TELEGRAM_CHAT_ID", ""),
            smtp_host=notif.get("smtp_host", ""),
            smtp_port=notif.get("smtp_port", 587),
            smtp_user=os.environ.get("LS_SMTP_USER", ""),
            smtp_password=os.environ.get("LS_SMTP_PASSWORD", ""),
            email_to=notif.get("email_to", ""),
        ),
    )
