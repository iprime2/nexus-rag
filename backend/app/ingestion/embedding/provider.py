"""The one thing the batcher needs from an embedding provider (spec §2)."""

from collections.abc import Sequence
from typing import Protocol

from app.ingestion.embedding.models import IndexedVector


class EmbeddingProvider(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[IndexedVector]:
        """Send ONE request for ``texts`` and return each vector with its input index.

        No retries inside (V1): a failure raises ``ProviderError``, already
        classified as retryable or not (V4), and the batcher decides what to do.
        """
        ...
