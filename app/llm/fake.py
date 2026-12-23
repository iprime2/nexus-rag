"""A scripted LLM for tests and offline development (CA2).

It plays back a list of events, can pause to simulate a slow provider, and
records what it was asked and whether its stream was closed. Deterministic,
free and needs no key: every automated test uses it (GD3).
"""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass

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
class Pause:
    seconds: float


# What NEXUS_LLM_PROVIDER=fake answers outside tests: it cites S1, so the
# whole pipeline, citation check included, can be tried without a key.
DEVELOPMENT_SCRIPT: tuple[LLMEvent, ...] = (
    TextDelta("This answer comes from the fake development LLM. "),
    TextDelta("It cites the best source [S1]."),
    UsageReport(input_tokens=0, output_tokens=0),
    Completed(stop_reason="stop"),
)


class FakeLLM:
    def __init__(
        self,
        script: Sequence[object],
        *,
        name: str = "fake",
        model: str = "fake-model",
        capabilities: ProviderCapabilities | None = None,
    ) -> None:
        self.script = list(script)
        self.name = name
        self.model = model
        self.capabilities = capabilities or ProviderCapabilities()
        self.thinking_level: ThinkingLevel | None = None
        self.requests: list[LLMRequest] = []
        self.closed = False

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        try:
            for item in self.script:
                if isinstance(item, Pause):
                    await asyncio.sleep(item.seconds)
                else:
                    yield item  # type: ignore[misc]  # scripts hold events and pauses
        finally:
            self.closed = True
