"""H2 S6: real worker processes that die, and a Redis that forgets (spec tests 9 and 13).

The times are short, so a test takes seconds: 2 s lease, a sweeper round every 0.3 s.
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.redis import create_redis_client
from app.db.models import DocumentChunk, IngestionJob
from app.ingestion.job_runner import EXTRACT
from app.main import create_app
from app.vectorstore.qdrant import create_client
from tests.integration.test_documents_api import close, new_key, upload
from tests.integration.test_job_queue import Factory, load, queue_settings, start
from tests.unit.extraction.pdf_builder import build_pdf

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

__all__ = ["queue_settings"]  # a fixture
pytestmark = pytest.mark.integration

LINE = "Drain the tank before repair and check fuel line {} for leaks, cracks and wear."


@pytest.fixture
def quick(queue_settings: Settings, vector_settings: Settings) -> Settings:
    return queue_settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
            "chunk_size": 500,  # the real size; tests normally cut into tiny passages
            "chunk_overlap": 50,
            "job_lease_seconds": 2.0,
            "job_heartbeat_seconds": 0.5,
            "job_retry_base_seconds": 0.1,
            "job_sweep_interval_seconds": 0.3,
            "job_unsent_after_seconds": 0.5,
            "job_unclaimed_after_seconds": 1.0,
        }
    )


class Programs:
    """The worker programs of one test, as separate processes."""

    def __init__(self, settings: Settings, folder: Path) -> None:
        self._settings = settings
        self._folder = folder
        self.running: list[asyncio.subprocess.Process] = []

    async def start(self, role: str) -> asyncio.subprocess.Process:
        log = self._folder / f"{len(self.running)}-{role}.log"
        self.running.append(await start(role, self._settings, log))
        return self.running[-1]

    def logs(self) -> str:
        return "\n".join(f"--- {p.name}\n{p.read_text()}" for p in self._folder.glob("*.log"))


@asynccontextmanager
async def programs(settings: Settings, folder: Path) -> AsyncIterator[Programs]:
    group = Programs(settings, folder)
    try:
        yield group
    finally:
        for process in group.running:
            if process.returncode is None:
                process.kill()
                await process.wait()


async def until(
    factory: Factory, job_id: uuid.UUID, reached: Callable[[IngestionJob], bool], group: Programs
) -> IngestionJob:
    deadline = time.monotonic() + 40
    while not reached(job := await load(factory, job_id)):
        assert time.monotonic() < deadline, f"still {job.status}\n{group.logs()}"
        await asyncio.sleep(0.02)
    return job


async def upload_all(factory: Factory, settings: Settings, files: list[bytes]) -> list[uuid.UUID]:
    key = await new_key(factory)
    app = create_app(settings)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            answers = [await upload(client, key, f, f"{i}.pdf") for i, f in enumerate(files)]
    finally:
        await close(app)
    assert [a.status_code for a in answers] == [202] * len(files)
    return [uuid.UUID(a.json()["job"]["id"]) for a in answers]


async def test_9_a_killed_workers_job_is_finished_by_another(
    session_factory: Factory, s3: "S3Client", quick: Settings, tmp_path: Path
) -> None:
    pages = [[LINE.format(f"{page}-{line}") for line in range(40)] for page in range(400)]
    pdf = build_pdf(tmp_path / "long.pdf", pages).read_bytes()
    [job_id] = await upload_all(session_factory, quick, [pdf])

    async with programs(quick, tmp_path) as group:
        first = await group.start("extract")
        await until(session_factory, job_id, lambda job: job.status == "EXTRACTING", group)
        first.kill()  # SIGKILL: no goodbye, as when a machine loses power
        await first.wait()
        left = await load(session_factory, job_id)
        assert left.status in EXTRACT.active and left.lease_owner is not None

        for role in ("extract", "embed", "sweep"):
            await group.start(role)
        done = await until(session_factory, job_id, lambda job: job.status == "COMPLETED", group)

    assert done.failed_tries == 1 and done.attempt == left.attempt + 2  # read again, then embedded
    async with session_factory() as session:
        chunks, places = (
            await session.execute(
                select(func.count(), func.count(DocumentChunk.chunk_index.distinct())).where(
                    DocumentChunk.document_version_id == done.document_version_id
                )
            )
        ).one()
    qdrant = create_client(quick)
    points = await qdrant.count(quick.vector_store.alias, exact=True)
    await qdrant.close()
    assert chunks == places == points.count > 0


async def test_13_jobs_survive_a_redis_that_lost_everything(
    session_factory: Factory, s3: "S3Client", quick: Settings, tmp_path: Path
) -> None:
    files = [build_pdf(tmp_path / f"{i}.pdf", [[LINE.format(i)]]).read_bytes() for i in range(5)]
    jobs = await upload_all(session_factory, quick, files)

    redis = create_redis_client(quick)
    line = f"{quick.job_queue_prefix}.extract"
    assert await redis.llen(line) == len(jobs)
    await redis.delete(line)
    await redis.aclose()

    async with programs(quick, tmp_path) as group:
        for role in ("extract", "embed", "sweep"):
            await group.start(role)
        done = [
            await until(session_factory, job_id, lambda job: job.status == "COMPLETED", group)
            for job_id in jobs
        ]
    assert [job.failed_tries for job in done] == [0] * len(jobs)
