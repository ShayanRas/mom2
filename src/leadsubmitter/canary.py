# src/leadsubmitter/canary.py
import imaplib
import random
from typing import List, Protocol


def generate_probe_email(domain: str, rng: random.Random) -> str:
    """Plain, unique local-part on a catch-all domain. NEVER plus-addressing (spec §0)."""
    token = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
    return f"canary-{token}@{domain}"


class InboxReader(Protocol):
    def has_message_for(self, address: str, sender_match: str) -> bool: ...


class ImapInboxReader:
    """Reads a catch-all destination mailbox over IMAP and checks for a funnel email to `address`.

    Searches multiple folders (Inbox AND Junk) so a spam-foldered confirmation still counts as a
    PASS — otherwise the canary would false-pause the pipeline (spec §7 / review I2).
    """

    def __init__(self, host: str, user: str, password: str, folders=("INBOX", "Junk")):
        self.host, self.user, self.password = host, user, password
        self.folders = folders

    def has_message_for(self, address: str, sender_match: str) -> bool:
        conn = imaplib.IMAP4_SSL(self.host)
        try:
            conn.login(self.user, self.password)
            for folder in self.folders:
                typ, _ = conn.select(folder)
                if typ != "OK":
                    continue                      # folder may not exist on this provider
                typ, data = conn.search(None, "TO", f'"{address}"', "FROM", f'"{sender_match}"')
                if typ == "OK" and data and data[0].split():
                    return True
            return False
        finally:
            try:
                conn.logout()
            except Exception:
                pass


class Canary:
    def __init__(self, cfg_domain, sender_match, submitter, inbox, ledger, rng):
        self.domain = cfg_domain
        self.sender_match = sender_match
        self.submitter = submitter
        self.inbox = inbox
        self.ledger = ledger
        self.rng = rng

    def send_probe(self) -> str:
        probe = generate_probe_email(self.domain, self.rng)
        self.ledger.add_canary_run(probe)
        self.submitter.submit_raw("Canary Probe", probe)
        self.ledger.record_event("canary_sent", probe)
        return probe

    def poll_once(self) -> List[str]:
        """Confirm any pending canaries whose funnel email has now arrived."""
        confirmed = []
        for run in self.ledger.pending_canaries():
            if self.inbox.has_message_for(run["probe_email"], self.sender_match):
                self.ledger.confirm_canary(run["probe_email"])
                confirmed.append(run["probe_email"])
        return confirmed
