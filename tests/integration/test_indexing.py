"""W4 S5: ingest → embed → index → version ACTIVE, against real Postgres.

Owner decisions VD5-VD7 (2026-12-21): two transactions with no connection held
while embedding (VD5), a failed version is marked FAILED so re-uploading is the
retry (VD6), and the provider is chosen by a setting (VD7). The vector store is
the in-memory fake here, except in the last test, which uses real Qdrant.
"""

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.tenancy import TenantContext
from app.db.models import Document, DocumentStatus, DocumentVersion, VersionStatus
from app.ingestion.chunk_store import chunk_id, save_chunks
from app.ingestion.chunking import Chunk
from app.ingestion.embedding.fake import FakeEmbeddingProvider, fake_vector
from app.ingestion.embedding.models import ProviderError
from app.ingestion.indexing import IndexingError, index_version
from app.ingestion.ingest import IngestResult, ingest_file
from app.retrieval import search
from app.retrieval.chunks import PostgresChunkReader
from app.vectorstore import VectorStore, VectorStoreUnavailableError
from app.vectorstore.fake import InMemoryVectorStore
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from tests.integration.factories import WordCounter, make_version

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

PARAGRAPH = "Check the engine oil level before every flight and top it up to the full mark."
TEXT = "\f".join(f"Page {n}. {PARAGRAPH} {PARAGRAPH}" for n in range(1, 3))
DIMS = 8


@pytest.fixture
def index_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"embedding_dimensions": DIMS})


@pytest.fixture
def manual(tmp_path: Path) -> Path:
    path = tmp_path / "oil-manual.txt"
    path.write_text(TEXT, encoding="utf-8")
    return path


def context(tenant_id: uuid.UUID) -> TenantContext:
    return TenantContext(tenant_id=tenant_id, tenant_slug="t", api_key_id=uuid.uuid4())


async def ingest_and_index(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    path: Path,
    store: VectorStore,
    provider: FakeEmbeddingProvider | None = None,
) -> IngestResult:
    """What the CLI does: transaction 1 (chunks) commits, then index_version."""
    async with session_factory() as session:
        result = await ingest_file(
            session, s3, settings, tenant_id=tenant_id, path=path, counter=WordCounter()
        )
        await session.commit()
        await index_version(
            session,
            store,
            provider or FakeEmbeddingProvider(DIMS),
            settings,
            tenant_id=tenant_id,
            document_id=result.document_id,
            version_id=result.version_id,
            chunks=result.chunks,
        )
    return result


async def load(session_factory: Factory, result: IngestResult) -> tuple[Document, DocumentVersion]:
    async with session_factory() as session:
        document = await session.get_one(Document, result.document_id)
        version = await session.get_one(DocumentVersion, result.version_id)
        return document, version


# ---------------------------------------------------------------- happy path


async def test_indexing_makes_the_version_current_and_searchable(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    result = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)

    document, version = await load(session_factory, result)
    assert version.status == VersionStatus.ACTIVE.value
    assert version.indexed_at is not None
    assert version.embedding_model == index_settings.embedding_model
    assert document.current_version_id == version.id
    # One point per chunk, ID = chunk ID, so a retry overwrites (VS3).
    assert set(store.points) == {chunk_id(version.id, c.chunk_index) for c in result.chunks}
    assert {p.tenant_id for p in store.points.values()} == {tenant_id}

    first = result.chunks[0]
    async with session_factory() as session:
        hits = await search(
            store,
            PostgresChunkReader(session),
            context(tenant_id),
            fake_vector(first.content, DIMS),
            top_k=3,
            dimensions=DIMS,
        )
    assert hits[0].chunk_id == chunk_id(version.id, first.chunk_index)
    assert hits[0].content == first.content


async def test_indexing_twice_writes_the_same_points(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    first = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    # The CLI re-ingests a known file (K2) and indexes it again: same IDs, no growth.
    again = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)

    assert again.reused and again.version_id == first.version_id
    assert len(store.points) == len(first.chunks)


async def test_index_version_refuses_an_open_transaction(
    session_factory: Factory,
    index_settings: Settings,
    tenant_id: uuid.UUID,
) -> None:
    # VD5: embedding can take tens of seconds; a connection must not be held.
    async with session_factory() as session:
        await session.execute(select(1))  # opens a transaction
        with pytest.raises(RuntimeError, match="commit"):
            await index_version(
                session,
                InMemoryVectorStore(),
                FakeEmbeddingProvider(DIMS),
                index_settings,
                tenant_id=tenant_id,
                document_id=uuid.uuid4(),
                version_id=uuid.uuid4(),
                chunks=[],
            )


# ---------------------------------------------------------------- failures (VD6)


async def test_vector_store_down_marks_the_version_failed_and_reupload_retries(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    store.unavailable = True
    with pytest.raises(IndexingError) as caught:
        await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    assert caught.value.code == "VECTOR_STORE_UNAVAILABLE"
    assert caught.value.retryable

    async with session_factory() as session:
        failed = await session.scalar(
            select(DocumentVersion).where(DocumentVersion.tenant_id == tenant_id)
        )
        assert failed is not None
        assert failed.status == VersionStatus.FAILED.value
        document = await session.get_one(Document, failed.document_id)
        assert document.current_version_id is None

    # FAILED is not "already ingested", so the same file goes through again.
    store.unavailable = False
    retry = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    assert not retry.reused
    assert retry.version_id != failed.id
    _, version = await load(session_factory, retry)
    assert version.status == VersionStatus.ACTIVE.value


async def test_an_embedding_failure_marks_failed_and_writes_no_points(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    bad_key = ProviderError("unauthorized", retryable=False, status=401)
    with pytest.raises(IndexingError) as caught:
        await ingest_and_index(
            session_factory,
            s3,
            index_settings,
            tenant_id,
            manual,
            store,
            FakeEmbeddingProvider(DIMS, outcomes=[bad_key]),
        )
    assert caught.value.code == "EMBEDDING_REJECTED"
    assert not caught.value.retryable
    assert store.points == {}


async def test_an_exhausted_embedding_retry_is_retryable(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    one_try = index_settings.model_copy(update={"embedding_max_attempts": 1})
    down = ProviderError("unavailable", retryable=True, status=503)
    with pytest.raises(IndexingError) as caught:
        await ingest_and_index(
            session_factory,
            s3,
            one_try,
            tenant_id,
            manual,
            InMemoryVectorStore(),
            FakeEmbeddingProvider(DIMS, outcomes=[down]),
        )
    assert caught.value.code == "EMBEDDING_UNAVAILABLE"
    assert caught.value.retryable


async def test_a_failed_reindex_keeps_an_active_version_searchable(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    first = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    points = dict(store.points)

    store.unavailable = True
    with pytest.raises(IndexingError):
        await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)

    document, version = await load(session_factory, first)
    assert version.status == VersionStatus.ACTIVE.value  # not FAILED: it was serving
    assert document.current_version_id == version.id
    assert store.points == points  # nothing deleted


async def test_a_deleted_document_is_not_activated(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    async with session_factory() as session:
        result = await ingest_file(
            session, s3, index_settings, tenant_id=tenant_id, path=manual, counter=WordCounter()
        )
        document = await session.get_one(Document, result.document_id)
        document.status = DocumentStatus.DELETING.value  # deleted while it was embedding
        await session.commit()

        with pytest.raises(IndexingError) as caught:
            await index_version(
                session,
                store,
                FakeEmbeddingProvider(DIMS),
                index_settings,
                tenant_id=tenant_id,
                document_id=result.document_id,
                version_id=result.version_id,
                chunks=result.chunks,
            )

    assert caught.value.code == "VERSION_NOT_INDEXABLE"
    document, version = await load(session_factory, result)
    assert version.status == VersionStatus.FAILED.value
    assert document.current_version_id is None
    assert store.points == {}  # the points just written were removed again


# ---------------------------------------------------------------- new versions (VD4)


async def second_version(
    session_factory: Factory, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[uuid.UUID, list[Chunk]]:
    """V2 of the same document, chunks saved and committed (as an upload would)."""
    chunks = [
        Chunk(chunk_index=0, content="new oil limits", token_count=3, page_start=1, page_end=1)
    ]
    async with session_factory() as session:
        version = await make_version(
            session, tenant_id, document_id, version_number=2, status="PROCESSING"
        )
        await save_chunks(session, version, chunks)
        await session.commit()
        return version.id, chunks


async def test_a_new_version_supersedes_the_old_one_and_removes_its_points(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = InMemoryVectorStore()
    v1 = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    v2_id, v2_chunks = await second_version(session_factory, tenant_id, v1.document_id)

    async with session_factory() as session:
        indexed = await index_version(
            session,
            store,
            FakeEmbeddingProvider(DIMS),
            index_settings,
            tenant_id=tenant_id,
            document_id=v1.document_id,
            version_id=v2_id,
            chunks=v2_chunks,
        )

    assert indexed.superseded_version_id == v1.version_id
    async with session_factory() as session:
        document = await session.get_one(Document, v1.document_id)
        old = await session.get_one(DocumentVersion, v1.version_id)
        new = await session.get_one(DocumentVersion, v2_id)
    assert document.current_version_id == v2_id
    assert (old.status, new.status) == ("SUPERSEDED", "ACTIVE")
    assert {p.document_version_id for p in store.points.values()} == {v2_id}


class DeleteFails(InMemoryVectorStore):
    async def delete_version(self, tenant_id: uuid.UUID, version_id: uuid.UUID) -> None:
        raise VectorStoreUnavailableError("delete failed")


async def test_old_points_left_by_a_failed_cleanup_are_never_returned(
    session_factory: Factory,
    s3: "S3Client",
    index_settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    store = DeleteFails()
    v1 = await ingest_and_index(session_factory, s3, index_settings, tenant_id, manual, store)
    v2_id, v2_chunks = await second_version(session_factory, tenant_id, v1.document_id)

    async with session_factory() as session:
        # The switch still succeeds: cleanup is best effort (VD4).
        await index_version(
            session,
            store,
            FakeEmbeddingProvider(DIMS),
            index_settings,
            tenant_id=tenant_id,
            document_id=v1.document_id,
            version_id=v2_id,
            chunks=v2_chunks,
        )
        assert {p.document_version_id for p in store.points.values()} == {v1.version_id, v2_id}

        # V1's points are still in the store, but search drops them (not current).
        hits = await search(
            store,
            PostgresChunkReader(session),
            context(tenant_id),
            fake_vector(v1.chunks[0].content, DIMS),
            top_k=10,
            dimensions=DIMS,
        )
    assert {hit.document_version_id for hit in hits} == {v2_id}


# ---------------------------------------------------------------- real Qdrant


async def test_indexing_into_real_qdrant_is_searchable(
    session_factory: Factory,
    s3: "S3Client",
    vector_settings: Settings,
    settings: Settings,
    tenant_id: uuid.UUID,
    manual: Path,
) -> None:
    # vector_settings owns the collection (its dimensions come from the
    # embedding settings), settings owns the bucket and the small chunks.
    combined = settings.model_copy(
        update={"qdrant_collection_prefix": vector_settings.qdrant_collection_prefix}
    )
    client = create_client(combined)
    store = QdrantVectorStore(client, combined.vector_store)
    try:
        provider = FakeEmbeddingProvider(combined.embedding_dimensions)
        result = await ingest_and_index(
            session_factory, s3, combined, tenant_id, manual, store, provider
        )
        first = result.chunks[0]
        async with session_factory() as session:
            hits = await search(
                store,
                PostgresChunkReader(session),
                context(tenant_id),
                fake_vector(first.content, combined.embedding_dimensions),
                top_k=3,
                dimensions=combined.embedding_dimensions,
            )
    finally:
        await client.close()

    assert hits[0].chunk_id == chunk_id(result.version_id, first.chunk_index)
