"""CG: take a cancelled document out of the search, and bring it back.

Spec: docs/specs/cg-cancelled-guides.md. A person decides (CG2); the vectors
leave Qdrant while the text and the file stay (CG1).

    cancel    status CANCELLED → commit → delete its vectors
    restore   embed the stored chunks → write the vectors → status ACTIVE

The order is what makes both safe. Search returns only documents that are
ACTIVE in Postgres, so cancelling hides the document at the commit, whatever
Qdrant still holds, and a restore shows it only once its vectors are back.

Known limit: a cancel and a restore of the same document at the same moment can
leave it active without vectors. Running ``restore`` won't notice; ``ingest`` of
the file repairs it.
"""

import uuid
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import Document, DocumentChunk, DocumentStatus, DocumentVersion
from app.ingestion.chunking import Chunk
from app.ingestion.embedding.models import EmbeddingError
from app.ingestion.embedding.provider import EmbeddingProvider
from app.ingestion.indexing import RETRYABLE_EMBEDDING, write_vectors
from app.vectorstore import VectorStore, VectorStoreUnavailableError

log = structlog.get_logger(__name__)


class CancellationError(Exception):
    """The document could not be cancelled or restored; its status is unchanged."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


async def cancel_document(
    session: AsyncSession, store: VectorStore, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> bool:
    """Mark the document as cancelled, then remove its vectors.

    ``True`` when both are done. ``False`` when Qdrant is unavailable: the
    document is already hidden, and calling this again removes the vectors.
    """
    async with session.begin():
        document = await _lock(session, tenant_id, document_id)
        if document.current_version_id is None:
            raise CancellationError(
                "DOCUMENT_NOT_INDEXED", "The document isn't in the search, so nothing to cancel."
            )
        document.status = DocumentStatus.CANCELLED.value
        versions = (
            await session.scalars(
                select(DocumentVersion.id).where(
                    DocumentVersion.tenant_id == tenant_id,
                    DocumentVersion.document_id == document_id,
                )
            )
        ).all()

    ids = {"tenant_id": str(tenant_id), "document_id": str(document_id)}
    try:
        # Every version: an earlier clean-up may have failed too (VD4).
        for version_id in versions:
            await store.delete_version(tenant_id, version_id)
    except VectorStoreUnavailableError:
        log.warning("document.cancelled", **ids, vectors_removed=False)
        return False
    log.info("document.cancelled", **ids, vectors_removed=True)
    return True


async def restore_document(
    session: AsyncSession,
    store: VectorStore,
    provider: EmbeddingProvider,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> int:
    """Make a cancelled document searchable again. Returns the vectors written
    (0 when it was active already). Raises ``CancellationError``."""
    async with session.begin():
        document = await _lock(session, tenant_id, document_id)
        if document.status == DocumentStatus.ACTIVE.value:
            return 0
        version_id = document.current_version_id
        assert version_id is not None  # noqa: S101 - cancelling requires a current version
        rows = await session.scalars(
            select(DocumentChunk)
            .where(
                DocumentChunk.tenant_id == tenant_id,
                DocumentChunk.document_version_id == version_id,
            )
            .order_by(DocumentChunk.chunk_index)
        )
        chunks = [
            Chunk(
                chunk_index=row.chunk_index,
                content=row.content,
                token_count=row.token_count,
                page_start=row.page_start,
                page_end=row.page_end,
                section_path=row.section_path,
            )
            for row in rows
        ]

    # No transaction while embedding (VD5).
    try:
        written = await write_vectors(
            store,
            provider,
            settings,
            tenant_id=tenant_id,
            document_id=document_id,
            version_id=version_id,
            chunks=chunks,
        )
    except EmbeddingError as error:
        raise CancellationError(
            error.code, error.message, retryable=error.code in RETRYABLE_EMBEDDING
        ) from error
    except VectorStoreUnavailableError as error:
        raise CancellationError(
            "VECTOR_STORE_UNAVAILABLE", "The vector store is unavailable.", retryable=True
        ) from error

    try:
        async with session.begin():
            document = await _lock(session, tenant_id, document_id)
            if document.current_version_id != version_id:
                raise _changed()
            version = await session.get_one(DocumentVersion, version_id)
            version.indexed_at = datetime.now(UTC)
            version.embedding_model = settings.embedding_model
            document.status = DocumentStatus.ACTIVE.value
    except CancellationError as error:  # deleted or re-indexed while we were embedding
        try:
            await store.delete_version(tenant_id, version_id)
        except VectorStoreUnavailableError:
            log.warning(
                "index.cleanup_failed", tenant_id=str(tenant_id), version_id=str(version_id)
            )
        raise _changed() from error

    log.info(
        "document.restored", tenant_id=str(tenant_id), document_id=str(document_id), points=written
    )
    return written


def _changed() -> CancellationError:
    return CancellationError(
        "DOCUMENT_CHANGED", "The document changed while it was being restored.", retryable=True
    )


async def _lock(session: AsyncSession, tenant_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    """The tenant's document, locked. Missing, deleted and another tenant's
    documents are one case with one answer (lesson L4)."""
    document: Document | None = await session.scalar(
        select(Document)
        .where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
            Document.status.in_([DocumentStatus.ACTIVE.value, DocumentStatus.CANCELLED.value]),
            Document.deleted_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if document is None:
        raise CancellationError("DOCUMENT_NOT_FOUND", "This tenant has no such document.")
    return document
