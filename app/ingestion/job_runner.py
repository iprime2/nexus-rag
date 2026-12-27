"""Run one stage of a job safely: take it, stay its owner, record how it ended (H2).

    take the job ── already taken or finished → SKIPPED (a second message is harmless)
         │
    the work ─────────────── next to it, a heartbeat renews the lease
         │                    └ the job is no longer ours → stop, write nothing → LOST
         ├ finished          → DONE (the work saved its own result, fenced)
         ├ failed            → app/ingestion/failures.py decides: RETRY, FAILED, DEAD_LETTER
         └ over the limit    → stopped, counts as a failure (rule 11)

If the whole process dies, nothing here runs. Then the lease runs out and the
sweeper calls ``record_failure`` instead. What a stage does is in stages.py.
"""

import asyncio
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import DocumentVersion, IngestionJob, VersionStatus
from app.ingestion.failures import JobSettings, RetryPolicy, decide, kind_of
from app.ingestion.jobs import JobError, TransitionResult, claim_job, renew_lease, transition_job
from app.ingestion.state import Checkpoint, JobStatus

log = structlog.get_logger(__name__)

Sessions = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class Stage:
    name: str
    waiting: JobStatus  # a worker may take the job from here
    first: JobStatus
    active: frozenset[JobStatus]
    checkpoint: Checkpoint  # where a retry starts again


EXTRACT = Stage(
    "extract",
    JobStatus.QUEUED,
    JobStatus.EXTRACTING,
    frozenset({JobStatus.EXTRACTING, JobStatus.CHUNKING}),
    Checkpoint.EXTRACT,
)
EMBED = Stage(
    "embed",
    JobStatus.CHUNKED,
    JobStatus.EMBEDDING,
    frozenset({JobStatus.EMBEDDING, JobStatus.INDEXING}),
    Checkpoint.EMBED,
)


class StageResult(StrEnum):
    DONE = "done"
    SKIPPED = "skipped"  # someone else has the job, or it is finished
    LOST = "lost"  # another worker took over; nothing was written
    CANCELLED = "cancelled"  # the document is gone
    RETRY = "retry"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


_AFTER_FAILURE = {
    JobStatus.RETRY_PENDING: StageResult.RETRY,
    JobStatus.FAILED: StageResult.FAILED,
    JobStatus.DEAD_LETTER: StageResult.DEAD_LETTER,
}


class StageError(Exception):
    """The work failed with a known code. The message may be shown to the tenant."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LostJobError(Exception):
    """The job belongs to another worker now. Whoever gets this must write nothing."""


Work = Callable[[TransitionResult], Awaitable[StageResult]]


async def run_stage(
    sessions: Sessions,
    job_id: uuid.UUID,
    *,
    stage: Stage,
    worker_id: str,
    settings: JobSettings,
    work: Work,
) -> StageResult:
    async with sessions.begin() as session:
        claim = await claim_job(
            session,
            job_id,
            expected=stage.waiting,
            target=stage.first,
            worker_id=worker_id,
            lease_seconds=settings.lease_seconds,
        )
    if claim is None:
        log.info("job.skipped", job_id=str(job_id), stage=stage.name)
        return StageResult.SKIPPED

    with structlog.contextvars.bound_contextvars(
        job_id=str(job_id),
        tenant_id=str(claim.tenant_id),
        stage=stage.name,
        attempt=claim.attempt,
        worker_id=worker_id,
    ):
        log.info("job.started")
        try:
            result = await _work_while_owner(sessions, claim, worker_id, settings, work)
        except LostJobError:
            log.warning("job.lost")
            return StageResult.LOST
        except StageError as error:
            failure = JobError(error.code, error.message)
        except Exception:
            # The details go to our log only: they can hold paths or passwords.
            log.exception("job.unexpected_error")
            failure = JobError("UNEXPECTED_ERROR", "Something went wrong with this file.")
        else:
            log.info("job.stage_ended", result=result.value)
            return result

        async with sessions.begin() as session:
            after = await record_failure(
                session,
                job_id,
                stage=stage,
                attempt=claim.attempt,
                error=failure,
                policy=settings.retry,
                worker_id=worker_id,
            )
        return after or StageResult.LOST


async def _work_while_owner(
    sessions: Sessions,
    claim: TransitionResult,
    worker_id: str,
    settings: JobSettings,
    work: Work,
) -> StageResult:
    working = asyncio.ensure_future(work(claim))
    beating = asyncio.ensure_future(_heartbeat(sessions, claim, worker_id, settings))
    try:
        await asyncio.wait(
            {working, beating},
            timeout=settings.stage_limit_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if working.done():
            return working.result()
        if beating.done():
            raise LostJobError
        raise StageError("STAGE_TIMEOUT", "Processing the file took too long.")
    finally:
        # Also when this worker is shut down in the middle of the work.
        working.cancel()
        beating.cancel()
        await asyncio.gather(working, beating, return_exceptions=True)


async def _heartbeat(
    sessions: Sessions, claim: TransitionResult, worker_id: str, settings: JobSettings
) -> None:
    """Renew the lease until it is no longer ours. Returns only in that case."""
    while True:
        await asyncio.sleep(settings.heartbeat_seconds)
        try:
            async with sessions.begin() as session:
                ours = await renew_lease(
                    session,
                    claim.job_id,
                    attempt=claim.attempt,
                    worker_id=worker_id,
                    lease_seconds=settings.lease_seconds,
                )
        except Exception as error:
            # One missed beat is fine: the lease outlasts several. If it does run
            # out, fencing refuses our writes.
            log.warning("job.heartbeat_failed", error=type(error).__name__)
            continue
        if not ours:
            return


async def record_failure(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    stage: Stage,
    attempt: int,
    error: JobError,
    policy: RetryPolicy,
    worker_id: str,
    jitter: Callable[[], float] = random.random,
) -> StageResult | None:
    """Decide what happens next and store it. ``None``: the job isn't ours any more.

    Used by the worker, and by the sweeper for a worker that died. The caller commits.
    """
    row = (
        await session.execute(
            select(
                IngestionJob.status,
                IngestionJob.document_version_id,
                IngestionJob.failed_tries,
                IngestionJob.max_attempts,
                IngestionJob.outage_since,
                func.now().label("now"),  # the database's clock, like the leases
            )
            .where(
                IngestionJob.id == job_id,
                IngestionJob.attempt == attempt,
                IngestionJob.status.in_([s.value for s in stage.active]),
            )
            .with_for_update()
        )
    ).one_or_none()
    if row is None:
        return None

    outcome = decide(
        kind_of(error.code),
        failed_tries=row.failed_tries,
        max_tries=row.max_attempts,
        outage_since=row.outage_since,
        now=row.now,
        policy=policy,
        jitter=jitter,
    )
    # The row is locked, so this and the transition can't be separated.
    await session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id)
        .values(failed_tries=outcome.failed_tries, outage_since=outcome.outage_since)
    )
    moved = await transition_job(
        session,
        job_id,
        expected=JobStatus(row.status),
        target=outcome.target,
        attempt=attempt,
        worker_id=worker_id,
        error=error,
        checkpoint=stage.checkpoint if outcome.target is JobStatus.RETRY_PENDING else None,
        next_retry_at=outcome.next_retry_at,
        details={"code": error.code, "failed_tries": outcome.failed_tries},
    )
    if moved is None:  # pragma: no cover - the row is locked and was just checked
        raise RuntimeError(f"job {job_id} changed while it was locked")

    if outcome.target is JobStatus.FAILED:
        # Frees the checksum: the user may upload the file again (rule 4). In the
        # dead letter the version stays PROCESSING, so an upload finds this job.
        await session.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.id == row.document_version_id,
                DocumentVersion.tenant_id == moved.tenant_id,
                DocumentVersion.status.in_(
                    [VersionStatus.PENDING.value, VersionStatus.PROCESSING.value]
                ),
            )
            .values(status=VersionStatus.FAILED.value)
        )
    # A dead letter needs a person, so it is an error in the log.
    report = log.error if outcome.target is JobStatus.DEAD_LETTER else log.warning
    report(
        "job.failure",
        job_id=str(job_id),
        code=error.code,
        next=outcome.target.value,
        failed_tries=outcome.failed_tries,
        next_retry_at=outcome.next_retry_at.isoformat() if outcome.next_retry_at else None,
    )
    return _AFTER_FAILURE[outcome.target]
