"""``POST /v1/query`` with ``Accept: text/event-stream`` (W5b S6).

The contract is docs/api-specification.md §4. The last test runs a real
uvicorn server: only a real connection can show what a disconnect does.
"""

import asyncio
import json
import socket
from typing import Any

import pytest
import uvicorn
from httpx import AsyncClient, Response

from app.api.dependencies.auth import get_tenant_context
from app.api.dependencies.providers import get_answer_service
from app.core.config import Settings
from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT
from app.llm.fake import FakeLLM, Pause
from app.llm.models import ProviderError, TextDelta
from app.main import create_app
from tests.unit.api.test_query_api import URL, make_client
from tests.unit.generation.test_service import ENGINE_OIL, TENANT_A, World, answer_events

SSE = {"Accept": "text/event-stream"}


async def ask(world: World, body: dict[str, Any] | None = None) -> Response:
    async for client in make_client(world):
        return await client.post(URL, json=body or {"question": "oil?"}, headers=SSE)
    raise AssertionError


async def world_with(*llm_events: object) -> World:
    world = World(FakeLLM(llm_events, name="gemini"))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    return world


def events(response: Response) -> list[tuple[str, Any]]:
    parsed = []
    for block in response.text.strip().split("\n\n"):
        if block.startswith(":"):
            continue
        name, data = block.split("\n")
        parsed.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return parsed


async def test_the_events_come_in_the_documented_order() -> None:
    response = await ask(await world_with(*answer_events("Every 50\n", "hours [S1] [S9].")))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    got = events(response)
    assert [name for name, _ in got] == ["meta", "sources", "token", "token", "citations", "done"]
    data = dict(got)
    assert data["meta"] == {"request_id": response.headers["x-request-id"]}
    (source,) = data["sources"]["sources"]
    assert set(source) == {"source_id", "document_id", "title", "pages"}
    assert got[2][1] == {"text": "Every 50\n"}  # a newline can't break the framing
    assert [c["source_id"] for c in data["citations"]["citations"]] == ["S1"]
    assert data["citations"]["invalid_citations_removed"] == 1
    assert data["citations"]["uncited"] is False
    assert data["citations"]["insufficient_evidence"] is False
    assert data["done"]["usage"]["provider"] == "gemini"
    assert data["done"]["degraded"] == []
    assert {"retrieval", "ttft", "total"} <= set(data["done"]["timings_ms"])


async def test_no_evidence_streams_the_fixed_text_and_no_sources() -> None:
    got = events(await ask(World()))

    assert [name for name, _ in got] == ["meta", "sources", "token", "citations", "done"]
    data = dict(got)
    assert data["sources"] == {"sources": []}
    assert data["token"] == {"text": INSUFFICIENT_EVIDENCE_TEXT}
    assert data["citations"]["insufficient_evidence"] is True
    assert data["done"]["usage"] is None


@pytest.mark.parametrize(
    ("llm_events", "sent", "status", "code"),
    [
        ([ProviderError("down", retryable=True)], [], 503, "LLM_UNAVAILABLE"),
        ([TextDelta("Half"), ProviderError("x", retryable=True)], ["Half"], 503, "LLM_UNAVAILABLE"),
        ([TextDelta("Half"), ProviderError("x", retryable=False)], ["Half"], 502, "LLM_FAILED"),
        (answer_events("Half", stop="refusal"), ["Half"], 502, "LLM_REFUSED"),
    ],
)
async def test_a_model_failure_is_an_error_event_and_nothing_after_it(
    llm_events: list[object], sent: list[str], status: int, code: str
) -> None:
    response = await ask(await world_with(*llm_events))

    assert response.status_code == 200  # already sent when the model failed
    got = events(response)
    assert [d["text"] for name, d in got if name == "token"] == sent
    assert [name for name, _ in got if name in ("citations", "done")] == []
    name, problem = got[-1]
    assert name == "error"
    assert (problem["status"], problem["code"]) == (status, code)
    assert problem["request_id"] == response.headers["x-request-id"]


async def test_a_bug_mid_stream_is_an_error_event_without_details(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = await world_with(TextDelta("Half"), "not an event")  # a stand-in for a bug

    response = await ask(world)

    name, problem = events(response)[-1]
    assert (name, problem["code"], problem["status"]) == ("error", "INTERNAL_ERROR", 500)
    logs = capsys.readouterr().out
    assert "answer.stream_failed" in logs
    assert "Half" not in logs  # the failure is logged, the customer's text is not


async def test_a_failure_before_the_stream_keeps_its_real_status() -> None:
    world = await world_with(*answer_events("never"))
    world.store.unavailable = True
    response = await ask(world)
    assert (response.status_code, response.json()["code"]) == (503, "VECTOR_STORE_UNAVAILABLE")

    response = await ask(World(), {"question": "oil?", "filters": {}})
    assert (response.status_code, response.json()["code"]) == (422, "FIELD_NOT_SUPPORTED")


async def test_a_client_that_leaves_cancels_the_model_call() -> None:
    world = await world_with(TextDelta("First [S1]."), Pause(0.9), *answer_events("late"))
    llm = world.llms[0]
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_tenant_context] = lambda: TENANT_A
    app.dependency_overrides[get_answer_service] = world.service
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with (
                AsyncClient(trust_env=False) as client,
                client.stream(
                    "POST", f"http://127.0.0.1:{port}{URL}", json={"question": "oil?"}, headers=SSE
                ) as response,
            ):
                async for line in response.aiter_lines():
                    if "First" in line:  # arrived before the answer was finished: not buffered
                        assert not llm.closed
                        break
            # The connection is closed now; the model would have gone on for 0.9 s.
            await asyncio.sleep(0.3)
            assert llm.closed
        finally:
            server.should_exit = True
            await serving


async def test_the_last_event_names_the_fake_parts() -> None:
    world = World()  # no documents: also "not enough information" must say it
    world.fake_parts = ("fake_embeddings", "fake_llm")
    data = dict(events(await ask(world)))
    assert data["done"]["degraded"] == ["fake_embeddings", "fake_llm"]
