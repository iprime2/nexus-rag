"""Calls the LLM with timeouts and the fallback chain (GD3, ADR-0007 Amendment 1).

Rules, each one tested in tests/unit/llm/test_chain.py:

* Fall back only **before the first token**: sent tokens can't be taken back,
  and a second model would mix two answers (Q26). A failure after it is
  passed on as it is: "no fallback" is the chain's rule, and ``retryable``
  still tells the caller whether asking again can work.
* Only on a **retryable** failure (429, 5xx, timeout, lost connection),
  never on a 400: the next provider would reject the same request.
* One **budget for the whole chain** before the first token (30 s by
  default), and each provider at most ``first_token_seconds`` (20 s) of it.
  After the first token, ``total_seconds`` (120 s) caps the whole answer.
* Closing the stream (a client that went away) closes the provider's
  stream, which cancels its HTTP call: no tokens paid for nobody.
"""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass

import structlog

from app.llm.models import (
    Completed,
    LLMError,
    LLMEvent,
    LLMRequest,
    LLMResult,
    ProviderError,
    TextDelta,
    UsageReport,
)
from app.llm.provider import LLMProvider

logger = structlog.get_logger(__name__)

MAX_PROVIDERS = 3  # GD3: the primary plus at most two fallbacks


@dataclass(frozen=True, slots=True)
class ChainTimeouts:
    first_token_seconds: float = 20.0
    fallback_budget_seconds: float = 30.0
    total_seconds: float = 120.0


class LLMClient:
    def __init__(self, providers: Sequence[LLMProvider], timeouts: ChainTimeouts) -> None:
        if not 1 <= len(providers) <= MAX_PROVIDERS:
            raise ValueError(f"an LLM chain has 1 to {MAX_PROVIDERS} providers")
        self.providers = list(providers)
        self.timeouts = timeouts

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self._check_options(request)
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget_ends = started + self.timeouts.fallback_budget_seconds
        last_error: ProviderError | None = None

        for provider in self.providers:
            if loop.time() >= budget_ends:
                break
            if last_error is not None:
                logger.warning(
                    "llm_fallback",
                    failed=last_error.provider,
                    status=last_error.status,
                    next=provider.name,
                )
            first_token_by = min(loop.time() + self.timeouts.first_token_seconds, budget_ends)
            sent_text = False
            events = provider.stream(request)
            try:
                while True:
                    deadline = (
                        started + self.timeouts.total_seconds if sent_text else first_token_by
                    )
                    try:
                        event = await asyncio.wait_for(anext(events), deadline - loop.time())
                    except StopAsyncIteration:
                        return
                    except TimeoutError:
                        event = ProviderError(
                            message="The model did not answer in time.", retryable=True
                        )

                    if isinstance(event, ProviderError):
                        error = event.attributed(provider.name, provider.model)
                        if sent_text:
                            # Too late for another model: pass the failure on and stop.
                            # ``retryable`` keeps its meaning for the caller: asking
                            # again from the start can work (R3).
                            yield error
                            return
                        if not error.retryable:
                            yield error
                            return
                        last_error = error
                        break  # try the next provider
                    if isinstance(event, TextDelta):
                        sent_text = True
                    if isinstance(event, Completed):
                        yield event.attributed(provider.name, provider.model)
                        return
                    yield event
            finally:
                await events.aclose()

        yield last_error or ProviderError(message="No provider was tried.", retryable=True)

    async def generate(self, request: LLMRequest) -> LLMResult:
        """The whole answer at once; raises ``LLMError`` on failure."""
        parts: list[str] = []
        usage = UsageReport(input_tokens=None, output_tokens=None)
        async with aclosing(self.stream(request)) as events:
            async for event in events:
                if isinstance(event, TextDelta):
                    parts.append(event.text)
                elif isinstance(event, UsageReport):
                    usage = event
                elif isinstance(event, ProviderError):
                    code = "LLM_UNAVAILABLE" if event.retryable else "LLM_FAILED"
                    raise LLMError(code, f"{event.provider}: {event.message}")
                else:
                    return LLMResult(
                        text="".join(parts),
                        stop_reason=event.stop_reason,
                        provider=event.provider or "",
                        model=event.model or "",
                        input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens,
                    )
        raise LLMError("LLM_FAILED", "The model stream ended without completing.")

    def _check_options(self, request: LLMRequest) -> None:
        # Checked against every provider of the chain: a fallback must not
        # silently drop an option the primary honoured.
        if request.temperature is not None:
            for provider in self.providers:
                if not provider.capabilities.supports_temperature:
                    raise LLMError(
                        "LLM_UNSUPPORTED_OPTION",
                        f"{provider.name} ({provider.model}) does not accept temperature.",
                    )
