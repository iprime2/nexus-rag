"""Search against real Postgres (and real Qdrant for spec tests 1-3).

Spec: docs/specs/w4-vector-search.md §7. The unit tests prove the logic with
fakes; these prove the SQL tenant condition, the visibility facts and the
Qdrant tenant filter in the real stores.
"""

import asyncio
import io
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main as cli_main
from app.core.config import Settings
from app.core.tenancy import TenantContext
from app.db.models import Document, DocumentVersion
from app.ingestion.chunk_store import chunk_id, save_chunks
from app.ingestion.chunking import Chunk
from app.retrieval import SearchError, search
from app.retrieval.chunks import PostgresChunkReader
from app.vectorstore import VectorPoint
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from tests.integration.factories import make_document, make_tenant, make_version

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


def context(tenant_id: uuid.UUID) -> TenantContext:
    return TenantContext(tenant_id=tenant_id, tenant_slug="t", api_key_id=uuid.uuid4())


async def indexed_version(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    text: str,
    *,
    document: Document | None = None,
    version_number: int = 1,
    current: bool = True,
    version_status: str = "ACTIVE",
) -> tuple[Document, DocumentVersion, uuid.UUID]:
    """A document version with one saved chunk; returns the chunk's ID."""
    document = document or await make_document(session, tenant_id)
    version = await make_version(
        session, tenant_id, document.id, version_number=version_number, status=version_status
    )
    await save_chunks(
        session,
        version,
        [Chunk(chunk_index=0, content=text, token_count=3, page_start=4, page_end=5)],
    )
    if current:
        document.current_version_id = version.id
        await session.flush()
    return document, version, chunk_id(version.id, 0)


# ---------------------------------------------------------------- the reader


async def test_reader_never_returns_another_tenants_row(session_factory: Factory) -> None:
    async with session_factory() as session:
        a = await make_tenant(session)
        b = await make_tenant(session)
        _, _, a_chunk = await indexed_version(session, a.id, "engine oil")
        await session.commit()

        rows = await PostgresChunkReader(session).fetch(b.id, [a_chunk])

    assert rows == []


async def test_reader_reports_the_visibility_facts(session_factory: Factory) -> None:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        document, _, old = await indexed_version(
            session, tenant.id, "v1", current=False, version_status="SUPERSEDED"
        )
        _, _, new = await indexed_version(
            session, tenant.id, "v2", document=document, version_number=2
        )
        deleted_document, _, in_deleted = await indexed_version(session, tenant.id, "gone")
        await session.execute(
            update(Document).where(Document.id == deleted_document.id).values(status="DELETING")
        )
        await session.commit()

        rows = {
            row.chunk_id: row
            for row in await PostgresChunkReader(session).fetch(tenant.id, [old, new, in_deleted])
        }

    assert (rows[new].is_current_version, rows[new].version_active, rows[new].document_active) == (
        True,
        True,
        True,
    )
    assert rows[new].title == "Doc"
    assert rows[new].content == "v2"
    assert (rows[new].page_start, rows[new].page_end) == (4, 5)
    assert (rows[old].is_current_version, rows[old].version_active) == (False, False)
    assert rows[in_deleted].document_active is False


async def test_reader_skips_unknown_ids(session_factory: Factory) -> None:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        await session.commit()

        assert await PostgresChunkReader(session).fetch(tenant.id, [uuid.uuid4()]) == []


# ---------------------------------------------------------------- spec tests 1-3 with Qdrant


@pytest.fixture
async def store(vector_settings: Settings) -> AsyncIterator[QdrantVectorStore]:
    client = create_client(vector_settings)
    yield QdrantVectorStore(client, vector_settings.vector_store)
    await client.close()


def axis(direction: int, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[direction] = 1.0
    vector[(direction + 1) % dimensions] = 0.05
    return vector


async def index(
    store: QdrantVectorStore,
    tenant_id: uuid.UUID,
    document: Document,
    version: DocumentVersion,
    point_id: uuid.UUID,
    vector: list[float],
) -> None:
    await store.upsert(
        [
            VectorPoint(
                id=point_id,
                vector=vector,
                tenant_id=tenant_id,
                document_id=document.id,
                document_version_id=version.id,
                chunk_index=0,
            )
        ]
    )


async def test_spec_1_tenant_b_never_gets_tenant_a_chunks(
    session_factory: Factory, store: QdrantVectorStore, vector_settings: Settings
) -> None:
    dims = vector_settings.embedding_dimensions
    async with session_factory() as session:
        a = await make_tenant(session)
        b = await make_tenant(session)
        a_doc, a_version, engine_oil = await indexed_version(session, a.id, "engine oil")
        b_doc, b_version, tyre = await indexed_version(session, b.id, "tyre pressure")
        await session.commit()
        await index(store, a.id, a_doc, a_version, engine_oil, axis(0, dims))
        await index(store, b.id, b_doc, b_version, tyre, axis(7, dims))

        results = await search(
            store, PostgresChunkReader(session), context(b.id), axis(0, dims), dimensions=dims
        )

    assert [r.chunk_id for r in results] == [tyre]


async def test_spec_2_only_the_current_version_comes_back(
    session_factory: Factory, store: QdrantVectorStore, vector_settings: Settings
) -> None:
    dims = vector_settings.embedding_dimensions
    async with session_factory() as session:
        tenant = await make_tenant(session)
        document, v1, old = await indexed_version(
            session, tenant.id, "v1", current=False, version_status="SUPERSEDED"
        )
        _, v2, new = await indexed_version(
            session, tenant.id, "v2", document=document, version_number=2
        )
        await session.commit()
        await index(store, tenant.id, document, v1, old, axis(0, dims))
        await index(store, tenant.id, document, v2, new, axis(0, dims))

        results = await search(
            store, PostgresChunkReader(session), context(tenant.id), axis(0, dims), dimensions=dims
        )

    assert [r.chunk_id for r in results] == [new]
    assert results[0].content == "v2"


async def test_spec_3_qdrant_down_is_an_error_not_an_empty_list(
    session_factory: Factory, vector_settings: Settings
) -> None:
    dims = vector_settings.embedding_dimensions
    down = vector_settings.model_copy(update={"qdrant_url": "http://127.0.0.1:1"})
    client = create_client(down)
    async with session_factory() as session:
        tenant = await make_tenant(session)
        await session.commit()
        with pytest.raises(SearchError) as raised:
            await search(
                QdrantVectorStore(client, down.vector_store),
                PostgresChunkReader(session),
                context(tenant.id),
                axis(0, dims),
                dimensions=dims,
            )
    await client.close()

    assert raised.value.code == "VECTOR_STORE_UNAVAILABLE"


# ---------------------------------------------------------------- the search CLI


async def test_cli_search_takes_the_tenant_from_the_api_key(
    settings: Settings,
    vector_settings: Settings,
    s3: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ingest for tenant A, then search with A's key and with B's key (spec test 1, end to end)."""
    cli_settings = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
        }
    )
    manual = tmp_path / "oil-manual.txt"
    manual.write_text("Check the engine oil level before every flight.", encoding="utf-8")

    def cli(*args: str, key: str = "") -> int:
        monkeypatch.setattr(sys, "stdin", io.StringIO(key + "\n"))  # piped: no prompt
        return cli_main(list(args), cli_settings)

    def issued_key() -> str:
        out = capsys.readouterr().out
        return next(line.split()[-1] for line in out.splitlines() if line.startswith("api key:"))

    for slug in ("tenant-a", "tenant-b"):
        assert await asyncio.to_thread(cli, "create-tenant", "--slug", slug, "--name", slug) == 0
    assert (
        await asyncio.to_thread(cli, "create-api-key", "--tenant", "tenant-a", "--name", "t") == 0
    )
    key_a = issued_key()
    assert (
        await asyncio.to_thread(cli, "create-api-key", "--tenant", "tenant-b", "--name", "t") == 0
    )
    key_b = issued_key()
    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "tenant-a") == 0
    capsys.readouterr()

    assert await asyncio.to_thread(cli, "search", "engine oil", key=key_a) == 0
    out = capsys.readouterr().out
    assert "tenant: tenant-a · 1 result(s)" in out
    assert "oil-manual" in out

    assert await asyncio.to_thread(cli, "search", "engine oil", key=key_b) == 0
    assert "tenant: tenant-b · 0 result(s)" in capsys.readouterr().out  # never A's chunk

    assert await asyncio.to_thread(cli, "search", "engine oil", key="wrong") == 1
    assert await asyncio.to_thread(cli, "search", "x", "--top-k", "11", key=key_a) == 1
    assert "INVALID_TOP_K" in capsys.readouterr().err
