"""Which indexed document is which FAA guide (EV S3).

A run only means something if the tenant holds exactly the dataset, processed
with today's settings. Documents are matched by the file's SHA-256, never by
title: a title is whatever the uploader called the file.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentStatus, DocumentVersion, VersionStatus


class CorpusError(Exception):
    """The tenant's documents are not the dataset; the message says what to fix."""


@dataclass(frozen=True, slots=True)
class ManifestDocument:
    doc_id: str
    sha256: str
    cancelled: bool


@dataclass(frozen=True, slots=True)
class Corpus:
    doc_ids: Mapping[uuid.UUID, str]  # document ID → manifest doc_id
    cancelled: frozenset[str]  # by the manifest: an answer must not rest on these
    cancelled_searchable: frozenset[str]  # of those, the ones this tenant can still find (CG)
    pipeline_version: str


async def load_corpus(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    manifest: list[ManifestDocument],
    pipeline_version: str,
) -> Corpus:
    """The tenant's documents, or ``CorpusError`` if they aren't the dataset.

    A guide the manifest calls cancelled may be cancelled here or not: the
    baseline ran with both still searchable. A valid guide must be active.
    """
    rows = (
        await session.execute(
            select(
                Document.id,
                Document.title,
                Document.status,
                DocumentVersion.checksum_sha256,
                DocumentVersion.pipeline_version,
            )
            .join(
                DocumentVersion,
                and_(
                    DocumentVersion.tenant_id == Document.tenant_id,
                    DocumentVersion.id == Document.current_version_id,
                ),
            )
            .where(
                Document.tenant_id == tenant_id,
                Document.status.in_([DocumentStatus.ACTIVE.value, DocumentStatus.CANCELLED.value]),
                Document.deleted_at.is_(None),
                DocumentVersion.status == VersionStatus.ACTIVE.value,
            )
        )
    ).all()

    by_checksum = {d.sha256: d.doc_id for d in manifest}
    doc_ids: dict[uuid.UUID, str] = {}
    cancelled = frozenset(d.doc_id for d in manifest if d.cancelled)
    searchable: set[str] = set()
    problems: list[str] = []
    for document_id, title, status, checksum, version in rows:
        doc_id = by_checksum.get(checksum.hex())
        if doc_id is None:
            problems.append(f"{title!r} is not part of the dataset")
        elif version != pipeline_version:
            problems.append(f"{doc_id} was chunked with {version}, not {pipeline_version}")
        elif status == DocumentStatus.CANCELLED.value and doc_id not in cancelled:
            problems.append(f"{doc_id} is cancelled in this tenant")
        else:
            doc_ids[document_id] = doc_id
            if status == DocumentStatus.ACTIVE.value:
                searchable.add(doc_id)
    present = {by_checksum.get(row.checksum_sha256.hex()) for row in rows}
    problems += [f"{d.doc_id} is not indexed" for d in manifest if d.doc_id not in present]
    if problems:
        raise CorpusError("; ".join(problems))
    return Corpus(doc_ids, cancelled, frozenset(cancelled & searchable), pipeline_version)
