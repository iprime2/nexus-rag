"""The fake provider that every W3 test relies on (spec test 13)."""

import math

import pytest

from app.ingestion.embedding import ProviderError
from app.ingestion.embedding.fake import FakeEmbeddingProvider, fake_vector


def test_the_same_text_always_gives_the_same_unit_vector() -> None:
    first, again = fake_vector("bleed the brakes", 8), fake_vector("bleed the brakes", 8)

    assert first == again
    assert len(first) == 8
    assert math.isclose(math.sqrt(sum(x * x for x in first)), 1.0)
    assert fake_vector("check the tyres", 8) != first


async def test_it_answers_with_indexed_vectors_and_records_each_call() -> None:
    provider = FakeEmbeddingProvider(dimensions=4)

    answer = await provider.embed(["a", "b"])

    assert answer == [(0, fake_vector("a", 4)), (1, fake_vector("b", 4))]
    assert provider.calls == [["a", "b"]]


async def test_scripted_outcomes_play_in_order_then_it_succeeds() -> None:
    limited = ProviderError("rate limited", retryable=True, status=429)
    provider = FakeEmbeddingProvider(dimensions=4, outcomes=[limited, None, limited])

    with pytest.raises(ProviderError):
        await provider.embed(["a"])
    assert len(await provider.embed(["a"])) == 1
    with pytest.raises(ProviderError):
        await provider.embed(["a"])
    assert len(await provider.embed(["a"])) == 1  # script used up: success from now on
    assert len(provider.calls) == 4


async def test_the_answer_can_be_mangled_to_imitate_a_misbehaving_provider() -> None:
    provider = FakeEmbeddingProvider(dimensions=4, mangle=lambda pairs: pairs[::-1])

    answer = await provider.embed(["a", "b", "c"])

    assert [index for index, _ in answer] == [2, 1, 0]
