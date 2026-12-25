"""W2b: ingest one local file for one tenant (walking skeleton, run from the CLI).

    checksum → known version? ─ yes → reuse it (K2)
                              └ no  → new document + version
    → extract → chunk → upload the original to object storage (new files only)
    → save chunks, in the caller's transaction
    then the caller commits and calls ``index_version`` (W4, app/ingestion/indexing.py)

Production order differs (docs/ingestion-workflow.md §1): the API uploads and
registers first, then a Celery worker extracts and chunks (H1/H2). Here every
step runs in one process, so the pure steps (extract, chunk) run first and a
file that can't be read writes nothing anywhere.

The caller commits. Registration, the version update and the chunk replace are
then one transaction: after a crash there is either a fully ingested version
or nothing.
"""

import asyncio
import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.ids import new_id
from app.db.models import Document, DocumentStatus, DocumentVersion, VersionStatus
from app.ingestion.chunk_store import save_chunks
from app.ingestion.chunking import Chunk, TokenCounter, chunk_pages
from app.ingestion.extraction import (
    MIME_TYPES_BY_SUFFIX,
    ExtractedDocument,
    ExtractionError,
    extract_document,
)
from app.ingestion.upload import ReceivedUpload

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = structlog.get_logger(__name__)

# Versions in these states don't count as "already ingested" (same rule as the
# partial unique index uq_document_versions_tenant_checksum_live).
_DEAD_STATES = (VersionStatus.DELETED.value, VersionStatus.FAILED.value)
LIVE_CHECKSUM_CONSTRAINT = "uq_document_versions_tenant_checksum_live"


class DocumentCancelledError(Exception):
    """The file belongs to a cancelled document. Only a restore brings it back (CG rule 2)."""

    def __init__(self, document_id: uuid.UUID) -> None:
        super().__init__(f"document {document_id} is cancelled")
        self.document_id = document_id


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


def _read_and_chunk(
    path: Path, mime_type: str, settings: Settings, counter: TokenCounter
) -> tuple[bytes, bytes, ExtractedDocument, list[Chunk]]:
    # The whole file in memory is fine for a CLI and FAA manuals (a few MB).
    # The upload API (H1) streams and hashes in fixed-size pieces instead.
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
    files and ``DocumentCancelledError`` for a file whose document is cancelled.

    Does not commit (see the module docstring).
    """
    mime_type = MIME_TYPES_BY_SUFFIX.get(path.suffix.lower())
    if mime_type is None:
        raise ExtractionError("UNSUPPORTED_TYPE", f"Unsupported file type {path.suffix!r}.")

    # Pure steps first: a file we can't read fails here, before any write.
    # They block (file I/O, PDF parsing, tokenizing), so they run in a worker
    # thread; on the event loop they would stall every other request (H1).
    prepared = await asyncio.to_thread(_read_and_chunk, path, mime_type, settings, counter)
    content, checksum, document_text, chunks = prepared

    version = await find_live_version(session, tenant_id, checksum)
    reused = version is not None
    if version is not None:
        document = await session.get_one(Document, version.document_id)
        if document.status == DocumentStatus.CANCELLED.value:
            raise DocumentCancelledError(document.id)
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


# --- H1: uploads through the API ------------------------------------------------


class Extractor(Protocol):
    """Turns a stored file into page text. Production: ``IsolatedExtractor``."""

    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument: ...


@dataclass(frozen=True, slots=True)
class UploadResult:
    outcome: Literal["created", "duplicate"]
    document_id: uuid.UUID
    version_id: uuid.UUID
    chunks: tuple[Chunk, ...] = ()  # "created" only: what the caller indexes next (W4)


def _violated_constraint(error: IntegrityError) -> str | None:
    """The constraint Postgres named in the error (psycopg 3 puts it in ``diag``)."""
    diag = getattr(error.orig, "diag", None)
    name: str | None = getattr(diag, "constraint_name", None)
    return name


async def ingest_upload(
    session: AsyncSession,
    s3: "S3Client",
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    upload: ReceivedUpload,
    extractor: Extractor,
    counter: TokenCounter,
) -> UploadResult:
    """Ingest one uploaded file inline (H1). Does not commit; the caller does.

    The session must hold no pending writes: after the duplicate check this
    ends the session's (read-only) transaction, so no pooled connection is held
    while parsing, which can take up to the extraction timeout (finding F1).

    Order, cheapest first:

    1. **Duplicate?** The checksum was computed while streaming, so a known
       file answers ``duplicate`` before any parsing (decisions U3 and P1).
       Unlike the CLI (K2), a duplicate is not re-chunked: re-uploading the
       same file must not be a way to burn CPU.
    2. **Extract** in a killable child process (U6). An ``ExtractionError``
       propagates and nothing has been written anywhere (U5).
    3. **Chunk**, then **upload** the original before any row points at it.
    4. **Register.** Two identical uploads can both pass step 1. The partial
       unique index ``uq_document_versions_tenant_checksum_live`` lets one win;
       the loser's INSERT waits for the winner's transaction, then fails, and
       we answer ``duplicate`` with the winner's IDs (lesson L3). Only *that*
       constraint is treated as a duplicate; any other integrity error is a
       bug and is raised. The loser leaves an orphaned object behind
       (harmless, cleanable, as in W2b).
    """
    existing = await find_live_version(session, tenant_id, upload.checksum_sha256)
    if existing is not None:
        return UploadResult("duplicate", existing.document_id, existing.id)
    # Give the connection back to the pool before the slow part; the session
    # opens a new transaction (and borrows a connection) at its next query.
    await session.rollback()

    document_text = await extractor.extract(upload.path, upload.mime_type)
    chunks = await asyncio.to_thread(chunk_pages, document_text.pages, settings.chunking, counter)

    document_id, version_id = new_id(), new_id()
    key = storage_key(tenant_id, document_id, version_id)
    # upload_file streams from disk (multipart for large files): the file is
    # never read into memory as a whole.
    await asyncio.to_thread(
        s3.upload_file,
        str(upload.path),
        settings.s3_bucket,
        key,
        ExtraArgs={"ContentType": upload.mime_type},
    )

    version = DocumentVersion(
        id=version_id,
        tenant_id=tenant_id,
        document_id=document_id,
        version_number=1,
        checksum_sha256=upload.checksum_sha256,
        size_bytes=upload.size_bytes,
        mime_type=upload.mime_type,
        original_filename=upload.filename,
        storage_key=key,
        status=VersionStatus.PROCESSING.value,  # ACTIVE once index_version has run (W4)
        page_count=document_text.page_count,
        pipeline_version=pipeline_version(settings),
    )
    try:
        # A savepoint: if the INSERT loses the race, only this block is undone
        # and the session stays usable for reading the winner.
        async with session.begin_nested():
            title = Path(upload.filename).stem or upload.filename
            session.add(Document(id=document_id, tenant_id=tenant_id, title=title))
            await session.flush()  # documents and versions reference each other
            session.add(version)
            # SQLAlchemy sends the INSERT here, not at commit: this is where a
            # racing upload's uncommitted row makes us wait, then fail.
            await session.flush()
    except IntegrityError as error:
        if _violated_constraint(error) != LIVE_CHECKSUM_CONSTRAINT:
            raise
        winner = await find_live_version(session, tenant_id, upload.checksum_sha256)
        if winner is None:  # the winner failed or was deleted meanwhile: don't guess
            raise
        log.info(
            "ingest.upload_race_lost",
            tenant_id=str(tenant_id),
            document_id=str(winner.document_id),
            orphaned_key=key,
        )
        return UploadResult("duplicate", winner.document_id, winner.id)

    await save_chunks(session, version, chunks)
    log.info(
        "ingest.uploaded",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        version_id=str(version_id),
        mime_type=upload.mime_type,
        bytes=upload.size_bytes,
        pages=document_text.page_count,
        chunks=len(chunks),
    )
    return UploadResult("created", document_id, version_id, tuple(chunks))
