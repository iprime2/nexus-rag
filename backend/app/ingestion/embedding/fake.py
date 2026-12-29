"""A deterministic stand-in for the embedding API, for tests and offline runs.

Real calls cost money, need the network and can't be made to answer 429 on
demand. The fake returns the same unit vector for the same text, can play a
script of failures, can mangle its answer like a misbehaving provider, and
records every call so tests can check the batches (lesson E3).
"""

import hashlib
import math
import random
from collections import deque
from collections.abc import Callable, Iterable, Sequence

from app.ingestion.embedding.models import IndexedVector, ProviderError, Vector


def fake_vector(text: str, dimensions: int) -> Vector:
    """A unit-length vector that depends only on ``text`` (stable across processes)."""
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    raw = [rng.gauss(0.0, 1.0) for _ in range(dimensions)]
    length = math.sqrt(sum(x * x for x in raw))
    return [x / length for x in raw]


class FakeEmbeddingProvider:
    def __init__(
        self,
        dimensions: int,
        *,
        outcomes: Iterable[ProviderError | None] = (),
        mangle: Callable[[list[IndexedVector]], list[IndexedVector]] | None = None,
    ) -> None:
        """``outcomes`` is played one per call: an error is raised, ``None`` succeeds;
        once it runs out, every call succeeds. ``mangle`` rewrites each answer."""
        self.dimensions = dimensions
        self.calls: list[list[str]] = []
        self._outcomes = deque(outcomes)
        self._mangle = mangle

    async def embed(self, texts: Sequence[str]) -> list[IndexedVector]:
        self.calls.append(list(texts))
        outcome = self._outcomes.popleft() if self._outcomes else None
        if outcome is not None:
            raise outcome
        answer = [(index, fake_vector(text, self.dimensions)) for index, text in enumerate(texts)]
        return self._mangle(answer) if self._mangle else answer
