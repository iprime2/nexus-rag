"""Spec tests for the W3 batcher (docs/specs/w3-embedding-batcher.md §9).

Every test uses the fake provider and a recorded, instant sleep: no network,
no cost, and backoff numbers can be checked exactly.
"""

from collections.abc import Callable
from dataclasses import replace

import pytest

from app.ingestion.chunking import Chunk
from app.ingestion.embedding import EmbeddingError, EmbeddingSettings, ProviderError
from app.ingestion.embedding.batcher import embed_chunks
from app.ingestion.embedding.fake import FakeEmbeddingProvider, fake_vector

DIMS = 4
SETTINGS = EmbeddingSettings(
    model="fake",
    dimensions=DIMS,
    batch_max_items=3,
    batch_max_tokens=1000,
    max_attempts=5,
    backoff_base_seconds=1.0,
    backoff_cap_seconds=16.0,
    request_timeout_seconds=30.0,
)
RATE_LIMITED = ProviderError("429", retryable=True, status=429)
UNAVAILABLE = ProviderError("503", retryable=True, status=503)
BAD_KEY = ProviderError("401", retryable=False, status=401)


def chunks(*token_counts: int) -> list[Chunk]:
    return [
        Chunk(chunk_index=i, content=f"chunk {i}", token_count=n, page_start=1, page_end=1)
        for i, n in enumerate(token_counts)
    ]


class RecordedSleep:
    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


def expected(items: list[Chunk]) -> list[list[float]]:
    return [fake_vector(chunk.content, DIMS) for chunk in items]


async def run(
    items: list[Chunk],
    provider: FakeEmbeddingProvider,
    settings: EmbeddingSettings = SETTINGS,
    *,
    jitter: Callable[[], float] | None = None,
) -> tuple[list[list[float]], RecordedSleep]:
    sleep = RecordedSleep()
    if jitter is None:
        vectors = await embed_chunks(items, provider, settings, sleep=sleep)
    else:
        vectors = await embed_chunks(items, provider, settings, sleep=sleep, jitter=jitter)
    return vectors, sleep


# --- batching (lesson E2) ----------------------------------------------------------


async def test_q13_greedy_batches_by_items_and_tokens() -> None:
    items = chunks(400, 500, 200, 300, 900, 100)
    provider = FakeEmbeddingProvider(DIMS)

    vectors, _ = await run(items, provider)

    assert provider.calls == [
        ["chunk 0", "chunk 1"],  # 400 + 500; adding 200 would make 1,100
        ["chunk 2", "chunk 3"],  # 200 + 300; adding 900 would make 1,400
        ["chunk 4", "chunk 5"],  # 900 + 100 = exactly 1,000: allowed
    ]
    assert vectors == expected(items)


async def test_an_empty_list_makes_no_call() -> None:
    provider = FakeEmbeddingProvider(DIMS)

    vectors, _ = await run([], provider)

    assert vectors == []
    assert provider.calls == []


async def test_the_item_limit_closes_a_batch_too() -> None:
    settings = replace(SETTINGS, batch_max_items=256, batch_max_tokens=50_000)

    one = FakeEmbeddingProvider(DIMS)
    await run(chunks(*[10] * 256), one, settings)
    two = FakeEmbeddingProvider(DIMS)
    await run(chunks(*[10] * 257), two, settings)

    assert [len(call) for call in one.calls] == [256]
    assert [len(call) for call in two.calls] == [256, 1]


async def test_a_chunk_bigger_than_any_batch_is_rejected_before_any_call() -> None:
    provider = FakeEmbeddingProvider(DIMS)
    settings = replace(SETTINGS, batch_max_tokens=4000)

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100, 6000), provider, settings)

    assert error.value.code == "CHUNK_TOO_LARGE"
    assert provider.calls == []


# --- retries (lesson E3) -----------------------------------------------------------


async def test_429_twice_then_success_returns_everything() -> None:
    items = chunks(100, 100)
    provider = FakeEmbeddingProvider(DIMS, outcomes=[RATE_LIMITED, RATE_LIMITED])

    vectors, sleep = await run(items, provider)

    assert vectors == expected(items)
    assert len(provider.calls) == 3
    assert len(sleep.seconds) == 2
    assert 0 <= sleep.seconds[0] <= 1
    assert 0 <= sleep.seconds[1] <= 2


async def test_always_429_gives_up_after_exactly_max_attempts() -> None:
    provider = FakeEmbeddingProvider(DIMS, outcomes=[RATE_LIMITED] * 10)

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100), provider, jitter=lambda: 1.0)  # always the longest sleep

    assert error.value.code == "EMBEDDING_RATE_LIMITED"
    assert len(provider.calls) == 5
    assert error.value.__cause__ is RATE_LIMITED


async def test_the_longest_total_sleep_is_15_seconds_q15() -> None:
    sleep = RecordedSleep()
    with pytest.raises(EmbeddingError):
        await embed_chunks(
            chunks(100),
            FakeEmbeddingProvider(DIMS, outcomes=[RATE_LIMITED] * 10),
            SETTINGS,
            sleep=sleep,
            jitter=lambda: 1.0,
        )
    assert sleep.seconds == [1, 2, 4, 8]
    assert sum(sleep.seconds) == 15


async def test_the_cap_limits_each_sleep() -> None:
    settings = replace(SETTINGS, max_attempts=6, backoff_cap_seconds=4.0)
    sleep = RecordedSleep()

    with pytest.raises(EmbeddingError):
        await embed_chunks(
            chunks(100),
            FakeEmbeddingProvider(DIMS, outcomes=[RATE_LIMITED] * 10),
            settings,
            sleep=sleep,
            jitter=lambda: 1.0,
        )

    assert sleep.seconds == [1, 2, 4, 4, 4]


async def test_server_errors_that_never_clear_are_unavailable() -> None:
    provider = FakeEmbeddingProvider(DIMS, outcomes=[UNAVAILABLE] * 10)

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100), provider)

    assert error.value.code == "EMBEDDING_UNAVAILABLE"
    assert len(provider.calls) == 5


async def test_a_bad_api_key_fails_at_once() -> None:
    provider = FakeEmbeddingProvider(DIMS, outcomes=[BAD_KEY])

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100), provider)

    assert error.value.code == "EMBEDDING_REJECTED"
    assert len(provider.calls) == 1


async def test_no_credit_fails_at_once_with_its_own_code() -> None:
    no_credit = ProviderError("no credit", retryable=False, status=429, out_of_credit=True)
    provider = FakeEmbeddingProvider(DIMS, outcomes=[no_credit])

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100), provider)

    assert error.value.code == "EMBEDDING_OUT_OF_CREDIT"
    assert len(provider.calls) == 1


async def test_retry_after_is_respected() -> None:
    slow_down = ProviderError("503", retryable=True, status=503, retry_after=20.0)
    provider = FakeEmbeddingProvider(DIMS, outcomes=[slow_down])

    _, sleep = await run(chunks(100), provider)

    assert sleep.seconds[0] >= 20


async def test_a_batch_that_fails_for_good_gives_no_partial_result() -> None:
    settings = replace(SETTINGS, batch_max_items=1)
    # batch 1 succeeds, batch 2 fails on every attempt, batch 3 is never sent
    provider = FakeEmbeddingProvider(DIMS, outcomes=[None] + [UNAVAILABLE] * 5)

    with pytest.raises(EmbeddingError):
        await run(chunks(100, 100, 100), provider, settings)

    assert len(provider.calls) == 1 + 5


# --- checking the answer (spec §4) -------------------------------------------------


async def test_vectors_are_put_back_in_input_order() -> None:
    items = chunks(100, 100, 100)
    provider = FakeEmbeddingProvider(DIMS, mangle=lambda pairs: pairs[::-1])

    vectors, _ = await run(items, provider)

    assert vectors == expected(items)


@pytest.mark.parametrize(
    "mangle",
    [
        pytest.param(lambda pairs: pairs[:-1], id="one vector short"),
        pytest.param(lambda pairs: [pairs[0], pairs[0], pairs[2]], id="an index twice"),
        # 4 pairs for 3 texts: dict() keeps one of the two index-2 vectors, so
        # only the length check notices (review gate R3).
        pytest.param(lambda pairs: [*pairs, (2, pairs[0][1])], id="an extra vector"),
        pytest.param(lambda pairs: [(i, v[:-1]) for i, v in pairs], id="wrong length"),
    ],
)
async def test_a_malformed_answer_is_a_bad_response_and_not_retried(mangle: Callable) -> None:  # type: ignore[type-arg]
    provider = FakeEmbeddingProvider(DIMS, mangle=mangle)

    with pytest.raises(EmbeddingError) as error:
        await run(chunks(100, 100, 100), provider)

    assert error.value.code == "EMBEDDING_BAD_RESPONSE"
    assert len(provider.calls) == 1
