"""Langfuse tracing (W5b S7, decisions GD4/GD4a): what is sent, and what never is.

The real SDK runs with an in-memory exporter, so these tests read exactly the
attributes that would leave the process.
"""

import json
import socket
import time
import uuid
from contextlib import aclosing
from typing import Any

import pytest
from opentelemetry import trace as otel
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError
from structlog.contextvars import bound_contextvars
from structlog.testing import capture_logs

from app.core.config import Settings
from app.core.tracing import Tracing, create_tracing
from app.generation.models import INSUFFICIENT_EVIDENCE_TEXT
from app.generation.service import AnswerError
from app.llm.fake import FakeLLM
from app.llm.models import ProviderError, TextDelta
from app.main import create_app
from tests.unit.generation.test_service import ENGINE_OIL, QUESTION, TENANT_A, World, answer_events

PASSAGE = "Check the engine oil every 50 hours."
ANSWER = "Every 50 hours [S1]. Also [S9]."


def settings(**overrides: Any) -> Settings:
    values = {
        "langfuse_enabled": True,
        "langfuse_public_key": f"pk-{uuid.uuid4().hex}",  # the SDK shares clients by key
        "langfuse_secret_key": "sk-very-secret",
        "langfuse_base_url": "http://127.0.0.1:9",
        **overrides,
    }
    return Settings(_env_file=None, **values)


class Traced:
    """A question asked through the real SDK; ``spans()`` is what would be sent."""

    def __init__(self, *llm_events: object, capture_text: bool = False) -> None:
        self.exporter = InMemorySpanExporter()
        self.tracing = create_tracing(
            settings(langfuse_capture_text=capture_text), span_exporter=self.exporter
        )
        self.world = World(FakeLLM(llm_events or answer_events(ANSWER), name="gemini"))
        self.world.tracing = self.tracing

    async def ask(self) -> Any:
        await self.world.chunk(TENANT_A, ENGINE_OIL, PASSAGE)
        return await self.world.service().answer(TENANT_A, QUESTION)

    def spans(self) -> dict[str, dict[str, Any]]:
        self.tracing.flush()
        return {span.name: attributes(span) for span in self.exporter.get_finished_spans()}


def attributes(span: ReadableSpan) -> dict[str, Any]:
    return {k.removeprefix("langfuse."): v for k, v in (span.attributes or {}).items()}


async def test_one_trace_per_question_with_a_span_per_step() -> None:
    traced = Traced()
    traced.world.llms[0].thinking_level = "medium"
    with bound_contextvars(request_id="req-1"):  # as RequestContextMiddleware does
        await traced.ask()

    spans = traced.spans()
    assert set(spans) == {
        "query",
        "embed_question",
        "search",
        "assemble_prompt",
        "generation",
        "citation_check",
    }
    finished = traced.exporter.get_finished_spans()
    assert len({span.context.trace_id for span in finished if span.context}) == 1
    for name, span in spans.items():  # every span can be found, and deleted, by tenant
        assert span["trace.metadata.tenant_id"] == json.dumps(str(TENANT_A.tenant_id)), name
        assert span["trace.metadata.request_id"] == '"req-1"', name
        assert span["trace.tags"] == (f"tenant:{TENANT_A.tenant_id}",), name

    assert json.loads(spans["search"]["observation.metadata.hits"])[0]["score"] == 1.0
    generation = spans["generation"]
    assert generation["observation.type"] == "generation"
    assert generation["observation.model.name"] == "fake-model"
    assert json.loads(generation["observation.usage_details"]) == {"input": 900, "output": 12}
    parameters = json.loads(generation["observation.model.parameters"])
    assert parameters == {"max_output_tokens": 500, "thinking_level": "medium"}
    assert "observation.completion_start_time" in generation  # time to first token
    assert spans["citation_check"]["observation.metadata.invalid_citations_removed"] == "1"
    assert "observation.level" not in spans["query"]


@pytest.mark.parametrize("capture_text", [False, True])
async def test_customer_text_leaves_only_when_capture_is_on(capture_text: bool) -> None:
    traced = Traced(capture_text=capture_text)
    await traced.ask()

    sent = json.dumps(traced.spans(), default=str)
    for text in (QUESTION, PASSAGE, "Every 50 hours", "Engine manual"):
        assert (text in sent) is capture_text, text
    assert "sk-very-secret" not in sent


async def test_the_evidence_gate_is_visible_and_has_no_generation() -> None:
    traced = Traced()
    result = await traced.world.service().answer(TENANT_A, QUESTION)  # no documents

    assert result.answer == INSUFFICIENT_EVIDENCE_TEXT
    spans = traced.spans()
    assert "generation" not in spans
    assert spans["assemble_prompt"]["observation.metadata.evidence_gate"] == '"no_results"'


async def test_a_failure_marks_the_step_and_the_trace_with_its_code_only() -> None:
    traced = Traced(TextDelta("Half"), ProviderError("raw provider message", retryable=True))
    with pytest.raises(AnswerError):
        await traced.ask()

    spans = traced.spans()
    for name in ("generation", "query"):
        assert spans[name]["observation.level"] == "ERROR"
        assert spans[name]["observation.status_message"] == "LLM_UNAVAILABLE"
    assert "raw provider message" not in json.dumps(spans, default=str)


async def test_a_failed_search_still_ends_the_trace() -> None:
    traced = Traced()
    traced.world.store.unavailable = True
    with pytest.raises(AnswerError):
        await traced.world.service().answer(TENANT_A, QUESTION)

    spans = traced.spans()
    assert spans["search"]["observation.status_message"] == "VECTOR_STORE_UNAVAILABLE"
    assert spans["query"]["observation.level"] == "ERROR"


async def test_a_client_that_leaves_is_a_cancelled_trace_not_an_error() -> None:
    traced = Traced(*answer_events("one", "two"))
    await traced.world.chunk(TENANT_A, ENGINE_OIL, PASSAGE)
    service = traced.world.service()
    prepared = await service.prepare(TENANT_A, QUESTION)
    async with aclosing(service.stream(TENANT_A, prepared)) as items:
        await anext(items)

    for name in ("generation", "query"):
        assert traced.spans()[name]["observation.level"] == "WARNING"
        assert traced.spans()[name]["observation.status_message"] == "cancelled"


async def test_a_broken_tracer_never_breaks_an_answer() -> None:
    class Broken:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("tracing bug")

    world = World(FakeLLM(answer_events(ANSWER), name="gemini"))
    world.tracing = Tracing(Broken(), capture_text=True, environment="test")
    await world.chunk(TENANT_A, ENGINE_OIL, PASSAGE)

    with capture_logs() as logs:
        first = await world.service().answer(TENANT_A, QUESTION)
        await world.service().answer(TENANT_A, QUESTION)

    assert first.answer.startswith("Every 50 hours")
    assert [e["event"] for e in logs].count("tracing.failed") == 1  # said once, not per span


async def test_langfuse_that_never_answers_delays_neither_answers_nor_shutdown() -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:  # accepts, never replies
        port = silent.getsockname()[1]
        tracing = create_tracing(settings(langfuse_base_url=f"http://127.0.0.1:{port}"))
        world = World(FakeLLM(answer_events(ANSWER), name="gemini"))
        world.tracing = tracing
        await world.chunk(TENANT_A, ENGINE_OIL, PASSAGE)

        started = time.monotonic()
        await world.service().answer(TENANT_A, QUESTION)
        assert time.monotonic() - started < 1

        started = time.monotonic()
        tracing.shutdown(timeout=0.3)
        assert time.monotonic() - started < 1


async def test_tracing_is_off_by_default_and_then_does_nothing() -> None:
    tracing = create_tracing(Settings(_env_file=None))

    assert tracing.enabled is False
    with tracing.query(TENANT_A, text_input="q") as trace, trace.step("x") as step:
        step.record(text_output="y", metadata={"a": 1})
    tracing.shutdown()


def test_the_global_opentelemetry_provider_is_left_alone() -> None:
    create_tracing(settings(), span_exporter=InMemorySpanExporter())
    assert isinstance(otel.get_tracer_provider(), otel.ProxyTracerProvider)


@pytest.mark.parametrize("missing", ["langfuse_public_key", "langfuse_secret_key"])
def test_enabled_without_keys_refuses_to_start(missing: str) -> None:
    with pytest.raises(ValidationError, match="NEXUS_LANGFUSE"):
        settings(**{missing: None})


async def test_the_api_sends_queued_traces_when_it_stops() -> None:
    exporter = InMemorySpanExporter()
    app = create_app(Settings(_env_file=None))
    app.state.tracing = create_tracing(settings(), span_exporter=exporter)

    async with app.router.lifespan_context(app):
        app.state.tracing.query(TENANT_A, text_input="q").end()

    assert [span.name for span in exporter.get_finished_spans()] == ["query"]
