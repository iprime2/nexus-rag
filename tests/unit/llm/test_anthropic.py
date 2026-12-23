"""The Claude adapter on the official ``anthropic`` SDK, against a fake transport."""

import json

import anthropic
import httpx2 as httpx
import pytest

from app.llm.anthropic_provider import AnthropicProvider
from app.llm.models import Completed, LLMRequest, ProviderError, TextDelta, UsageReport
from tests.unit.llm.sse import recording, sse

REQUEST = LLMRequest(system="Rules.", user="Sources and question.", max_output_tokens=300)


def message_events(*texts: str, stop: str = "end_turn") -> httpx.Response:
    return sse(
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 120, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "hidden"},
        },
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        *(
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": t}}
            for t in texts
        ),
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 9},
        },
        {"type": "message_stop"},
        named=True,
    )


def provider(handler, model: str = "claude-opus-5-6"):  # type: ignore[no-untyped-def]
    transport, seen = recording(handler)
    http_client = anthropic.DefaultAsyncHttpxClient(transport=transport)
    adapter = AnthropicProvider.create(
        model=model,
        api_key="test-key-not-real",
        connect_timeout=5,
        read_timeout=120,
        http_client=http_client,
    )
    return adapter, seen


async def events_of(adapter: AnthropicProvider) -> list[object]:
    return [e async for e in adapter.stream(REQUEST)]


async def test_streams_only_the_answer_text_then_usage_then_completed() -> None:
    adapter, _ = provider(lambda _: message_events("Inspect ", "daily [S1]."))

    assert await events_of(adapter) == [
        TextDelta("Inspect "),
        TextDelta("daily [S1]."),  # thinking deltas are never part of the answer
        UsageReport(input_tokens=120, output_tokens=9),
        Completed(stop_reason="end_turn"),
    ]


async def test_the_request_carries_the_prompt_and_server_side_refusal_fallback() -> None:
    adapter, seen = provider(lambda _: message_events())
    await events_of(adapter)

    (request,) = seen
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5-6"
    assert body["system"] == "Rules."
    assert body["messages"] == [{"role": "user", "content": "Sources and question."}]
    assert body["max_tokens"] == 300 and body["stream"] is True
    assert "temperature" not in body  # Claude rejects it; the capability says so
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    assert "test-key-not-real" in request.headers["authorization"]  # SDK 2.x sends it here


async def test_models_without_server_side_fallback_get_no_beta() -> None:
    adapter, seen = provider(lambda _: message_events(), model="claude-haiku-4-5")
    await events_of(adapter)

    assert "fallbacks" not in json.loads(seen[0].content)
    assert "anthropic-beta" not in seen[0].headers


async def test_a_refusal_is_reported_as_the_stop_reason() -> None:
    adapter, _ = provider(lambda _: message_events(stop="refusal"))
    assert (await events_of(adapter))[-1] == Completed(stop_reason="refusal")


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (529, True), (500, True), (400, False), (401, False)]
)
async def test_http_failures_become_classified_errors_without_sdk_retries(
    status: int, retryable: bool
) -> None:
    error = {"type": "error", "error": {"type": "x", "message": "x"}}
    adapter, seen = provider(lambda _: httpx.Response(status, json=error))

    (event,) = await events_of(adapter)

    assert isinstance(event, ProviderError)
    assert (event.status, event.retryable) == (status, retryable)
    assert len(seen) == 1


def test_claude_does_not_accept_temperature() -> None:
    adapter, _ = provider(lambda _: message_events())
    assert adapter.capabilities.supports_temperature is False


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-haiku-4-5"])
@pytest.mark.parametrize("level", [None, "low"])
async def test_the_thinking_level_becomes_claudes_effort(model: str, level: str | None) -> None:
    adapter, seen = provider(lambda _: message_events(), model=model)
    adapter.thinking_level = level
    await events_of(adapter)

    expected = {"effort": level} if level else None
    assert json.loads(seen[0].content).get("output_config") == expected
