"""H2 S3: handing a job to a worker, and real worker processes (spec rules 2, 7 and 8)."""

import asyncio
import base64
import json
import os
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.redis import create_redis_client
from app.db.models import DocumentChunk, DocumentVersion, IngestionJob
from app.ingestion.job_queue import JobQueue, JobSender, QueueUnavailableError, put_in_line
from app.ingestion.job_runner import EMBED, EXTRACT, Stage
from app.ingestion.jobs import claim_job
from app.ingestion.state import JobStatus
from app.main import create_app
from app.vectorstore.qdrant import create_client
from app.worker.celery_app import CeleryJobQueue, create_celery
from tests.integration.factories import make_job_chain
from tests.integration.test_documents_api import close, headers, new_key, upload
from tests.unit.extraction.pdf_builder import build_pdf

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


class RecordingQueue:
    def __init__(self) -> None:
        self.sent: list[tuple[str, uuid.UUID]] = []

    async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
        self.sent.append((stage.name, job_id))


class BrokenQueue:
    async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
        raise QueueUnavailableError("down")


async def new_job(factory: Factory, status: str, **values: object) -> uuid.UUID:
    async with factory.begin() as session:
        job = await make_job_chain(session, status=status)
        if values:
            await session.execute(
                update(IngestionJob).where(IngestionJob.id == job.id).values(**values)
            )
        return job.id


async def load(factory: Factory, job_id: uuid.UUID) -> IngestionJob:
    async with factory() as session:
        return await session.get_one(IngestionJob, job_id)


# ---------------------------------------------------------------- putting a job in line

PAST = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("status", "values", "after", "stage"),
    [
        ("PENDING", {}, "QUEUED", "extract"),
        ("QUEUED", {"queued_at": PAST}, "QUEUED", "extract"),  # its message was lost
        ("CHUNKED", {}, "CHUNKED", "embed"),
        (
            "RETRY_PENDING",
            {"checkpoint": "extract", "next_retry_at": PAST},
            "QUEUED",
            "extract",
        ),
        ("RETRY_PENDING", {"checkpoint": "embed", "next_retry_at": PAST}, "CHUNKED", "embed"),
    ],
)
async def test_a_waiting_job_gets_a_message_for_its_stage(
    session_factory: Factory, status: str, values: dict[str, object], after: str, stage: str
) -> None:
    job_id = await new_job(session_factory, status, **values)
    queue = RecordingQueue()
    assert await put_in_line(session_factory, queue, job_id)
    assert queue.sent == [(stage, job_id)]
    job = await load(session_factory, job_id)
    assert job.status == after
    assert job.queued_at is not None and job.queued_at > PAST  # when it was last sent


@pytest.mark.parametrize(
    "status", ["EXTRACTING", "INDEXING", "COMPLETED", "FAILED", "DEAD_LETTER", "CANCELLED"]
)
async def test_other_jobs_get_no_message(session_factory: Factory, status: str) -> None:
    job_id = await new_job(session_factory, status)
    queue = RecordingQueue()
    assert not await put_in_line(session_factory, queue, job_id)
    assert queue.sent == []
    assert (await load(session_factory, job_id)).status == status


async def test_a_retry_waits_for_its_time(session_factory: Factory) -> None:
    later = datetime.now(UTC) + timedelta(minutes=5)
    job_id = await new_job(
        session_factory, "RETRY_PENDING", checkpoint="extract", next_retry_at=later
    )
    queue = RecordingQueue()
    assert not await put_in_line(session_factory, queue, job_id)
    assert queue.sent == []


@pytest.mark.parametrize("status", ["PENDING", "CHUNKED"])
async def test_4_if_sending_fails_nothing_has_changed(
    session_factory: Factory, status: str
) -> None:
    """The job doesn't claim to be sent, so the sweeper sees it after 30 seconds."""
    job_id = await new_job(session_factory, status)
    assert not await put_in_line(session_factory, BrokenQueue(), job_id)
    job = await load(session_factory, job_id)
    assert (job.status, job.queued_at) == (status, None)


async def test_a_message_faster_than_the_commit_is_not_wasted(session_factory: Factory) -> None:
    """The worker reads the message before we commit QUEUED. It waits, then takes the job."""
    job_id = await new_job(session_factory, "PENDING")
    claims: list[asyncio.Task[bool]] = []

    class InstantWorker:
        async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
            async def claim() -> bool:
                async with session_factory.begin() as session:
                    claimed = await claim_job(
                        session,
                        job_id,
                        expected=JobStatus.QUEUED,
                        target=JobStatus.EXTRACTING,
                        worker_id="fast",
                        lease_seconds=60,
                    )
                    return claimed is not None

            claims.append(asyncio.create_task(claim()))
            await asyncio.sleep(0.3)  # the worker is already asking for the job

    assert await put_in_line(session_factory, InstantWorker(), job_id)
    assert await asyncio.wait_for(claims[0], 5) is True
    assert (await load(session_factory, job_id)).status == "EXTRACTING"


async def test_a_sender_gives_its_place_back(session_factory: Factory) -> None:
    """Also after a failure. Otherwise the API would stop sending after two uploads."""
    queue = RecordingQueue()
    for broken in (True, False):
        job_id = await new_job(session_factory, "PENDING")
        sender = JobSender(session_factory, BrokenQueue() if broken else queue, at_once=1)
        first = await sender.send(job_id)
        second = await sender.send(job_id)  # the same sender, so the same single place
        assert (first, second) == (not broken, not broken)
    assert len(queue.sent) == 2


# ---------------------------------------------------------------- real Redis


@pytest.fixture
async def queue_settings(settings: Settings) -> AsyncIterator[Settings]:
    """Queues of this test's own, in a Redis database no app uses."""
    own = settings.model_copy(
        update={"job_queue_prefix": f"t-{uuid.uuid4().hex[:8]}", "redis_db": 15}
    )
    yield own
    redis = create_redis_client(own)
    keys = [key async for key in redis.scan_iter(f"*{own.job_queue_prefix}*")]
    if keys:
        await redis.delete(*keys)
    await redis.aclose()


async def test_the_message_holds_only_the_job_number(queue_settings: Settings) -> None:
    job_id = uuid.uuid4()
    queue: JobQueue = CeleryJobQueue(create_celery(queue_settings), queue_settings)
    await queue.send(EMBED, job_id)

    redis = create_redis_client(queue_settings)
    raw = await redis.lrange(f"{queue_settings.job_queue_prefix}.embed", 0, -1)
    await redis.aclose()
    assert len(raw) == 1
    args, kwargs, _ = json.loads(base64.b64decode(json.loads(raw[0])["body"]))
    assert (args, kwargs) == ([str(job_id)], {})


async def test_redis_down_is_noticed_quickly(queue_settings: Settings) -> None:
    """An upload waits for this answer, so it must not hang (rule 2)."""
    down = queue_settings.model_copy(update={"redis_port": 9})
    queue = CeleryJobQueue(create_celery(down), down)
    started = time.monotonic()
    with pytest.raises(QueueUnavailableError):
        await queue.send(EXTRACT, uuid.uuid4())
    assert time.monotonic() - started < 5


# ---------------------------------------------------------------- real worker processes


def worker_env(settings: Settings) -> dict[str, str]:
    """This test's settings as environment variables, as a container gets them."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("NEXUS_")}
    for name, value in settings.model_dump(exclude_none=True).items():
        plain = value.get_secret_value() if isinstance(value, SecretStr) else value
        env[f"NEXUS_{name.upper()}"] = str(plain)
    return env


async def start(role: str, settings: Settings, log: Path) -> asyncio.subprocess.Process:
    with log.open("wb") as out:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.worker",
            role,
            env=worker_env(settings),
            stdout=out,
            stderr=out,
        )


async def test_1_an_uploaded_pdf_becomes_searchable(
    session_factory: Factory,
    s3: "S3Client",
    queue_settings: Settings,
    vector_settings: Settings,
    tmp_path: Path,
) -> None:
    """The real API, Redis, both workers and Qdrant. Only the vectors are fake."""
    settings = queue_settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
        }
    )
    key = await new_key(session_factory)
    text = "Drain the tank before repair and check the fuel lines for leaks. "
    pdf = build_pdf(tmp_path / "tank.pdf", [[text], [text]]).read_bytes()

    logs = {role: tmp_path / f"{role}.log" for role in ("extract", "embed")}
    processes = {role: await start(role, settings, log) for role, log in logs.items()}

    def output() -> str:
        return "\n".join(f"--- {role}\n{log.read_text()}" for role, log in logs.items())

    app = create_app(settings)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            accepted = await upload(client, key, pdf, "tank.pdf")
            assert accepted.status_code == 202
            deadline = time.monotonic() + 45
            while True:
                url = accepted.headers["location"]
                job = (await client.get(url, headers=headers(key))).json()
                if job["status"] == "COMPLETED":
                    break
                assert time.monotonic() < deadline, f"still {job}\n{output()}"
                await asyncio.sleep(0.2)
        for process in processes.values():
            process.send_signal(signal.SIGTERM)  # what Docker sends to stop a container
        codes = [await asyncio.wait_for(p.wait(), 20) for p in processes.values()]
    finally:
        await close(app)
        for process in processes.values():
            if process.returncode is None:
                process.kill()
                await process.wait()
    assert codes == [0, 0], output()
    # Only the embed worker makes vectors, so only its log says that they are fake.
    warned = {role: "config.fake_parts" in log.read_text() for role, log in logs.items()}
    assert warned == {"extract": False, "embed": True}

    version_id = uuid.UUID(accepted.json()["document"]["version"]["id"])
    async with session_factory() as session:
        assert (await session.get_one(DocumentVersion, version_id)).status == "ACTIVE"
        chunks = await session.scalar(
            select(func.count()).where(DocumentChunk.document_version_id == version_id)
        )
    qdrant = create_client(settings)
    points = await qdrant.count(settings.vector_store.alias, exact=True)
    await qdrant.close()
    assert chunks and points.count == chunks


async def test_an_embed_worker_without_a_key_refuses_to_start(
    queue_settings: Settings, tmp_path: Path
) -> None:
    """Better than starting and dead-lettering every job."""
    settings = queue_settings.model_copy(
        update={"embedding_provider": "openai", "openai_api_key": None}
    )
    log = tmp_path / "embed.log"
    process = await start("embed", settings, log)
    assert await asyncio.wait_for(process.wait(), 30) == 1
    assert "EMBEDDING_NOT_CONFIGURED" in await asyncio.to_thread(log.read_text)
