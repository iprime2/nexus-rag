"""The OpenAI-compatible adapter (GD2/GD3): gemini, deepseek, openai and any
compatible server, run against a fake HTTP transport. Real SDK, no network."""

import json

import httpx2 as httpx
import openai
import pytest

from app.llm.models import Completed, LLMRequest, ProviderError, TextDelta, UsageReport
from app.llm.openai_compatible import PRESETS, OpenAICompatibleProvider
from tests.unit.llm.sse import recording, sse

REQUEST = LLMRequest(system="Rules.", user="Sources and question.", max_output_tokens=300)


def chunk(content: str | None = None, finish: str | None = None) -> dict[str, object]:
    delta = {} if content is None else {"content": content}
    return {
        "id": "c1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


USAGE = {
    "id": "c1",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "m",
    "choices": [],
    "usage": {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49},
}


def provider(preset: str, handler, base_url: str | None = None):  # type: ignore[no-untyped-def]
    transport, seen = recording(handler)
    http_client = openai.DefaultAsyncHttpxClient(transport=transport)
    adapter = OpenAICompatibleProvider.create(
        PRESETS[preset],
        model="test-model",
        api_key="test-key-not-real",
        base_url=base_url,
        connect_timeout=5,
        read_timeout=120,
        http_client=http_client,
    )
    return adapter, seen


async def events_of(adapter: OpenAICompatibleProvider) -> list[object]:
    return [e async for e in adapter.stream(REQUEST)]


async def test_streams_text_then_usage_then_completed() -> None:
    body = sse(chunk("Inspect "), chunk("daily [S1]."), chunk(finish="stop"), USAGE, done=True)
    adapter, _ = provider("gemini", lambda _: body)

    assert await events_of(adapter) == [
        TextDelta("Inspect "),
        TextDelta("daily [S1]."),
        UsageReport(input_tokens=42, output_tokens=7),
        Completed(stop_reason="stop"),
    ]


async def test_gemini_preset_calls_googles_openai_endpoint_with_the_prompt() -> None:
    adapter, seen = provider("gemini", lambda _: sse(chunk(finish="stop"), done=True))
    await events_of(adapter)

    (request,) = seen
    assert str(request.url).startswith("https://generativelanguage.googleapis.com/v1beta/openai/")
    body = json.loads(request.content)
    assert body["model"] == "test-model"
    assert body["messages"] == [
        {"role": "system", "content": "Rules."},
        {"role": "user", "content": "Sources and question."},
    ]
    assert body["max_tokens"] == 300
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert request.headers["authorization"] == "Bearer test-key-not-real"


async def test_hidden_thinking_tokens_are_counted_as_output() -> None:
    # Measured on Gemini (2026-12-23): 3,073 thinking tokens appeared only in the
    # total. They are billed as output and count towards max_tokens.
    usage = {"prompt_tokens": 57, "completion_tokens": 7, "total_tokens": 3137}
    body = sse(chunk("4.5"), chunk(finish="stop"), {**USAGE, "usage": usage}, done=True)
    adapter, _ = provider("gemini", lambda _: body)

    assert UsageReport(input_tokens=57, output_tokens=3080) in await events_of(adapter)


async def test_openai_preset_uses_max_completion_tokens() -> None:
    adapter, seen = provider("openai", lambda _: sse(chunk(finish="stop"), done=True))
    await events_of(adapter)

    body = json.loads(seen[0].content)
    assert body["max_completion_tokens"] == 300 and "max_tokens" not in body
    assert str(seen[0].url).startswith("https://api.openai.com/")


async def test_deepseek_and_custom_base_urls() -> None:
    adapter, seen = provider("deepseek", lambda _: sse(chunk(finish="stop"), done=True))
    await events_of(adapter)
    assert str(seen[0].url).startswith("https://api.deepseek.com/")

    adapter, seen = provider(
        "openai_compatible",
        lambda _: sse(chunk(finish="stop"), done=True),
        base_url="http://localhost:11434/v1",
    )
    await events_of(adapter)
    assert str(seen[0].url).startswith("http://localhost:11434/v1/")


async def test_temperature_is_sent_only_when_set() -> None:
    adapter, seen = provider("gemini", lambda _: sse(chunk(finish="stop"), done=True))
    await events_of(adapter)
    assert "temperature" not in json.loads(seen[0].content)

    request = LLMRequest(system="s", user="u", max_output_tokens=5, temperature=0.1)
    _ = [e async for e in adapter.stream(request)]
    assert json.loads(seen[1].content)["temperature"] == 0.1


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (500, True), (503, True), (400, False), (401, False)]
)
async def test_http_failures_become_classified_errors_without_sdk_retries(
    status: int, retryable: bool
) -> None:
    adapter, seen = provider("gemini", lambda _: httpx.Response(status, json={"error": {}}))

    (event,) = await events_of(adapter)

    assert isinstance(event, ProviderError)
    assert (event.status, event.retryable) == (status, retryable)
    assert len(seen) == 1  # max_retries=0: only the chain decides what happens next


async def test_a_lost_connection_is_retryable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    adapter, _ = provider("gemini", refuse)
    (event,) = await events_of(adapter)
    assert isinstance(event, ProviderError) and event.retryable and event.status is None


def test_presets_declare_their_capabilities() -> None:
    assert PRESETS["gemini"].capabilities.supports_temperature is True
    assert PRESETS["openai"].capabilities.supports_temperature is False  # reasoning models


@pytest.mark.parametrize("level", [None, "medium"])
async def test_the_thinking_level_is_sent_only_when_set(level: str | None) -> None:
    adapter, seen = provider("gemini", lambda _: sse(chunk(finish="stop"), done=True))
    adapter.thinking_level = level
    await events_of(adapter)

    assert json.loads(seen[0].content).get("reasoning_effort") == level
