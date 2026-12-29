"""Chunks in, vectors out: greedy batches, retries with full jitter (W3).

Spec: docs/specs/w3-embedding-batcher.md. Lessons E2 (batching) and E3
(retries) in docs/learning/03-embedding-concepts.md.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable, Sequence

import structlog

from app.ingestion.chunking import Chunk
from app.ingestion.embedding.models import (
    EmbeddingError,
    EmbeddingSettings,
    IndexedVector,
    ProviderError,
    Vector,
)
from app.ingestion.embedding.provider import EmbeddingProvider

logger = structlog.get_logger(__name__)

type Sleep = Callable[[float], Awaitable[None]]


def plan_batches(chunks: Sequence[Chunk], max_items: int, max_tokens: int) -> list[list[Chunk]]:
    """Greedy, in order: a chunk joins the current batch unless that would pass
    either limit (exactly the limit is allowed: ``>``, not ``>=``)."""
    for chunk in chunks:
        if chunk.token_count > max_tokens:
            # Startup validation makes this impossible with real settings (Q14);
            # if it happens anyway, fail clearly instead of looping or sending it.
            raise EmbeddingError(
                "CHUNK_TOO_LARGE",
                f"Chunk {chunk.chunk_index} has {chunk.token_count} tokens; "
                f"a batch allows {max_tokens}.",
            )
    batches: list[list[Chunk]] = []
    current: list[Chunk] = []
    tokens = 0
    for chunk in chunks:
        if current and (len(current) + 1 > max_items or tokens + chunk.token_count > max_tokens):
            batches.append(current)
            current, tokens = [], 0
        current.append(chunk)
        tokens += chunk.token_count
    if current:
        batches.append(current)
    return batches


async def embed_chunks(
    chunks: Sequence[Chunk],
    provider: EmbeddingProvider,
    settings: EmbeddingSettings,
    *,
    sleep: Sleep = asyncio.sleep,
    jitter: Callable[[], float] = random.random,
) -> list[Vector]:
    """Return one vector per chunk, in input order, or raise ``EmbeddingError``.

    All or nothing: if any batch fails for good, earlier batches' vectors are
    dropped. That is safe because embedding has no side effects. Batches go
    one after another; concurrency belongs to the workers (H2).
    ``sleep`` and ``jitter`` are injectable so tests run instantly and exactly.
    """
    vectors: list[Vector] = []
    batches = plan_batches(chunks, settings.batch_max_items, settings.batch_max_tokens)
    for number, batch in enumerate(batches, start=1):
        texts = [chunk.content for chunk in batch]
        answer = await _send_with_retries(provider, texts, settings, number, sleep, jitter)
        vectors.extend(_in_input_order(answer, len(texts), settings.dimensions))
    return vectors


async def _send_with_retries(
    provider: EmbeddingProvider,
    texts: list[str],
    settings: EmbeddingSettings,
    batch_number: int,
    sleep: Sleep,
    jitter: Callable[[], float],
) -> list[IndexedVector]:
    for attempt in range(settings.max_attempts):
        try:
            return await provider.embed(texts)
        except ProviderError as error:
            if error.out_of_credit:
                raise EmbeddingError(
                    "EMBEDDING_OUT_OF_CREDIT",
                    "The embedding account is out of credit. Top it up, then try again.",
                ) from error
            if not error.retryable:
                raise EmbeddingError(
                    "EMBEDDING_REJECTED",
                    f"The embedding provider refused the request (HTTP {error.status}).",
                ) from error
            if attempt == settings.max_attempts - 1:
                code = "EMBEDDING_RATE_LIMITED" if error.status == 429 else "EMBEDDING_UNAVAILABLE"
                raise EmbeddingError(
                    code,
                    f"The embedding provider still failed after {settings.max_attempts} attempts.",
                ) from error
            # Full jitter (V3): anywhere between 0 and the exponential limit, so
            # clients that failed together don't retry together.
            limit = min(settings.backoff_cap_seconds, settings.backoff_base_seconds * 2**attempt)
            delay = jitter() * limit
            if error.retry_after is not None:
                delay = max(delay, error.retry_after)  # never sooner than the server asked
            logger.warning(
                "embedding.retry",
                batch=batch_number,
                attempt=attempt + 1,
                status=error.status,
                sleep_s=round(delay, 3),
            )
            await sleep(delay)
    raise AssertionError("unreachable: max_attempts >= 1")  # pragma: no cover


def _in_input_order(answer: list[IndexedVector], expected: int, dimensions: int) -> list[Vector]:
    """Match vectors to texts by the provider's index, never by position (spec §4)."""
    by_index = dict(answer)
    if (
        len(answer) != expected
        or sorted(by_index) != list(range(expected))
        or any(len(vector) != dimensions for vector in by_index.values())
    ):
        raise EmbeddingError(
            "EMBEDDING_BAD_RESPONSE",
            f"Expected {expected} vectors of length {dimensions} from the embedding provider.",
        )
    return [by_index[index] for index in range(expected)]
