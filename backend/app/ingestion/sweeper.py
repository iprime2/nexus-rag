"""The sweeper: once a minute, find jobs that got stuck and move them on (H2 rule 14).

    a lease ran out          the worker died           → next try, or dead letter
    never sent for 30 s      Redis was down            → send
    sent 15 min ago, still   Redis lost the message    → send again
      waiting                (or the line is long)
    a retry is due           normal                    → send

It keeps nothing in memory: everything it needs is in Postgres. So it may crash,
start late or run twice. A message too many is harmless, because only one worker
can take a job, and giving up on a worker happens under a lock.

With a line longer than 15 minutes every waiting job is sent again each 15
minutes. The extra messages cost one quick look each.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

import structlog
from sqlalchemy import ColumnElement, and_, func, or_, select

from app.core.config import Settings
from app.db.models import IngestionJob
from app.ingestion.failures import RetryPolicy
from app.ingestion.job_queue import JobQueue, QueueUnavailableError, send_waiting_job
from app.ingestion.job_runner import EMBED, EXTRACT, Sessions, record_failure
from app.ingestion.jobs import JobError
from app.ingestion.state import ACTIVE_STAGES, JobStatus

log = structlog.get_logger(__name__)

_WORKER_ID = "sweeper"
_LEASE_RAN_OUT = and_(
    IngestionJob.status.in_(sorted(ACTIVE_STAGES)), IngestionJob.lease_expires_at < func.now()
)


@dataclass(frozen=True, slots=True)
class Swept:
    given_up: int = 0  # workers that died
    sent: int = 0


async def sweep(
    sessions: Sessions, queue: JobQueue, settings: Settings, *, batch: int = 500
) -> Swept:
    """One round. Dead workers first, so that a retry that is due at once is sent."""

    async def give_up(job_id: uuid.UUID) -> bool:
        return await give_up_on_worker(sessions, job_id, settings.jobs.retry)

    async def send(job_id: uuid.UUID) -> bool:
        return await send_waiting_job(sessions, queue, job_id)

    given_up = await _for_each(sessions, _LEASE_RAN_OUT, give_up, batch)
    sent = await _for_each(sessions, _forgotten(settings), send, batch)
    return Swept(given_up, sent)


def _forgotten(settings: Settings) -> ColumnElement[bool]:
    unsent = timedelta(seconds=settings.job_unsent_after_seconds)
    unclaimed = timedelta(seconds=settings.job_unclaimed_after_seconds)
    waiting = IngestionJob.status.in_([JobStatus.PENDING, JobStatus.QUEUED, JobStatus.CHUNKED])
    return or_(
        and_(
            waiting, IngestionJob.queued_at.is_(None), IngestionJob.updated_at < func.now() - unsent
        ),
        and_(waiting, IngestionJob.queued_at < func.now() - unclaimed),
        and_(
            IngestionJob.status == JobStatus.RETRY_PENDING,
            IngestionJob.next_retry_at <= func.now(),
        ),
    )


async def _for_each(
    sessions: Sessions,
    condition: ColumnElement[bool],
    repair: Callable[[uuid.UUID], Awaitable[bool]],
    batch: int,
) -> int:
    """Repair every job that matches, oldest first. Each in a transaction of its own."""
    repaired, after = 0, uuid.UUID(int=0)
    while True:
        async with sessions() as session:
            found = (
                await session.scalars(
                    select(IngestionJob.id)
                    .where(condition, IngestionJob.id > after)
                    .order_by(IngestionJob.id)  # UUIDv7: in the order they were created
                    .limit(batch)
                )
            ).all()
        for job_id in found:
            try:
                repaired += await repair(job_id)
            except QueueUnavailableError as error:
                # The next job would wait for the same dead Redis.
                log.warning("sweeper.queue_down", error=str(error))
                return repaired
            except Exception:
                log.exception("sweeper.job_failed", job_id=str(job_id))
        if len(found) < batch:
            return repaired
        after = found[-1]  # go on behind them, so a job that fails can't stop the round


async def give_up_on_worker(sessions: Sessions, job_id: uuid.UUID, policy: RetryPolicy) -> bool:
    """Take the job away from a worker whose lease ran out. Counts as a try (rule 12)."""
    async with sessions.begin() as session:
        # Checked again under the lock: the worker may have renewed its lease meanwhile.
        row = (
            await session.execute(
                select(IngestionJob.status, IngestionJob.attempt, IngestionJob.lease_owner)
                .where(IngestionJob.id == job_id, _LEASE_RAN_OUT)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            return False
        log.warning("sweeper.worker_lost", job_id=str(job_id), worker_id=row.lease_owner)
        await record_failure(
            session,
            job_id,
            stage=EXTRACT if row.status in EXTRACT.active else EMBED,
            attempt=row.attempt,
            error=JobError("WORKER_LOST", "Processing the file was interrupted."),
            policy=policy,
            worker_id=_WORKER_ID,
        )
    return True


async def sweep_forever(
    sessions: Sessions, queue: JobQueue, settings: Settings, stop: asyncio.Event
) -> None:
    """A round now and then every minute, until ``stop``. No failure ends it."""
    while not stop.is_set():
        try:
            swept = await sweep(sessions, queue, settings)
            # Also when there was nothing to do: a missing line means a dead sweeper.
            log.info("sweeper.round", given_up=swept.given_up, sent=swept.sent)
        except Exception:
            log.exception("sweeper.round_failed")
        try:
            async with asyncio.timeout(settings.job_sweep_interval_seconds):
                await stop.wait()
        except TimeoutError:
            pass
