"""The Postgres side of search: fetch hits and the facts the check needs (spec §4.3).

One query for at most ``MAX_TOP_K`` IDs. The tenant condition is in the SQL,
so another tenant's row can never come back, even if a bad point ID did.
The visibility decision itself is made in ``search`` from the returned facts,
so each reason for a drop can be counted.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentChunk, DocumentVersion
from app.db.models.ingestion import DocumentStatus, VersionStatus
from app.retrieval.models import ChunkRow


class PostgresChunkReader:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def fetch(self, tenant_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID]) -> list[ChunkRow]:
        if not chunk_ids:
            return []
        statement = (
            select(
                DocumentChunk,
                Document.title,
                Document.current_version_id,
                Document.status,
                Document.deleted_at,
                DocumentVersion.status,
            )
            .join(
                Document,
                and_(
                    Document.tenant_id == DocumentChunk.tenant_id,
                    Document.id == DocumentChunk.document_id,
                ),
            )
            .join(
                DocumentVersion,
                and_(
                    DocumentVersion.tenant_id == DocumentChunk.tenant_id,
                    DocumentVersion.id == DocumentChunk.document_version_id,
                ),
            )
            .where(DocumentChunk.tenant_id == tenant_id, DocumentChunk.id.in_(chunk_ids))
        )
        rows = (await self._session.execute(statement)).all()
        return [
            ChunkRow(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                document_version_id=chunk.document_version_id,
                chunk_index=chunk.chunk_index,
                title=title,
                content=chunk.content,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                section_path=chunk.section_path,
                is_current_version=current_version_id == chunk.document_version_id,
                version_active=version_status == VersionStatus.ACTIVE,
                document_active=document_status == DocumentStatus.ACTIVE and deleted_at is None,
            )
            for chunk, title, current_version_id, document_status, deleted_at, version_status in (
                rows
            )
        ]
