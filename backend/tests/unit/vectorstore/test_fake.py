"""The in-memory store must behave like the real one, or tests lie."""

import uuid
from dataclasses import replace

import pytest

from app.core.tenancy import TenantContext
from app.vectorstore import VectorPoint, VectorStoreUnavailableError
from app.vectorstore.fake import InMemoryVectorStore

TENANT_A = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="a", api_key_id=uuid.uuid4())
TENANT_B = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="b", api_key_id=uuid.uuid4())
VERSION = uuid.uuid4()


def point(
    tenant: TenantContext, vector: list[float], *, version: uuid.UUID = VERSION
) -> VectorPoint:
    return VectorPoint(
        id=uuid.uuid4(),
        vector=vector,
        tenant_id=tenant.tenant_id,
        document_id=uuid.uuid4(),
        document_version_id=version,
        chunk_index=0,
    )


async def test_query_returns_only_the_tenants_points_best_first() -> None:
    store = InMemoryVectorStore()
    near, far = point(TENANT_B, [1.0, 0.1]), point(TENANT_B, [0.1, 1.0])
    closest_but_other_tenant = point(TENANT_A, [1.0, 0.0])
    await store.upsert([far, closest_but_other_tenant, near])

    hits = await store.query(TENANT_B, [1.0, 0.0], limit=5)

    assert [hit.id for hit in hits] == [near.id, far.id]
    assert hits[0].score > hits[1].score


async def test_query_stops_at_the_limit() -> None:
    store = InMemoryVectorStore()
    await store.upsert([point(TENANT_A, [1.0, float(i)]) for i in range(4)])

    assert len(await store.query(TENANT_A, [1.0, 0.0], limit=2)) == 2


async def test_upserting_the_same_id_overwrites() -> None:
    store = InMemoryVectorStore()
    first = point(TENANT_A, [1.0, 0.0])
    await store.upsert([first])
    await store.upsert([replace(first, vector=[0.0, 1.0])])

    assert list(store.points.values()) == [replace(first, vector=[0.0, 1.0])]


async def test_delete_version_removes_only_that_tenants_version() -> None:
    store = InMemoryVectorStore()
    old_a, new_a = point(TENANT_A, [1.0, 0.0]), point(TENANT_A, [1.0, 0.0], version=uuid.uuid4())
    same_version_other_tenant = point(TENANT_B, [1.0, 0.0])
    await store.upsert([old_a, new_a, same_version_other_tenant])

    await store.delete_version(TENANT_A.tenant_id, VERSION)

    assert set(store.points) == {new_a.id, same_version_other_tenant.id}


async def test_an_unavailable_store_raises_instead_of_answering_empty() -> None:
    store = InMemoryVectorStore()
    store.unavailable = True

    with pytest.raises(VectorStoreUnavailableError):
        await store.query(TENANT_A, [1.0, 0.0], limit=5)
