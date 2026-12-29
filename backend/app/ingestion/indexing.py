"""W4 S5: embed a version's chunks, write their vectors, then make it searchable.

Owner decisions (docs/learning/04-vector-search-concepts.md): VD2 (indexing
runs right after chunking), VD4 (old points deleted after the switch, best
effort), VD5 (two transactions), VD6 (a failure marks the version FAILED).

    transaction 1 (caller)   chunks saved, version PROCESSING → commit
    no transaction held      embed (W3 batcher) → upsert points
    transaction 2 (here)     version ACTIVE, the previous current version
                             SUPERSEDED, documents.current_version_id switched
    after the commit         delete the previous version's points (best effort)

Why no transaction while embedding (VD5): it can take tens of seconds with
retries. Holding a pooled connection that long starves other requests
(finding F1), and an open INSERT holds the duplicate-check index lock.

The two stores disagree for a moment at each arrow. That is safe because
Postgres decides visibility at read time: search drops points of a version
that is not ACTIVE and current, whatever Qdrant returns.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import Document, DocumentStatus, DocumentVersion, VersionStatus
from app.ingestion.chunk_store import chunk_id
from app.ingestion.chunking import Chunk
from app.ingestion.embedding.batcher import embed_chunks
from app.ingestion.embedding.models import EmbeddingError, Vector
from app.ingestion.embedding.provider import EmbeddingProvider
from app.vectorstore import VectorPoint, VectorStore, VectorStoreUnavailableError

log = structlog.get_logger(__name__)

# Embedding failures worth trying again later; the others need a fix first.
RETRYABLE_EMBEDDING = frozenset({"EMBEDDING_RATE_LIMITED", "EMBEDDING_UNAVAILABLE"})
# A version in one of these states is never made ACTIVE again.
_DEAD = (VersionStatus.FAILED.value, VersionStatus.DELETED.value)
_INDEXABLE = (DocumentStatus.ACTIVE.value, DocumentStatus.CANCELLED.value)


class IndexingError(Exception):
    """Indexing failed; the version was marked FAILED unless it was already ACTIVE.

    ``retryable``: True when trying again later can work (provider or Qdrant
    outage), so the API answers 503; False when it needs a fix (bad key).
    """

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class IndexResult:
    version_id: uuid.UUID
    points: int
    superseded_version_id: uuid.UUID | None


async def index_version(
    session: AsyncSession,
    store: VectorStore,
    provider: EmbeddingProvider,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    chunks: Sequence[Chunk],
) -> IndexResult:
    """Index a version whose chunks are committed. Commits its own transaction.

    Raises ``IndexingError``. Running it again for the same version is safe:
    point IDs are chunk IDs, so the upsert overwrites (VS3).
    """
    if session.in_transaction():
        # VD5: embedding can take tens of seconds; never hold a connection meanwhile.
        raise RuntimeError("commit the chunks before indexing")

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
        await _mark_failed(session, store, tenant_id, version_id, error.code)
        raise IndexingError(
            error.code, error.message, retryable=error.code in RETRYABLE_EMBEDDING
        ) from error
    except VectorStoreUnavailableError as error:
        await _mark_failed(session, store, tenant_id, version_id, "VECTOR_STORE_UNAVAILABLE")
        raise IndexingError(
            "VECTOR_STORE_UNAVAILABLE", "The vector store is unavailable.", retryable=True
        ) from error

    async with session.begin():
        activated = await activate_version(session, settings, tenant_id, document_id, version_id)
    if activated is None:  # document or version gone meanwhile: undo, don't activate
        await _mark_failed(session, store, tenant_id, version_id, "VERSION_NOT_INDEXABLE")
        raise IndexingError(
            "VERSION_NOT_INDEXABLE",
            "The document was deleted or the version failed while it was being indexed.",
            retryable=False,
        )
    superseded = activated.previous if activated.previous != version_id else None

    if superseded is not None:
        # VD4: search already drops these points (not current); a later
        # cleanup can remove them. Never fail an indexed version for this.
        await delete_vectors_best_effort(store, tenant_id, superseded)
    if activated.cancelled:
        # CG rule 8: cancelled while we were embedding. Search already hides the
        # document, but its vectors would take places in the top k.
        await delete_vectors_best_effort(store, tenant_id, version_id)
        raise IndexingError(
            "DOCUMENT_CANCELLED",
            "The document was cancelled while it was being indexed.",
            retryable=False,
        )

    log.info(
        "index.completed",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        version_id=str(version_id),
        points=written,
        superseded_version_id=str(superseded) if superseded else None,
    )
    return IndexResult(version_id, written, superseded)


async def write_vectors(
    store: VectorStore,
    provider: EmbeddingProvider,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    chunks: Sequence[Chunk],
) -> int:
    """Embed the chunks and write their points. Returns how many were written.

    Changes nothing in Postgres, so the points stay invisible until the caller
    makes the document and version active.
    """
    vectors = await embed_chunks(chunks, provider, settings.embedding)
    await upsert_vectors(
        store,
        tenant_id=tenant_id,
        document_id=document_id,
        version_id=version_id,
        chunks=chunks,
        vectors=vectors,
    )
    return len(vectors)


async def upsert_vectors(
    store: VectorStore,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    chunks: Sequence[Chunk],
    vectors: Sequence[Vector],
) -> None:
    """Point IDs are chunk IDs, so writing the same version twice adds nothing (VS3)."""
    await store.upsert(
        [
            VectorPoint(
                id=chunk_id(version_id, chunk.chunk_index),
                vector=vector,
                tenant_id=tenant_id,
                document_id=document_id,
                document_version_id=version_id,
                chunk_index=chunk.chunk_index,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
    )


async def delete_vectors_best_effort(
    store: VectorStore, tenant_id: uuid.UUID, version_id: uuid.UUID
) -> None:
    try:
        await store.delete_version(tenant_id, version_id)
    except VectorStoreUnavailableError:
        log.warning("index.cleanup_failed", tenant_id=str(tenant_id), version_id=str(version_id))


@dataclass(frozen=True, slots=True)
class Activated:
    previous: uuid.UUID  # the version that was current; this version's own ID when none was
    cancelled: bool  # the document is CANCELLED, so its current version stays hidden


async def activate_version(
    session: AsyncSession,
    settings: Settings,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> Activated | None:
    """Inside the caller's transaction. ``None`` if the version can't be activated.

    The caller commits, so a worker (H2) finishes its job in the same transaction.

    A cancelled document still gets its version switched: failing the version
    would free the file's checksum, and uploading it again would then create a
    second, valid copy of a cancelled guide (CG rule 2).
    """
    # Lock the document first, then the version: one order for every writer,
    # so two switches on the same document wait instead of deadlocking.
    document = await session.scalar(
        select(Document)
        .where(Document.tenant_id == tenant_id, Document.id == document_id)
        .with_for_update()
    )
    version = await session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.tenant_id == tenant_id, DocumentVersion.id == version_id)
        .with_for_update()
    )
    if (
        document is None
        or version is None
        or document.status not in _INDEXABLE
        or document.deleted_at is not None
        or version.status in _DEAD
    ):
        return None

    previous = document.current_version_id
    if previous is not None and previous != version_id:
        old = await session.scalar(
            select(DocumentVersion)
            .where(DocumentVersion.tenant_id == tenant_id, DocumentVersion.id == previous)
            .with_for_update()
        )
        if old is not None:
            old.status = VersionStatus.SUPERSEDED.value
    version.status = VersionStatus.ACTIVE.value
    version.indexed_at = datetime.now(UTC)
    version.embedding_model = settings.embedding_model
    document.current_version_id = version_id
    cancelled = document.status == DocumentStatus.CANCELLED.value
    return Activated(previous or version_id, cancelled)


async def _mark_failed(
    session: AsyncSession,
    store: VectorStore,
    tenant_id: uuid.UUID,
    version_id: uuid.UUID,
    code: str,
) -> None:
    """VD6: FAILED frees the checksum, so uploading the file again is the retry.

    A version that is already ACTIVE (a re-index) keeps serving: its status and
    its points are left alone.
    """
    async with session.begin():
        version = await session.scalar(
            select(DocumentVersion)
            .where(DocumentVersion.tenant_id == tenant_id, DocumentVersion.id == version_id)
            .with_for_update()
        )
        was_active = version is not None and version.status == VersionStatus.ACTIVE.value
        if version is not None and not was_active:
            version.status = VersionStatus.FAILED.value
    log.warning(
        "index.failed",
        tenant_id=str(tenant_id),
        version_id=str(version_id),
        code=code,
        kept_active=was_active,
    )
    if was_active:
        return
    # Points of a FAILED version are never returned; removing them saves space.
    await delete_vectors_best_effort(store, tenant_id, version_id)
