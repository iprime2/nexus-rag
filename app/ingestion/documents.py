"""Read a tenant's documents and jobs (H1, lesson L4, decision U4; H2 rule 5).

The tenant is part of the query itself, never a check after it: another
tenant's row is never loaded, so nothing added between "fetch" and "check"
(a log line, an error message, a delete) can ever touch it, and "missing"
and "not yours" are one code path with one answer. What you never load, you
can never leak.
"""

import uuid

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentVersion, IngestionJob


async def get_document(
    session: AsyncSession, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[Document, DocumentVersion] | None:
    """The tenant's document with its latest version, or ``None``.

    ``None`` both when the document doesn't exist and when it belongs to
    another tenant: callers can't tell the two apart, by design.
    """
    row = (
        await session.execute(
            select(Document, DocumentVersion)
            .join(
                DocumentVersion,
                and_(
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.tenant_id == Document.tenant_id,
                ),
            )
            .where(
                Document.id == document_id,
                Document.tenant_id == tenant_id,
                Document.deleted_at.is_(None),
            )
            .order_by(DocumentVersion.version_number.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    document, version = row
    return document, version


async def get_job(
    session: AsyncSession, tenant_id: uuid.UUID, job_id: uuid.UUID
) -> tuple[IngestionJob, uuid.UUID] | None:
    """The tenant's job with its document's ID. ``None`` as in ``get_document``."""
    row = (
        await session.execute(
            select(IngestionJob, DocumentVersion.document_id)
            .join(
                DocumentVersion,
                and_(
                    DocumentVersion.id == IngestionJob.document_version_id,
                    DocumentVersion.tenant_id == IngestionJob.tenant_id,
                ),
            )
            .where(IngestionJob.id == job_id, IngestionJob.tenant_id == tenant_id)
        )
    ).one_or_none()
    if row is None:
        return None
    job, document_id = row
    return job, document_id
