"""One adapter for every OpenAI-compatible chat API (GD2, GD3).

Presets: ``gemini`` (Google's OpenAI-compatible endpoint, so no Google SDK),
``deepseek``, ``openai``, and ``openai_compatible`` for any other server
(Ollama, vLLM, OpenRouter…) at ``NEXUS_LLM_BASE_URL``.

The SDK never retries (``max_retries=0``): the chain is the only layer that
decides what a failure means, as with embeddings (V1, Q16).
"""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Literal, Self

import httpx2 as httpx
import openai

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


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    base_url: str | None  # None: the SDK's default (api.openai.com), or the setting
    capabilities: ProviderCapabilities
    # OpenAI's newer models only take max_completion_tokens; the others take max_tokens.
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"


PRESETS: dict[str, Preset] = {
    "gemini": Preset(
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        ProviderCapabilities(supports_temperature=True),
    ),
    "deepseek": Preset(
        "deepseek", "https://api.deepseek.com", ProviderCapabilities(supports_temperature=True)
    ),
    "openai": Preset(
        "openai",
        None,
        # Reasoning models reject a temperature other than the default.
        ProviderCapabilities(supports_temperature=False),
        max_tokens_field="max_completion_tokens",
    ),
    "openai_compatible": Preset(
        "openai_compatible", None, ProviderCapabilities(supports_temperature=True)
    ),
}


class OpenAICompatibleProvider:
    def __init__(
        self,
        client: openai.AsyncOpenAI,
        preset: Preset,
        model: str,
        thinking_level: ThinkingLevel | None = None,
    ) -> None:
        self.client = client
        self.preset = preset
        self.name = preset.name
        self.model = model
        self.capabilities = preset.capabilities
        self.thinking_level = thinking_level

    @classmethod
    def create(
        cls,
        preset: Preset,
        *,
        model: str,
        api_key: str,
        base_url: str | None,
        connect_timeout: float,
        read_timeout: float,
        thinking_level: ThinkingLevel | None = None,
        http_client: openai.DefaultAsyncHttpxClient | None = None,
    ) -> Self:
        client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or preset.base_url,
            max_retries=0,
            # The chain enforces first-token and total time; this is the backstop.
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            http_client=http_client,
        )
        return cls(client, preset, model, thinking_level)

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        by_field = self.preset.max_tokens_field == "max_tokens"
        try:
            stream = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.user},
                ],
                stream=True,
                stream_options={"include_usage": True},
                max_tokens=request.max_output_tokens if by_field else openai.omit,
                max_completion_tokens=openai.omit if by_field else request.max_output_tokens,
                reasoning_effort=self.thinking_level or openai.omit,
                temperature=openai.omit if request.temperature is None else request.temperature,
            )
        except STATUS_ERRORS as error:
            yield from_status(error.status_code)
            return
        except CONNECTION_ERRORS as error:
            yield from_connection(error)
            return

        stop_reason = "stop"
        usage: UsageReport | None = None
        try:
            async for chunk in stream:
                if chunk.usage is not None:  # the last chunk, with no choices
                    # Gemini reports hidden thinking tokens only in the total, but
                    # bills them as output. OpenAI already counts them as completion.
                    generated = chunk.usage.total_tokens - chunk.usage.prompt_tokens
                    usage = UsageReport(
                        input_tokens=chunk.usage.prompt_tokens,
                        output_tokens=max(chunk.usage.completion_tokens, generated),
                    )
                for choice in chunk.choices:
                    if choice.delta.content:
                        yield TextDelta(choice.delta.content)
                    if choice.finish_reason is not None:
                        stop_reason = choice.finish_reason
        except STATUS_ERRORS as error:
            yield from_status(error.status_code)
            return
        except CONNECTION_ERRORS as error:
            yield from_connection(error)
            return
        finally:
            await stream.close()  # also runs when the consumer stops early

        if usage is not None:
            yield usage
        yield Completed(stop_reason=stop_reason)
