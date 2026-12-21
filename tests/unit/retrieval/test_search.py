"""Spec tests for search (docs/specs/w4-vector-search.md §7), with fakes.

The vector store is the exact in-memory fake; Postgres is a fake reader that
serves rows from a dict. The same tests 1-3 run against real Qdrant and
Postgres in tests/integration/test_search.py.
"""

import uuid
from collections.abc import Sequence
from dataclasses import replace

import pytest
from structlog.testing import capture_logs

from app.core.tenancy import TenantContext
from app.retrieval import ChunkRow, SearchError, SearchResult, search
from app.vectorstore import VectorPoint
from app.vectorstore.fake import InMemoryVectorStore

DIMS = 3
TENANT_A = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="a", api_key_id=uuid.uuid4())
TENANT_B = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="b", api_key_id=uuid.uuid4())
ENGINE_OIL = [1.0, 0.0, 0.0]
TYRE_PRESSURE = [0.0, 1.0, 0.0]


class FakeReader:
    """Postgres stand-in: rows per tenant; records what was asked."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, tuple[uuid.UUID, ChunkRow]] = {}
        self.calls: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    def add(self, tenant: TenantContext, row: ChunkRow) -> None:
        self.rows[row.chunk_id] = (tenant.tenant_id, row)

    async def fetch(self, tenant_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID]) -> list[ChunkRow]:
        self.calls.append((tenant_id, list(chunk_ids)))
        found = (self.rows.get(chunk_id) for chunk_id in chunk_ids)
        return [
            row
            for owner_and_row in found
            if owner_and_row
            for owner, row in [owner_and_row]
            if owner == tenant_id
        ]


class World:
    def __init__(self) -> None:
        self.store = InMemoryVectorStore()
        self.reader = FakeReader()

    async def chunk(
        self,
        tenant: TenantContext,
        vector: list[float],
        *,
        title: str = "AC 43.13-1B",
        **facts: object,
    ) -> ChunkRow:
        """A chunk indexed in the store and (unless told otherwise) visible in Postgres."""
        row = ChunkRow(
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            chunk_index=0,
            title=title,
            content=f"text of {title}",
            page_start=4,
            page_end=5,
            section_path="Chapter 1",
            is_current_version=True,
            version_active=True,
            document_active=True,
        )
        row = replace(row, **facts)  # type: ignore[arg-type]
        await self.store.upsert(
            [
                VectorPoint(
                    id=row.chunk_id,
                    vector=vector,
                    tenant_id=tenant.tenant_id,
                    document_id=row.document_id,
                    document_version_id=row.document_version_id,
                    chunk_index=row.chunk_index,
                )
            ]
        )
        self.reader.add(tenant, row)
        return row

    async def search(
        self, tenant: TenantContext, vector: list[float], *, top_k: int = 5
    ) -> list[SearchResult]:
        return await search(self.store, self.reader, tenant, vector, top_k=top_k, dimensions=DIMS)


@pytest.fixture
def world() -> World:
    return World()


# ---------------------------------------------------------------- spec §7


async def test_1_tenant_b_never_gets_tenant_a_chunks(world: World) -> None:
    await world.chunk(TENANT_A, ENGINE_OIL, title="engine oil")
    tyre = await world.chunk(TENANT_B, TYRE_PRESSURE, title="tyre pressure")

    results = await world.search(TENANT_B, ENGINE_OIL)

    # B's own chunk may come back (with a low score); A's never does.
    assert [r.chunk_id for r in results] == [tyre.chunk_id]
    assert results[0].score < 0.5


async def test_2_only_the_current_version_comes_back(world: World) -> None:
    document = uuid.uuid4()
    v1 = await world.chunk(TENANT_A, ENGINE_OIL, document_id=document, is_current_version=False)
    v2 = await world.chunk(TENANT_A, [0.9, 0.1, 0.0], document_id=document)

    results = await world.search(TENANT_A, ENGINE_OIL)

    # V1's point still exists in the store; the Postgres check drops it.
    assert [r.chunk_id for r in results] == [v2.chunk_id]
    assert v1.chunk_id in world.store.points  # search never deletes


async def test_3_an_unreachable_store_is_an_error_not_an_empty_list(world: World) -> None:
    await world.chunk(TENANT_A, ENGINE_OIL)
    world.store.unavailable = True

    with pytest.raises(SearchError) as raised:
        await world.search(TENANT_A, ENGINE_OIL)

    assert raised.value.code == "VECTOR_STORE_UNAVAILABLE"
    assert world.reader.calls == []  # Postgres not queried


@pytest.mark.parametrize("top_k", [0, 11, -1])
async def test_4_top_k_outside_1_to_10_is_rejected_before_any_call(
    world: World, top_k: int
) -> None:
    with pytest.raises(SearchError) as raised:
        await world.search(TENANT_A, ENGINE_OIL, top_k=top_k)

    assert raised.value.code == "INVALID_TOP_K"
    assert world.store.queries == []


async def test_5_an_id_postgres_does_not_know_is_dropped_counted_not_deleted(
    world: World,
) -> None:
    ghost = await world.chunk(TENANT_A, ENGINE_OIL)
    del world.reader.rows[ghost.chunk_id]  # in Qdrant, not in Postgres
    real = await world.chunk(TENANT_A, [0.5, 0.5, 0.0])

    with capture_logs() as logs:
        results = await world.search(TENANT_A, ENGINE_OIL)

    assert [r.chunk_id for r in results] == [real.chunk_id]
    assert ghost.chunk_id in world.store.points
    [dropped] = [log for log in logs if log["event"] == "search.dropped"]
    assert dropped["not_found"] == 1


async def test_6_results_are_best_first_with_everything_w5_needs(world: World) -> None:
    low = await world.chunk(TENANT_A, [0.3, 1.0, 0.0])
    high = await world.chunk(TENANT_A, [1.0, 0.05, 0.0])
    mid = await world.chunk(TENANT_A, [1.0, 0.6, 0.0])

    results = await world.search(TENANT_A, ENGINE_OIL)

    assert [r.chunk_id for r in results] == [high.chunk_id, mid.chunk_id, low.chunk_id]
    assert results[0].score > results[1].score > results[2].score
    assert results[0] == SearchResult(
        chunk_id=high.chunk_id,
        document_id=high.document_id,
        document_version_id=high.document_version_id,
        chunk_index=0,
        title="AC 43.13-1B",
        content="text of AC 43.13-1B",
        page_start=4,
        page_end=5,
        section_path="Chapter 1",
        score=results[0].score,
    )


async def test_7_a_tenant_with_no_documents_gets_an_empty_list(world: World) -> None:
    await world.chunk(TENANT_A, ENGINE_OIL)

    assert await world.search(TENANT_B, ENGINE_OIL) == []


# ---------------------------------------------------------------- rules


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        ({"version_active": False}, "version_inactive"),
        ({"document_active": False}, "document_inactive"),
        ({"is_current_version": False}, "not_current"),
    ],
)
async def test_each_failed_check_drops_the_chunk_and_is_counted(
    world: World, facts: dict[str, bool], reason: str
) -> None:
    await world.chunk(TENANT_A, ENGINE_OIL, **facts)  # type: ignore[arg-type]

    with capture_logs() as logs:
        assert await world.search(TENANT_A, ENGINE_OIL) == []

    [dropped] = [log for log in logs if log["event"] == "search.dropped"]
    assert dropped[reason] == 1


async def test_drops_are_not_refilled(world: World) -> None:
    for _ in range(3):
        await world.chunk(TENANT_A, ENGINE_OIL, is_current_version=False)
    for _ in range(3):
        await world.chunk(TENANT_A, [0.2, 1.0, 0.0])

    results = await world.search(TENANT_A, ENGINE_OIL, top_k=5)

    # The top 5 were 3 stale + 2 good; no second search for more (C4).
    assert len(results) == 2
    assert len(world.store.queries) == 1


async def test_the_store_and_postgres_are_asked_for_the_callers_tenant(world: World) -> None:
    hit = await world.chunk(TENANT_A, ENGINE_OIL)

    await world.search(TENANT_A, ENGINE_OIL, top_k=3)

    assert world.store.queries == [(TENANT_A.tenant_id, 3)]
    assert world.reader.calls == [(TENANT_A.tenant_id, [hit.chunk_id])]


async def test_no_hits_skips_postgres(world: World) -> None:
    assert await world.search(TENANT_A, ENGINE_OIL) == []
    assert world.reader.calls == []


async def test_a_vector_of_the_wrong_length_is_a_bug(world: World) -> None:
    with pytest.raises(ValueError, match="dimensions"):
        await world.search(TENANT_A, [1.0, 0.0])
    assert world.store.queries == []
