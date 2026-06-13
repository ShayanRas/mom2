# src/leadsubmitter/config.py
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class Paths:
    leads_dir: str
    processed_dir: str
    db_path: str
    profile_dir: str
    meta_raw_dir: str = "data/meta_raw"


@dataclass
class Pacing:
    daily_cap: int
    min_gap_seconds: int
    max_gap_seconds: int
    browser_restart_every: int
    max_attempts: int = 3           # total submit tries per lead before -> needs_review


@dataclass
class MetaCfg:
    page_id: str
    api_version: str = "v23.0"
    poll_seconds: int = 60
    failure_alert_threshold: int = 5
    access_token: str = ""
    initial_lookback_days: int = 0          # first sight of a form: only pull leads newer than
                                            # now - N days (0 = all history)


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
    enabled: bool = True                    # False = no IMAP poll, no canary probes (bring-up)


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
    meta: Optional["MetaCfg"] = None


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
    meta = None
    if "meta" in data:
        m = data["meta"]
        meta = MetaCfg(
            page_id=str(m["page_id"]),
            api_version=m.get("api_version", "v23.0"),
            poll_seconds=int(m.get("poll_seconds", 60)),
            failure_alert_threshold=int(m.get("failure_alert_threshold", 5)),
            access_token=os.environ.get("META_ACCESS_TOKEN", ""),
            initial_lookback_days=int(m.get("initial_lookback_days", 0)),
        )
    return Config(
        target_url=data["target_url"],
        success_marker=data.get("success_marker", "/send?hash="),
        timezone=data.get("timezone", "America/Toronto"),
        paths=Paths(p["leads_dir"], p["processed_dir"], p["db_path"], p["profile_dir"],
                    meta_raw_dir=p.get("meta_raw_dir", "data/meta_raw")),
        pacing=Pacing(pac["daily_cap"], pac["min_gap_seconds"], pac["max_gap_seconds"],
                      pac["browser_restart_every"], max_attempts=pac.get("max_attempts", 3)),
        canary=CanaryCfg(
            domain=can["domain"], sender_match=can["sender_match"],
            confirm_timeout_seconds=can["confirm_timeout_seconds"],
            every_n_leads=can["every_n_leads"], imap_host=can["imap_host"],
            miss_threshold=can.get("miss_threshold", 2),
            folders=tuple(can.get("folders", ["INBOX", "Junk"])),
            imap_user=os.environ.get("LS_IMAP_USER", ""),
            imap_password=os.environ.get("LS_IMAP_PASSWORD", ""),
            enabled=bool(can.get("enabled", True)),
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
        meta=meta,
    )
