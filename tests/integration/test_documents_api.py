"""H1 upload API end to end: HTTP → streaming intake → child extraction → Postgres + S3."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.service import create_tenant, issue_api_key
from app.core.config import Settings
from app.db.models import Document
from app.ingestion.cancellation import cancel_document
from app.ingestion.embedding.fake import FakeEmbeddingProvider
from app.main import create_app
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


@pytest.fixture
def store() -> InMemoryVectorStore:
    return InMemoryVectorStore()


def use_fakes(app: Any, store: InMemoryVectorStore, settings: Settings) -> None:
    """Fake vectors and an in-memory store; tests/integration/test_indexing.py
    covers real Qdrant."""
    app.state.token_counter = WordCounter()  # keeps the tokenizer download out of the test
    app.state.vector_store = store
    app.state.embedding_provider = FakeEmbeddingProvider(settings.embedding_dimensions)


async def close(app: Any) -> None:
    await app.state.engine.dispose()
    await app.state.redis.aclose()
    await app.state.http.aclose()
    await app.state.qdrant.close()


@pytest.fixture
async def client(
    settings: Settings, s3: "S3Client", store: InMemoryVectorStore
) -> AsyncIterator[AsyncClient]:
    app = create_app(
        settings.model_copy(update={"max_upload_bytes": LIMIT, "upload_deadline_seconds": 2.0})
    )
    use_fakes(app, store, settings)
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


async def test_upload_creates_a_document_and_get_returns_it(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    created = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))

    assert created.status_code == 201
    body = created.json()
    assert body["outcome"] == "created"
    assert body["detected_type"] == "text/plain"
    document = body["document"]
    assert document["title"] == "brakes"
    assert document["version"]["original_filename"] == "brakes.txt"
    assert document["version"]["size_bytes"] == len(BODY)
    assert document["version"]["status"] == "ACTIVE"  # indexed before the answer (W4 S5)

    fetched = await client.get(f"/v1/documents/{document['id']}", headers=headers(key))
    assert fetched.status_code == 200
    assert fetched.json() == document


async def test_an_upload_writes_one_vector_per_chunk_for_its_tenant(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore
) -> None:
    key = await new_key(session_factory)
    created = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))

    version_id = uuid.UUID(created.json()["document"]["version"]["id"])
    points = list(store.points.values())
    assert points  # the text produced at least one chunk
    assert {p.document_version_id for p in points} == {version_id}
    assert len({p.tenant_id for p in points}) == 1


async def test_vector_store_down_is_503_and_uploading_again_retries(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore
) -> None:
    key = await new_key(session_factory)
    store.unavailable = True
    failed = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))

    assert failed.status_code == 503
    assert failed.json()["code"] == "VECTOR_STORE_UNAVAILABLE"
    assert "upload it again" in failed.json()["detail"]

    # VD6: the failed version is FAILED, so the same file is not a "duplicate".
    store.unavailable = False
    retried = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))
    assert retried.status_code == 201
    assert retried.json()["document"]["version"]["status"] == "ACTIVE"


async def test_the_same_file_again_is_200_with_the_same_document(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    first = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))
    second = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))

    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["outcome"] == "duplicate"
    assert second.json()["document"]["id"] == first.json()["document"]["id"]


async def test_uploading_a_cancelled_file_again_does_not_bring_it_back(
    client: AsyncClient, session_factory: Factory, store: InMemoryVectorStore
) -> None:
    """CG spec test 3: the uploader is told the document is cancelled."""
    key = await new_key(session_factory)
    first = await client.post("/v1/documents", content=multipart(BODY), headers=headers(key))
    assert first.json()["document"]["status"] == "ACTIVE"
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


async def test_two_identical_uploads_at_once_give_one_document(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    responses = await asyncio.gather(
        client.post("/v1/documents", content=multipart(BODY), headers=headers(key)),
        client.post("/v1/documents", content=multipart(BODY), headers=headers(key)),
    )
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json()["document"]["id"] == responses[1].json()["document"]["id"]
    assert await documents(session_factory) == 1


async def test_a_file_of_exactly_the_limit_is_accepted(
    client: AsyncClient, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    exact = (BODY * 100)[:LIMIT]
    response = await client.post("/v1/documents", content=multipart(exact), headers=headers(key))
    assert response.status_code == 201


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


async def test_a_poison_pdf_is_422_and_stores_nothing(
    client: AsyncClient, session_factory: Factory, settings: Settings, s3: "S3Client"
) -> None:
    key = await new_key(session_factory)
    fake = b"%PDF-1.7\n<html><script>alert(1)</script></html>\n"
    response = await client.post(
        "/v1/documents", content=multipart(fake, "invoice.pdf"), headers=headers(key)
    )
    assert response.status_code == 422
    assert response.json()["code"] == "CORRUPT_DOCUMENT"
    assert await documents(session_factory) == 0
    assert s3.list_objects_v2(Bucket=settings.s3_bucket).get("KeyCount", 0) == 0


async def test_a_pdf_without_text_is_422(
    client: AsyncClient, session_factory: Factory, tmp_path: "Path"
) -> None:
    key = await new_key(session_factory)
    blank = build_pdf(tmp_path / "scan.pdf", [[""], [""]]).read_bytes()
    response = await client.post(
        "/v1/documents", content=multipart(blank, "scan.pdf"), headers=headers(key)
    )
    assert response.status_code == 422
    assert response.json()["code"] == "NO_TEXT_LAYER"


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
    settings: Settings, s3: "S3Client", store: InMemoryVectorStore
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
    use_fakes(app, store, settings)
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
        assert (await upload).status_code == 201


async def test_a_parse_in_progress_does_not_hold_a_connection(
    one_connection_app: Any, session_factory: Factory
) -> None:
    key = await new_key(session_factory)
    parsing, resume = asyncio.Event(), asyncio.Event()
    real = one_connection_app.state.extractor

    class GatedExtractor:
        async def extract(self, path: "Path", mime_type: str) -> Any:
            parsing.set()
            await resume.wait()  # a long parse
            return await real.extract(path, mime_type)

    one_connection_app.state.extractor = GatedExtractor()
    transport = ASGITransport(app=one_connection_app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        upload = asyncio.create_task(
            client.post("/v1/documents", content=multipart(BODY), headers=headers(key))
        )
        await asyncio.wait_for(parsing.wait(), 5)
        try:
            me = await client.get("/v1/me", headers={"Authorization": f"ApiKey {key}"})
        finally:
            resume.set()

        assert me.status_code == 200
        assert (await upload).status_code == 201
