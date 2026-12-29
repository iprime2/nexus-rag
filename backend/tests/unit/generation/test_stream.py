"""``AnswerService.stream`` (W5b S6): text as it arrives, then the checked answer.

``complete`` (JSON) drains the same generator, so test_service.py already
covers the shared rules; these tests cover what only a stream can get wrong.
"""

from contextlib import aclosing

import pytest

from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT
from app.generation.service import Answer, AnswerError
from app.llm.fake import FakeLLM
from app.llm.models import ProviderError, TextDelta
from tests.unit.generation.test_service import ENGINE_OIL, QUESTION, TENANT_A, World, answer_events


async def run(*events: object, chunk: bool = True) -> tuple[list[str], Answer]:
    world = World(FakeLLM(events, name="gemini"))
    if chunk:
        await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    service = world.service()
    prepared = await service.prepare(TENANT_A, QUESTION)
    items = [item async for item in service.stream(TENANT_A, prepared)]
    *texts, answer = items
    assert isinstance(answer, Answer)
    assert all(isinstance(text, str) for text in texts)
    return [str(text) for text in texts], answer


async def test_text_is_passed_on_piece_by_piece_then_the_answer() -> None:
    texts, answer = await run(*answer_events("Every 50 ", "hours [S1]."))

    assert texts == ["Every 50 ", "hours [S1]."]
    assert [c.source_id for c in answer.citations] == ["S1"]


async def test_the_insufficient_evidence_signal_is_never_shown() -> None:
    texts, answer = await run(*answer_events("INSUFF", "ICIENT_", "EVIDENCE", "\n"))

    assert texts == [INSUFFICIENT_EVIDENCE_TEXT]  # not one character of the signal
    assert answer.insufficient_evidence is True


@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        (["IN", "SPECT it [S1]."], ["INSPECT it [S1]."]),  # shares the first letters only
        (["INSUFFICIENT_EVIDENCE", " is a phrase [S1]."], None),  # the signal, then more text
        (["INSUFF"], ["INSUFF"]),  # cut off by the token limit: still shown
        (["  ", "Yes [S1]."], ["  Yes [S1]."]),
    ],
)
async def test_held_back_text_is_released_whole(
    pieces: list[str], expected: list[str] | None
) -> None:
    texts, _ = await run(*answer_events(*pieces))

    assert "".join(texts) == "".join(pieces)  # nothing lost, nothing repeated
    if expected is not None:
        assert texts == expected


async def test_the_evidence_gate_sends_the_fixed_text_without_a_model_call() -> None:
    texts, answer = await run(*answer_events("never"), chunk=False)

    assert texts == [INSUFFICIENT_EVIDENCE_TEXT]
    assert answer.usage is None


async def test_an_invalid_citation_stays_in_the_stream_but_is_counted() -> None:
    texts, answer = await run(*answer_events("Rule [S9]. Check [S1]."))

    assert texts == ["Rule [S9]. Check [S1]."]  # sent text can't be taken back (B3)
    assert answer.answer == "Rule. Check [S1]."
    assert answer.invalid_citations_removed == 1


async def test_a_failure_mid_answer_raises_after_the_text_already_sent() -> None:
    world = World(FakeLLM([TextDelta("Half"), ProviderError("lost", retryable=True)]))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    service = world.service()
    prepared = await service.prepare(TENANT_A, QUESTION)

    seen: list[object] = []
    with pytest.raises(AnswerError) as raised:
        async for item in service.stream(TENANT_A, prepared):
            seen.append(item)
    assert seen == ["Half"]
    assert raised.value.code == "LLM_UNAVAILABLE"


async def test_closing_the_stream_closes_the_provider_call() -> None:
    llm = FakeLLM(answer_events("one", "two"))
    world = World(llm)
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    service = world.service()
    prepared = await service.prepare(TENANT_A, QUESTION)

    async with aclosing(service.stream(TENANT_A, prepared)) as items:
        assert await anext(items) == "one"
    assert llm.closed
