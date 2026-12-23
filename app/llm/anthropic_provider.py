"""The Claude adapter, on the official ``anthropic`` SDK (GD2, ADR-0007).

* Only ``text_delta`` events become answer text. Current Claude models think
  before answering; their thinking blocks are never part of the answer.
* Claude rejects ``temperature``, so the capability says so and the chain
  refuses such a request instead of dropping the option (CA2).
* Models that support it get the API's **server-side refusal fallback**: if
  a safety classifier declines, the API re-runs the request on a fallback
  model inside the same stream. A refusal that remains is reported as
  ``stop_reason="refusal"``.
* ``max_retries=0``: only the chain decides about retries and fallback.
"""

from collections.abc import AsyncGenerator
from typing import Self

import anthropic
import httpx2 as httpx
from anthropic import AsyncStream
from anthropic.types.beta import (
    BetaMessageParam,
    BetaOutputConfigParam,
    BetaRawContentBlockDeltaEvent,
    BetaRawMessageDeltaEvent,
    BetaRawMessageStartEvent,
    BetaRawMessageStreamEvent,
    BetaTextDelta,
)

from app.llm.errors import CONNECTION_ERRORS, STATUS_ERRORS, from_connection, from_status
from app.llm.models import (
    Completed,
    LLMEvent,
    LLMRequest,
    ProviderCapabilities,
    TextDelta,
    ThinkingLevel,
    UsageReport,
)

SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept fallbacks="default" (the Claude API docs, 2026-12). Any
# other model gets no beta, because an unknown parameter would be a 400.
SERVER_FALLBACK_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-opus-5-6",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
    }
)


class AnthropicProvider:
    name = "anthropic"
    capabilities = ProviderCapabilities(supports_temperature=False)

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        model: str,
        thinking_level: ThinkingLevel | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.thinking_level = thinking_level

    @classmethod
    def create(
        cls,
        *,
        model: str,
        api_key: str,
        connect_timeout: float,
        read_timeout: float,
        thinking_level: ThinkingLevel | None = None,
        http_client: anthropic.DefaultAsyncHttpxClient | None = None,
    ) -> Self:
        client = anthropic.AsyncAnthropic(
            api_key=api_key,
            max_retries=0,
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            http_client=http_client,
        )
        return cls(client, model, thinking_level)

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        try:
            stream = await self._open(request)
        except STATUS_ERRORS as error:
            yield from_status(error.status_code)
            return
        except CONNECTION_ERRORS as error:
            yield from_connection(error)
            return

        input_tokens: int | None = None
        output_tokens: int | None = None
        stop_reason = "end_turn"
        try:
            async for event in stream:
                if isinstance(event, BetaRawMessageStartEvent):
                    input_tokens = event.message.usage.input_tokens
                elif isinstance(event, BetaRawContentBlockDeltaEvent) and isinstance(
                    event.delta, BetaTextDelta
                ):
                    yield TextDelta(event.delta.text)
                elif isinstance(event, BetaRawMessageDeltaEvent):
                    output_tokens = event.usage.output_tokens
                    if event.delta.stop_reason is not None:
                        stop_reason = event.delta.stop_reason
        except STATUS_ERRORS as error:  # an error event in the middle of the stream
            yield from_status(error.status_code)
            return
        except CONNECTION_ERRORS as error:
            yield from_connection(error)
            return
        finally:
            await stream.close()

        yield UsageReport(input_tokens=input_tokens, output_tokens=output_tokens)
        yield Completed(stop_reason=stop_reason)

    async def _open(self, request: LLMRequest) -> AsyncStream[BetaRawMessageStreamEvent]:
        messages: list[BetaMessageParam] = [{"role": "user", "content": request.user}]
        output_config: BetaOutputConfigParam | anthropic.Omit = anthropic.omit
        if self.thinking_level == "minimal":
            raise ValueError("Claude has no minimal effort")  # Settings refuses it at startup
        if self.thinking_level is not None:
            output_config = {"effort": self.thinking_level}  # Claude's name for it
        if self.model in SERVER_FALLBACK_MODELS:
            return await self.client.beta.messages.create(
                model=self.model,
                max_tokens=request.max_output_tokens,
                system=request.system,
                messages=messages,
                output_config=output_config,
                stream=True,
                betas=[SERVER_FALLBACK_BETA],
                fallbacks="default",
            )
        return await self.client.beta.messages.create(
            model=self.model,
            max_tokens=request.max_output_tokens,
            system=request.system,
            messages=messages,
            output_config=output_config,
            stream=True,
        )
