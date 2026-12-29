"""Persist a version's chunks: idempotent and atomic (docs/ingestion-workflow.md §5).

* **Idempotent:** saving the same version again replaces its chunks instead of
  adding to them. The old rows are deleted first, so a re-run that produces
  fewer chunks (40 → 25) leaves no stale rows behind.
* **Atomic:** the DELETE and the INSERT run in the caller's transaction. If
  anything fails before COMMIT, Postgres rolls both back and readers keep
  seeing the old chunks: never zero, never a mix.
* **Deterministic IDs (D-7):** a chunk's ID depends only on its version and
  position, so W4 can reuse it as the Qdrant point ID and a retried upsert
  overwrites the same point instead of adding a duplicate.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DocumentChunk, DocumentVersion
from app.ingestion.chunking import Chunk

# Fixed forever. Changing it changes every chunk ID and orphans every Qdrant
# point (tests/unit/test_chunk_ids.py pins it).
CHUNK_ID_NAMESPACE = uuid.UUID("5d99eda9-fae4-4483-97de-8f7d06a73a05")


def chunk_id(document_version_id: uuid.UUID, chunk_index: int) -> uuid.UUID:
    """``uuid5(NAMESPACE, "<version_id>:<chunk_index>")``: same input, same ID."""
    if chunk_index < 0:
        raise ValueError(f"chunk_index must be >= 0, got {chunk_index}")
    return uuid.uuid5(CHUNK_ID_NAMESPACE, f"{document_version_id}:{chunk_index}")


async def save_chunks(
    session: AsyncSession, version: DocumentVersion, chunks: Sequence[Chunk]
) -> int:
    """Replace ``version``'s chunks with ``chunks``. Returns how many were saved.

    Does not commit: the caller commits once, so this replace (and, from H2
    on, the job's move to EMBEDDING) is a single transaction.
    """
    await session.execute(
        delete(DocumentChunk).where(
            DocumentChunk.tenant_id == version.tenant_id,
            DocumentChunk.document_version_id == version.id,
        )
    )
    if chunks:
        # One INSERT statement with many parameter sets ("executemany"), not
        # one ORM object per chunk: faster, and nothing to track afterwards.
        await session.execute(
            insert(DocumentChunk),
            [
                {
                    "id": chunk_id(version.id, chunk.chunk_index),
                    "tenant_id": version.tenant_id,
                    "document_id": version.document_id,
                    "document_version_id": version.id,
                    "chunk_index": chunk.chunk_index,
                    "content": chunk.content,
                    "token_count": chunk.token_count,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "section_path": chunk.section_path,
                }
                for chunk in chunks
            ],
        )
    return len(chunks)


async def load_chunks(
    session: AsyncSession, tenant_id: uuid.UUID, version_id: uuid.UUID
) -> list[Chunk]:
    """The saved chunks in document order, so embedding needs no second read of the file."""
    rows = await session.scalars(
        select(DocumentChunk)
        .where(
            DocumentChunk.tenant_id == tenant_id,
            DocumentChunk.document_version_id == version_id,
        )
        .order_by(DocumentChunk.chunk_index)
    )
    return [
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
