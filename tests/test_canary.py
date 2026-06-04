# tests/test_canary.py
import random
from leadsubmitter.canary import generate_probe_email, Canary
from leadsubmitter.models import Outcome, SubmitResult


def test_probe_email_is_plain_and_unique():
    rng = random.Random(1)
    a = generate_probe_email("canary.example.com", rng)
    b = generate_probe_email("canary.example.com", rng)
    assert a.endswith("@canary.example.com")
    assert "+" not in a                      # NEVER plus-addressing (spec §0)
    assert a != b


class FakeSubmitter:
    def __init__(self, outcome): self.calls = []; self.outcome = outcome
    def submit_raw(self, first_name, email):
        self.calls.append((first_name, email))
        return SubmitResult(outcome=self.outcome, final_url="https://x/send?hash=1")


class FakeInbox:
    def __init__(self, deliver_to=None): self.deliver_to = deliver_to or set()
    def has_message_for(self, address, sender_match): return address in self.deliver_to


def test_send_probe_records_pending(tmp_path):
    from leadsubmitter.ledger import Ledger
    L = Ledger(tmp_path / "l.db")
    sub = FakeSubmitter(Outcome.FORM_ACCEPTED)
    canary = Canary(cfg_domain="canary.example.com", sender_match="x.com",
                    submitter=sub, inbox=FakeInbox(), ledger=L, rng=random.Random(2))
    probe = canary.send_probe()
    assert probe.endswith("@canary.example.com")
    assert len(L.pending_canaries()) == 1
    assert sub.calls and sub.calls[0][1] == probe


def test_poll_confirms_when_email_arrives(tmp_path):
    from leadsubmitter.ledger import Ledger
    from leadsubmitter.models import CanaryStatus
    L = Ledger(tmp_path / "l.db")
    inbox = FakeInbox()
    canary = Canary("canary.example.com", "x.com", FakeSubmitter(Outcome.FORM_ACCEPTED),
                    inbox, L, random.Random(3))
    probe = canary.send_probe()
    cid = L.pending_canaries()[0]["id"]
    assert canary.poll_once() == []                      # not delivered yet
    inbox.deliver_to.add(probe)
    confirmed = canary.poll_once()                       # now delivered
    assert confirmed == [probe]
    assert L.get_canary_status(cid) == CanaryStatus.CONFIRMED
