"""Rebuild the saved passages and vectors behind the search check on GitHub (EV S5).

    uv run python -m scripts.build_retrieval_snapshot --tenant faa

Needed after a change of chunk size, chunking code, embedding model or tuning
questions, once the tenant holds the five guides ingested with that change.
Chunk vectors are read from Qdrant. Embedded again are only the questions (one
small request each) and guides cancelled in the tenant, whose vectors are gone:
the search check needs them, because it cancels those guides itself. The final
questions stay sealed: they are left out.
"""

import argparse
import asyncio
import csv
import sys
import uuid
from pathlib import Path

from sqlalchemy import select

from app.auth.service import get_tenant_by_slug
from app.core.config import Settings, get_settings
from app.db.models import Document, DocumentChunk
from app.db.session import create_engine, create_sessionmaker
from app.evaluation.corpus import CorpusError, ManifestDocument, load_corpus
from app.evaluation.golden_set import GoldenQuestion, validate_golden_set
from app.evaluation.snapshot import Snapshot, SnapshotChunk, save_snapshot
from app.ingestion.chunking import Chunk
from app.ingestion.embedding.batcher import embed_chunks
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.ingest import pipeline_version
from app.vectorstore.qdrant import create_client

MANIFEST = Path("datasets/faa/manifest.csv")
GOLDEN_SET = Path("eval/golden_set.jsonl")
SNAPSHOT = Path("eval/retrieval_snapshot.bin.gz")
_PAGE = 256


def read_dataset() -> tuple[list[dict[str, str]], list[GoldenQuestion]]:
    with MANIFEST.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    golden, errors = validate_golden_set(
        GOLDEN_SET.read_text(encoding="utf-8").splitlines(),
        {row["doc_id"]: row["status"] for row in rows},
    )
    if errors:
        raise CorpusError("the golden set has errors; run check-golden-set")
    return rows, golden


async def read_vectors(settings: Settings, ids: list[uuid.UUID]) -> dict[str, list[float]]:
    client = create_client(settings)
    vectors: dict[str, list[float]] = {}
    try:
        for start in range(0, len(ids), _PAGE):
            points = await client.retrieve(
                settings.vector_store.alias,
                ids=[str(i) for i in ids[start : start + _PAGE]],
                with_vectors=True,
            )
            for point in points:
                assert isinstance(point.vector, list)  # noqa: S101 - one unnamed vector per point
                vectors[str(point.id)] = [float(x) for x in point.vector]  # type: ignore[arg-type]
    finally:
        await client.close()
    return vectors


async def build(settings: Settings, tenant_slug: str) -> Snapshot:
    rows, golden = read_dataset()
    questions = {q.id: q.question for q in golden if q.split == "tuning" and q.answerable}

    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session:
            tenant = await get_tenant_by_slug(session, tenant_slug)
            if tenant is None:
                raise CorpusError(f"no tenant {tenant_slug!r}")
            manifest = [
                ManifestDocument(r["doc_id"], r["sha256"], r["status"] == "cancelled") for r in rows
            ]
            corpus = await load_corpus(session, tenant.id, manifest, pipeline_version(settings))
            chunks = (
                await session.scalars(
                    select(DocumentChunk)
                    .join(
                        Document, Document.current_version_id == DocumentChunk.document_version_id
                    )
                    .where(DocumentChunk.tenant_id == tenant.id)
                )
            ).all()
    finally:
        await engine.dispose()

    ordered = sorted(chunks, key=lambda c: (corpus.doc_ids[c.document_id], c.chunk_index))
    vectors = await read_vectors(settings, [c.id for c in ordered])
    provider = create_embedding_provider(settings)
    gone = [c for c in ordered if str(c.id) not in vectors]
    withdrawn = corpus.cancelled - corpus.cancelled_searchable
    if lost := {corpus.doc_ids[c.document_id] for c in gone} - withdrawn:
        raise CorpusError(f"vectors missing in Qdrant for {', '.join(sorted(lost))}")
    again = await embed_chunks(
        [
            Chunk(i, c.content, c.token_count, c.page_start, c.page_end, c.section_path)
            for i, c in enumerate(gone)
        ],
        provider,
        settings.embedding,
    )
    vectors |= {str(c.id): vector for c, vector in zip(gone, again, strict=True)}
    question_vectors = {}
    for question_id, text in questions.items():  # one by one, as a user's question is embedded
        ((_, question_vectors[question_id]),) = await provider.embed([text])
    return Snapshot(
        pipeline_version=corpus.pipeline_version,
        embedding_model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        chunks=tuple(
            SnapshotChunk(
                corpus.doc_ids[c.document_id], c.chunk_index, c.page_start, c.page_end, c.content
            )
            for c in ordered
        ),
        chunk_vectors=[vectors[str(c.id)] for c in ordered],
        questions=questions,
        question_vectors=question_vectors,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--tenant", required=True, help="slug of the tenant with the five guides")
    args = parser.parse_args()
    try:
        snapshot = asyncio.run(build(get_settings(), args.tenant))
    except CorpusError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    save_snapshot(snapshot, SNAPSHOT)
    print(f"{SNAPSHOT}: {len(snapshot.chunks)} chunks, {len(snapshot.questions)} questions")
    print("now run: uv run pytest -m integration tests/integration/test_retrieval_floor.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
