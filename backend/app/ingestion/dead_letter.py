"""The dead-letter shelf: jobs that need a person (H2 rule 15). For operators only.

The error is shown as it is, also when the problem is ours (an unpaid bill, a
refused key); the API hides that from users (app/api/schemas/jobs.py).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DocumentVersion, IngestionJob, Tenant, VersionStatus
from app.ingestion.job_queue import JobQueue, put_in_line
from app.ingestion.job_runner import Sessions
from app.ingestion.jobs import retry_dead_letter
from app.ingestion.state import JobStatus


@dataclass(frozen=True, slots=True)
class DeadJob:
    job_id: uuid.UUID
    tenant_slug: str
    filename: str
    error_code: str | None
    error_message: str | None
    failed_tries: int
    since: datetime | None


class RetryResult(StrEnum):
    SENT = "sent"
    WAITING = "waiting"  # Redis is down: the sweeper sends it
    NOT_FOUND = "not_found"
    NOT_DEAD = "not_dead"
    ALREADY_REPAIRED = "already_repaired"  # e.g. by `ingest`; nothing left to do


_VERSION_OF_JOB = and_(
    DocumentVersion.id == IngestionJob.document_version_id,
    DocumentVersion.tenant_id == IngestionJob.tenant_id,
)


async def dead_jobs(
    session: AsyncSession, *, tenant_id: uuid.UUID | None = None, limit: int = 50
) -> list[DeadJob]:
    """Oldest first. Without jobs whose file was repaired in another way."""
    query = (
        select(
            IngestionJob.id,
            Tenant.slug,
            DocumentVersion.original_filename,
            IngestionJob.error_code,
            IngestionJob.error_message,
            IngestionJob.failed_tries,
            IngestionJob.completed_at,
        )
        .join(DocumentVersion, _VERSION_OF_JOB)
        .join(Tenant, Tenant.id == IngestionJob.tenant_id)
        .where(
            IngestionJob.status == JobStatus.DEAD_LETTER.value,
            DocumentVersion.status == VersionStatus.PROCESSING.value,
        )
        .order_by(IngestionJob.completed_at, IngestionJob.id)
        .limit(limit)
    )
    if tenant_id is not None:
        query = query.where(IngestionJob.tenant_id == tenant_id)
    return [DeadJob(*row) for row in await session.execute(query)]


async def retry_job(sessions: Sessions, queue: JobQueue, job_id: uuid.UUID) -> RetryResult:
    """Three new tries and six new hours, after the cause has been fixed."""
    async with sessions.begin() as session:
        row = (
            await session.execute(
                select(IngestionJob.status, DocumentVersion.status.label("version_status"))
                .join(DocumentVersion, _VERSION_OF_JOB)
                .where(IngestionJob.id == job_id)
                .with_for_update(of=IngestionJob)
            )
        ).one_or_none()
        if row is None:
            return RetryResult.NOT_FOUND
        if row.status != JobStatus.DEAD_LETTER.value:
            return RetryResult.NOT_DEAD
        if row.version_status != VersionStatus.PROCESSING.value:
            return RetryResult.ALREADY_REPAIRED
        await retry_dead_letter(session, job_id)
        # Not sent yet. If sending fails below, the sweeper sees that after 30 seconds.
        await session.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_id)
            .values(queued_at=None, completed_at=None)
        )
    return RetryResult.SENT if await put_in_line(sessions, queue, job_id) else RetryResult.WAITING
