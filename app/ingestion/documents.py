"""Read a tenant's documents and jobs (H1, lesson L4, decision U4; H2 rule 5).

The tenant is part of the query itself, never a check after it: another
tenant's row is never loaded, so nothing added between "fetch" and "check"
(a log line, an error message, a delete) can ever touch it, and "missing"
and "not yours" are one code path with one answer. What you never load, you
can never leak.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Document, DocumentStatus, DocumentVersion, IngestionJob, VersionStatus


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


@dataclass(frozen=True)
class ListedDocument:
    id: uuid.UUID
    title: str
    created_at: datetime
    state: str


async def list_documents(
    session: AsyncSession, tenant_id: uuid.UUID, limit: int
) -> list[ListedDocument]:
    """The tenant's documents, newest first, each with one state in plain words (l3-8)."""
    current = aliased(DocumentVersion)
    latest = (
        select(DocumentVersion.status, DocumentVersion.original_filename)
        .where(
            DocumentVersion.document_id == Document.id,
            DocumentVersion.tenant_id == Document.tenant_id,
        )
        .order_by(DocumentVersion.version_number.desc())
        .limit(1)
        .lateral()
    )
    rows = await session.execute(
        select(Document, current.status, latest.c.status, latest.c.original_filename)
        .select_from(Document)
        .join(latest, true())
        .outerjoin(
            current,
            and_(
                current.id == Document.current_version_id, current.tenant_id == Document.tenant_id
            ),
        )
        .where(Document.tenant_id == tenant_id, Document.deleted_at.is_(None))
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit)
    )
    return [
        ListedDocument(
            id=document.id,
            title=document.title or filename,
            created_at=document.created_at,
            state=_state(document.status, in_use, newest),
        )
        for document, in_use, newest, filename in rows
    ]


def _state(document: str, version_in_use: str | None, newest_version: str) -> str:
    if document == DocumentStatus.CANCELLED:
        return "cancelled"
    if version_in_use == VersionStatus.ACTIVE:
        return "used for answers"  # also while a newer version is processed, or after it failed
    return "failed" if newest_version == VersionStatus.FAILED else "not ready yet"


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
