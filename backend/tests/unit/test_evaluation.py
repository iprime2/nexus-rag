"""The evaluation run: asking the questions, counting the scores, writing the report."""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from app.evaluation.corpus import Corpus
from app.evaluation.golden_set import Evidence, GoldenQuestion
from app.evaluation.metrics import RetrievedPages, RetrievedText
from app.evaluation.report import RunInfo, render
from app.evaluation.runner import Outcome, Retrieved, run_questions
from app.evaluation.scores import SearchScores, Share, score
from app.generation.service import Answer, AnswerError
from app.ingestion.embedding import ProviderError as EmbeddingProviderError
from app.llm.fake import FakeLLM
from app.llm.models import LLMEvent, LLMRequest, ProviderError
from tests.unit.generation.test_service import (
    ENGINE_OIL,
    QUESTION,
    TENANT_A,
    TYRES,
    World,
    answer_events,
)

DOC, OLD = "AC 43-9D", "AC 43-9C"
SENTENCE = "Check the engine oil every 50 hours."


def question(number: int = 1, *, page: int = 12, **overrides: Any) -> GoldenQuestion:
    fields: dict[str, Any] = {
        "id": f"q{number:03d}",
        "type": "factual",
        "question": QUESTION,
        "answerable": True,
        "expected_answer": "Every 50 hours.",
        "evidence": [Evidence(doc_id=DOC, page=page, quote=SENTENCE)],
        "written_by": "claude",
        "verified_on": date(2026, 12, 24),
        "split": "tuning",
    }
    if overrides.get("type") == "unanswerable":
        fields |= {"answerable": False, "expected_answer": None, "evidence": []}
    return GoldenQuestion(**(fields | overrides))


class OneScriptPerCall(FakeLLM):
    """Plays a different script on each call, to fail first and answer later."""

    def __init__(self, *scripts: Sequence[object]) -> None:
        super().__init__([], name="gemini")
        self.scripts = list(scripts)

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.script = list(self.scripts.pop(0))
        async for event in super().stream(request):
            yield event


class Clock:
    """Records the waits instead of waiting."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)


async def ask(
    world: World, corpus: Corpus, questions: Sequence[GoldenQuestion]
) -> tuple[list[Outcome], list[float]]:
    clock = Clock()
    outcomes = await run_questions(
        world.service(), TENANT_A, corpus, questions, pause_seconds=5, sleep=clock.sleep
    )
    return outcomes, clock.waits


async def one_document(world: World) -> Corpus:
    row = await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")
    return Corpus({row.document_id: DOC}, frozenset({OLD}), frozenset(), "w2/500-50")


# --- running the questions ----------------------------------------------------------


async def test_an_outcome_holds_what_was_found_and_what_was_cited() -> None:
    world = World()
    corpus = await one_document(world)

    ((outcome,), waits) = await ask(world, corpus, [question()])

    assert outcome.retrieved is not None
    (found,) = outcome.retrieved
    assert found.pages == RetrievedPages(DOC, 12, 12) and found.score == pytest.approx(1.0)
    assert found.text == RetrievedText(DOC, SENTENCE)
    assert outcome.cited == (RetrievedPages(DOC, 12, 12),)
    assert outcome.answer is not None and outcome.error is None
    assert waits == []  # one question: nothing to pause between
    assert world.embedder.texts == [QUESTION]  # searched once, by the same code users get


async def test_search_results_are_kept_when_the_score_limit_refuses() -> None:
    world = World(question_vector=TYRES)  # score 0: below the limit, no model call
    corpus = await one_document(world)

    ((outcome,), _) = await ask(world, corpus, [question()])

    assert outcome.answer is not None and outcome.answer.insufficient_evidence
    assert [r.pages.page_start for r in outcome.retrieved or ()] == [12]


async def test_a_document_outside_the_manifest_never_looks_like_a_needed_one() -> None:
    world = World()
    await one_document(world)

    ((outcome,), _) = await ask(world, Corpus({}, frozenset(), frozenset(), "x"), [question()])

    assert outcome.cited[0].doc_id == "other: Engine manual"


async def test_a_busy_model_is_tried_again_after_a_wait() -> None:
    busy = ProviderError("busy", retryable=True)
    llm = OneScriptPerCall([busy], [busy], answer_events("Every 50 hours [S1]."))
    world = World(llm)
    corpus = await one_document(world)

    ((outcome,), waits) = await ask(world, corpus, [question()])

    assert outcome.error is None
    assert waits == [20, 40]


async def test_a_question_that_keeps_failing_is_an_error_not_a_refusal() -> None:
    busy = ProviderError("busy", retryable=True)
    world = World(OneScriptPerCall([busy], [busy], [busy]))
    corpus = await one_document(world)

    ((outcome,), waits) = await ask(world, corpus, [question()])

    assert (outcome.answer, outcome.error) == (None, "LLM_UNAVAILABLE")
    assert outcome.retrieved  # search worked, so it still counts for recall
    assert waits == [20, 40]


async def test_a_failure_that_would_hit_every_question_stops_the_run() -> None:
    world = World()
    corpus = await one_document(world)
    world.embedder.error = EmbeddingProviderError("out of credit", retryable=False)

    with pytest.raises(AnswerError) as raised:
        await ask(world, corpus, [question(1), question(2)])

    assert raised.value.code == "EMBEDDING_FAILED"
    assert len(world.embedder.texts) == 1


async def test_it_pauses_between_questions() -> None:
    world = World()
    corpus = await one_document(world)

    (outcomes, waits) = await ask(world, corpus, [question(n) for n in (1, 2, 3)])

    assert len(outcomes) == 3
    assert waits == [5, 5]


# --- counting the scores --------------------------------------------------------------


def outcome(
    q: GoldenQuestion,
    *,
    found: Sequence[Retrieved] | None = (),
    refused: bool = False,
    cited: Sequence[RetrievedPages] = (),
    error: str | None = None,
    total_ms: int = 1000,
) -> Outcome:
    answer = Answer(
        answer="text",
        insufficient_evidence=refused,
        citations=(),
        invalid_citations_removed=0,
        uncited=False,
        usage=None,
        degraded=(),
        timings_ms={"total": total_ms},
    )
    return Outcome(
        question=q,
        retrieved=None if found is None else tuple(found),
        answer=None if error else answer,
        cited=tuple(cited),
        error=error,
    )


RIGHT, WRONG = RetrievedPages(DOC, 12, 12), RetrievedPages(DOC, 1, 1)
CANCELLED = frozenset({OLD})

# Search results: the sentence, only its page, or neither.
FOUND = Retrieved(RIGHT, RetrievedText(DOC, SENTENCE), 0.5)
PAGE_ONLY = Retrieved(RIGHT, RetrievedText(DOC, "Another part of page 12."), 0.5)
ELSEWHERE = Retrieved(WRONG, RetrievedText(DOC, "Page 1."), 0.5)


def test_search_scores_skip_unanswerable_questions() -> None:
    scores = score(
        [
            outcome(question(1), found=[FOUND]),
            outcome(question(2), found=[ELSEWHERE, PAGE_ONLY]),
            outcome(question(3), found=[ELSEWHERE]),
            outcome(question(4, type="unanswerable"), found=[ELSEWHERE], refused=True),
        ],
        CANCELLED,
        k=5,
    )

    assert scores.searched == 3
    assert scores.by_page == SearchScores(2 / 3, 0.5)
    assert scores.by_sentence == SearchScores(1 / 3, 1 / 3)


def test_refusals_are_counted_on_both_sides() -> None:
    scores = score(
        [
            outcome(question(1), refused=True),
            outcome(question(2), refused=False),
            outcome(question(3, type="unanswerable"), refused=True),
            outcome(question(4, type="unanswerable"), refused=False),
            outcome(question(5, type="unanswerable"), refused=True),
        ],
        CANCELLED,
        k=5,
    )

    assert scores.wrong_refusals == Share(1, 2)
    assert scores.right_refusals == Share(2, 3)


def test_a_citation_is_correct_when_it_holds_the_needed_page() -> None:
    scores = score(
        [
            outcome(question(1), cited=[WRONG, RIGHT]),
            outcome(question(2), cited=[WRONG]),
            outcome(question(3), cited=[]),
            outcome(question(4), refused=True),  # no answer, so no citation to judge
        ],
        CANCELLED,
        k=5,
    )

    assert scores.citations_correct == Share(1, 3)


def test_a_superseded_answer_must_not_cite_a_cancelled_document() -> None:
    old = RetrievedPages(OLD, 7, 7)
    scores = score(
        [
            outcome(question(1, type="superseded"), cited=[RIGHT]),
            outcome(question(2, type="superseded"), cited=[RIGHT, old]),
            outcome(question(3, type="factual"), cited=[old]),  # not a trap question
        ],
        CANCELLED,
        k=5,
    )

    assert scores.cancelled_avoided == Share(1, 2)


def test_errors_are_left_out_of_every_answer_score_and_counted() -> None:
    scores = score(
        [
            outcome(question(1), found=[FOUND], error="LLM_UNAVAILABLE"),
            outcome(question(2), found=None, error="VECTOR_STORE_UNAVAILABLE"),
            outcome(question(3, type="unanswerable"), error="LLM_UNAVAILABLE"),
        ],
        CANCELLED,
        k=5,
    )

    assert scores.errors == 3
    assert scores.by_sentence == scores.by_page == SearchScores(1.0, 1.0)
    assert scores.searched == 1  # question 2 was never searched
    assert scores.right_refusals == Share(0, 0)
    assert scores.wrong_refusals == Share(0, 0)
    assert scores.latency_p50_ms is None


def test_nothing_searched_gives_no_score_instead_of_zero() -> None:
    scores = score([outcome(question(1), found=None, error="X")], CANCELLED, k=5)

    assert scores.by_page is None and scores.by_sentence is None


def test_latency_percentiles_use_real_measurements() -> None:
    outcomes = [outcome(question(n), total_ms=n * 100) for n in range(1, 21)]

    scores = score(outcomes, CANCELLED, k=5)

    assert (scores.latency_p50_ms, scores.latency_p95_ms) == (1000, 1900)


# --- the report -----------------------------------------------------------------------

INFO = RunInfo(
    label="baseline",
    day=date(2026, 12, 24),
    split="tuning",
    commit="abc1234",
    golden_set_commit="def5678",
    settings={"chunking": "w2/500-50", "top_k": "5"},
)


def test_the_report_says_who_wrote_the_questions_and_what_ran() -> None:
    outcomes = [
        outcome(question(1), found=[ELSEWHERE, FOUND], cited=[RIGHT]),
        outcome(question(2), found=[PAGE_ONLY], refused=True),
    ]

    text = render(INFO, score(outcomes, CANCELLED, k=5), outcomes)

    assert "abc1234" in text and "def5678" in text and "w2/500-50" in text
    assert "written by an LLM" in text  # the plan requires this disclosure
    assert "| Recall@5 by sentence | 0.50 |" in text
    assert "| MRR by sentence | 0.25 |" in text
    assert "| Recall@5 by page | 1.00 |" in text
    assert "| MRR by page | 0.75 |" in text
    assert "| q001 | factual | 2 | 2 |" in text
    assert "| q002 | factual | not found | 1 |" in text  # right page, wrong passage
    assert "INCOMPLETE" not in text


def test_a_run_with_errors_is_marked_incomplete_at_the_top() -> None:
    outcomes = [outcome(question(1), found=[FOUND], error="LLM_UNAVAILABLE")]

    text = render(INFO, score(outcomes, CANCELLED, k=5), outcomes)

    assert "INCOMPLETE" in text.split("## ")[0]
    assert "LLM_UNAVAILABLE" in text


def test_an_answer_cannot_break_the_reports_layout() -> None:
    broken = outcome(question(1), found=[FOUND])
    assert broken.answer is not None
    answer = replace(broken.answer, answer="line one\n## Fake heading\n| a | b |")

    text = render(INFO, score([broken], CANCELLED, k=5), [replace(broken, answer=answer)])

    assert "\n## Fake heading" not in text


def test_a_share_of_nothing_is_shown_as_not_measured() -> None:
    assert str(Share(0, 0)) == "not measured"
    assert str(Share(3, 4)) == "3 of 4 (75%)"
