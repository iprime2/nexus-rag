"""The real embedding provider: OpenAI's embeddings API through the official SDK.

One request per call and **no retries inside** (V1): the SDK's ``max_retries``
is 0, so only the batcher retries and every retry is visible and tested
(Q16: layered retries multiply). Each failure becomes a ``ProviderError``
that says whether it is worth retrying (V4).

The SDK (v3) runs on ``httpx2``, the successor of ``httpx`` by the same
author; tests inject ``openai.DefaultAsyncHttpxClient`` with a mock transport.
"""

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Self

import openai

from app.ingestion.embedding.models import EmbeddingError, IndexedVector, ProviderError

if TYPE_CHECKING:
    from app.core.config import Settings

# 408 and 409 are temporary on OpenAI's side too (the SDK's own retry list).
_RETRYABLE_STATUSES = frozenset({408, 409, 429})
# OpenAI answers 429 both for "too fast" and for "no credit left"; only the error
# code or type tells them apart.
_OUT_OF_CREDIT = frozenset({"insufficient_quota", "credit_balance_exhausted"})


class OpenAIEmbeddingProvider:
    def __init__(self, client: openai.AsyncOpenAI, model: str, dimensions: int) -> None:
        self.client = client
        self.model = model
        self.dimensions = dimensions

    @classmethod
    def from_settings(
        cls, settings: "Settings", *, http_client: openai.DefaultAsyncHttpxClient | None = None
    ) -> Self:
        if settings.openai_api_key is None:
            raise EmbeddingError(
                "EMBEDDING_NOT_CONFIGURED", "Set NEXUS_OPENAI_API_KEY to call the embedding API."
            )
        client = openai.AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            max_retries=0,  # V1: the batcher is the only retry layer
            timeout=settings.embedding_request_timeout_seconds,
            http_client=http_client,
        )
        return cls(client, settings.embedding_model, settings.embedding_dimensions)

    async def embed(self, texts: Sequence[str]) -> list[IndexedVector]:
        try:
            response = await self.client.embeddings.create(
                model=self.model, input=list(texts), dimensions=self.dimensions
            )
        except openai.APIStatusError as error:
            status = error.status_code
            if error.code in _OUT_OF_CREDIT or error.type in _OUT_OF_CREDIT:
                raise ProviderError(
                    f"The embedding account is out of credit (HTTP {status}).",
                    retryable=False,
                    status=status,
                    out_of_credit=True,
                ) from error
            raise ProviderError(
                f"Embedding request failed with HTTP {status}.",
                retryable=status in _RETRYABLE_STATUSES or status >= 500,
                status=status,
                retry_after=_retry_after_seconds(error.response.headers),
            ) from error
        except openai.APIConnectionError as error:  # includes APITimeoutError
            raise ProviderError(
                f"Embedding request did not complete ({type(error).__name__}).", retryable=True
            ) from error
        # The API reports each vector's input position; the batcher puts them back in order.
        return [(item.index, item.embedding) for item in response.data]


def _retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """``Retry-After`` as seconds; OpenAI also sends a millisecond variant.
    An unreadable value counts as absent (the backoff still applies)."""
    try:
        if (milliseconds := headers.get("retry-after-ms")) is not None:
            return float(milliseconds) / 1000
        if (seconds := headers.get("retry-after")) is not None:
            return float(seconds)
    except ValueError:
        return None
    return None
