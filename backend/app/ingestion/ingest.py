"""W2b: ingest one local file for one tenant (walking skeleton, run from the CLI).

    checksum → known version? ─ yes → reuse it (K2)
                              └ no  → new document + version
    → extract → chunk → upload the original to object storage (new files only)
    → save chunks, in the caller's transaction
    then the caller commits and calls ``index_version`` (W4, app/ingestion/indexing.py)

Uploads through the API work differently (docs/ingestion-workflow.md §1): the
API stores and registers the file (submission.py), then workers extract, chunk
and embed it (stages.py). Here every step runs in one process, so the pure steps
(extract, chunk) run first and a file that can't be read writes nothing anywhere.

The caller commits. Registration, the version update and the chunk replace are
then one transaction: after a crash there is either a fully ingested version
or nothing.
"""

import asyncio
import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.ids import new_id
from app.db.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IngestionJob,
    VersionStatus,
)
from app.ingestion.chunk_store import save_chunks
from app.ingestion.chunking import Chunk, TokenCounter, chunk_pages
from app.ingestion.extraction import (
    MIME_TYPES_BY_SUFFIX,
    ExtractedDocument,
    ExtractionError,
    extract_document,
)
from app.ingestion.state import TERMINAL_STATES

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = structlog.get_logger(__name__)

# Versions in these states don't count as "already ingested" (same rule as the
# partial unique index uq_document_versions_tenant_checksum_live).
_DEAD_STATES = (VersionStatus.DELETED.value, VersionStatus.FAILED.value)


class DocumentCancelledError(Exception):
    """The file belongs to a cancelled document. Only a restore brings it back (CG rule 2)."""

    def __init__(self, document_id: uuid.UUID) -> None:
        super().__init__(f"document {document_id} is cancelled")
        self.document_id = document_id


class DocumentBusyError(Exception):
    """A worker still has this file; two at once would write over each other (H2 rule 16)."""

    def __init__(self, job_id: uuid.UUID, status: str) -> None:
        super().__init__(f"job {job_id} is {status}")
        self.job_id = job_id
        self.status = status


@dataclass(frozen=True, slots=True)
class IngestResult:
    document_id: uuid.UUID
    version_id: uuid.UUID
    reused: bool  # True: this file was already ingested; its chunks were rebuilt
    page_count: int
    chunks: list[Chunk]


def storage_key(tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID) -> str:
    """Built from IDs only; the user's filename is never part of the key (system-design §6)."""
    return f"tenants/{tenant_id}/documents/{document_id}/{version_id}"


def pipeline_version(settings: Settings) -> str:
    """Records how the version was chunked, to find what needs re-indexing after a change."""
    return f"w2/{settings.tokenizer_encoding}/{settings.chunk_size}-{settings.chunk_overlap}"


async def find_live_version(
    session: AsyncSession, tenant_id: uuid.UUID, checksum: bytes
) -> DocumentVersion | None:
    version: DocumentVersion | None = await session.scalar(
        select(DocumentVersion).where(
            DocumentVersion.tenant_id == tenant_id,
            DocumentVersion.checksum_sha256 == checksum,
            DocumentVersion.status.not_in(_DEAD_STATES),
        )
    )
    return version


async def _unfinished_job(session: AsyncSession, version: DocumentVersion) -> IngestionJob | None:
    job: IngestionJob | None = await session.scalar(
        select(IngestionJob).where(
            IngestionJob.tenant_id == version.tenant_id,
            IngestionJob.document_version_id == version.id,
            IngestionJob.status.not_in(sorted(TERMINAL_STATES)),
        )
    )
    return job


def _read_and_chunk(
    path: Path, mime_type: str, settings: Settings, counter: TokenCounter
) -> tuple[bytes, bytes, ExtractedDocument, list[Chunk]]:
    # The whole file in memory is fine for a CLI and FAA manuals (a few MB).
    # The upload API streams and hashes in fixed-size pieces instead.
    content = path.read_bytes()
    checksum = hashlib.sha256(content).digest()
    document_text = extract_document(path, mime_type)
    chunks = chunk_pages(document_text.pages, settings.chunking, counter)
    return content, checksum, document_text, chunks


async def ingest_file(
    session: AsyncSession,
    s3: "S3Client",
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    path: Path,
    counter: TokenCounter,
) -> IngestResult:
    """Ingest ``path`` for ``tenant_id``. Raises ``ExtractionError`` for unusable
    files, ``DocumentCancelledError`` for a file whose document is cancelled and
    ``DocumentBusyError`` for one whose job isn't finished.

    Does not commit (see the module docstring).
    """
    mime_type = MIME_TYPES_BY_SUFFIX.get(path.suffix.lower())
    if mime_type is None:
        raise ExtractionError("UNSUPPORTED_TYPE", f"Unsupported file type {path.suffix!r}.")

    # Pure steps first: a file we can't read fails here, before any write.
    # They block (file I/O, PDF parsing, tokenizing), so they run in a worker
    # thread; on the event loop they would stall everything else.
    prepared = await asyncio.to_thread(_read_and_chunk, path, mime_type, settings, counter)
    content, checksum, document_text, chunks = prepared

    version = await find_live_version(session, tenant_id, checksum)
    reused = version is not None
    if version is not None:
        document = await session.get_one(Document, version.document_id)
        if document.status == DocumentStatus.CANCELLED.value:
            raise DocumentCancelledError(document.id)
        job = await _unfinished_job(session, version)
        if job is not None:
            raise DocumentBusyError(job.id, job.status)
    if version is None:
        # Same bytes not seen before in this tenant: register a new document.
        document_id, version_id = new_id(), new_id()
        key = storage_key(tenant_id, document_id, version_id)
        # Upload before the database rows exist. If the upload fails, nothing
        # points at a missing object. If the commit fails afterwards, an
        # unreferenced object is left over: harmless, and cleanable later.
        await asyncio.to_thread(
            s3.put_object,
            Bucket=settings.s3_bucket,
            Key=key,
            Body=content,
            ContentType=mime_type,
        )
        session.add(Document(id=document_id, tenant_id=tenant_id, title=path.stem))
        # documents and document_versions reference each other, so make the
        # INSERT order explicit: document first, then the version, then chunks.
        await session.flush()
        version = DocumentVersion(
            id=version_id,
            tenant_id=tenant_id,
            document_id=document_id,
            version_number=1,
            checksum_sha256=checksum,
            size_bytes=len(content),
            mime_type=mime_type,
            original_filename=path.name,
            storage_key=key,
            # PROCESSING until index_version (W4) has written its vectors; then ACTIVE.
            status=VersionStatus.PROCESSING.value,
        )
        session.add(version)
        await session.flush()

    version.page_count = document_text.page_count
    version.pipeline_version = pipeline_version(settings)
    await save_chunks(session, version, chunks)

    log.info(
        "ingest.chunked",
        tenant_id=str(tenant_id),
        document_id=str(version.document_id),
        version_id=str(version.id),
        reused=reused,
        pages=document_text.page_count,
        chunks=len(chunks),
    )
    return IngestResult(
        document_id=version.document_id,
        version_id=version.id,
        reused=reused,
        page_count=document_text.page_count,
        chunks=chunks,
    )


class Extractor(Protocol):
    """Turns a stored file into page text. Production: ``IsolatedExtractor``."""

    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument: ...
