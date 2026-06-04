from dataclasses import dataclass
from enum import Enum
from typing import Optional


class LeadStatus(str, Enum):
    PENDING = "pending"
    ATTEMPTING = "attempting"
    SUBMITTED = "submitted"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"
    SKIPPED_NO_CONSENT = "skipped_no_consent"
    DUPLICATE = "duplicate"


class Outcome(str, Enum):
    FORM_ACCEPTED = "form_accepted"   # page-observed success (302 -> /send?hash=)
    REJECTED = "rejected"             # submitted but no success signal
    V2_CHALLENGE = "v2_challenge"     # unexpected visible challenge appeared
    ERROR = "error"                   # exception / timeout during submit


class CanaryStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    MISSED = "missed"


@dataclass
class LeadRecord:
    first_name: str
    email: str
    consent: bool
    source_id: Optional[str] = None

    @property
    def email_norm(self) -> str:
        return self.email.strip().lower()


@dataclass
class SubmitResult:
    outcome: Outcome
    final_url: Optional[str] = None
    detail: str = ""
