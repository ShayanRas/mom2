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
    # NB: the Meta fetcher is built LATER, only on the run path — it makes a live Graph API
    # call (page-token exchange), which must not gate --probe / --resume.
    return service, submitter, canary, cfg


def _build_fetcher(cfg, notifier, clock):
    """The fetcher thread gets its OWN Ledger connection (sqlite + threads)."""
    if cfg.meta is None:
        return None
    if not cfg.meta.access_token:
        print("[warn] [meta] configured but META_ACCESS_TOKEN missing — Meta fetching DISABLED.")
        return None
    from .metasource import GraphClient, MetaLeadSource, FetcherLoop, resolve_page_token
    fetch_ledger = Ledger(cfg.paths.db_path, clock=clock, tz=cfg.timezone)
    # Reading leads needs a PAGE token; exchange the configured System User token for one
    # (non-expiring). resolve_page_token falls back to the token as-is if it's already a Page token.
    page_token = resolve_page_token(
        GraphClient(cfg.meta.access_token, cfg.meta.api_version), cfg.meta.page_id)
    client = GraphClient(page_token, cfg.meta.api_version)
    source = MetaLeadSource(client, cfg.meta.page_id, fetch_ledger,
                            cfg.paths.meta_raw_dir, clock, cfg.timezone,
                            initial_lookback_days=cfg.meta.initial_lookback_days)
    return FetcherLoop(source, fetch_ledger, notifier,
                       failure_alert_threshold=cfg.meta.failure_alert_threshold,
                       poll_seconds=cfg.meta.poll_seconds)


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


def run_reconcile(args) -> int:
    from .reconcile import parse_sheet, reconcile
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if not args:
        print("usage: python -m leadsubmitter reconcile <file.xlsx|file.csv> "
              "[config.toml] [--dry-run]")
        return 2
    sheet = Path(args[0])
    # Guard up front: parse_sheet is a generator, so a missing file / bad extension
    # would otherwise surface as a raw traceback when reconcile() first iterates it.
    if not sheet.exists():
        print(f"[reconcile] sheet not found: {sheet}")
        return 2
    if sheet.suffix.lower() not in (".csv", ".xlsx"):
        print(f"[reconcile] unsupported sheet type: {sheet.name} (use .csv or .xlsx)")
        return 2
    config_path = args[1] if len(args) > 1 else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    ledger = Ledger(cfg.paths.db_path, tz=cfg.timezone)
    report = reconcile(ledger, parse_sheet(sheet), dry_run=dry)
    label = " (dry-run)" if dry else ""
    print(f"[reconcile]{label} " + " ".join(f"{k}={v}" for k, v in report.items()))
    return 0


def run_status(args) -> int:
    import os
    import time as _time
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from .status import (collect_status, render_status, resolve_targets, requeue_targets)
    once = "--once" in args
    watch = "--watch" in args
    args = [a for a in args if a not in ("--once", "--watch")]
    config_path = args[0] if args else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    ledger = Ledger(cfg.paths.db_path, tz=cfg.timezone)
    tz = ZoneInfo(cfg.timezone)

    def snapshot(offset=0, interactive=False):
        now = datetime.now(timezone.utc)
        s = collect_status(ledger, now, recent_offset=offset)
        local = now.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
        return render_status(s, local, tz=tz, interactive=interactive), s

    # --once: one snapshot
    if once:
        text, _ = snapshot()
        print(text)
        return 0

    # --watch: passive auto-refresh (Bahareh's desktop shortcut)
    if watch:
        while True:
            text, _ = snapshot()
            os.system("cls" if os.name == "nt" else "clear")
            print(text)
            _time.sleep(10)

    # default: interactive control panel
    offset = 0
    while True:
        text, s = snapshot(offset=offset, interactive=True)
        os.system("cls" if os.name == "nt" else "clear")
        print(text)
        try:
            cmd = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        low = cmd.lower()
        if low in ("x", "q", "quit", "exit"):
            return 0
        if low == "m":
            offset += 15
            if offset >= s["total_leads"]:
                offset = 0
            continue
        if low == "r":
            _interactive_resubmit(ledger, resolve_targets, requeue_targets)
            continue
        # Enter / anything else -> refresh
        continue


def _interactive_resubmit(ledger, resolve_targets, requeue_targets):
    # Whole body guarded: any input() (incl. the "(enter to continue)" prompts) hitting
    # EOF/Ctrl-C just returns to the panel instead of escaping as an uncaught traceback.
    try:
        print("  Re-submit which?")
        print("    - emails:   space-separated   (e.g. a@x.com b@y.com)")
        print("    - last N:   e.g.  last 5")
        print("    - a status: e.g.  status needs_review")
        print("    - blank to cancel")
        spec = input("  > ").strip()
        if not spec:
            return
        r = resolve_targets(ledger, spec)
        if r["error"]:
            print("  ! " + r["error"]); input("  (enter to continue) "); return
        if r["unknown"]:
            print("  ! not found (skipped): " + ", ".join(r["unknown"]))
        if not r["emails"]:
            print("  nothing to re-submit."); input("  (enter to continue) "); return
        print(f"  These {len(r['emails'])} lead(s) will be re-queued:")
        print("    " + ", ".join(r["emails"][:20]) + (" ..." if len(r["emails"]) > 20 else ""))
        confirm = input("  Type 'yes' to confirm: ").strip().lower()
        if confirm != "yes":
            print("  cancelled."); input("  (enter to continue) "); return
        n = requeue_targets(ledger, r["emails"])
        print(f"  Re-queued {n} lead(s). The service will re-submit them shortly.")
        input("  (enter to continue) ")
    except (EOFError, KeyboardInterrupt):
        return


def run_selftest(args) -> int:
    """Install-time check: confirm the Meta token resolves to a Page token and one poll
    works — WITHOUT submitting anything. Prints PASS/FAIL with a clear reason."""
    config_path = args[0] if args else "config.toml"
    load_env_file()
    cfg = load_config(Path(config_path))
    if cfg.meta is None or not cfg.meta.access_token:
        print("[selftest] FAIL - [meta] not configured or META_ACCESS_TOKEN missing in .env")
        return 1
    from .metasource import GraphClient, resolve_page_token
    try:
        page_token = resolve_page_token(
            GraphClient(cfg.meta.access_token, cfg.meta.api_version), cfg.meta.page_id)
        forms = list(GraphClient(page_token, cfg.meta.api_version)
                     .paginate(f"{cfg.meta.page_id}/leadgen_forms", {"fields": "id"}))
        print(f"[selftest] PASS - Meta token OK, {len(forms)} lead form(s) reachable.")
        return 0
    except Exception as e:                                # noqa: BLE001
        print(f"[selftest] FAIL - Meta check errored: {e!r}")
        return 1


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    if argv and argv[0] == "reconcile":
        return run_reconcile(argv[1:])
    if argv and argv[0] == "status":
        return run_status(argv[1:])
    if argv and argv[0] == "selftest":
        return run_selftest(argv[1:])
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
        # Build the Meta fetcher only here (its page-token exchange hits the network).
        fetcher_loop = _build_fetcher(cfg, service.notifier, service.clock)
        service.run_forever(fetcher_loop=fetcher_loop)
    finally:
        try:
            # No-op after the submitter thread's finalizer ran. If the 120 s join timed
            # out mid-submit, this cross-thread close would raise (Playwright sync API
            # is thread-bound) — swallow it; the process is exiting anyway.
            submitter.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
