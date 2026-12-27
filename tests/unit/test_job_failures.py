"""What happens to a job after a failure (H2 spec, rules 12 and 13)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.ingestion.failures import (
    FailureKind,
    FailureOutcome,
    RetryPolicy,
    decide,
    kind_of,
)
from app.ingestion.state import JobStatus

K = FailureKind
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
POLICY = RetryPolicy()


def after(
    kind: FailureKind,
    *,
    failed_tries: int = 0,
    max_tries: int = 3,
    outage_since: datetime | None = None,
    now: datetime = NOW,
    jitter: float = 1.0,  # 1.0: always the longest wait
) -> FailureOutcome:
    return decide(
        kind,
        failed_tries=failed_tries,
        max_tries=max_tries,
        outage_since=outage_since,
        now=now,
        policy=POLICY,
        jitter=lambda: jitter,
    )


# ---------------------------------------------------------------- which kind is it?


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("ENCRYPTED_DOCUMENT", K.FILE),
        ("CORRUPT_DOCUMENT", K.FILE),
        ("NO_TEXT_LAYER", K.FILE),
        ("UNSUPPORTED_TYPE", K.FILE),
        ("PAGE_LIMIT_EXCEEDED", K.FILE),
        ("DOCUMENT_TOO_COMPLEX", K.FILE),
        ("EXTRACTION_FAILED", K.UNCLEAR),
        ("EXTRACTION_TIMEOUT", K.UNCLEAR),
        ("EMBEDDING_BAD_RESPONSE", K.UNCLEAR),
        ("EMBEDDING_RATE_LIMITED", K.OUTAGE),
        ("EMBEDDING_UNAVAILABLE", K.OUTAGE),
        ("EMBEDDING_OUT_OF_CREDIT", K.OUTAGE),
        ("VECTOR_STORE_UNAVAILABLE", K.OUTAGE),
        ("STORAGE_UNAVAILABLE", K.OUTAGE),
        ("EMBEDDING_REJECTED", K.SETUP),
        ("EMBEDDING_NOT_CONFIGURED", K.SETUP),
        ("CHUNK_TOO_LARGE", K.SETUP),
        ("STORAGE_REJECTED", K.SETUP),
        ("STORED_FILE_MISSING", K.SETUP),
        ("STAGE_TIMEOUT", K.UNCLEAR),
        ("WORKER_LOST", K.UNCLEAR),
        ("UNEXPECTED_ERROR", K.UNCLEAR),
    ],
)
def test_each_code_has_its_kind(code: str, kind: FailureKind) -> None:
    assert kind_of(code) is kind


def test_an_unknown_code_uses_up_a_try() -> None:
    """The safe default: tried again, but never forever."""
    assert kind_of("SOMETHING_NEW") is K.UNCLEAR


# ---------------------------------------------------------------- the file is the problem


def test_a_bad_file_fails_at_once_without_a_retry() -> None:
    outcome = after(K.FILE)
    assert outcome.target is JobStatus.FAILED
    assert outcome.next_retry_at is None


# ---------------------------------------------------------------- unclear: three tries


def test_unclear_failures_dead_letter_on_the_third() -> None:
    targets, failed_tries = [], 0
    for _ in range(3):
        outcome = after(K.UNCLEAR, failed_tries=failed_tries)
        failed_tries = outcome.failed_tries
        targets.append(outcome.target)
    assert targets == [JobStatus.RETRY_PENDING, JobStatus.RETRY_PENDING, JobStatus.DEAD_LETTER]
    assert failed_tries == 3


def test_the_longest_wait_doubles_and_is_capped() -> None:
    waits = []
    for failed_tries in (0, 1, 2, 20):
        outcome = after(K.UNCLEAR, failed_tries=failed_tries, max_tries=99)
        assert outcome.next_retry_at is not None
        waits.append(outcome.next_retry_at - NOW)
    assert waits == [timedelta(seconds=s) for s in (30, 60, 120, 1800)]


def test_the_wait_is_random_between_zero_and_the_limit() -> None:
    assert after(K.UNCLEAR, jitter=0.0).next_retry_at == NOW
    assert after(K.UNCLEAR, jitter=0.5).next_retry_at == NOW + timedelta(seconds=15)


# ---------------------------------------------------------------- outage: no try used, 6 hours


def test_an_outage_uses_no_try_and_remembers_when_it_began() -> None:
    outcome = after(K.OUTAGE, failed_tries=2)
    assert outcome.target is JobStatus.RETRY_PENDING
    assert outcome.failed_tries == 2
    assert outcome.outage_since == NOW


def test_a_second_outage_failure_keeps_the_first_start() -> None:
    began = NOW - timedelta(minutes=10)
    assert after(K.OUTAGE, outage_since=began).outage_since == began


def test_an_outage_dead_letters_after_six_hours_not_before() -> None:
    six_hours = timedelta(hours=6)
    just_before = after(K.OUTAGE, outage_since=NOW - six_hours + timedelta(seconds=1))
    assert just_before.target is JobStatus.RETRY_PENDING
    assert after(K.OUTAGE, outage_since=NOW - six_hours).target is JobStatus.DEAD_LETTER


def test_waits_grow_with_the_length_of_the_outage() -> None:
    def longest_wait(minutes: float) -> timedelta:
        outcome = after(K.OUTAGE, outage_since=NOW - timedelta(minutes=minutes))
        assert outcome.next_retry_at is not None
        return outcome.next_retry_at - NOW

    assert longest_wait(0) == timedelta(seconds=30)  # never below the base
    assert longest_wait(4) == timedelta(minutes=4)
    assert longest_wait(120) == timedelta(minutes=30)  # the cap


def test_an_unclear_failure_ends_the_outage() -> None:
    """The service answered again, so a later outage gets its own six hours."""
    outcome = after(K.UNCLEAR, outage_since=NOW - timedelta(hours=5))
    assert outcome.outage_since is None


# ---------------------------------------------------------------- our setup is wrong


def test_a_wrong_setup_dead_letters_at_once_and_uses_no_try() -> None:
    outcome = after(K.SETUP)
    assert outcome.target is JobStatus.DEAD_LETTER
    assert outcome.failed_tries == 0
