"""What happens to a job after a failure (H2 spec, rules 12 and 13).

Pure: no database, no clock, no randomness of its own, so every rule is tested
in memory. The caller stores the outcome.

    FILE      the file is the problem        → FAILED at once
    UNCLEAR   crash, timeout, surprise       → uses a try; DEAD_LETTER after the third
    OUTAGE    a service we need is down      → uses no try; DEAD_LETTER after six hours
    SETUP     our key or settings are wrong  → DEAD_LETTER at once, for an operator

FAILED and DEAD_LETTER differ in who can help: a new file from the user, or an
operator who fixes the cause and retries.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.ingestion.state import JobStatus


class FailureKind(StrEnum):
    FILE = "file"
    UNCLEAR = "unclear"
    OUTAGE = "outage"
    SETUP = "setup"


_KINDS: dict[str, FailureKind] = {
    "ENCRYPTED_DOCUMENT": FailureKind.FILE,
    "CORRUPT_DOCUMENT": FailureKind.FILE,
    "NO_TEXT_LAYER": FailureKind.FILE,
    "UNSUPPORTED_TYPE": FailureKind.FILE,
    "PAGE_LIMIT_EXCEEDED": FailureKind.FILE,
    "DOCUMENT_TOO_COMPLEX": FailureKind.FILE,
    # The reader crashed or hung. Often the file, but a busy machine does it too.
    "EXTRACTION_FAILED": FailureKind.UNCLEAR,
    "EXTRACTION_TIMEOUT": FailureKind.UNCLEAR,
    "EMBEDDING_BAD_RESPONSE": FailureKind.UNCLEAR,
    "STAGE_TIMEOUT": FailureKind.UNCLEAR,
    "WORKER_LOST": FailureKind.UNCLEAR,
    "UNEXPECTED_ERROR": FailureKind.UNCLEAR,
    "EMBEDDING_RATE_LIMITED": FailureKind.OUTAGE,
    "EMBEDDING_UNAVAILABLE": FailureKind.OUTAGE,
    # Topping up the account within six hours is enough: nobody has to retry by hand.
    "EMBEDDING_OUT_OF_CREDIT": FailureKind.OUTAGE,
    "VECTOR_STORE_UNAVAILABLE": FailureKind.OUTAGE,
    "STORAGE_UNAVAILABLE": FailureKind.OUTAGE,
    "EMBEDDING_REJECTED": FailureKind.SETUP,
    "EMBEDDING_NOT_CONFIGURED": FailureKind.SETUP,
    "CHUNK_TOO_LARGE": FailureKind.SETUP,
    "STORAGE_REJECTED": FailureKind.SETUP,
    "STORED_FILE_MISSING": FailureKind.SETUP,
}


def kind_of(code: str) -> FailureKind:
    """An unknown code is UNCLEAR: tried again, but never forever."""
    return _KINDS.get(code, FailureKind.UNCLEAR)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    base: timedelta = timedelta(seconds=30)
    cap: timedelta = timedelta(minutes=30)
    outage_limit: timedelta = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class JobSettings:
    """H2-3 and H2-4; built from ``Settings.jobs``."""

    lease_seconds: float
    heartbeat_seconds: float
    stage_limit_seconds: float
    retry: RetryPolicy


@dataclass(frozen=True, slots=True)
class FailureOutcome:
    """What to store on the job."""

    target: JobStatus
    failed_tries: int
    outage_since: datetime | None
    next_retry_at: datetime | None = None  # RETRY_PENDING only


def decide(
    kind: FailureKind,
    *,
    failed_tries: int,
    max_tries: int,
    outage_since: datetime | None,
    now: datetime,
    policy: RetryPolicy,
    jitter: Callable[[], float] = random.random,
) -> FailureOutcome:
    """``failed_tries`` and ``outage_since`` are the job's values before this failure.

    ``jitter`` returns a number from 0 to 1. The wait is that share of the longest
    wait ("full jitter"), so jobs that failed together don't come back together.
    """
    if kind is FailureKind.FILE:
        return FailureOutcome(JobStatus.FAILED, failed_tries, None)
    if kind is FailureKind.SETUP:
        return FailureOutcome(JobStatus.DEAD_LETTER, failed_tries, None)

    if kind is FailureKind.OUTAGE:
        since = outage_since or now
        lasted = now - since
        if lasted >= policy.outage_limit:
            return FailureOutcome(JobStatus.DEAD_LETTER, failed_tries, since)
        # No tries to count here, so the wait grows with the outage itself.
        longest = min(policy.cap, max(policy.base, lasted))
        return FailureOutcome(
            JobStatus.RETRY_PENDING, failed_tries, since, now + jitter() * longest
        )

    used = failed_tries + 1
    if used >= max_tries:
        return FailureOutcome(JobStatus.DEAD_LETTER, used, None)
    # The exponent is limited so that a large counter can't overflow a timedelta.
    longest = min(policy.cap, policy.base * 2 ** min(failed_tries, 16))
    return FailureOutcome(JobStatus.RETRY_PENDING, used, None, now + jitter() * longest)
