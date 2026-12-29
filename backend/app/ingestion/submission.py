"""The upload's part of the work: save the file, register it, make one job (H2, S4).

    checksum known?  ─ yes → "duplicate" with the existing document and job
                     └ no  → room in the line? → store the file → document + version + job

Reading, cutting and embedding are the workers' part. The caller commits, and
only then sends the message (``JobSender``) and answers ``202``: a ticket always
stands for a file that is really saved (spec rule 1).
"""

import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import structlog
from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.ids import new_id
from app.db.models import Document, DocumentVersion, IngestionJob, VersionStatus
from app.ingestion.ingest import find_live_version, storage_key
from app.ingestion.state import TERMINAL_STATES
from app.ingestion.upload import ReceivedUpload
from app.storage.s3 import storage_error

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = structlog.get_logger(__name__)

LIVE_CHECKSUM_CONSTRAINT = "uq_document_versions_tenant_checksum_live"


class TooManyJobsError(Exception):
    """The tenant has as many unfinished jobs as it may have (rule 6)."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"{limit} unfinished jobs")
        self.limit = limit


@dataclass(frozen=True, slots=True)
class Submission:
    outcome: Literal["accepted", "duplicate"]
    document_id: uuid.UUID
    job_id: uuid.UUID | None  # None: a duplicate of a file that the command line ingested


def _violated_constraint(error: IntegrityError) -> str | None:
    """The constraint Postgres named in the error (psycopg 3 puts it in ``diag``)."""
    diag = getattr(error.orig, "diag", None)
    name: str | None = getattr(diag, "constraint_name", None)
    return name


async def _duplicate_of(session: AsyncSession, version: DocumentVersion) -> Submission:
    job_id = await session.scalar(
        select(IngestionJob.id)
        .where(
            IngestionJob.tenant_id == version.tenant_id,
            IngestionJob.document_version_id == version.id,
        )
        .order_by(IngestionJob.created_at.desc())
        .limit(1)
    )
    return Submission("duplicate", version.document_id, job_id)


async def _check_room(session: AsyncSession, tenant_id: uuid.UUID, limit: int) -> None:
    """Approximate when many uploads arrive at once: they count before they add.

    Measured: 20 ms for a tenant with 200,000 finished jobs. It grows with that
    number; an index on unfinished jobs only would take 1 ms.
    """
    unfinished = (
        select(IngestionJob.id)
        .where(
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.status.not_in(sorted(TERMINAL_STATES)),
        )
        .limit(limit)  # no need to count further
        .subquery()
    )
    if (await session.scalar(select(func.count()).select_from(unfinished)) or 0) >= limit:
        raise TooManyJobsError(limit)


async def submit_upload(
    session: AsyncSession,
    s3: "S3Client",
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    upload: ReceivedUpload,
) -> Submission:
    """Raises ``TooManyJobsError`` or ``StorageError``, both before any row exists.

    Two identical uploads can both pass the duplicate check. The unique index on
    the checksum lets one win; the loser's INSERT waits for the winner's commit,
    then fails, and it answers with the winner's document and job. Only *that*
    constraint means "duplicate"; any other integrity error is a bug. The loser
    leaves an object behind that nothing points at (harmless, cleanable).
    """
    existing = await find_live_version(session, tenant_id, upload.checksum_sha256)
    if existing is not None:
        return await _duplicate_of(session, existing)
    await _check_room(session, tenant_id, settings.max_unfinished_jobs_per_tenant)
    # No pooled connection is held while the file travels to storage (finding F1).
    await session.rollback()

    document_id, version_id, job_id = new_id(), new_id(), new_id()
    key = storage_key(tenant_id, document_id, version_id)
    try:
        # Streams from disk: the file is never in memory as a whole.
        await asyncio.to_thread(
            s3.upload_file,
            str(upload.path),
            settings.s3_bucket,
            key,
            ExtraArgs={"ContentType": upload.mime_type},
        )
    except (ClientError, BotoCoreError, Boto3Error) as error:
        raise storage_error(error) from error

    try:
        # A savepoint: a lost race undoes this block only, and the session stays usable.
        async with session.begin_nested():
            title = Path(upload.filename).stem or upload.filename
            session.add(Document(id=document_id, tenant_id=tenant_id, title=title))
            await session.flush()  # documents and versions reference each other
            session.add(
                DocumentVersion(
                    id=version_id,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version_number=1,
                    checksum_sha256=upload.checksum_sha256,
                    size_bytes=upload.size_bytes,
                    mime_type=upload.mime_type,
                    original_filename=upload.filename,
                    storage_key=key,
                    status=VersionStatus.PROCESSING.value,  # ACTIVE when the job completes
                )
            )
            await session.flush()  # a racing upload's uncommitted row makes us wait here
            session.add(
                IngestionJob(id=job_id, tenant_id=tenant_id, document_version_id=version_id)
            )
    except IntegrityError as error:
        if _violated_constraint(error) != LIVE_CHECKSUM_CONSTRAINT:
            raise
        winner = await find_live_version(session, tenant_id, upload.checksum_sha256)
        if winner is None:  # the winner failed or was deleted meanwhile: don't guess
            raise
        log.info("upload.race_lost", document_id=str(winner.document_id), orphaned_key=key)
        return await _duplicate_of(session, winner)

    log.info(
        "upload.accepted",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        job_id=str(job_id),
        mime_type=upload.mime_type,
        bytes=upload.size_bytes,
    )
    return Submission("accepted", document_id, job_id)
