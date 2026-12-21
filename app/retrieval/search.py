"""Tenant-filtered vector search (W4, the owner's spec).

Spec: docs/specs/w4-vector-search.md. Flow: validate → query the vector store
with the tenant filter it builds itself → check every hit in Postgres
(tenant, current active version, active document) → return the survivors in
score order. Search never writes and never turns an outage into ``[]``.
"""

from collections import Counter
from collections.abc import Sequence

import structlog

from app.core.tenancy import TenantContext
from app.retrieval.models import MAX_TOP_K, ChunkReader, ChunkRow, SearchError, SearchResult
from app.vectorstore import VectorStore, VectorStoreUnavailableError

logger = structlog.get_logger(__name__)


async def search(
    store: VectorStore,
    chunks: ChunkReader,
    tenant: TenantContext,
    vector: Sequence[float],
    *,
    top_k: int = 5,
    dimensions: int,
) -> list[SearchResult]:
    # Rule 1: validate before any call.
    if not 1 <= top_k <= MAX_TOP_K:
        raise SearchError("INVALID_TOP_K", f"top_k must be 1 to {MAX_TOP_K}, got {top_k}")
    if len(vector) != dimensions:
        # Our own embedder makes the vector: a wrong length is a bug (500), not user input.
        raise ValueError(f"vector has {len(vector)} dimensions, expected {dimensions}")

    # Rule 2: the store adds the tenant filter itself, inside the search.
    try:
        hits = await store.query(tenant, vector, top_k)
    except VectorStoreUnavailableError as error:
        raise SearchError("VECTOR_STORE_UNAVAILABLE", "vector search is unavailable") from error
    if not hits:
        return []

    # Rule 3: Postgres decides what is visible. A database error propagates:
    # without the check nothing may be returned (fail closed).
    rows = {row.chunk_id: row for row in await chunks.fetch(tenant.tenant_id, [h.id for h in hits])}

    results: list[SearchResult] = []
    dropped: Counter[str] = Counter()
    for hit in hits:  # rule 5: keep the store's score order
        row = rows.get(hit.id)
        if row is None:  # unknown ID, or another tenant's (the reader never returns those)
            dropped["not_found"] += 1
            continue
        reason = _drop_reason(row)
        if reason is not None:
            dropped[reason] += 1
            continue
        results.append(_result(row, hit.score))

    if dropped:
        # Rule 4: count and log; never delete here, never search again to refill.
        logger.warning("search.dropped", tenant_id=str(tenant.tenant_id), **dropped)
    return results


def _drop_reason(row: ChunkRow) -> str | None:
    if not row.document_active:
        return "document_inactive"
    if not row.is_current_version:
        return "not_current"
    if not row.version_active:
        return "version_inactive"
    return None


def _result(row: ChunkRow, score: float) -> SearchResult:
    return SearchResult(
        chunk_id=row.chunk_id,
        document_id=row.document_id,
        document_version_id=row.document_version_id,
        chunk_index=row.chunk_index,
        title=row.title,
        content=row.content,
        page_start=row.page_start,
        page_end=row.page_end,
        section_path=row.section_path,
        score=score,
    )
