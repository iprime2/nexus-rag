"""Types shared by every LLM provider (W5 lesson CA2, ADR-0007).

A provider's ``stream()`` yields these events in order:
``TextDelta``* → ``UsageReport``? → ``Completed``, or stops at a
``ProviderError``. Failures are events, not exceptions, so the chain can
decide in one place whether a failure is worth a fallback.
"""

import dataclasses
from dataclasses import dataclass
from typing import Literal

# How much a model thinks before it answers. Not every model has every level.
ThinkingLevel = Literal["minimal", "low", "medium", "high", "xhigh"]


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """What a provider accepts. An option it lacks is rejected, never dropped (CA2)."""

    supports_temperature: bool = True


@dataclass(frozen=True, slots=True)
class LLMRequest:
    system: str
    user: str
    max_output_tokens: int
    temperature: float | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class UsageReport:
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True, slots=True)
class Completed:
    stop_reason: str
    provider: str | None = None  # filled in by the chain: who actually answered
    model: str | None = None

    def attributed(self, provider: str, model: str) -> "Completed":
        return dataclasses.replace(self, provider=provider, model=model)


@dataclass(frozen=True, slots=True)
class ProviderError:
    """A failed call. ``retryable``: 429, 5xx, timeouts and lost connections."""

    message: str
    retryable: bool
    status: int | None = None
    provider: str | None = None
    model: str | None = None

    def attributed(self, provider: str, model: str) -> "ProviderError":
        return dataclasses.replace(self, provider=provider, model=model)


LLMEvent = TextDelta | UsageReport | Completed | ProviderError


@dataclass(frozen=True, slots=True)
class LLMResult:
    """A whole answer, for callers that don't stream (the CLI, the JSON API)."""

    text: str
    stop_reason: str
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class LLMError(Exception):
    """An LLM failure with a stable code.

    ``LLM_NOT_CONFIGURED`` · ``LLM_UNSUPPORTED_OPTION`` · ``LLM_UNAVAILABLE``
    (every provider failed in a way that may pass: 503) · ``LLM_FAILED``
    (a failure retrying won't fix).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
