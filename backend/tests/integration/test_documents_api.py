"""The upload API end to end (H1 and H2 S4): HTTP → stored file and job → worker stages.

No Redis and no worker processes here: ``Line`` remembers the messages, and
``Line.work`` does the workers' part. tests/integration/test_job_queue.py uses the
real ones.
"""

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import AnyHttpUrl
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.service import create_tenant, issue_api_key
from app.core.config import Settings
from app.db.models import Document, IngestionJob
from app.ingestion.cancellation import cancel_document
from app.ingestion.embedding.fake import FakeEmbeddingProvider
from app.ingestion.extraction.isolated import ExtractionLimits, IsolatedExtractor
from app.ingestion.job_queue import JobSender, QueueUnavailableError
from app.ingestion.job_runner import Stage, StageResult
from app.ingestion.jobs import JobError
from app.ingestion.stages import EmbedDeps, ExtractDeps, run_embed, run_extract
from app.main import create_app
from app.storage.s3 import create_s3_client
from app.vectorstore.fake import InMemoryVectorStore
from tests.integration.factories import WordCounter
from tests.unit.extraction.pdf_builder import build_pdf

if TYPE_CHECKING:
    from pathlib import Path

    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
LIMIT = 20_000
TEXT = "Bleed the brake lines until no air bubbles appear, then check the pedal travel.\n" * 40
BODY = TEXT.encode()
BOUNDARY = "nexus-api-test"


def multipart(data: bytes, filename: str = "brakes.txt", field: str = "file") -> bytes:
    return (
        (
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{field}"; '
            f'filename="{filename}"\r\nContent-Type: text/plain\r\n\r\n'
        ).encode()
        + data
        + f"\r\n--{BOUNDARY}--\r\n".encode()
    )


def headers(key: str) -> dict[str, str]:
    return {
        "Authorization": f"ApiKey {key}",
        "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
    }


class Line:
    """Stands in for Redis and the workers."""

    def __init__(self) -> None:
        self.app: Any = None
        self.sent: list[tuple[str, uuid.UUID]] = []
        self.down = False

    async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
        if self.down:
            raise QueueUnavailableError("down")
        self.sent.append((stage.name, job_id))

    async def work(self) -> list[StageResult]:
        """Do every job in line, both stages. Real reader process, fake vectors."""
        state = self.app.state
        shared: dict[str, Any] = {
            "sessions": state.sessionmaker,
            "settings": state.settings,
            "worker_id": "test",
        }
        extract = ExtractDeps(
            **shared,
            s3=state.s3,
            extractor=IsolatedExtractor(ExtractionLimits(30, 1024 * 1024 * 1024)),
            counter=WordCounter(),
        )
        embed = EmbedDeps(**shared, store=state.vector_store, provider=state.embedding_provider)
        results = []
        while self.sent:
            _, job_id = self.sent.pop(0)
            result = await run_extract(extract, job_id)
            if result is StageResult.DONE:
                result = await run_embed(embed, job_id)
            results.append(result)
        return results


@pytest.fixture
def store() -> InMemoryVectorStore:
    return InMemoryVectorStore()


@pytest.fixture
def line() -> Line:
    return Line()


def use_fakes(app: Any, store: InMemoryVectorStore, settings: Settings, line: Line) -> None:
    """Fake vectors and an in-memory store; tests/integration/test_indexing.py
    covers real Qdrant."""
    app.state.token_counter = WordCounter()  # keeps the tokenizer download out of the test
    app.state.vector_store = store
    app.state.embedding_provider = FakeEmbeddingProvider(settings.embedding_dimensions)
    app.state.job_sender = JobSender(app.state.sessionmaker, line)
    line.app = app


async def close(app: Any) -> None:
    await app.state.engine.dispose()
    await app.state.redis.aclose()
    await app.state.http.aclose()
    await app.state.qdrant.close()


@pytest.fixture
async def client(
    settings: Settings, s3: "S3Client", store: InMemoryVectorStore, line: Line
) -> AsyncIterator[AsyncClient]:
    app = create_app(
        settings.model_copy(update={"max_upload_bytes": LIMIT, "upload_deadline_seconds": 2.0})
    )
    use_fakes(app, store, settings, line)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c
    await close(app)


async def new_key(session_factory: Factory, slug: str | None = None) -> str:
    async with session_factory() as session:
        tenant = await create_tenant(session, slug or f"t-{uuid.uuid4().hex[:8]}", "Tenant")
        issued = await issue_api_key(session, tenant.id, "test")
        await session.commit()
    return issued.plaintext


async def documents(session_factory: Factory) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(Document)) or 0


def without_request_id(problem: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in problem.items() if name != "request_id"}


async def upload(
    client: AsyncClient, key: str, data: bytes = BODY, name: str = "brakes.txt"
) -> Response:
    return await client.post("/v1/documents", content=multipart(data, name), headers=headers(key))


async def test_an_upload_gets_a_ticket_and_the_file_becomes_searchable(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore, line: Line
) -> None:
    key = await new_key(session_factory)
    accepted = await upload(client, key)

    assert accepted.status_code == 202
    body = accepted.json()
    assert (body["outcome"], body["detected_type"]) == ("accepted", "text/plain")
    document, job = body["document"], body["job"]
    assert (document["title"], document["version"]["status"]) == ("brakes", "PROCESSING")
    assert (job["status"], job["document_id"], job["error"]) == ("QUEUED", document["id"], None)
    assert accepted.headers["location"] == f"/v1/jobs/{job['id']}"
    assert line.sent == [("extract", uuid.UUID(job["id"]))]
    assert store.points == {}  # the upload itself did none of the slow work

    assert await line.work() == [StageResult.DONE]
    done = await client.get(accepted.headers["location"], headers=headers(key))
    assert (done.status_code, done.json()["status"]) == (200, "COMPLETED")
    assert done.json()["completed_at"] is not None
    fetched = await client.get(f"/v1/documents/{document['id']}", headers=headers(key))
    assert fetched.json()["version"]["status"] == "ACTIVE"
    assert {str(p.document_version_id) for p in store.points.values()} == {
        document["version"]["id"]
    }


async def test_2_a_pdf_without_text_fails_in_the_job(
    client: AsyncClient, session_factory: Factory, tmp_path: "Path", line: Line
) -> None:
    key = await new_key(session_factory)
    blank = build_pdf(tmp_path / "scan.pdf", [[""], [""]]).read_bytes()
    accepted = await upload(client, key, blank, "scan.pdf")
    assert accepted.status_code == 202

    assert await line.work() == [StageResult.FAILED]
    job = (await client.get(accepted.headers["location"], headers=headers(key))).json()
    assert (job["status"], job["error"]["code"]) == ("FAILED", "NO_TEXT_LAYER")
    async with session_factory() as session:
        assert (await session.scalars(select(IngestionJob.attempt))).one() == 1

    # A failed file may be uploaded again: it gets a new ticket.
    again = await upload(client, key, blank, "scan.pdf")
    assert again.status_code == 202
    assert again.json()["job"]["id"] != job["id"]


async def test_4_redis_down_still_gives_a_ticket(
    client: AsyncClient, session_factory: Factory, line: Line
) -> None:
    key = await new_key(session_factory)
    line.down = True
    accepted = await upload(client, key)
    assert accepted.status_code == 202
    assert accepted.json()["job"]["status"] == "PENDING"  # the sweeper sends it later (S5)


async def test_an_upload_needs_neither_openai_nor_qdrant(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore, line: Line
) -> None:
    key = await new_key(session_factory)
    line.app.state.settings = line.app.state.settings.model_copy(
        update={"embedding_provider": "openai", "openai_api_key": None}
    )
    line.app.state.embedding_provider = None
    store.unavailable = True
    assert (await upload(client, key)).status_code == 202


async def test_the_same_file_again_is_200_with_the_same_job(
    client: AsyncClient, session_factory: Factory, line: Line
) -> None:
    key = await new_key(session_factory)
    first, second = await upload(client, key), await upload(client, key)

    assert (first.status_code, second.status_code) == (202, 200)
    assert second.json()["outcome"] == "duplicate"
    assert second.json()["document"]["id"] == first.json()["document"]["id"]
    assert second.json()["job"]["id"] == first.json()["job"]["id"]
    assert len(line.sent) == 1  # no second message either


async def test_7_a_full_line_is_429_with_retry_after(
    client: AsyncClient, session_factory: Factory, line: Line
) -> None:
    line.app.state.settings = line.app.state.settings.model_copy(
        update={"max_unfinished_jobs_per_tenant": 1}
    )
    busy, other = await new_key(session_factory), await new_key(session_factory)
    assert (await upload(client, busy)).status_code == 202
    refused = await upload(client, busy, b"Another file. " * 20)

    assert refused.status_code == 429
    assert refused.json()["code"] == "TENANT_QUOTA_EXCEEDED"
    assert int(refused.headers["retry-after"]) > 0
    assert (await upload(client, other)).status_code == 202


async def test_3_storage_down_is_503_and_no_ticket(
    client: AsyncClient, session_factory: Factory, settings: Settings, line: Line
) -> None:
    key = await new_key(session_factory)
    line.app.state.s3 = create_s3_client(
        settings.model_copy(update={"s3_endpoint_url": AnyHttpUrl("http://127.0.0.1:9")})
    )
    refused = await upload(client, key)
    assert (refused.status_code, refused.json()["code"]) == (503, "STORAGE_UNAVAILABLE")
    assert await documents(session_factory) == 0
    assert line.sent == []


# ---------------------------------------------------------------- GET /v1/jobs/{id}


async def test_6_another_tenants_job_looks_exactly_like_a_missing_one(
    client: AsyncClient, session_factory: Factory
) -> None:
    owner, stranger = await new_key(session_factory), await new_key(session_factory)
    job_id = (await upload(client, owner)).json()["job"]["id"]

    theirs = await client.get(f"/v1/jobs/{job_id}", headers=headers(stranger))
    missing = await client.get(f"/v1/jobs/{uuid.uuid4()}", headers=headers(stranger))
    assert theirs.status_code == missing.status_code == 404
    assert without_request_id(theirs.json()) == without_request_id(missing.json())
    nobody = await client.get(f"/v1/jobs/{job_id}")
    assert nobody.status_code == 401


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (JobError("ENCRYPTED_DOCUMENT", "The PDF has a password."), "ENCRYPTED_DOCUMENT"),
        (JobError("EXTRACTION_TIMEOUT", "Reading took too long."), "EXTRACTION_TIMEOUT"),
        (JobError("EMBEDDING_OUT_OF_CREDIT", "Top up the account."), "SERVICE_PROBLEM"),
        (JobError("STORAGE_REJECTED", "The storage refused access."), "SERVICE_PROBLEM"),
    ],
)
async def test_a_job_shows_file_problems_but_not_ours(
    client: AsyncClient, session_factory: Factory, stored: JobError, shown: str
) -> None:
    """The user can act on a password. Our unpaid bill is not their business."""
    key = await new_key(session_factory)
    job_id = (await upload(client, key)).json()["job"]["id"]
    async with session_factory.begin() as session:
        await session.execute(
            update(IngestionJob).values(error_code=stored.code, error_message=stored.message)
        )
    error = (await client.get(f"/v1/jobs/{job_id}", headers=headers(key))).json()["error"]
    assert error["code"] == shown
    assert (stored.message in error["message"]) is (shown == stored.code)


async def test_uploading_a_cancelled_file_again_does_not_bring_it_back(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore, line: Line
) -> None:
    """CG spec test 3: the uploader is told the document is cancelled."""
    key = await new_key(session_factory)
    first = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))
    assert await line.work() == [StageResult.DONE]
    assert store.points
    document_id = uuid.UUID(first.json()["document"]["id"])
    async with session_factory() as session:
        tenant_id = (await session.get_one(Document, document_id)).tenant_id
        await session.rollback()
        await cancel_document(session, store, tenant_id=tenant_id, document_id=document_id)

    again = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))

    assert again.status_code == 200
    assert again.json()["outcome"] == "duplicate"
    assert again.json()["document"]["id"] == str(document_id)
    assert again.json()["document"]["status"] == "CANCELLED"
    assert store.points == {}
    fetched = await client.get(f"/v1/documents/{document_id}", headers=headers(key))
    assert fetched.json()["status"] == "CANCELLED"


async def test_a_file_of_exactly_the_limit_is_accepted(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    exact = (BODY * 100)[:LIMIT]
    response = await client.post("/v1/documents", content=multipart(exact), headers=headers(key))
    assert response.status_code == 202


async def test_too_large_without_content_length_is_413(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    body = multipart(b"x" * (LIMIT + 1))

    async def chunked() -> AsyncIterator[bytes]:  # no Content-Length: chunked transfer
        for start in range(0, len(body), 4096):
            yield body[start : start + 4096]

    response = await client.post("/v1/documents", content=chunked(), headers=headers(key))
    assert response.status_code == 413
    problem = response.json()
    assert response.headers["content-type"] == "application/problem+json"
    assert problem["code"] == "FILE_TOO_LARGE"
    assert problem["status"] == 413
    assert problem["request_id"] == response.headers["x-request-id"]
    assert await documents(session_factory) == 0


async def test_a_declared_content_length_far_over_the_limit_is_rejected_first(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    response = await client.post(
        "/v1/documents", content=multipart(b"x" * (LIMIT * 5)), headers=headers(key)
    )
    assert response.status_code == 413


async def test_binary_content_is_415(client: AsyncClient, session_factory: Factory) -> None:
    key = await new_key(session_factory)
    exe = b"MZ\x90\x00\x03\x00\x00\x00" * 100
    response = await client.post(
        "/v1/documents", content=multipart(exe, "report.pdf"), headers=headers(key)
    )
    assert response.status_code == 415
    assert response.json()["code"] == "UNSUPPORTED_TYPE"


async def test_a_malformed_body_is_400(client: AsyncClient, session_factory: Factory) -> None:
    key = await new_key(session_factory)
    response = await client.post(
        "/v1/documents", content=multipart(BODY, field="attachment"), headers=headers(key)
    )
    assert response.status_code == 400
    assert response.json()["code"] == "MALFORMED_UPLOAD"


async def test_a_slow_upload_hits_the_deadline(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    body = multipart(BODY)

    async def trickle() -> AsyncIterator[bytes]:  # slowloris: a few bytes, then silence
        yield body[:100]
        await asyncio.sleep(5)
        yield body[100:]

    response = await client.post("/v1/documents", content=trickle(), headers=headers(key))
    assert response.status_code == 408
    assert response.json()["code"] == "UPLOAD_TIMEOUT"


async def test_upload_without_a_key_is_401(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/documents",
        content=multipart(BODY),
        headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"},
    )
    assert response.status_code == 401


async def test_another_tenants_document_looks_exactly_like_a_missing_one(
    client: AsyncClient, session_factory: Factory
) -> None:
    owner, stranger = await new_key(session_factory), await new_key(session_factory)
    created = await client.post("/v1/documents", content=multipart(BODY), headers=headers(owner))
    document_id = created.json()["document"]["id"]

    theirs = await client.get(f"/v1/documents/{document_id}", headers=headers(stranger))
    missing = await client.get(f"/v1/documents/{uuid.uuid4()}", headers=headers(stranger))

    assert theirs.status_code == missing.status_code == 404
    # Same body, not just the same status: nothing tells "exists" from "missing" (U4).
    assert without_request_id(theirs.json()) == without_request_id(missing.json())


# --- F1: an upload must not hold a pooled database connection while it waits ---------


@pytest.fixture
async def one_connection_app(
    settings: Settings, s3: "S3Client", store: InMemoryVectorStore, line: Line
) -> AsyncIterator[Any]:
    """A pool of exactly one connection: any request that keeps it starves the others."""
    app = create_app(
        settings.model_copy(
            update={
                "max_upload_bytes": LIMIT,
                "upload_deadline_seconds": 10.0,
                "db_pool_size": 1,
                "db_max_overflow": 0,
                "db_pool_timeout_seconds": 1.0,
            }
        )
    )
    use_fakes(app, store, settings, line)
    yield app
    await close(app)


async def test_a_slow_upload_does_not_hold_a_connection_while_streaming(
    one_connection_app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    body = multipart(BODY)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def slow_body() -> AsyncIterator[bytes]:
        yield body[:100]
        paused.set()
        await resume.wait()  # the client is still sending
        yield body[100:]

    transport = ASGITransport(app=one_connection_app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        upload = asyncio.create_task(
            client.post("/v1/documents", content=slow_body(), headers=headers(key))
        )
        await asyncio.wait_for(paused.wait(), 5)
        try:
            me = await client.get("/v1/me", headers={"Authorization": f"ApiKey {key}"})
        finally:
            resume.set()

        assert me.status_code == 200
        assert (await upload).status_code == 202


async def test_storing_a_file_does_not_hold_a_connection(
    one_connection_app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    storing, resume = threading.Event(), threading.Event()
    real = one_connection_app.state.s3

    class SlowStorage:
        def upload_file(self, *args: Any, **kwargs: Any) -> None:
            storing.set()
            assert resume.wait(5)
            real.upload_file(*args, **kwargs)

    one_connection_app.state.s3 = SlowStorage()
    transport = ASGITransport(app=one_connection_app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        uploading = asyncio.create_task(upload(client, key))
        assert await asyncio.to_thread(storing.wait, 5)
        try:
            me = await client.get("/v1/me", headers={"Authorization": f"ApiKey {key}"})
        finally:
            resume.set()
        assert me.status_code == 200
        assert (await uploading).status_code == 202


async def test_a_hanging_redis_does_not_take_all_connections(
    settings: Settings, s3: "S3Client", store: InMemoryVectorStore, session_factory: Factory
) -> None:
    """Sending holds a connection. Without a limit, a few uploads would block everyone."""
    keys = [await new_key(session_factory) for _ in range(6)]

    class HangingLine(Line):
        async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
            await asyncio.sleep(3)  # the Redis client gives up after a few seconds
            raise QueueUnavailableError("timeout")

    app = create_app(
        settings.model_copy(
            update={"db_pool_size": 4, "db_max_overflow": 0, "db_pool_timeout_seconds": 1.0}
        )
    )
    use_fakes(app, store, settings, HangingLine())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            uploads = [asyncio.create_task(upload(client, key)) for key in keys]
            await asyncio.sleep(1)
            me = await client.get("/v1/me", headers={"Authorization": f"ApiKey {keys[0]}"})
            assert me.status_code == 200
            assert [r.status_code for r in await asyncio.gather(*uploads)] == [202] * 6
    finally:
        await close(app)
