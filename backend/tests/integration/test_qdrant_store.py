"""QdrantVectorStore against a real Qdrant server (W4).

The unit tests use qdrant-client's in-process engine, which ignores payload
indexes. These run the same key checks on the real server, with the real
tenant index, plus the setup job's idempotency.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from qdrant_client import AsyncQdrantClient

from app.core.config import Settings
from app.core.tenancy import TenantContext
from app.ingestion.embedding.fake import fake_vector
from app.vectorstore import VectorPoint
from app.vectorstore.qdrant import QdrantVectorStore, create_client, ensure_collection

pytestmark = pytest.mark.integration

TENANT_A = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="a", api_key_id=uuid.uuid4())
TENANT_B = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="b", api_key_id=uuid.uuid4())
VERSION = uuid.uuid4()


def point(
    tenant: TenantContext, direction: int, dimensions: int, *, version: uuid.UUID = VERSION
) -> VectorPoint:
    vector = [0.0] * dimensions
    vector[direction] = 1.0
    vector[(direction + 1) % dimensions] = 0.1
    return VectorPoint(
        id=uuid.uuid4(),
        vector=vector,
        tenant_id=tenant.tenant_id,
        document_id=uuid.uuid4(),
        document_version_id=version,
        chunk_index=0,
    )


def axis(direction: int, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[direction] = 1.0
    return vector


@pytest.fixture
async def client(vector_settings: Settings) -> AsyncIterator[AsyncQdrantClient]:
    client = create_client(vector_settings)
    yield client
    await client.close()


@pytest.fixture
def store(client: AsyncQdrantClient, vector_settings: Settings) -> QdrantVectorStore:
    return QdrantVectorStore(client, vector_settings.vector_store)


async def test_setup_is_idempotent_and_indexes_the_tenant(
    client: AsyncQdrantClient, vector_settings: Settings
) -> None:
    again = await ensure_collection(client, vector_settings.vector_store)

    assert (again.created_collection, again.created_alias) == (False, False)
    info = await client.get_collection(vector_settings.vector_store.collection)
    schema = info.payload_schema
    assert schema["tenant_id"].params is not None
    assert getattr(schema["tenant_id"].params, "is_tenant", None) is True
    assert "document_version_id" in schema


async def test_tenant_b_never_gets_tenant_a_points(
    store: QdrantVectorStore, vector_settings: Settings
) -> None:
    dims = vector_settings.embedding_dimensions
    a_exact_match = point(TENANT_A, 0, dims)
    b_far = point(TENANT_B, 5, dims)
    await store.upsert([a_exact_match, b_far])

    hits = await store.query(TENANT_B, axis(0, dims), limit=5)

    assert [hit.id for hit in hits] == [b_far.id]


async def test_retry_overwrites_and_delete_version_is_scoped(
    store: QdrantVectorStore, client: AsyncQdrantClient, vector_settings: Settings
) -> None:
    dims = vector_settings.embedding_dimensions
    old = [point(TENANT_A, i, dims) for i in range(3)]
    new = point(TENANT_A, 0, dims, version=uuid.uuid4())
    other_tenant_same_version = point(TENANT_B, 0, dims)
    await store.upsert(old[:2])
    await store.upsert([*old, new, other_tenant_same_version])  # retry: same IDs again

    assert (await client.count(vector_settings.vector_store.alias)).count == 5

    await store.delete_version(TENANT_A.tenant_id, VERSION)

    assert [h.id for h in await store.query(TENANT_A, axis(0, dims), limit=5)] == [new.id]
    assert [h.id for h in await store.query(TENANT_B, axis(0, dims), limit=5)] == [
        other_tenant_same_version.id
    ]


async def test_a_document_too_big_for_one_request_is_written(
    store: QdrantVectorStore, client: AsyncQdrantClient, vector_settings: Settings
) -> None:
    """Qdrant refuses a request over 32 MB: about 1,000 passages with full-length vectors."""
    vector = fake_vector("as long as a real one when written as JSON", 1536)
    points = [
        VectorPoint(uuid.uuid4(), vector, TENANT_A.tenant_id, uuid.uuid4(), VERSION, index)
        for index in range(1_200)
    ]
    await store.upsert(points)
    assert (await client.count(vector_settings.vector_store.alias)).count == len(points)
