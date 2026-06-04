import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config, load_env_file
from .ledger import Ledger
from .leadsource import FileLeadSource
from .submitter import PatchrightSubmitter
from .canary import Canary, ImapInboxReader
from .notifier import make_notifier
from .service import Service


def _build(cfg):
    def clock():
        return datetime.now(timezone.utc)
    rng = random.Random()
    ledger = Ledger(cfg.paths.db_path, clock=clock, tz=cfg.timezone)
    leadsource = FileLeadSource(cfg.paths.leads_dir, cfg.paths.processed_dir)
    submitter = PatchrightSubmitter(cfg, rng)
    notifier = make_notifier(cfg.notifier)
    inbox = ImapInboxReader(cfg.canary.imap_host, cfg.canary.imap_user,
                            cfg.canary.imap_password, folders=cfg.canary.folders)
    canary = Canary(cfg.canary.domain, cfg.canary.sender_match, submitter, inbox, ledger, rng)
    service = Service(cfg, ledger, leadsource, submitter, canary, notifier, clock, rng)
    return service, submitter, canary, cfg


def run_probe(cfg, canary, poll_every=30) -> int:
    """Rung-1 go-live gate: one probe, wait for IMAP confirmation, return 0 (pass) / 1 (fail)."""
    probe = canary.send_probe()
    print(f"[probe] sent {probe}; waiting up to {cfg.canary.confirm_timeout_seconds}s ...")
    deadline = time.time() + cfg.canary.confirm_timeout_seconds
    while time.time() < deadline:
        if canary.poll_once():
            print(f"[probe] GO-LIVE GATE PASSED — {probe} landed in the funnel.")
            return 0
        time.sleep(poll_every)
    print(f"[probe] GO-LIVE GATE FAILED — {probe} never arrived. Do NOT submit real leads; "
          f"investigate or climb the trust ladder (spec §3.5).")
    return 1


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    probe_mode = "--probe" in argv
    resume_mode = "--resume" in argv
    argv = [a for a in argv if a not in ("--probe", "--resume")]
    config_path = argv[0] if argv else "config.toml"
    load_env_file()                      # load .env secrets BEFORE reading config
    cfg = load_config(Path(config_path))

    service, submitter, canary, cfg = _build(cfg)
    try:
        if resume_mode:
            service.ledger.set_paused(False, "manual resume")
            print("[resume] pause cleared — real submissions will resume on the next tick.")
            return 0
        if probe_mode:
            return run_probe(cfg, canary)
        service.run_forever()
    finally:
        submitter.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
