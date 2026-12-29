"""Hand a waiting job to a worker: tell the queue, and note in Postgres that we did.

Postgres is the truth; the queue only says "go and look" (ADR-0004). The two
can't be changed in one transaction, so the order decides what a crash costs:

    lock the job → QUEUED, queued_at = now → send the message → commit
                                                  └ fails: roll back, as if we never tried

* **The message is faster than our commit:** the worker's claim waits for the
  row lock, then sees QUEUED. Without the lock it would see PENDING and throw
  the message away.
* **Sending fails (Redis is down):** the job is unchanged, with no
  ``queued_at``. The sweeper sees that it was never sent and tries again.
* **We crash after sending:** the worker finds an unchanged job and does
  nothing; the sweeper sends again. A message too many is harmless, because
  only one worker can take a job.

The lock is held while talking to Redis. That is short (the client gives up
after a few seconds), and it blocks only this one job.
"""

import asyncio
import uuid
from typing import Protocol

import structlog
from sqlalchemy import func, select, update

from app.db.models import IngestionJob
from app.ingestion.job_runner import EMBED, EXTRACT, Sessions, Stage
from app.ingestion.jobs import transition_job
from app.ingestion.state import Checkpoint, JobStatus

log = structlog.get_logger(__name__)


class QueueUnavailableError(Exception):
    """The message could not be sent."""


class JobQueue(Protocol):
    async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
        """Send one message that holds only the job number, or raise ``QueueUnavailableError``."""
        ...


async def send_waiting_job(sessions: Sessions, queue: JobQueue, job_id: uuid.UUID) -> bool:
    """Send the message for the job's next stage. ``False``: the job isn't waiting.

    Works for every waiting job: a new one, one between the two stages, a retry
    whose time has come, and one whose message was lost. Raises
    ``QueueUnavailableError`` if it can't be sent; nothing has changed then.
    """
    async with sessions.begin() as session:
        row = (
            await session.execute(
                select(
                    IngestionJob.status,
                    IngestionJob.checkpoint,
                    (IngestionJob.next_retry_at <= func.now()).label("due"),
                )
                .where(IngestionJob.id == job_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            return False
        status = JobStatus(row.status)
        if status in (JobStatus.PENDING, JobStatus.QUEUED):
            stage = EXTRACT
        elif status is JobStatus.CHUNKED:
            stage = EMBED
        elif status is JobStatus.RETRY_PENDING and row.due:
            stage = EMBED if row.checkpoint == Checkpoint.EMBED.value else EXTRACT
        else:
            return False

        if status is not stage.waiting:
            await transition_job(session, job_id, expected=status, target=stage.waiting)
        await session.execute(
            update(IngestionJob).where(IngestionJob.id == job_id).values(queued_at=func.now())
        )
        await queue.send(stage, job_id)
    log.info("job.sent", job_id=str(job_id), stage=stage.name)
    return True


async def put_in_line(sessions: Sessions, queue: JobQueue, job_id: uuid.UUID) -> bool:
    """``send_waiting_job`` for callers that leave a failure to the sweeper."""
    try:
        return await send_waiting_job(sessions, queue, job_id)
    except QueueUnavailableError as error:
        log.warning("job.not_sent", job_id=str(job_id), error=str(error))
        return False


class JobSender:
    """``put_in_line`` for the API, which must keep answering when Redis hangs.

    Sending holds a database connection until the Redis client gives up (5 s).
    A process has ten, so a few uploads could take them all and block every
    other request. So only ``at_once`` uploads send at the same time. One that
    finds no free place within ``patience`` seconds leaves its job to the sweeper.
    """

    def __init__(
        self, sessions: Sessions, queue: JobQueue, *, at_once: int = 2, patience: float = 0.5
    ) -> None:
        self._sessions = sessions
        self._queue = queue
        self._places = asyncio.Semaphore(at_once)
        self._patience = patience

    async def send(self, job_id: uuid.UUID) -> bool:
        try:
            async with asyncio.timeout(self._patience):
                await self._places.acquire()
        except TimeoutError:
            log.warning("job.not_sent", job_id=str(job_id), error="too many are sending")
            return False
        try:
            return await put_in_line(self._sessions, self._queue, job_id)
        finally:
            self._places.release()
