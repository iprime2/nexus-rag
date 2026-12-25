"""Types shared by the embedding batcher, its providers and the settings (W3).

Spec: docs/specs/w3-embedding-batcher.md. Decisions V1 to V4:
docs/learning/03-embedding-concepts.md.
"""

from dataclasses import dataclass

# One embedding: ``dimensions`` floats (1,536 for text-embedding-3-small).
type Vector = list[float]

# What a provider returns for one request: each vector with the position of
# its input text, as the API reports it (``data[i].index``). The batcher puts
# them back in order and checks that nothing is missing (spec §4).
type IndexedVector = tuple[int, Vector]

# The provider's hard cap on inputs per request.
PROVIDER_MAX_INPUTS = 2048


@dataclass(frozen=True, slots=True)
class EmbeddingSettings:
    """Batch limits (V2) and retry numbers (V3); built from ``Settings.embedding``."""

    model: str
    dimensions: int
    batch_max_items: int
    batch_max_tokens: int
    max_attempts: int
    backoff_base_seconds: float
    backoff_cap_seconds: float
    request_timeout_seconds: float


class EmbeddingError(Exception):
    """The batcher gave up. ``code`` is stable (spec §8); the message never holds
    chunk text or credentials."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProviderError(Exception):
    """One failed provider request, already classified by the provider.

    ``retryable`` is V4: 429, 5xx, timeouts and dropped connections are worth
    another try; 400/401/403/404 are not. ``retry_after`` is the server's
    ``Retry-After`` in seconds, if it sent one. ``out_of_credit`` is a 429 that
    waiting can't fix: the account has to be topped up.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool,
        status: int | None = None,
        retry_after: float | None = None,
        out_of_credit: bool = False,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after
        self.out_of_credit = out_of_credit
