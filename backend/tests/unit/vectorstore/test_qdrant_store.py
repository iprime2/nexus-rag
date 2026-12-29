"""QdrantVectorStore against qdrant-client's in-process engine.

``AsyncQdrantClient(location=":memory:")`` runs Qdrant's filtering and scoring
in this process, so these tests check our requests (alias, tenant filter,
payload, delete selector) without a server. The same behaviour is checked
against a real Qdrant in tests/integration/test_qdrant_store.py.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.core.tenancy import TenantContext
from app.vectorstore import VectorPoint, VectorStoreSettings, VectorStoreUnavailableError
from app.vectorstore.qdrant import QdrantVectorStore, ensure_collection

# The in-process engine ignores payload indexes (it scans); the real index is
# checked in the integration tests.
pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

SETTINGS = VectorStoreSettings(
    alias="chunks", collection="chunks__test-model__v1", dimensions=2, timeout_seconds=5
)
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


@pytest.fixture
async def client() -> AsyncIterator[AsyncQdrantClient]:
    client = AsyncQdrantClient(location=":memory:")
    await ensure_collection(client, SETTINGS)
    yield client
    await client.close()


@pytest.fixture
def store(client: AsyncQdrantClient) -> QdrantVectorStore:
    return QdrantVectorStore(client, SETTINGS)


async def test_setup_creates_the_collection_and_alias_once() -> None:
    client = AsyncQdrantClient(location=":memory:")

    first = await ensure_collection(client, SETTINGS)
    second = await ensure_collection(client, SETTINGS)

    assert (first.created_collection, first.created_alias) == (True, True)
    assert (second.created_collection, second.created_alias) == (False, False)
    assert second.alias_target == SETTINGS.collection
    info = await client.get_collection(SETTINGS.collection)
    assert isinstance(info.config.params.vectors, models.VectorParams)
    assert info.config.params.vectors.size == 2
    assert info.config.params.vectors.distance == models.Distance.COSINE


async def test_setup_leaves_an_alias_that_points_at_another_collection() -> None:
    client = AsyncQdrantClient(location=":memory:")
    await ensure_collection(client, SETTINGS)
    v2 = VectorStoreSettings(
        alias="chunks", collection="chunks__test-model__v2", dimensions=2, timeout_seconds=5
    )

    result = await ensure_collection(client, v2)

    # The new collection is created, but search keeps using v1 until a
    # re-embed fills v2 and someone switches the alias on purpose.
    assert result.created_collection is True
    assert result.alias_target == SETTINGS.collection


async def test_query_returns_only_the_tenants_points_best_first(store: QdrantVectorStore) -> None:
    near, far = point(TENANT_B, [1.0, 0.1]), point(TENANT_B, [0.1, 1.0])
    closest_but_other_tenant = point(TENANT_A, [1.0, 0.0])
    await store.upsert([far, closest_but_other_tenant, near])

    hits = await store.query(TENANT_B, [1.0, 0.0], limit=5)

    assert [hit.id for hit in hits] == [near.id, far.id]
    assert hits[0].score > hits[1].score


async def test_query_stops_at_the_limit(store: QdrantVectorStore) -> None:
    await store.upsert([point(TENANT_A, [1.0, float(i)]) for i in range(4)])

    assert len(await store.query(TENANT_A, [1.0, 0.0], limit=2)) == 2


async def test_writing_a_point_again_overwrites_it(
    store: QdrantVectorStore, client: AsyncQdrantClient
) -> None:
    # Q21: a retry after a crash writes the same IDs again: 100, not 160.
    points = [point(TENANT_A, [1.0, float(i)]) for i in range(5)]
    await store.upsert(points[:3])  # the crash
    await store.upsert(points)  # the retry

    assert (await client.count(SETTINGS.alias)).count == 5


async def test_the_payload_holds_filter_fields_but_no_text(
    store: QdrantVectorStore, client: AsyncQdrantClient
) -> None:
    written = point(TENANT_A, [1.0, 0.0])
    await store.upsert([written])

    [record] = await client.retrieve(SETTINGS.alias, ids=[str(written.id)])

    assert record.payload == {
        "tenant_id": str(written.tenant_id),
        "document_id": str(written.document_id),
        "document_version_id": str(written.document_version_id),
        "chunk_index": 0,
    }


async def test_delete_version_removes_only_that_tenants_version(
    store: QdrantVectorStore,
) -> None:
    old_a = point(TENANT_A, [1.0, 0.0])
    new_a = point(TENANT_A, [1.0, 0.0], version=uuid.uuid4())
    same_version_other_tenant = point(TENANT_B, [1.0, 0.0])
    await store.upsert([old_a, new_a, same_version_other_tenant])

    await store.delete_version(TENANT_A.tenant_id, VERSION)

    assert [hit.id for hit in await store.query(TENANT_A, [1.0, 0.0], limit=5)] == [new_a.id]
    assert [hit.id for hit in await store.query(TENANT_B, [1.0, 0.0], limit=5)] == [
        same_version_other_tenant.id
    ]


async def test_writing_nothing_makes_no_call() -> None:
    class NoCalls:
        async def upsert(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("no call expected")

    await QdrantVectorStore(NoCalls(), SETTINGS).upsert([])  # type: ignore[arg-type]


# ---------------------------------------------------------------- failures


async def test_an_unreachable_qdrant_raises_unavailable() -> None:
    # Nothing listens on port 1: the connection is refused at once.
    client = AsyncQdrantClient(url="http://127.0.0.1:1", timeout=1, check_compatibility=False)

    with pytest.raises(VectorStoreUnavailableError):
        await QdrantVectorStore(client, SETTINGS).query(TENANT_A, [1.0, 0.0], limit=5)


class Failing:
    """A client whose every query raises the given error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def query_points(self, *args: object, **kwargs: object) -> object:
        raise self.error


def unexpected(status: int) -> UnexpectedResponse:
    return UnexpectedResponse(status, "x", b"", httpx.Headers())


@pytest.mark.parametrize(
    "error",
    [
        unexpected(503),
        unexpected(500),
        unexpected(404),  # alias missing: setup didn't run
        unexpected(429),
        ResponseHandlingException(ConnectionError("reset")),
        httpx.ConnectError("refused"),
        TimeoutError(),
    ],
    ids=["503", "500", "404", "429", "handling", "connect", "timeout"],
)
async def test_outages_become_unavailable_never_an_empty_list(error: Exception) -> None:
    store = QdrantVectorStore(Failing(error), SETTINGS)  # type: ignore[arg-type]

    with pytest.raises(VectorStoreUnavailableError) as raised:
        await store.query(TENANT_A, [1.0, 0.0], limit=5)
    assert raised.value.__cause__ is error


async def test_a_bad_request_is_a_bug_and_is_not_hidden() -> None:
    store = QdrantVectorStore(Failing(unexpected(400)), SETTINGS)  # type: ignore[arg-type]

    with pytest.raises(UnexpectedResponse):
        await store.query(TENANT_A, [1.0, 0.0], limit=5)
