"""The interface every LLM adapter implements (CA2; NestJS: an interface token).

Adapters only stream. Timeouts, fallback and collecting a whole answer live
once, in ``app.llm.chain.LLMClient``, instead of in every adapter.
"""

from collections.abc import AsyncGenerator
from typing import Protocol

from app.llm.models import LLMEvent, LLMRequest, ProviderCapabilities, ThinkingLevel


class LLMProvider(Protocol):
    name: str  # "gemini", "anthropic", …: the label in logs and traces
    model: str
    capabilities: ProviderCapabilities
    thinking_level: ThinkingLevel | None  # None: the model's own default

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        """Yield events; closing the iterator must cancel the HTTP call."""
        ...
