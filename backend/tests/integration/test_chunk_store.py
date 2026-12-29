"""Saving chunks: idempotent (re-run = same rows) and atomic (all or nothing).

docs/ingestion-workflow.md §5: chunk persistence is "delete the version's
chunks + insert the new ones" in ONE transaction.
"""

import uuid

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import DocumentChunk, DocumentVersion
from app.ingestion.chunk_store import chunk_id, save_chunks
from app.ingestion.chunking import Chunk
from tests.integration.factories import make_document, make_tenant, make_version

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


def make_chunks(count: int, label: str = "v1") -> list[Chunk]:
    return [
        Chunk(
            chunk_index=i,
            content=f"{label} chunk {i}",
            token_count=3,
            page_start=i // 4 + 1,
            page_end=i // 4 + 1,
        )
        for i in range(count)
    ]


async def new_version(session_factory: Factory) -> DocumentVersion:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        document = await make_document(session, tenant.id)
        version = await make_version(session, tenant.id, document.id)
        await session.commit()
        return version


async def stored(session_factory: Factory, version_id: uuid.UUID) -> list[DocumentChunk]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.document_version_id == version_id)
            .order_by(DocumentChunk.chunk_index)
        )
        return list(rows)


async def save(session_factory: Factory, version: DocumentVersion, chunks: list[Chunk]) -> None:
    async with session_factory() as session:
        await save_chunks(session, version, chunks)
        await session.commit()


# ------------------------------------------------------------------ idempotency


async def test_saving_twice_gives_the_same_rows(session_factory: Factory) -> None:
    version = await new_version(session_factory)

    await save(session_factory, version, make_chunks(5))
    first = [(row.id, row.content) for row in await stored(session_factory, version.id)]
    await save(session_factory, version, make_chunks(5))
    second = [(row.id, row.content) for row in await stored(session_factory, version.id)]

    assert first == second
    assert [row_id for row_id, _ in second] == [chunk_id(version.id, i) for i in range(5)]


async def test_fewer_chunks_on_rerun_leave_no_stale_rows(session_factory: Factory) -> None:
    """40 chunks, then a re-chunk produces 25: exactly 25 rows remain, all new."""
    version = await new_version(session_factory)

    await save(session_factory, version, make_chunks(40, "old"))
    await save(session_factory, version, make_chunks(25, "new"))

    rows = await stored(session_factory, version.id)
    assert len(rows) == 25
    assert [row.chunk_index for row in rows] == list(range(25))
    assert all(row.content.startswith("new") for row in rows)


async def test_saving_one_version_leaves_other_versions_alone(session_factory: Factory) -> None:
    first, second = await new_version(session_factory), await new_version(session_factory)

    await save(session_factory, first, make_chunks(3))
    await save(session_factory, second, make_chunks(2))

    assert len(await stored(session_factory, first.id)) == 3
    assert len(await stored(session_factory, second.id)) == 2


async def test_saved_rows_carry_the_version_tenant_and_document(session_factory: Factory) -> None:
    version = await new_version(session_factory)
    await save(session_factory, version, make_chunks(1))

    (row,) = await stored(session_factory, version.id)
    assert (row.tenant_id, row.document_id) == (version.tenant_id, version.document_id)
    assert (row.page_start, row.page_end, row.token_count) == (1, 1, 3)


# -------------------------------------------------------------------- atomicity


async def test_a_failed_save_keeps_the_old_chunks(session_factory: Factory) -> None:
    """Simulates a crash after the DELETE: the transaction rolls back, nothing is lost.

    The last new chunk breaks a CHECK constraint (token_count > 0), so the
    INSERT fails after the DELETE already ran inside the same transaction.
    """
    version = await new_version(session_factory)
    await save(session_factory, version, make_chunks(40, "old"))

    broken = make_chunks(25, "new")
    broken[-1] = Chunk(chunk_index=24, content="bad", token_count=0, page_start=1, page_end=1)
    async with session_factory() as session:
        with pytest.raises(IntegrityError, match="ck_document_chunks_token_count_positive"):
            await save_chunks(session, version, broken)
        await session.rollback()

    rows = await stored(session_factory, version.id)
    assert len(rows) == 40
    assert all(row.content.startswith("old") for row in rows)


# ------------------------------------------------------- rules the database enforces


async def test_chunk_cannot_point_at_another_tenants_version(session_factory: Factory) -> None:
    version = await new_version(session_factory)
    async with session_factory() as session:
        other_tenant = await make_tenant(session)
        session.add(
            DocumentChunk(
                id=uuid.uuid4(),
                tenant_id=other_tenant.id,  # wrong tenant for this version
                document_id=version.document_id,
                document_version_id=version.id,
                chunk_index=0,
                content="leak",
                token_count=1,
                page_start=1,
                page_end=1,
            )
        )
        with pytest.raises(IntegrityError, match="fk_document_chunks_"):
            await session.flush()


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("chunk_index", -1, "ck_document_chunks_chunk_index_non_negative"),
        ("token_count", 0, "ck_document_chunks_token_count_positive"),
        ("page_start", 0, "ck_document_chunks_page_range"),
        ("page_end", 1, "ck_document_chunks_page_range"),  # page_start is 2 below
    ],
)
async def test_check_constraints(
    session_factory: Factory, field: str, value: int, constraint: str
) -> None:
    version = await new_version(session_factory)
    values = {"chunk_index": 0, "token_count": 1, "page_start": 2, "page_end": 2, field: value}
    async with session_factory() as session:
        session.add(
            DocumentChunk(
                id=uuid.uuid4(),
                tenant_id=version.tenant_id,
                document_id=version.document_id,
                document_version_id=version.id,
                content="x",
                **values,
            )
        )
        with pytest.raises(IntegrityError, match=constraint):
            await session.flush()


async def test_one_row_per_version_and_index(session_factory: Factory) -> None:
    version = await new_version(session_factory)
    async with session_factory() as session:
        for _ in range(2):
            session.add(
                DocumentChunk(
                    id=uuid.uuid4(),
                    tenant_id=version.tenant_id,
                    document_id=version.document_id,
                    document_version_id=version.id,
                    chunk_index=0,
                    content="x",
                    token_count=1,
                    page_start=1,
                    page_end=1,
                )
            )
        with pytest.raises(IntegrityError, match="uq_document_chunks_document_version_id"):
            await session.flush()


async def test_deleting_a_version_deletes_its_chunks(session_factory: Factory) -> None:
    version = await new_version(session_factory)
    await save(session_factory, version, make_chunks(3))

    async with session_factory() as session:
        await session.execute(delete(DocumentVersion).where(DocumentVersion.id == version.id))
        await session.commit()
        remaining = await session.scalar(select(func.count()).select_from(DocumentChunk))
    assert remaining == 0
