"""CG: a cancelled document is never used for an answer until someone restores it.

Spec: docs/specs/cg-cancelled-guides.md §4. Test numbers below are the spec's.
Postgres is real; the vector store is the in-memory fake, except where Qdrant's
own delete matters.
"""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.tenancy import TenantContext
from app.core.tracing import Tracing
from app.db.models import Document, DocumentStatus, DocumentVersion, VersionStatus
from app.generation.models import AssemblySettings
from app.generation.service import AnswerService, AnswerSettings
from app.ingestion.cancellation import (
    CancellationError,
    cancel_document,
    restore_document,
)
from app.ingestion.chunk_store import save_chunks
from app.ingestion.chunking import Chunk
from app.ingestion.embedding.fake import FakeEmbeddingProvider, fake_vector
from app.ingestion.embedding.models import ProviderError
from app.ingestion.indexing import IndexingError, index_version
from app.ingestion.ingest import DocumentCancelledError, ingest_file
from app.llm.chain import ChainTimeouts, LLMClient
from app.llm.fake import FakeLLM
from app.retrieval import search
from app.retrieval.chunks import PostgresChunkReader
from app.vectorstore import VectorPoint, VectorStore
from app.vectorstore.fake import InMemoryVectorStore
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from tests.integration.conftest import run_alembic
from tests.integration.factories import WordCounter, make_document, make_tenant, make_version

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DIMS = 8


@pytest.fixture
def small(settings: Settings) -> Settings:
    return settings.model_copy(update={"embedding_dimensions": DIMS})


@dataclass(frozen=True)
class Guide:
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    chunks: list[Chunk]


async def add_guide(
    factory: Factory, store: VectorStore, settings: Settings, tenant_id: uuid.UUID, *texts: str
) -> Guide:
    """A searchable document with one chunk per text."""
    chunks = [
        Chunk(chunk_index=i, content=t, token_count=2, page_start=i + 1, page_end=i + 1)
        for i, t in enumerate(texts)
    ]
    async with factory() as session:
        document = await make_document(session, tenant_id)
        version = await make_version(session, tenant_id, document.id, status="PROCESSING")
        await save_chunks(session, version, chunks)
        await session.commit()
        guide = Guide(tenant_id, document.id, version.id, chunks)
        await index(session, store, settings, guide)
    return guide


async def index(
    session: AsyncSession, store: VectorStore, settings: Settings, guide: Guide
) -> None:
    await index_version(
        session,
        store,
        FakeEmbeddingProvider(DIMS),
        settings,
        tenant_id=guide.tenant_id,
        document_id=guide.document_id,
        version_id=guide.version_id,
        chunks=guide.chunks,
    )


async def found(
    factory: Factory, store: VectorStore, tenant_id: uuid.UUID, question: str
) -> list[str]:
    async with factory() as session:
        results = await search(
            store,
            PostgresChunkReader(session),
            TenantContext(tenant_id=tenant_id, tenant_slug="t", api_key_id=uuid.uuid4()),
            fake_vector(question, DIMS),
            dimensions=DIMS,
        )
    return [r.content for r in results]


async def cancel(factory: Factory, store: VectorStore, guide: Guide) -> bool:
    async with factory() as session:
        return await cancel_document(
            session, store, tenant_id=guide.tenant_id, document_id=guide.document_id
        )


async def restore(
    factory: Factory,
    store: VectorStore,
    settings: Settings,
    guide: Guide,
    provider: FakeEmbeddingProvider | None = None,
) -> int:
    async with factory() as session:
        return await restore_document(
            session,
            store,
            provider or FakeEmbeddingProvider(DIMS),
            settings,
            tenant_id=guide.tenant_id,
            document_id=guide.document_id,
        )


async def status_of(factory: Factory, guide: Guide) -> str:
    async with factory() as session:
        return (await session.get_one(Document, guide.document_id)).status


def versions_in(store: InMemoryVectorStore) -> set[uuid.UUID]:
    return {p.document_version_id for p in store.points.values()}


# ---------------------------------------------------------------- the migration


async def test_downgrade_refuses_while_a_document_is_cancelled(
    db_settings: Settings, session_factory: Factory
) -> None:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        document = await make_document(session, tenant.id)
        document.status = DocumentStatus.CANCELLED.value
        await session.commit()

    with pytest.raises(RuntimeError, match="cancelled"):
        run_alembic(db_settings, "downgrade", "08c2872510bc")

    # Nothing changed: the document is still cancelled and the status still allowed.
    async with session_factory() as session:
        assert (await session.get_one(Document, document.id)).status == "CANCELLED"
        assert (
            await session.scalar(text("SELECT version_num FROM alembic_version")) != "08c2872510bc"
        )


async def test_an_unknown_document_status_is_still_rejected(session_factory: Factory) -> None:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        document = await make_document(session, tenant.id)
        document.status = "WITHDRAWN"
        with pytest.raises(IntegrityError, match="ck_documents_status"):
            await session.flush()


# ---------------------------------------------------------------- cancel


async def test_1_a_cancelled_guide_gives_its_places_to_valid_ones(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InMemoryVectorStore()
    old = await add_guide(session_factory, store, small, tenant_id, *["oil limits"] * 5)
    await add_guide(session_factory, store, small, tenant_id, *[f"new {n}" for n in range(5)])
    assert await found(session_factory, store, tenant_id, "oil limits") == ["oil limits"] * 5

    assert await cancel(session_factory, store, old) is True

    # Five valid passages, not zero: they were removed before the search picked.
    after = await found(session_factory, store, tenant_id, "oil limits")
    assert sorted(after) == [f"new {n}" for n in range(5)]
    assert await status_of(session_factory, old) == "CANCELLED"


async def test_cancelling_removes_the_vectors_from_real_qdrant(
    session_factory: Factory, vector_settings: Settings, tenant_id: uuid.UUID
) -> None:
    client = create_client(vector_settings)
    store = QdrantVectorStore(client, vector_settings.vector_store)
    try:
        dims = vector_settings.embedding_dimensions
        provider = FakeEmbeddingProvider(dims)
        chunk = Chunk(chunk_index=0, content="oil", token_count=1, page_start=1, page_end=1)
        async with session_factory() as session:
            document = await make_document(session, tenant_id)
            version = await make_version(session, tenant_id, document.id, status="PROCESSING")
            await save_chunks(session, version, [chunk])
            await session.commit()
            ids = {"tenant_id": tenant_id, "document_id": document.id}
            await index_version(
                session,
                store,
                provider,
                vector_settings,
                **ids,
                version_id=version.id,
                chunks=[chunk],
            )
            tenant = TenantContext(tenant_id=tenant_id, tenant_slug="t", api_key_id=uuid.uuid4())
            assert len(await store.query(tenant, fake_vector("oil", dims), 5)) == 1

            assert await cancel_document(session, store, **ids)
            assert await store.query(tenant, fake_vector("oil", dims), 5) == []

            assert await restore_document(session, store, provider, vector_settings, **ids) == 1
            assert len(await store.query(tenant, fake_vector("oil", dims), 5)) == 1
    finally:
        await client.close()


async def test_5_and_6_the_mark_counts_while_qdrant_is_down_and_a_second_run_cleans_up(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InMemoryVectorStore()
    old = await add_guide(session_factory, store, small, tenant_id, "oil limits")
    store.unavailable = True

    assert await cancel(session_factory, store, old) is False  # not cleaned up yet

    store.unavailable = False
    assert versions_in(store) == {old.version_id}  # Qdrant still has it …
    assert await found(session_factory, store, tenant_id, "oil limits") == []  # … search doesn't

    assert await cancel(session_factory, store, old) is True
    assert store.points == {}


async def test_8_another_tenants_document_looks_missing_and_stays_unchanged(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InMemoryVectorStore()
    theirs = await add_guide(session_factory, store, small, tenant_id, "oil limits")
    async with session_factory() as session:
        mine = (await make_tenant(session)).id
        await session.commit()

    messages = set()
    for document_id in (theirs.document_id, uuid.uuid4()):
        intruder = Guide(mine, document_id, theirs.version_id, [])
        for attempt in (
            cancel(session_factory, store, intruder),
            restore(session_factory, store, small, intruder),
        ):
            with pytest.raises(CancellationError) as caught:
                await attempt
            assert caught.value.code == "DOCUMENT_NOT_FOUND"
            messages.add(caught.value.message)

    assert len(messages) == 1  # "not yours" and "doesn't exist" can't be told apart
    assert await status_of(session_factory, theirs) == "ACTIVE"
    assert await found(session_factory, store, tenant_id, "oil limits") == ["oil limits"]


async def test_a_document_that_is_not_searchable_yet_cannot_be_cancelled(
    session_factory: Factory, tenant_id: uuid.UUID
) -> None:
    async with session_factory() as session:
        document = await make_document(session, tenant_id)
        version = await make_version(session, tenant_id, document.id, status="PROCESSING")
        await session.commit()
    guide = Guide(tenant_id, document.id, version.id, [])

    with pytest.raises(CancellationError) as caught:
        await cancel(session_factory, InMemoryVectorStore(), guide)
    assert caught.value.code == "DOCUMENT_NOT_INDEXED"
    assert await status_of(session_factory, guide) == "ACTIVE"


async def test_7_a_question_only_a_cancelled_guide_answers_is_refused_without_a_model_call(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InMemoryVectorStore()
    old = await add_guide(session_factory, store, small, tenant_id, "oil limits")
    store.unavailable = True
    await cancel(session_factory, store, old)  # the hard case: its vectors are still there
    store.unavailable = False

    model = FakeLLM([])
    async with session_factory() as session:
        service = AnswerService(
            embedder=FakeEmbeddingProvider(DIMS),
            store=store,
            chunks=PostgresChunkReader(session),
            llm=LLMClient([model], ChainTimeouts(1, 1, 1)),
            counter=WordCounter(),
            tracing=Tracing.off(),
            settings=AnswerSettings(
                dimensions=DIMS,
                embedding_model="fake",
                assembly=AssemblySettings(context_token_budget=6000, evidence_threshold=0.30),
                max_output_tokens=500,
            ),
        )
        tenant = TenantContext(tenant_id=tenant_id, tenant_slug="t", api_key_id=uuid.uuid4())
        answer = await service.answer(tenant, "oil limits")

    assert answer.insufficient_evidence
    assert answer.citations == ()
    assert model.requests == []


# ---------------------------------------------------------------- restore


async def test_2_a_restored_guide_is_searchable_again_and_repeating_is_harmless(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InMemoryVectorStore()
    guide = await add_guide(session_factory, store, small, tenant_id, "oil", "fuel")
    before = dict(store.points)
    await cancel(session_factory, store, guide)

    assert await restore(session_factory, store, small, guide) == 2
    assert await status_of(session_factory, guide) == "ACTIVE"
    assert store.points == before  # same IDs, same vectors

    again = FakeEmbeddingProvider(DIMS)
    assert await restore(session_factory, store, small, guide, again) == 0
    assert again.calls == []  # an active document costs nothing
    assert store.points == before


@pytest.mark.parametrize("broken", ["embedding", "qdrant"])
async def test_9_a_failed_restore_leaves_the_guide_cancelled(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID, broken: str
) -> None:
    store = InMemoryVectorStore()
    guide = await add_guide(session_factory, store, small, tenant_id, "oil limits")
    await cancel(session_factory, store, guide)
    one_try = small.model_copy(update={"embedding_max_attempts": 1})
    down = ProviderError("unavailable", retryable=True, status=503)
    provider = FakeEmbeddingProvider(DIMS, outcomes=[down] if broken == "embedding" else [])
    store.unavailable = broken == "qdrant"

    with pytest.raises(CancellationError) as caught:
        await restore(session_factory, store, one_try, guide, provider)

    assert caught.value.retryable
    assert await status_of(session_factory, guide) == "CANCELLED"
    assert store.points == {}
    async with session_factory() as session:  # the version isn't marked FAILED either
        version = await session.get_one(DocumentVersion, guide.version_id)
        assert version.status == VersionStatus.ACTIVE.value


async def test_a_guide_deleted_during_a_restore_is_not_brought_back(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InterruptedStore()
    guide = await add_guide(session_factory, store, small, tenant_id, "oil limits")
    await cancel(session_factory, store, guide)

    async def delete() -> None:
        async with session_factory() as session:
            document = await session.get_one(Document, guide.document_id)
            document.status = DocumentStatus.DELETING.value
            await session.commit()

    store.after_upsert = delete
    with pytest.raises(CancellationError) as caught:
        await restore(session_factory, store, small, guide)

    assert caught.value.code == "DOCUMENT_CHANGED"
    assert await status_of(session_factory, guide) == "DELETING"
    assert store.points == {}


# ---------------------------------------------------------------- the two traps


class InterruptedStore(InMemoryVectorStore):
    """Runs ``after_upsert`` once, between writing the vectors and activation."""

    after_upsert: Callable[[], Awaitable[object]] | None = None

    async def upsert(self, points: Sequence[VectorPoint]) -> None:
        await super().upsert(points)
        if self.after_upsert is not None:
            action, self.after_upsert = self.after_upsert, None
            await action()


async def test_10_cancelling_during_a_reindex_wins_and_leaves_no_vectors(
    session_factory: Factory, small: Settings, tenant_id: uuid.UUID
) -> None:
    store = InterruptedStore()
    guide = await add_guide(session_factory, store, small, tenant_id, "oil limits")

    async def cancel_while_the_store_answers() -> None:
        # The clean-up of this cancel runs before the re-index has finished, so
        # only the re-index itself can remove the vectors it just wrote.
        store.unavailable = True
        assert await cancel(session_factory, store, guide) is False
        store.unavailable = False

    store.after_upsert = cancel_while_the_store_answers
    async with session_factory() as session:
        with pytest.raises(IndexingError) as caught:
            await index(session, store, small, guide)

    assert caught.value.code == "DOCUMENT_CANCELLED"
    assert not caught.value.retryable
    assert await status_of(session_factory, guide) == "CANCELLED"
    assert store.points == {}
    # The version keeps its state: a restore works, and the file's checksum stays
    # taken, so uploading it again can't create a second, valid copy.
    async with session_factory() as session:
        version = await session.get_one(DocumentVersion, guide.version_id)
        assert version.status == VersionStatus.ACTIVE.value
    assert await restore(session_factory, store, small, guide) == 1


async def test_4_ingesting_a_cancelled_file_again_is_refused(
    session_factory: Factory,
    s3: "S3Client",
    small: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    path = tmp_path / "oil-manual.txt"
    path.write_text("Check the engine oil level before every flight.", encoding="utf-8")
    store = InMemoryVectorStore()
    async with session_factory() as session:
        first = await ingest_file(
            session, s3, small, tenant_id=tenant_id, path=path, counter=WordCounter()
        )
        await session.commit()
        guide = Guide(tenant_id, first.document_id, first.version_id, first.chunks)
        await index(session, store, small, guide)
    await cancel(session_factory, store, guide)

    async with session_factory() as session:
        with pytest.raises(DocumentCancelledError) as caught:
            await ingest_file(
                session, s3, small, tenant_id=tenant_id, path=path, counter=WordCounter()
            )
    assert caught.value.document_id == first.document_id
    assert await status_of(session_factory, guide) == "CANCELLED"
    assert store.points == {}
