"""The fallback chain (GD3, ADR-0007 Amendment 1), driven by scripted fake LLMs.

Rules: fall back only before the first token, only on a retryable failure
(429, 5xx, timeout), never on a 400; one budget for the whole chain; a
client that goes away cancels the provider call.
"""

import asyncio

import pytest

from app.llm.chain import ChainTimeouts, LLMClient
from app.llm.fake import FakeLLM, Pause
from app.llm.models import (
    Completed,
    LLMError,
    LLMEvent,
    LLMRequest,
    ProviderCapabilities,
    ProviderError,
    TextDelta,
    UsageReport,
)

REQUEST = LLMRequest(system="sys", user="question", max_output_tokens=100)
FAST = ChainTimeouts(first_token_seconds=0.2, fallback_budget_seconds=0.3, total_seconds=1.0)


def ok(*texts: str, name: str = "fake") -> list[object]:
    return [
        *(TextDelta(t) for t in texts),
        UsageReport(input_tokens=10, output_tokens=len(texts)),
        Completed(stop_reason="stop"),
    ]


def failure(status: int | None, *, retryable: bool) -> ProviderError:
    return ProviderError(message=f"HTTP {status}", retryable=retryable, status=status)


async def collect(client: LLMClient, request: LLMRequest = REQUEST) -> list[LLMEvent]:
    return [event async for event in client.stream(request)]


def texts(events: list[LLMEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, TextDelta))


async def test_the_primary_answers_and_no_fallback_is_called() -> None:
    primary = FakeLLM(ok("Inspect ", "daily [S1]."), name="gemini")
    backup = FakeLLM(ok("never"), name="anthropic")

    events = await collect(LLMClient([primary, backup], FAST))

    assert texts(events) == "Inspect daily [S1]."
    assert events[-1] == Completed(stop_reason="stop", provider="gemini", model="fake-model")
    assert (len(primary.requests), len(backup.requests)) == (1, 0)


async def test_a_retryable_failure_before_any_token_falls_back() -> None:
    primary = FakeLLM([failure(429, retryable=True)], name="gemini")
    backup = FakeLLM(ok("From the backup."), name="anthropic")

    events = await collect(LLMClient([primary, backup], FAST))

    assert texts(events) == "From the backup."
    assert isinstance(events[-1], Completed) and events[-1].provider == "anthropic"


async def test_a_bad_request_never_falls_back() -> None:
    primary = FakeLLM([failure(400, retryable=False)], name="gemini")
    backup = FakeLLM(ok("never"), name="anthropic")

    events = await collect(LLMClient([primary, backup], FAST))

    assert events == [failure(400, retryable=False).attributed("gemini", "fake-model")]
    assert backup.requests == []


async def test_a_failure_after_the_first_token_is_passed_on_without_fallback() -> None:
    primary = FakeLLM([TextDelta("Half a sent"), failure(503, retryable=True)], name="gemini")
    backup = FakeLLM(ok("never"), name="anthropic")

    events = await collect(LLMClient([primary, backup], FAST))

    assert texts(events) == "Half a sent"  # tokens can't be taken back (Q26)
    # The flag stays true: "no fallback" is the chain's rule, not the error's.
    # A client that asks again can get a whole answer (R3).
    assert events[-1] == failure(503, retryable=True).attributed("gemini", "fake-model")
    assert backup.requests == []


async def test_a_non_retryable_failure_after_the_first_token_stays_non_retryable() -> None:
    primary = FakeLLM([TextDelta("Half"), failure(400, retryable=False)], name="gemini")

    events = await collect(LLMClient([primary], FAST))

    assert isinstance(events[-1], ProviderError) and events[-1].retryable is False


async def test_a_slow_first_token_times_out_and_falls_back() -> None:
    primary = FakeLLM([Pause(5), *ok("late")], name="gemini")
    backup = FakeLLM(ok("On time."), name="anthropic")
    timeouts = ChainTimeouts(first_token_seconds=0.05, fallback_budget_seconds=1, total_seconds=2)

    events = await collect(LLMClient([primary, backup], timeouts))

    assert texts(events) == "On time."
    assert primary.closed  # the abandoned call is cancelled, not left running


async def test_the_chain_budget_stops_further_attempts() -> None:
    slow = [Pause(5), *ok("late")]
    first, second, third = (FakeLLM(slow, name=n) for n in ("gemini", "anthropic", "deepseek"))
    timeouts = ChainTimeouts(first_token_seconds=0.1, fallback_budget_seconds=0.15, total_seconds=2)

    loop = asyncio.get_running_loop()
    started = loop.time()
    events = await collect(LLMClient([first, second, third], timeouts))

    assert loop.time() - started < 0.4  # one budget for the chain, not one per provider
    assert third.requests == []
    assert isinstance(events[-1], ProviderError) and events[-1].retryable is True


async def test_all_providers_failing_returns_the_last_error() -> None:
    first = FakeLLM([failure(503, retryable=True)], name="gemini")
    second = FakeLLM([failure(429, retryable=True)], name="anthropic")

    events = await collect(LLMClient([first, second], FAST))

    assert events == [failure(429, retryable=True).attributed("anthropic", "fake-model")]


async def test_the_total_timeout_stops_a_stream_that_never_ends() -> None:
    primary = FakeLLM([TextDelta("Start"), Pause(5), *ok("end")], name="gemini")
    timeouts = ChainTimeouts(
        first_token_seconds=0.2, fallback_budget_seconds=0.2, total_seconds=0.1
    )

    events = await collect(LLMClient([primary], timeouts))

    assert texts(events) == "Start"
    # A timeout is retryable, as it is before the first token.
    assert isinstance(events[-1], ProviderError) and events[-1].retryable is True
    assert primary.closed


async def test_a_consumer_that_stops_early_closes_the_provider_call() -> None:
    primary = FakeLLM([TextDelta("one"), Pause(5), *ok("two")], name="gemini")
    stream = LLMClient([primary], FAST).stream(REQUEST)

    assert await anext(stream) == TextDelta("one")
    await stream.aclose()  # what a client disconnect does to the SSE response

    assert primary.closed


async def test_an_unsupported_option_is_rejected_before_any_call() -> None:
    no_temperature = ProviderCapabilities(supports_temperature=False)
    primary = FakeLLM(ok("x"), name="anthropic", capabilities=no_temperature)
    request = LLMRequest(system="s", user="q", max_output_tokens=10, temperature=0.2)

    with pytest.raises(LLMError) as raised:
        await collect(LLMClient([primary], FAST), request)

    assert raised.value.code == "LLM_UNSUPPORTED_OPTION"
    assert primary.requests == []


async def test_generate_collects_text_usage_and_who_answered() -> None:
    primary = FakeLLM(ok("A ", "B"), name="gemini")

    result = await LLMClient([primary], FAST).generate(REQUEST)

    assert (result.text, result.provider, result.stop_reason) == ("A B", "gemini", "stop")
    assert (result.input_tokens, result.output_tokens) == (10, 2)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (failure(503, retryable=True), "LLM_UNAVAILABLE"),
        (failure(400, retryable=False), "LLM_FAILED"),
    ],
)
async def test_generate_raises_on_failure(error: ProviderError, code: str) -> None:
    with pytest.raises(LLMError) as raised:
        await LLMClient([FakeLLM([error])], FAST).generate(REQUEST)
    assert raised.value.code == code


def test_a_chain_needs_one_to_three_providers() -> None:
    with pytest.raises(ValueError):
        LLMClient([], FAST)
    with pytest.raises(ValueError):
        LLMClient([FakeLLM([]) for _ in range(4)], FAST)
