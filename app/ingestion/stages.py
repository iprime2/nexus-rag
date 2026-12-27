"""The two work stages of a job (H2 spec, rule 9). No Celery here: S3 calls these.

    extract   stored file → text → passages     QUEUED  → … → CHUNKED
    embed     passages → vectors → searchable   CHUNKED → … → COMPLETED

Each stage saves its result and its progress in one transaction (rule 10), and
the job row is locked first. If the job was taken over, nothing is saved. The
passages in Postgres are the checkpoint: an embedding failure never reads the
file again.
"""

import asyncio
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import DocumentVersion, IngestionJob, VersionStatus
from app.ingestion.chunk_store import load_chunks, save_chunks
from app.ingestion.chunking import TokenCounter, chunk_pages
from app.ingestion.embedding.batcher import embed_chunks
from app.ingestion.embedding.models import EmbeddingError
from app.ingestion.embedding.provider import EmbeddingProvider
from app.ingestion.extraction import ExtractionError
from app.ingestion.indexing import activate_version, delete_vectors_best_effort, upsert_vectors
from app.ingestion.ingest import Extractor, pipeline_version
from app.ingestion.job_runner import (
    EMBED,
    EXTRACT,
    LostJobError,
    Sessions,
    StageError,
    StageResult,
    run_stage,
)
from app.ingestion.jobs import TransitionResult, transition_job
from app.ingestion.state import JobStatus
from app.vectorstore import VectorStore, VectorStoreUnavailableError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = structlog.get_logger(__name__)


@dataclass(kw_only=True)
class WorkerDeps:
    """What a worker process creates once and shares between its jobs."""

    sessions: Sessions
    settings: Settings
    worker_id: str


@dataclass(kw_only=True)
class ExtractDeps(WorkerDeps):
    s3: "S3Client"
    extractor: Extractor
    counter: TokenCounter


@dataclass(kw_only=True)
class EmbedDeps(WorkerDeps):
    """The only worker that needs the embedding key."""

    store: VectorStore
    provider: EmbeddingProvider


async def run_extract(deps: ExtractDeps, job_id: uuid.UUID) -> StageResult:
    return await run_stage(
        deps.sessions,
        job_id,
        stage=EXTRACT,
        worker_id=deps.worker_id,
        settings=deps.settings.jobs,
        work=lambda claim: _extract(deps, claim),
    )


async def run_embed(deps: EmbedDeps, job_id: uuid.UUID) -> StageResult:
    return await run_stage(
        deps.sessions,
        job_id,
        stage=EMBED,
        worker_id=deps.worker_id,
        settings=deps.settings.jobs,
        work=lambda claim: _embed(deps, claim),
    )


# ---------------------------------------------------------------- extract


async def _extract(deps: ExtractDeps, claim: TransitionResult) -> StageResult:
    async with deps.sessions() as session:
        version = await _version_of(session, claim)
    # No connection is held while downloading, reading and cutting.
    with tempfile.TemporaryDirectory(prefix="nexus-job-") as folder:
        path = Path(folder) / "document"
        await _download(deps, version.storage_key, path)
        try:
            text = await deps.extractor.extract(path, version.mime_type)
        except ExtractionError as error:
            raise StageError(error.code, error.message) from error

    async with deps.sessions.begin() as session:
        await _move(session, deps, claim, JobStatus.EXTRACTING, JobStatus.CHUNKING)
    chunks = await asyncio.to_thread(chunk_pages, text.pages, deps.settings.chunking, deps.counter)

    async with deps.sessions.begin() as session:
        await _move(session, deps, claim, JobStatus.CHUNKING, JobStatus.CHUNKED)
        await _forget_troubles(session, claim)
        # The message for the embed stage isn't sent yet (put_in_line sets the time).
        await session.execute(
            update(IngestionJob).where(IngestionJob.id == claim.job_id).values(queued_at=None)
        )
        version = await _version_of(session, claim)
        version.page_count = text.page_count
        version.pipeline_version = pipeline_version(deps.settings)
        await save_chunks(session, version, chunks)
    log.info("job.chunked", pages=text.page_count, chunks=len(chunks))
    return StageResult.DONE


async def _download(deps: ExtractDeps, key: str, path: Path) -> None:
    try:
        await asyncio.to_thread(deps.s3.download_file, deps.settings.s3_bucket, key, str(path))
    except ClientError as error:
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if status == 404:
            raise StageError("STORED_FILE_MISSING", "The stored file is missing.") from error
        if status in (400, 401, 403):
            raise StageError("STORAGE_REJECTED", "The file storage refused access.") from error
        raise _storage_down() from error
    except (BotoCoreError, Boto3Error) as error:
        raise _storage_down() from error


def _storage_down() -> StageError:
    return StageError("STORAGE_UNAVAILABLE", "The file storage is unavailable.")


# ---------------------------------------------------------------- embed


async def _embed(deps: EmbedDeps, claim: TransitionResult) -> StageResult:
    async with deps.sessions() as session:
        version = await _version_of(session, claim)
        chunks = await load_chunks(session, claim.tenant_id, version.id)
    try:
        vectors = await embed_chunks(chunks, deps.provider, deps.settings.embedding)
    except EmbeddingError as error:
        raise StageError(error.code, error.message) from error

    async with deps.sessions.begin() as session:
        await _move(session, deps, claim, JobStatus.EMBEDDING, JobStatus.INDEXING)
    try:
        await upsert_vectors(
            deps.store,
            tenant_id=claim.tenant_id,
            document_id=version.document_id,
            version_id=version.id,
            chunks=chunks,
            vectors=vectors,
        )
    except VectorStoreUnavailableError as error:
        raise StageError("VECTOR_STORE_UNAVAILABLE", "The vector store is unavailable.") from error

    async with deps.sessions.begin() as session:
        await _lock_job(session, claim, JobStatus.INDEXING)
        activated = await activate_version(
            session, deps.settings, claim.tenant_id, version.document_id, version.id
        )
        target = JobStatus.COMPLETED if activated else JobStatus.CANCELLED
        await _move(session, deps, claim, JobStatus.INDEXING, target)
        await _forget_troubles(session, claim)
        if activated is None:
            # The document was deleted meanwhile. FAILED frees the file's checksum.
            await session.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.id == version.id,
                    DocumentVersion.tenant_id == claim.tenant_id,
                    DocumentVersion.status == VersionStatus.PROCESSING.value,
                )
                .values(status=VersionStatus.FAILED.value)
            )

    # Search already hides these points; a leftover only takes up space.
    if activated is None or activated.cancelled:
        await delete_vectors_best_effort(deps.store, claim.tenant_id, version.id)
    if activated is None:
        return StageResult.CANCELLED
    if activated.previous != version.id:
        await delete_vectors_best_effort(deps.store, claim.tenant_id, activated.previous)
    log.info("job.indexed", points=len(vectors))
    return StageResult.DONE


# ---------------------------------------------------------------- shared


async def _version_of(session: AsyncSession, claim: TransitionResult) -> DocumentVersion:
    """The job's version. The tenant comes from the job row, never from a message."""
    version: DocumentVersion = (
        await session.scalars(
            select(DocumentVersion)
            .join(IngestionJob, IngestionJob.document_version_id == DocumentVersion.id)
            .where(IngestionJob.id == claim.job_id, DocumentVersion.tenant_id == claim.tenant_id)
        )
    ).one()
    return version


async def _move(
    session: AsyncSession,
    deps: WorkerDeps,
    claim: TransitionResult,
    current: JobStatus,
    target: JobStatus,
) -> None:
    moved = await transition_job(
        session,
        claim.job_id,
        expected=current,
        target=target,
        attempt=claim.attempt,
        worker_id=deps.worker_id,
    )
    if moved is None:
        raise LostJobError  # leaves the caller's transaction, which rolls back


async def _lock_job(session: AsyncSession, claim: TransitionResult, status: JobStatus) -> None:
    """Every writer locks the job before the document, so two never wait for each other."""
    mine = await session.scalar(
        select(IngestionJob.id)
        .where(
            IngestionJob.id == claim.job_id,
            IngestionJob.attempt == claim.attempt,
            IngestionJob.status == status.value,
        )
        .with_for_update()
    )
    if mine is None:
        raise LostJobError


async def _forget_troubles(session: AsyncSession, claim: TransitionResult) -> None:
    """A finished stage is progress: the outage is over and the old error is history
    (it stays in ``ingestion_job_events``). ``failed_tries`` stays: 3 per job."""
    await session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == claim.job_id)
        .values(outage_since=None, error_code=None, error_message=None, error_details=None)
    )
