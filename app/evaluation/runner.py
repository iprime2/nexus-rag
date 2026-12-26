"""Ask the golden questions through the real answer service (EV S3).

The service is the one the API uses, so a score describes what users get.
Questions go one at a time with a pause: a free model tier allows only a few
calls per minute, and a rate-limited run would measure the limit, not us.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import structlog

from app.core.tenancy import TenantContext
from app.evaluation.corpus import Corpus
from app.evaluation.golden_set import GoldenQuestion
from app.evaluation.metrics import RetrievedPages, RetrievedText
from app.generation.models import Citation
from app.generation.service import Answer, AnswerError, AnswerService
from app.retrieval import SearchResult

logger = structlog.get_logger(__name__)

RETRY_WAITS_SECONDS = (20.0, 40.0)
_TEMPORARY = frozenset({"LLM_UNAVAILABLE", "EMBEDDING_UNAVAILABLE", "VECTOR_STORE_UNAVAILABLE"})
# A bad key or no credit fails every question the same way: stop, don't score it.
_STOPS_THE_RUN = frozenset({"EMBEDDING_FAILED"})


@dataclass(frozen=True, slots=True)
class Retrieved:
    pages: RetrievedPages
    text: RetrievedText
    score: float


@dataclass(frozen=True, slots=True)
class Outcome:
    """What happened to one question. ``error`` set means there is no answer to judge."""

    question: GoldenQuestion
    retrieved: tuple[Retrieved, ...] | None  # None: the search itself failed
    answer: Answer | None
    cited: tuple[RetrievedPages, ...]
    error: str | None


async def run_questions(
    service: AnswerService,
    tenant: TenantContext,
    corpus: Corpus,
    questions: Sequence[GoldenQuestion],
    *,
    top_k: int = 5,
    pause_seconds: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for number, question in enumerate(questions):
        if number:
            await sleep(pause_seconds)
        outcome = await _ask(service, tenant, corpus, question, top_k, sleep)
        logger.info("evaluation.question", question_id=question.id, error=outcome.error)
        outcomes.append(outcome)
    return outcomes


async def _ask(
    service: AnswerService,
    tenant: TenantContext,
    corpus: Corpus,
    question: GoldenQuestion,
    top_k: int,
    sleep: Callable[[float], Awaitable[None]],
) -> Outcome:
    retrieved: tuple[Retrieved, ...] | None = None
    error = ""
    for wait in (*RETRY_WAITS_SECONDS, None):
        try:
            prepared = await service.prepare(tenant, question.question, top_k=top_k)
            retrieved = tuple(_retrieved(corpus, r) for r in prepared.results)
            answer = await service.complete(tenant, prepared)
        except AnswerError as failure:
            if failure.code in _STOPS_THE_RUN:
                raise
            error = failure.code
            if error not in _TEMPORARY or wait is None:
                break
            await sleep(wait)
        else:
            cited = tuple(_pages(corpus, c) for c in answer.citations)
            return Outcome(question, retrieved, answer, cited, None)
    return Outcome(question, retrieved, None, (), error)


def _retrieved(corpus: Corpus, result: SearchResult) -> Retrieved:
    pages = _pages(corpus, result)
    return Retrieved(pages, RetrievedText(pages.doc_id, result.content), result.score)


def _pages(corpus: Corpus, source: SearchResult | Citation) -> RetrievedPages:
    # load_corpus refuses other documents; one added during the run must still not match.
    doc_id = corpus.doc_ids.get(source.document_id, f"other: {source.title}")
    return RetrievedPages(doc_id, source.page_start, source.page_end)
