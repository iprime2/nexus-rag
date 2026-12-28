"""The answer service (W5 S4): embed → search → gate → assemble → LLM → parse.

Real search, assembly and parsing; fakes for the embedder, Qdrant, Postgres
and the LLM. The fake LLM records exactly what the model would have seen.
"""

import uuid
from collections.abc import Sequence

import pytest
from structlog.testing import capture_logs

from app.core.tenancy import TenantContext
from app.core.tracing import Tracing
from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT, AssemblySettings
from app.generation.service import AnswerError, AnswerService, AnswerSettings
from app.ingestion.embedding import ProviderError as EmbeddingProviderError
from app.llm.chain import ChainTimeouts, LLMClient
from app.llm.fake import FakeLLM, Pause
from app.llm.models import Completed, ProviderError, TextDelta, UsageReport
from app.llm.prompts import SYSTEM_PROMPT
from app.retrieval import ChunkRow
from app.vectorstore import VectorPoint
from app.vectorstore.fake import InMemoryVectorStore
from tests.unit.generation.test_assembly import WordCounter
from tests.unit.retrieval.test_search import FakeReader

TENANT_A = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="a", api_key_id=uuid.uuid4())
TENANT_B = TenantContext(tenant_id=uuid.uuid4(), tenant_slug="b", api_key_id=uuid.uuid4())
ENGINE_OIL = [1.0, 0.0, 0.0]
TYRES = [0.0, 1.0, 0.0]
QUESTION = "How often is the engine oil checked?"
FAST = ChainTimeouts(first_token_seconds=0.2, fallback_budget_seconds=0.3, total_seconds=1.0)


class FakeEmbedder:
    def __init__(self, vector: list[float]) -> None:
        self.vector = vector
        self.texts: list[str] = []
        self.error: Exception | None = None

    async def embed(self, texts: Sequence[str]) -> list[tuple[int, list[float]]]:
        self.texts.extend(texts)
        if self.error is not None:
            raise self.error
        return [(i, self.vector) for i, _ in enumerate(texts)]


def answer_events(*texts: str, stop: str = "stop") -> list[object]:
    return [*(TextDelta(t) for t in texts), UsageReport(900, 12), Completed(stop_reason=stop)]


class World:
    def __init__(self, *llms: FakeLLM, question_vector: list[float] = ENGINE_OIL) -> None:
        self.store = InMemoryVectorStore()
        self.reader = FakeReader()
        self.embedder = FakeEmbedder(question_vector)
        self.llms = llms or (
            FakeLLM(answer_events("Check it every 50 hours [S1]."), name="gemini"),
        )
        self.tracing = Tracing.off()
        self.fake_parts: tuple[str, ...] = ()

    async def chunk(self, tenant: TenantContext, vector: list[float], content: str) -> ChunkRow:
        row = ChunkRow(
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            chunk_index=0,
            title="Engine manual",
            content=content,
            page_start=12,
            page_end=12,
            section_path=None,
            is_current_version=True,
            version_active=True,
            document_active=True,
        )
        await self.store.upsert(
            [
                VectorPoint(
                    id=row.chunk_id,
                    vector=vector,
                    tenant_id=tenant.tenant_id,
                    document_id=row.document_id,
                    document_version_id=row.document_version_id,
                    chunk_index=0,
                )
            ]
        )
        self.reader.add(tenant, row)
        return row

    def service(self) -> AnswerService:
        return AnswerService(
            embedder=self.embedder,
            store=self.store,
            chunks=self.reader,
            llm=LLMClient(list(self.llms), FAST),
            counter=WordCounter(),
            tracing=self.tracing,
            settings=AnswerSettings(
                dimensions=3,
                embedding_model="fake-embedding",
                assembly=AssemblySettings(context_token_budget=6000, evidence_threshold=0.30),
                max_output_tokens=500,
                fake_parts=self.fake_parts,
            ),
        )


async def test_a_question_gets_a_cited_answer() -> None:
    world = World()
    row = await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    result = await world.service().answer(TENANT_A, QUESTION)

    assert result.answer == "Check it every 50 hours [S1]."
    assert result.insufficient_evidence is False and result.uncited is False
    (citation,) = result.citations
    assert (citation.source_id, citation.chunk_ids) == ("S1", (row.chunk_id,))
    assert (result.usage.provider, result.usage.input_tokens) == ("gemini", 900)  # type: ignore[union-attr]
    assert result.degraded == ()
    assert set(result.timings_ms) == {"retrieval", "ttft", "total"}


async def test_the_model_sees_the_system_prompt_sources_and_question() -> None:
    world = World()
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    await world.service().answer(TENANT_A, QUESTION)

    (request,) = world.llms[0].requests
    assert request.system == SYSTEM_PROMPT
    assert "Check the engine oil every 50 hours." in request.user
    assert request.user.endswith(f"Question: {QUESTION}")
    assert request.max_output_tokens == 500
    assert world.embedder.texts == [QUESTION]


async def test_another_tenants_text_never_reaches_the_model() -> None:
    world = World()
    await world.chunk(TENANT_A, ENGINE_OIL, "Tenant A's secret oil procedure.")
    await world.chunk(TENANT_B, ENGINE_OIL, "Tenant B's own oil procedure.")

    await world.service().answer(TENANT_B, QUESTION)

    (request,) = world.llms[0].requests
    assert "Tenant B's own oil procedure." in request.user
    assert "Tenant A" not in request.user


async def test_weak_evidence_skips_the_model() -> None:
    world = World()
    await world.chunk(TENANT_A, TYRES, "Tyre pressure is 40 psi.")  # cosine 0 with the question

    result = await world.service().answer(TENANT_A, QUESTION)

    assert result.insufficient_evidence is True
    assert result.answer == INSUFFICIENT_EVIDENCE_TEXT
    assert result.citations == () and result.usage is None
    assert world.llms[0].requests == []  # no LLM call, no cost


async def test_no_documents_at_all_skips_the_model() -> None:
    world = World()
    result = await world.service().answer(TENANT_A, QUESTION)
    assert result.insufficient_evidence is True and world.llms[0].requests == []


async def test_the_models_insufficient_evidence_signal_is_honoured() -> None:
    world = World(FakeLLM(answer_events("INSUFFICIENT_EVIDENCE")))
    await world.chunk(TENANT_A, ENGINE_OIL, "Engine oil grade is SAE 50.")

    result = await world.service().answer(TENANT_A, QUESTION)

    assert result.insufficient_evidence is True
    assert result.answer == INSUFFICIENT_EVIDENCE_TEXT
    assert result.usage is not None  # the model was called, and that is recorded


async def test_invalid_and_missing_citations_are_logged() -> None:
    world = World(FakeLLM(answer_events("Every 50 hours [S7].")))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    with capture_logs() as logs:
        result = await world.service().answer(TENANT_A, QUESTION)

    assert (result.invalid_citations_removed, result.uncited) == (1, True)
    assert result.answer == "Every 50 hours."
    events = {entry["event"]: entry for entry in logs}
    assert events["answer.invalid_citations"]["count"] == 1
    assert events["answer.uncited"]["tenant_id"] == str(TENANT_A.tenant_id)


async def test_a_fallback_answer_is_marked_degraded() -> None:
    primary = FakeLLM([ProviderError("HTTP 503", retryable=True, status=503)], name="gemini")
    backup = FakeLLM(answer_events("Every 50 hours [S1]."), name="anthropic")
    world = World(primary, backup)
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    result = await world.service().answer(TENANT_A, QUESTION)

    assert result.usage.provider == "anthropic"  # type: ignore[union-attr]
    assert result.degraded == ("llm_fallback",)


async def test_an_answer_made_with_fake_parts_says_so() -> None:
    world = World(FakeLLM(answer_events("Every 50 [S1]", stop="length")))
    world.fake_parts = ("fake_embeddings", "fake_llm")
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    answered = await world.service().answer(TENANT_A, QUESTION)
    refused = await world.service().answer(TENANT_B, QUESTION)  # B has no documents

    assert answered.degraded == ("fake_embeddings", "fake_llm", "answer_truncated")
    assert refused.insufficient_evidence
    assert refused.degraded == ("fake_embeddings", "fake_llm")


async def test_a_truncated_answer_is_marked_degraded() -> None:
    world = World(FakeLLM(answer_events("Every 50 [S1]", stop="length")))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    result = await world.service().answer(TENANT_A, QUESTION)

    assert "answer_truncated" in result.degraded


@pytest.mark.parametrize(
    ("events", "code"),
    [
        ([ProviderError("HTTP 503", retryable=True, status=503)], "LLM_UNAVAILABLE"),
        ([ProviderError("HTTP 400", retryable=False, status=400)], "LLM_FAILED"),
        ([Pause(5)], "LLM_UNAVAILABLE"),  # no first token in time
        # R3: the connection drops mid-answer. The JSON client received nothing,
        # so asking again can work: 503, not 502.
        (
            [TextDelta("Inspect every"), ProviderError("connection lost", retryable=True)],
            "LLM_UNAVAILABLE",
        ),
        ([TextDelta("Inspect"), ProviderError("HTTP 400", retryable=False)], "LLM_FAILED"),
        (answer_events("Partial", stop="refusal"), "LLM_REFUSED"),
    ],
)
async def test_llm_failures_become_answer_errors(events: list[object], code: str) -> None:
    world = World(FakeLLM(events))
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    with pytest.raises(AnswerError) as raised:
        await world.service().answer(TENANT_A, QUESTION)
    assert raised.value.code == code


async def test_a_vector_store_outage_is_an_error_not_insufficient_evidence() -> None:
    world = World()
    world.store.unavailable = True

    with pytest.raises(AnswerError) as raised:
        await world.service().answer(TENANT_A, QUESTION)

    assert raised.value.code == "VECTOR_STORE_UNAVAILABLE"
    assert world.llms[0].requests == []


@pytest.mark.parametrize(
    ("retryable", "code"), [(True, "EMBEDDING_UNAVAILABLE"), (False, "EMBEDDING_FAILED")]
)
async def test_an_embedding_failure_is_an_error(retryable: bool, code: str) -> None:
    world = World()
    world.embedder.error = EmbeddingProviderError("HTTP 5xx", retryable=retryable)

    with pytest.raises(AnswerError) as raised:
        await world.service().answer(TENANT_A, QUESTION)
    assert raised.value.code == code


async def test_an_empty_question_is_rejected_before_any_call() -> None:
    world = World()
    with pytest.raises(AnswerError) as raised:
        await world.service().answer(TENANT_A, "   ")
    assert raised.value.code == "INVALID_QUESTION"
    assert world.embedder.texts == []


async def test_an_overlong_question_is_rejected() -> None:
    world = World()
    with pytest.raises(AnswerError) as raised:
        await world.service().answer(TENANT_A, "x" * 2001)
    assert raised.value.code == "INVALID_QUESTION"


async def test_a_failure_mid_answer_closes_the_provider_stream_at_once() -> None:
    llm = FakeLLM([TextDelta("Half"), ProviderError("HTTP 503", retryable=True, status=503)])
    world = World(llm)
    await world.chunk(TENANT_A, ENGINE_OIL, "Check the engine oil every 50 hours.")

    with pytest.raises(AnswerError):
        await world.service().answer(TENANT_A, QUESTION)

    assert llm.closed  # not left to the garbage collector
