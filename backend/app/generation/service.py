"""The answer pipeline (W5 S4): embed → search → gate → assemble → LLM → parse.

Two phases:

* ``prepare``: the question becomes an assembled prompt, or "insufficient
  evidence" with no LLM call.
* ``stream``: calls the model and yields its text as it arrives, then the
  finished ``Answer`` with the citations checked against this request's
  source map. ``complete`` (JSON) drains it and keeps only the ``Answer``,
  so both paths follow the same rules.

``answer`` runs both phases. The API runs them separately and releases its database
connection in between: the model can take up to two minutes, and a pooled
connection must not sit idle in a transaction that long.

Every failure is an ``AnswerError`` with a stable code; an outage is never
turned into "insufficient evidence" (the W4 rule: an outage is not [] ).
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog

from app.core.tenancy import TenantContext
from app.core.tracing import Span, Tracing
from app.generation.assembly import assemble
from app.generation.citations import parse_citations
from app.generation.models import (
    INSUFFICIENT_EVIDENCE_TEXT,
    AssembledPrompt,
    AssemblySettings,
    Citation,
    InsufficientEvidence,
)
from app.ingestion.chunking.tokenizer import TokenCounter
from app.ingestion.embedding import ProviderError as EmbeddingProviderError
from app.ingestion.embedding.provider import EmbeddingProvider
from app.llm.chain import LLMClient
from app.llm.models import Completed, LLMRequest, ProviderError, TextDelta, UsageReport
from app.llm.prompts import INSUFFICIENT_EVIDENCE_SIGNAL, PROMPT_VERSION
from app.retrieval import ChunkReader, SearchError, SearchResult, search
from app.vectorstore import VectorStore

logger = structlog.get_logger(__name__)

MAX_QUESTION_CHARS = 2000  # a question, not a document: keeps cost and abuse bounded
TRUNCATED_STOP_REASONS = frozenset({"length", "max_tokens"})


class AnswerError(Exception):
    """A failed question, with a stable code the API maps to a status (S5).

    ``message`` is for the person who asked. ``reason`` is for the operator's log
    only: which provider failed, and how.
    """

    def __init__(self, code: str, message: str, *, reason: str | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.reason = reason


@dataclass(frozen=True, slots=True)
class AnswerSettings:
    dimensions: int
    embedding_model: str  # for the trace only
    assembly: AssemblySettings
    max_output_tokens: int
    fake_parts: tuple[str, ...] = ()  # Settings.fake_parts


@dataclass(frozen=True, slots=True)
class Usage:
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    stop_reason: str


@dataclass(frozen=True, slots=True)
class Answer:
    answer: str
    insufficient_evidence: bool
    citations: tuple[Citation, ...]
    invalid_citations_removed: int
    uncited: bool
    usage: Usage | None  # None: the evidence gate stopped it, no model was called
    degraded: tuple[str, ...]  # fake parts, "llm_fallback", "answer_truncated"
    timings_ms: dict[str, int]


@dataclass(frozen=True, slots=True)
class Prepared:
    outcome: AssembledPrompt | InsufficientEvidence
    started: float  # loop time, for timings
    retrieval_ms: int
    trace: Span  # still open: ``stream`` ends it
    results: tuple[SearchResult, ...]  # what search found, before the gate (evaluation reads it)


class AnswerService:
    def __init__(
        self,
        *,
        embedder: EmbeddingProvider,
        store: VectorStore,
        chunks: ChunkReader,
        llm: LLMClient,
        counter: TokenCounter,
        tracing: Tracing,
        settings: AnswerSettings,
    ) -> None:
        self.embedder = embedder
        self.store = store
        self.chunks = chunks
        self.llm = llm
        self.counter = counter
        self.tracing = tracing
        self.settings = settings

    async def prepare(self, tenant: TenantContext, question: str, *, top_k: int = 5) -> Prepared:
        loop = asyncio.get_running_loop()
        started = loop.time()
        question = question.strip()
        if not question or len(question) > MAX_QUESTION_CHARS:
            raise AnswerError(
                "INVALID_QUESTION", f"The question must be 1 to {MAX_QUESTION_CHARS} characters."
            )

        trace = self.tracing.query(
            tenant, text_input=question, metadata={"top_k": top_k, "question_chars": len(question)}
        )
        try:
            outcome, results = await self._retrieve(tenant, question, top_k, trace)
        except BaseException as error:
            trace.end(error)
            raise
        return Prepared(outcome, started, _ms(loop.time() - started), trace, tuple(results))

    async def _retrieve(
        self, tenant: TenantContext, question: str, top_k: int, trace: Span
    ) -> tuple[AssembledPrompt | InsufficientEvidence, list[SearchResult]]:
        with trace.step(
            "embed_question", "embedding", text_input=question, model=self.settings.embedding_model
        ) as step:
            step.record(usage_details={"input": self.counter.count(question)})
            try:
                # One request, no retries: the client can ask again (as the search CLI).
                ((_, vector),) = await self.embedder.embed([question])
            except EmbeddingProviderError as error:
                code = "EMBEDDING_UNAVAILABLE" if error.retryable else "EMBEDDING_FAILED"
                raise AnswerError(
                    code, "The question could not be embedded.", reason=str(error)
                ) from error

        with trace.step("search", "retriever", text_input=question) as step:
            try:
                results = await search(
                    self.store,
                    self.chunks,
                    tenant,  # the tenant filter: from the credential, never from the request
                    vector,
                    top_k=top_k,
                    dimensions=self.settings.dimensions,
                )
            except SearchError as error:
                raise AnswerError(error.code, error.message) from error
            step.record(
                metadata={
                    "hits": [
                        {"chunk_id": str(r.chunk_id), "score": round(r.score, 4)} for r in results
                    ]
                }
            )

        with trace.step("assemble_prompt") as step:
            outcome = assemble(
                question, results, settings=self.settings.assembly, counter=self.counter
            )
            if isinstance(outcome, InsufficientEvidence):
                step.record(
                    metadata={"evidence_gate": outcome.reason, "best_score": outcome.best_score}
                )
            else:
                step.record(
                    text_output=outcome.user_message,
                    metadata={
                        "sources": {
                            s.source_id: [str(c) for c in s.chunk_ids]
                            for s in outcome.sources.values()
                        },
                        "passages_used": outcome.passages_used,
                        "passages_dropped": outcome.passages_dropped,
                        "context_tokens": outcome.context_tokens,
                    },
                )
        return outcome, results

    async def answer(self, tenant: TenantContext, question: str, *, top_k: int = 5) -> Answer:
        """Both phases at once (the CLI). The API calls them separately, to
        release its database connection before waiting on the model."""
        return await self.complete(tenant, await self.prepare(tenant, question, top_k=top_k))

    async def complete(self, tenant: TenantContext, prepared: Prepared) -> Answer:
        async with aclosing(self.stream(tenant, prepared)) as items:
            async for item in items:
                if isinstance(item, Answer):
                    return item
        raise AssertionError("stream() always ends with an Answer or an error")

    async def stream(
        self, tenant: TenantContext, prepared: Prepared
    ) -> AsyncGenerator[str | Answer]:
        """The answer's text in pieces, then the ``Answer`` as the last item.

        A failure raises ``AnswerError``, possibly after some text was yielded:
        the caller must then mark that text as incomplete. The pieces are the
        model's raw text; an invalid citation can't be taken back once sent, so
        it is only removed in ``Answer.answer`` (B3).
        """
        # Ends the trace on every way out: an error, a cancelled request, or a
        # client that left (GeneratorExit). A finished answer ends it itself.
        with prepared.trace as trace:
            if isinstance(prepared.outcome, InsufficientEvidence):
                answer = self._gated(prepared, prepared.outcome)
                yield answer.answer
            else:
                async with aclosing(self._generate(tenant, prepared, prepared.outcome)) as items:
                    async for item in items:
                        if isinstance(item, Answer):
                            answer = item
                        else:
                            yield item
            trace.record(
                text_output=answer.answer,
                metadata={
                    "insufficient_evidence": answer.insufficient_evidence,
                    "degraded": list(answer.degraded),
                    "timings_ms": answer.timings_ms,
                },
            )
            # Before the last yield: ``complete`` stops reading there, which
            # would otherwise look like a client that left.
            trace.end()
            yield answer

    def _gated(self, prepared: Prepared, gate: InsufficientEvidence) -> Answer:
        logger.info("answer.evidence_gate", reason=gate.reason, best_score=gate.best_score)
        loop = asyncio.get_running_loop()
        return Answer(
            answer=INSUFFICIENT_EVIDENCE_TEXT,
            insufficient_evidence=True,
            citations=(),
            invalid_citations_removed=0,
            uncited=False,
            usage=None,
            degraded=self.settings.fake_parts,
            timings_ms={
                "retrieval": prepared.retrieval_ms,
                "total": _ms(loop.time() - prepared.started),
            },
        )

    async def _generate(
        self, tenant: TenantContext, prepared: Prepared, prompt: AssembledPrompt
    ) -> AsyncGenerator[str | Answer]:
        """Call the model: its text in pieces, then the checked ``Answer``."""
        loop = asyncio.get_running_loop()
        request = LLMRequest(
            system=prompt.system_prompt,
            user=prompt.user_message,
            max_output_tokens=self.settings.max_output_tokens,
        )
        parts: list[str] = []
        held = ""  # text that may still turn out to be the signal (B5)
        holding = True
        usage_report = UsageReport(input_tokens=None, output_tokens=None)
        first_token: float | None = None
        completed: Completed | None = None
        with prepared.trace.step(
            "generation",
            "generation",
            text_input={"system": prompt.system_prompt, "user": prompt.user_message},
            model=self.llm.providers[0].model,
            model_parameters={
                "max_output_tokens": request.max_output_tokens,
                "thinking_level": self.llm.providers[0].thinking_level or "default",
            },
            metadata={
                "prompt_version": PROMPT_VERSION,
                "chain": [provider.name for provider in self.llm.providers],
            },
        ) as step:
            # aclosing: an early exit (an error below, a cancelled request) closes
            # the chain's stream at once, which cancels the provider's HTTP call.
            async with aclosing(self.llm.stream(request)) as events:
                async for event in events:
                    if isinstance(event, TextDelta):
                        if first_token is None:
                            first_token = loop.time()
                            step.record(completion_start_time=datetime.now(UTC))
                        parts.append(event.text)
                        if not holding:
                            yield event.text
                            continue
                        held += event.text
                        if not _may_be_signal(held):
                            holding = False
                            yield held
                    elif isinstance(event, UsageReport):
                        usage_report = event
                    elif isinstance(event, ProviderError):
                        code = "LLM_UNAVAILABLE" if event.retryable else "LLM_FAILED"
                        reason = f"{event.provider} ({event.model}): {event.message}"
                        raise AnswerError(code, "The answer model failed.", reason=reason)
                    else:
                        completed = event
            if completed is None:
                raise AnswerError("LLM_FAILED", "The answer model stopped without finishing.")
            tokens = {"input": usage_report.input_tokens, "output": usage_report.output_tokens}
            step.record(
                text_output="".join(parts),
                model=completed.model,  # the one that answered, which can be a fallback
                usage_details={kind: count for kind, count in tokens.items() if count is not None},
                metadata={"provider": completed.provider, "stop_reason": completed.stop_reason},
            )
            if completed.stop_reason == "refusal":
                # A declined answer, even partial, is discarded, never shown as an answer.
                raise AnswerError("LLM_REFUSED", "The answer model declined this question.")

        with prepared.trace.step("citation_check") as step:
            parsed = parse_citations("".join(parts), prompt.sources)
            step.record(
                metadata={
                    "cited": [citation.source_id for citation in parsed.citations],
                    "invalid_citations_removed": parsed.invalid_citations_removed,
                    "uncited": parsed.uncited,
                }
            )
        self._log_citation_problems(tenant, parsed.invalid_citations_removed, parsed.uncited)
        if parsed.insufficient_evidence:
            yield INSUFFICIENT_EVIDENCE_TEXT
        elif holding and held:
            yield held  # a very short answer that only looked like the signal

        degraded = list(self.settings.fake_parts)
        if completed.provider != self.llm.providers[0].name:
            degraded.append("llm_fallback")
        if completed.stop_reason in TRUNCATED_STOP_REASONS:
            degraded.append("answer_truncated")

        timings = {"retrieval": prepared.retrieval_ms, "total": _ms(loop.time() - prepared.started)}
        if first_token is not None:
            timings["ttft"] = _ms(first_token - prepared.started)
        yield Answer(
            answer=parsed.answer,
            insufficient_evidence=parsed.insufficient_evidence,
            citations=parsed.citations,
            invalid_citations_removed=parsed.invalid_citations_removed,
            uncited=parsed.uncited,
            usage=Usage(
                provider=completed.provider or "",
                model=completed.model or "",
                input_tokens=usage_report.input_tokens,
                output_tokens=usage_report.output_tokens,
                stop_reason=completed.stop_reason,
            ),
            degraded=tuple(degraded),
            timings_ms=timings,
        )

    @staticmethod
    def _log_citation_problems(tenant: TenantContext, invalid: int, uncited: bool) -> None:
        # The metric nexus_invalid_citations_total comes with the metrics stack;
        # until then these log events are what a dashboard or alert counts.
        if invalid:
            logger.warning(
                "answer.invalid_citations", tenant_id=str(tenant.tenant_id), count=invalid
            )
        if uncited:
            logger.warning("answer.uncited", tenant_id=str(tenant.tenant_id))


def _may_be_signal(text: str) -> bool:
    """Whether ``text`` is the insufficient-evidence signal or the start of it."""
    text = text.lstrip()
    return INSUFFICIENT_EVIDENCE_SIGNAL.startswith(text) or (
        text.rstrip() == INSUFFICIENT_EVIDENCE_SIGNAL
    )


def _ms(seconds: float) -> int:
    return round(seconds * 1000)
