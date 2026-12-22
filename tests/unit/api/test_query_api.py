"""``POST /v1/query`` (W5 S5), JSON path, with the service built on fakes.

The real auth and Postgres paths are covered by
tests/integration/test_query_api.py; here the tenant and the service are
injected, the way a NestJS test overrides a provider.
"""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies.auth import get_tenant_context
from app.api.dependencies.providers import get_answer_service
from app.core.config import Settings
from app.llm.fake import FakeLLM
from app.llm.models import ProviderError
from app.main import create_app
from tests.unit.generation.test_service import ENGINE_OIL, TENANT_A, World, answer_events

URL = "/v1/query"


async def make_client(world: World) -> AsyncIterator[AsyncClient]:
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_tenant_context] = lambda: TENANT_A
    app.dependency_overrides[get_answer_service] = world.service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        yield client


@pytest.fixture
async def world() -> World:
    world = World()
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    return world


@pytest.fixture
async def client(world: World) -> AsyncIterator[AsyncClient]:
    async for client in make_client(world):
        yield client


async def test_a_question_returns_a_cited_answer(client: AsyncClient) -> None:
    response = await client.post(URL, json={"question": "How often is the oil checked?"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Check it every 50 hours [S1]."
    assert body["insufficient_evidence"] is False
    assert body["uncited"] is False and body["invalid_citations_removed"] == 0
    (citation,) = body["citations"]
    assert citation["source_id"] == "S1" and citation["pages"] == [12, 12]
    assert set(citation) == {
        "source_id",
        "document_id",
        "version_id",
        "title",
        "pages",
        "chunk_ids",
    }
    assert body["usage"]["provider"] == "gemini"
    assert body["degraded"] == []
    assert {"retrieval", "total"} <= set(body["timings_ms"])


async def test_top_k_is_passed_to_search(client: AsyncClient, world: World) -> None:
    await client.post(URL, json={"question": "oil?", "retrieval": {"top_k": 3}})
    assert world.store.queries[-1][1] == 3


async def test_insufficient_evidence_is_a_normal_answer(world: World) -> None:
    empty = World()  # no documents
    async for client in make_client(empty):
        body = (await client.post(URL, json={"question": "oil?"})).json()
        assert body["insufficient_evidence"] is True
        assert body["citations"] == [] and body["usage"] is None


@pytest.mark.parametrize(
    "extra",
    [
        {"conversation_id": "c1"},
        {"filters": {"tags": ["hr"]}},
        {"generation": {"provider": "anthropic"}},
        {"retrieval": {"use_reranker": True}},
    ],
)
async def test_spec_fields_not_built_yet_are_refused_not_ignored(
    client: AsyncClient, extra: dict[str, object]
) -> None:
    response = await client.post(URL, json={"question": "oil?", **extra})

    assert response.status_code == 422
    assert response.json()["code"] == "FIELD_NOT_SUPPORTED"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": ""},
        {"question": "x" * 2001},
        {"question": "oil?", "retrieval": {"top_k": 11}},
        {"question": "oil?", "unknown": 1},
    ],
)
async def test_invalid_requests_are_422(client: AsyncClient, body: dict[str, object]) -> None:
    assert (await client.post(URL, json=body)).status_code == 422


async def test_streaming_is_refused_until_it_exists(client: AsyncClient) -> None:
    response = await client.post(
        URL, json={"question": "oil?"}, headers={"Accept": "text/event-stream"}
    )
    assert response.status_code == 406
    assert response.json()["code"] == "STREAMING_NOT_AVAILABLE"


@pytest.mark.parametrize(
    ("llm_events", "status", "code"),
    [
        ([ProviderError("HTTP 503", retryable=True, status=503)], 503, "LLM_UNAVAILABLE"),
        ([ProviderError("HTTP 400", retryable=False, status=400)], 502, "LLM_FAILED"),
        (answer_events("x", stop="refusal"), 502, "LLM_REFUSED"),
    ],
)
async def test_model_failures_map_to_problem_responses(
    llm_events: list[object], status: int, code: str
) -> None:
    world = World(FakeLLM(llm_events))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    async for client in make_client(world):
        response = await client.post(URL, json={"question": "oil?"})
        assert response.status_code == status
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == code


async def test_a_vector_store_outage_is_503(world: World) -> None:
    world.store.unavailable = True
    async for client in make_client(world):
        response = await client.post(URL, json={"question": "oil?"})
        assert (response.status_code, response.json()["code"]) == (503, "VECTOR_STORE_UNAVAILABLE")
