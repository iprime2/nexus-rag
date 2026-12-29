"""``POST /v1/query`` and ``ask`` against real Postgres (W5 S5).

The unit tests prove the logic with fakes. These prove, through the real
auth and the real SQL: tenant isolation end to end, the 401, and that the
request holds **no** pooled connection while the model is answering.
"""

import asyncio
import io
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from structlog.testing import capture_logs

from app.cli import main as cli_main
from app.core.config import Settings
from app.ingestion.embedding import ProviderError as EmbeddingProviderError
from app.ingestion.job_queue import JobSender
from app.ingestion.job_runner import StageResult
from app.llm.chain import ChainTimeouts, LLMClient
from app.llm.fake import FakeLLM
from app.llm.models import (
    Completed,
    LLMEvent,
    LLMRequest,
    ProviderError,
    TextDelta,
    UsageReport,
)
from app.main import create_app
from app.vectorstore.fake import InMemoryVectorStore
from tests.integration.factories import WordCounter
from tests.integration.test_documents_api import (
    Factory,
    Line,
    close,
    new_key,
    upload,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

TIMEOUTS = ChainTimeouts(first_token_seconds=2, fallback_budget_seconds=2, total_seconds=5)
ANSWER = [TextDelta("Bleed until no bubbles appear [S1]."), UsageReport(10, 5), Completed("stop")]


class SameVector:
    """Every text gets one vector: any stored chunk matches any question (cosine 1)."""

    def __init__(self, dimensions: int) -> None:
        self.vector = [1.0] + [0.0] * (dimensions - 1)

    async def embed(self, texts: Sequence[str]) -> list[tuple[int, list[float]]]:
        return [(i, self.vector) for i, _ in enumerate(texts)]


class PoolProbe(FakeLLM):
    """A fake model that records how many pooled connections are in use when it is called."""

    def __init__(self, app: Any) -> None:
        super().__init__(ANSWER, name="gemini")
        self.app = app
        self.checked_out: list[int] = []

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.checked_out.append(self.app.state.engine.sync_engine.pool.checkedout())
        async for event in super().stream(request):
            yield event


@pytest.fixture
async def app(settings: Settings, s3: "S3Client") -> AsyncIterator[Any]:
    app = create_app(settings)
    app.state.token_counter = WordCounter()
    app.state.vector_store = InMemoryVectorStore()
    app.state.embedding_provider = SameVector(settings.embedding_dimensions)
    app.state.llm_client = LLMClient([PoolProbe(app)], TIMEOUTS)
    app.state.line = Line()
    app.state.line.app = app
    app.state.job_sender = JobSender(app.state.sessionmaker, app.state.line)
    yield app
    await close(app)


@pytest.fixture
async def client(app: Any) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        yield client


def ask(question: str, key: str) -> dict[str, Any]:
    return {"json": {"question": question}, "headers": {"Authorization": f"ApiKey {key}"}}


async def test_a_tenant_gets_answers_only_from_its_own_documents(
    client: AsyncClient, app: Any, session_factory: Factory
) -> None:
    key_a = await new_key(session_factory)
    key_b = await new_key(session_factory)
    uploaded = await upload(client, key_a)
    assert await app.state.line.work() == [StageResult.DONE]
    document_id = uploaded.json()["document"]["id"]

    answer_a = await client.post("/v1/query", **ask("How do I bleed the brakes?", key_a))
    assert answer_a.status_code == 200
    body = answer_a.json()
    assert body["answer"] == "Bleed until no bubbles appear [S1]."
    assert [c["document_id"] for c in body["citations"]] == [document_id]

    probe: PoolProbe = app.state.llm_client.providers[0]
    calls_after_a = len(probe.requests)
    answer_b = await client.post("/v1/query", **ask("How do I bleed the brakes?", key_b))
    assert answer_b.status_code == 200
    assert answer_b.json()["insufficient_evidence"] is True  # B has no documents
    assert len(probe.requests) == calls_after_a  # A's text never went to a model for B


async def test_no_connection_is_held_while_the_model_answers(
    client: AsyncClient, app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    await upload(client, key)
    await app.state.line.work()

    response = await client.post("/v1/query", **ask("How do I bleed the brakes?", key))

    assert response.status_code == 200
    probe: PoolProbe = app.state.llm_client.providers[0]
    assert probe.checked_out == [0]


async def test_a_streamed_answer_holds_no_connection_and_cites_the_document(
    client: AsyncClient, app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    uploaded = await upload(client, key)
    await app.state.line.work()

    request = ask("How do I bleed the brakes?", key)
    request["headers"]["Accept"] = "text/event-stream"
    response = await client.post("/v1/query", **request)

    assert response.status_code == 200
    assert response.text.index("event: sources") < response.text.index("event: token")
    assert response.text.rstrip().split("\n\n")[-1].startswith("event: done")
    assert uploaded.json()["document"]["id"] in response.text
    probe: PoolProbe = app.state.llm_client.providers[0]
    assert probe.checked_out == [0]  # the session's dependency is still open while streaming


class RefusingEmbedder:
    async def embed(self, texts: Sequence[str]) -> list[tuple[int, list[float]]]:
        raise EmbeddingProviderError("Request failed with HTTP 404.", retryable=False, status=404)


@pytest.mark.parametrize("accept", ["application/json", "text/event-stream"])
async def test_a_failed_answer_leaves_its_reason_in_the_log_only(
    client: AsyncClient, app: Any, session_factory: Factory, accept: str
) -> None:
    key = await new_key(session_factory)
    await upload(client, key)
    await app.state.line.work()
    request = ask("How do I bleed the brakes?", key)
    request["headers"]["Accept"] = accept
    busy = ProviderError("The model API answered HTTP 429.", retryable=True, status=429)
    app.state.llm_client = LLMClient([FakeLLM([busy], name="gemini", model="flash")], TIMEOUTS)

    with capture_logs() as logs:
        response = await client.post("/v1/query", **request)

    (line,) = [log for log in logs if log["event"] == "answer.failed"]
    assert (line["log_level"], line["code"]) == ("warning", "LLM_UNAVAILABLE")
    assert line["reason"] == "gemini (flash): The model API answered HTTP 429."
    assert "bleed" not in str(line)  # never the question
    assert "LLM_UNAVAILABLE" in response.text
    assert "429" not in response.text and "gemini" not in response.text  # ours to fix


async def test_a_failed_search_vector_is_logged_and_a_wrong_question_is_not(
    client: AsyncClient, app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    app.state.embedding_provider = RefusingEmbedder()

    with capture_logs() as logs:
        failed = await client.post("/v1/query", **ask("How do I bleed the brakes?", key))
        empty = await client.post("/v1/query", **ask("   ", key))

    assert (failed.status_code, empty.status_code) == (502, 422)
    (line,) = [log for log in logs if log["event"] == "answer.failed"]
    assert line["code"] == "EMBEDDING_FAILED"
    assert line["reason"] == "Request failed with HTTP 404."
    assert "404" not in failed.text


@pytest.mark.parametrize("authorization", [None, "ApiKey wrong", "Bearer x"])
async def test_a_missing_or_wrong_key_is_401(
    client: AsyncClient, authorization: str | None
) -> None:
    sent = {} if authorization is None else {"Authorization": authorization}
    response = await client.post("/v1/query", json={"question": "x"}, headers=sent)
    assert response.status_code == 401


async def test_ask_cli_end_to_end(
    settings: Settings,
    vector_settings: Settings,
    s3: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ingest for tenant A with the CLI, then ask with A's key and with B's key."""
    text = "Check the engine oil level before every flight."
    cli_settings = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",  # the same text gets the same vector
            "llm_provider": "fake",  # the development script cites S1
        }
    )
    manual = tmp_path / "oil-manual.txt"
    manual.write_text(text, encoding="utf-8")

    def cli(*args: str, key: str = "") -> int:
        monkeypatch.setattr(sys, "stdin", io.StringIO(key + "\n"))
        return cli_main(list(args), cli_settings)

    def issued_key() -> str:
        out = capsys.readouterr().out
        return next(line.split()[-1] for line in out.splitlines() if line.startswith("api key:"))

    keys = {}
    for slug in ("ask-a", "ask-b"):
        assert await asyncio.to_thread(cli, "create-tenant", "--slug", slug, "--name", slug) == 0
        assert await asyncio.to_thread(cli, "create-api-key", "--tenant", slug, "--name", "t") == 0
        keys[slug] = issued_key()
    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "ask-a") == 0
    capsys.readouterr()

    assert await asyncio.to_thread(cli, "ask", text, key=keys["ask-a"]) == 0
    out = capsys.readouterr().out
    assert "[S1]" in out and "oil-manual" in out
    assert "model: fake/" in out

    assert await asyncio.to_thread(cli, "ask", text, key=keys["ask-b"]) == 0
    captured = capsys.readouterr()
    assert "no model call" in captured.out  # B sees nothing of A's
    assert "degraded: fake_embeddings, fake_llm" in captured.err

    assert await asyncio.to_thread(cli, "ask", text, key="wrong") == 1


@pytest.mark.parametrize("fake", [True, False])
async def test_a_stranger_without_keys_is_told_why(
    settings: Settings, session_factory: Factory, vector_settings: Settings, fake: bool
) -> None:
    """The real wiring from the settings to the answer. No document, so no model is called."""
    own = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake" if fake else "openai",
            "llm_provider": "fake" if fake else "gemini",
            "llm_model": None if fake else "gemini-3.5-flash-lite",
            "openai_api_key": SecretStr("not-used"),
            "gemini_api_key": SecretStr("not-used"),
        }
    )
    app = create_app(own)
    if not fake:
        app.state.embedding_provider = SameVector(own.embedding_dimensions)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            key = await new_key(session_factory)
            answer = await client.post("/v1/query", **ask("How do I bleed the brakes?", key))
    finally:
        await close(app)
    assert answer.json()["insufficient_evidence"] is True
    assert answer.json()["degraded"] == (["fake_embeddings", "fake_llm"] if fake else [])
