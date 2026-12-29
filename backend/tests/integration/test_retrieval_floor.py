"""The search check (EV S5): did a change make search worse on the tuning questions?

Loads the saved passages and their vectors into real Postgres and Qdrant, cancels the guides the
FAA cancelled (CG) and runs the product's own ``search``. The vectors never
change, so any drop comes from our code (EV3).
Accepting a drop means lowering ``eval/retrieval_floor.json`` in the same pull
request, where a reviewer sees it.
"""

import csv
import json
import uuid
import warnings
from itertools import groupby
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.tenancy import TenantContext
from app.evaluation.metrics import (
    Page,
    Quote,
    RetrievedPages,
    RetrievedText,
    mean,
    recall_at_k,
    reciprocal_rank,
)
from app.evaluation.snapshot import below_floor, load_snapshot
from app.ingestion.cancellation import cancel_document
from app.ingestion.chunk_store import chunk_id, save_chunks
from app.ingestion.chunking import Chunk
from app.retrieval import search
from app.retrieval.chunks import PostgresChunkReader
from app.vectorstore import VectorPoint
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from tests.integration.factories import make_document, make_tenant, make_version

pytestmark = pytest.mark.integration

EVAL = Path("eval")
MANIFEST = Path("datasets/faa/manifest.csv")


def cancelled_guides() -> set[str]:
    manifest = csv.DictReader(MANIFEST.read_text(encoding="utf-8").splitlines())
    return {row["doc_id"] for row in manifest if row["status"] == "cancelled"}


async def test_search_is_not_worse_than_the_saved_scores(
    session_factory: async_sessionmaker[AsyncSession], vector_settings: Settings
) -> None:
    snapshot = load_snapshot(EVAL / "retrieval_snapshot.bin.gz")
    floor = json.loads((EVAL / "retrieval_floor.json").read_text(encoding="utf-8"))
    golden = map(json.loads, (EVAL / "golden_set.jsonl").read_text(encoding="utf-8").splitlines())
    evidence = {q["id"]: q["evidence"] for q in golden}
    cancelled = cancelled_guides()

    client = create_client(vector_settings)
    store = QdrantVectorStore(client, vector_settings.vector_store)
    scores: dict[str, list[float]] = {name: [] for name in floor}
    try:
        async with session_factory() as session:
            tenant = await make_tenant(session)
            doc_ids: dict[uuid.UUID, str] = {}
            rows = zip(snapshot.chunks, snapshot.chunk_vectors, strict=True)
            for doc_id, group in groupby(rows, key=lambda row: row[0].doc_id):
                document = await make_document(session, tenant.id)
                version = await make_version(session, tenant.id, document.id, status="ACTIVE")
                document.current_version_id = version.id
                doc_ids[document.id] = doc_id
                members = list(group)
                await save_chunks(
                    session,
                    version,
                    [
                        Chunk(
                            chunk_index=c.chunk_index,
                            content=c.content,
                            token_count=1,
                            page_start=c.page_start,
                            page_end=c.page_end,
                        )
                        for c, _ in members
                    ],
                )
                points = [
                    VectorPoint(
                        id=chunk_id(version.id, c.chunk_index),
                        vector=vector,
                        tenant_id=tenant.id,
                        document_id=document.id,
                        document_version_id=version.id,
                        chunk_index=c.chunk_index,
                    )
                    for c, vector in members
                ]
                for start in range(0, len(points), 200):
                    await store.upsert(points[start : start + 200])
            await session.commit()

            for document_id, name in doc_ids.items():
                if name in cancelled:
                    assert await cancel_document(
                        session, store, tenant_id=tenant.id, document_id=document_id
                    )

            context = TenantContext(tenant_id=tenant.id, tenant_slug="t", api_key_id=uuid.uuid4())
            for question_id, vector in snapshot.question_vectors.items():
                found = await search(
                    store,
                    PostgresChunkReader(session),
                    context,
                    vector,
                    dimensions=snapshot.dimensions,
                )
                quotes = [Quote(e["doc_id"], e["quote"]) for e in evidence[question_id]]
                texts = [RetrievedText(doc_ids[r.document_id], r.content) for r in found]
                scores["sentence_recall_at_5"].append(recall_at_k(quotes, texts, k=5))
                scores["sentence_mrr"].append(reciprocal_rank(quotes, texts, k=5))
                needed = [Page(e["doc_id"], e["page"]) for e in evidence[question_id]]
                pages = [
                    RetrievedPages(doc_ids[r.document_id], r.page_start, r.page_end) for r in found
                ]
                scores["page_recall_at_5"].append(recall_at_k(needed, pages, k=5))
                scores["page_mrr"].append(reciprocal_rank(needed, pages, k=5))
    finally:
        await client.close()

    measured = {name: mean(values) for name, values in scores.items()}
    assert below_floor(floor, measured) == []
    if below_floor(measured, floor):
        warnings.warn(f"search improved; raise the floor to {measured}", stacklevel=1)
