"""H2 S2: the two work stages, without Celery (docs/specs/h2-background-workers.md §4).

Test numbers are the spec's. Postgres and object storage are real. The sweeper
comes in S5, so ``put_back_in_line`` plays its part here.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    IngestionJob,
    IngestionJobEvent,
)
from app.ingestion.chunk_store import save_chunks
from app.ingestion.embedding.fake import FakeEmbeddingProvider
from app.ingestion.embedding.models import ProviderError
from app.ingestion.extraction import ExtractedDocument, ExtractionError, PageText
from app.ingestion.ingest import Extractor
from app.ingestion.job_runner import EMBED, EXTRACT, Stage, StageResult, record_failure
from app.ingestion.jobs import JobError, transition_job
from app.ingestion.stages import EmbedDeps, ExtractDeps, run_embed, run_extract
from app.ingestion.state import JobStatus
from app.storage.s3 import create_s3_client
from app.vectorstore import VectorPoint
from app.vectorstore.fake import InMemoryVectorStore
from tests.integration.factories import (
    WordCounter,
    make_document,
    make_job,
    make_tenant,
    make_version,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
R = StageResult
DIMS = 8
TEXT = " ".join(f"word{n}" for n in range(60))  # several chunks of 20 "tokens"


class FakeExtractor:
    """Returns fixed pages. ``script`` holds errors to raise first, one per call."""

    def __init__(
        self,
        *script: Exception,
        before: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self.calls = 0
        self._script = list(script)
        self._before = before

    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument:
        self.calls += 1
        assert await asyncio.to_thread(path.read_bytes) == TEXT.encode()  # the stored file
        if self._before is not None:
            await self._before()
        if self._script:
            raise self._script.pop(0)
        return ExtractedDocument(pages=[PageText(1, TEXT)])


@dataclass(kw_only=True)
class Worker(ExtractDeps, EmbedDeps):
    """Can do both stages, so a test can pick either."""


@dataclass
class Bench:
    """One tenant with files in line, and the parts a worker needs."""

    factory: Factory
    s3: "S3Client"
    settings: Settings
    store: InMemoryVectorStore = field(default_factory=InMemoryVectorStore)
    provider: FakeEmbeddingProvider = field(default_factory=lambda: FakeEmbeddingProvider(DIMS))

    def worker(self, extractor: Extractor | None = None, **settings: object) -> Worker:
        return Worker(
            sessions=self.factory,
            s3=self.s3,
            settings=self.settings.model_copy(update=settings),
            extractor=extractor or FakeExtractor(),
            counter=WordCounter(),
            store=self.store,
            provider=self.provider,
            worker_id=f"w-{uuid.uuid4().hex[:6]}",
        )

    async def submit(self, *, stored: bool = True) -> uuid.UUID:
        """What the upload will do (S4): a saved file, its rows, and a job in line."""
        async with self.factory.begin() as session:
            tenant = await make_tenant(session)
            document = await make_document(session, tenant.id)
            version = await make_version(session, tenant.id, document.id, status="PROCESSING")
            job = await make_job(session, tenant.id, version.id, status="QUEUED")
            key = version.storage_key
        if stored:
            await asyncio.to_thread(
                self.s3.put_object, Bucket=self.settings.s3_bucket, Key=key, Body=TEXT.encode()
            )
        return job.id

    async def job(self, job_id: uuid.UUID) -> IngestionJob:
        async with self.factory() as session:
            return await session.get_one(IngestionJob, job_id)

    async def version(self, job_id: uuid.UUID) -> DocumentVersion:
        job = await self.job(job_id)
        async with self.factory() as session:
            return await session.get_one(DocumentVersion, job.document_version_id)

    async def chunk_count(self, job_id: uuid.UUID) -> int:
        job = await self.job(job_id)
        async with self.factory() as session:
            count = await session.scalar(
                select(func.count()).where(
                    DocumentChunk.document_version_id == job.document_version_id
                )
            )
        return count or 0

    async def set(self, job_id: uuid.UUID, **values: object) -> None:
        async with self.factory.begin() as session:
            await session.execute(
                update(IngestionJob).where(IngestionJob.id == job_id).values(**values)
            )

    async def put_back_in_line(self, job_id: uuid.UUID) -> None:
        job = await self.job(job_id)
        target = JobStatus.CHUNKED if job.checkpoint == "embed" else JobStatus.QUEUED
        async with self.factory.begin() as session:
            assert await transition_job(
                session, job_id, expected=JobStatus.RETRY_PENDING, target=target
            )

    async def give_up_on_worker(self, job_id: uuid.UUID, stage: Stage) -> None:
        """The lease ran out: the sweeper takes the job away and puts it back."""
        job = await self.job(job_id)
        async with self.factory.begin() as session:
            result = await record_failure(
                session,
                job_id,
                stage=stage,
                attempt=job.attempt,
                error=JobError("WORKER_LOST", "The worker stopped."),
                policy=self.settings.jobs.retry,
                worker_id="sweeper",
            )
        assert result is R.RETRY
        await self.put_back_in_line(job_id)


@pytest.fixture
def bench(session_factory: Factory, s3: "S3Client", settings: Settings) -> Bench:
    small = settings.model_copy(
        update={
            "embedding_dimensions": DIMS,
            "embedding_max_attempts": 1,  # the job's retries are tested here, not the batcher's
        }
    )
    return Bench(session_factory, s3, small)


# ---------------------------------------------------------------- the normal way


async def test_a_file_goes_through_both_stages(bench: Bench) -> None:
    job_id = await bench.submit()
    await bench.set(job_id, queued_at=func.now())

    assert await run_extract(bench.worker(), job_id) is R.DONE
    job = await bench.job(job_id)
    assert (job.status, job.lease_owner) == ("CHUNKED", None)
    assert job.queued_at is None  # no message for the embed stage yet
    assert (await bench.version(job_id)).status == "PROCESSING"  # not searchable yet
    assert bench.store.points == {}

    assert await run_embed(bench.worker(), job_id) is R.DONE
    job, version = await bench.job(job_id), await bench.version(job_id)
    assert (job.status, job.failed_tries, job.error_code) == ("COMPLETED", 0, None)
    assert (version.status, version.page_count) == ("ACTIVE", 1)
    chunks = await bench.chunk_count(job_id)
    assert chunks > 1 and len(bench.store.points) == chunks
    async with bench.factory() as session:
        document = await session.get_one(Document, version.document_id)
        assert document.current_version_id == version.id
        workers = await session.scalars(
            select(IngestionJobEvent.worker_id).where(IngestionJobEvent.job_id == job_id)
        )
        assert None not in set(workers)  # the audit trail says who did each step


# ---------------------------------------------------------------- one worker per job


async def test_8_the_same_message_twice_at_once_is_worked_on_once(bench: Bench) -> None:
    job_id = await bench.submit()
    extractor = FakeExtractor()
    results = await asyncio.gather(
        *(run_extract(bench.worker(extractor), job_id) for _ in range(3))
    )
    assert sorted(results) == sorted([R.DONE, R.SKIPPED, R.SKIPPED])
    assert extractor.calls == 1

    results = await asyncio.gather(*(run_embed(bench.worker(), job_id) for _ in range(3)))
    assert sorted(results) == sorted([R.DONE, R.SKIPPED, R.SKIPPED])
    assert len(bench.provider.calls) == 1
    assert len(bench.store.points) == await bench.chunk_count(job_id)


async def test_a_late_message_for_a_finished_or_unknown_job_does_nothing(bench: Bench) -> None:
    job_id = await bench.submit()
    await run_extract(bench.worker(), job_id)
    await run_embed(bench.worker(), job_id)
    assert await run_extract(bench.worker(), job_id) is R.SKIPPED
    assert await run_embed(bench.worker(), job_id) is R.SKIPPED
    assert await run_extract(bench.worker(), uuid.uuid4()) is R.SKIPPED
    assert (await bench.job(job_id)).status == "COMPLETED"


# ---------------------------------------------------------------- workers that die or sleep


async def test_10_an_embed_worker_killed_before_searchable(bench: Bench) -> None:
    """Its vectors are written, the last step isn't. The file isn't read again."""
    job_id = await bench.submit()
    extractor = FakeExtractor()
    await run_extract(bench.worker(extractor), job_id)

    written = asyncio.Event()

    class DiesAfterWriting(InMemoryVectorStore):
        async def upsert(self, points: Sequence[VectorPoint]) -> None:
            await bench.store.upsert(points)
            written.set()
            await asyncio.Event().wait()

    dying = bench.worker()
    dying.store = DiesAfterWriting()
    task = asyncio.create_task(run_embed(dying, job_id))
    await asyncio.wait_for(written.wait(), 10)
    task.cancel()  # like a killed process: nothing is written about the failure
    with pytest.raises(asyncio.CancelledError):
        await task
    job = await bench.job(job_id)
    assert (job.status, job.failed_tries) == ("INDEXING", 0)
    assert (await bench.version(job_id)).status == "PROCESSING"  # still hidden

    await bench.give_up_on_worker(job_id, EMBED)
    assert await run_embed(bench.worker(extractor), job_id) is R.DONE
    assert extractor.calls == 1
    assert len(bench.store.points) == await bench.chunk_count(job_id)
    assert (await bench.job(job_id)).failed_tries == 1


async def test_11_a_worker_that_slept_past_its_lease_is_refused(bench: Bench) -> None:
    job_id = await bench.submit()
    asleep, wake_up = asyncio.Event(), asyncio.Event()

    async def sleep() -> None:
        asleep.set()
        await wake_up.wait()

    slow = asyncio.create_task(run_extract(bench.worker(FakeExtractor(before=sleep)), job_id))
    await asyncio.wait_for(asleep.wait(), 10)
    await bench.give_up_on_worker(job_id, EXTRACT)
    assert await run_extract(bench.worker(), job_id) is R.DONE
    after_takeover = await bench.job(job_id)

    wake_up.set()
    assert await slow is R.LOST
    job = await bench.job(job_id)
    assert (job.status, job.attempt, job.failed_tries) == ("CHUNKED", 2, 1)
    assert job.updated_at == after_takeover.updated_at  # it wrote nothing at all


async def test_11b_a_sleeper_cannot_report_a_failure_either(bench: Bench) -> None:
    job_id = await bench.submit()
    asleep, wake_up = asyncio.Event(), asyncio.Event()

    async def sleep() -> None:
        asleep.set()
        await wake_up.wait()

    broken = FakeExtractor(ExtractionError("NO_TEXT_LAYER", "No text."), before=sleep)
    slow = asyncio.create_task(run_extract(bench.worker(broken), job_id))
    await asyncio.wait_for(asleep.wait(), 10)
    await bench.give_up_on_worker(job_id, EXTRACT)
    assert await run_extract(bench.worker(), job_id) is R.DONE

    wake_up.set()
    assert await slow is R.LOST
    assert (await bench.job(job_id)).status == "CHUNKED"
    assert (await bench.version(job_id)).status == "PROCESSING"


@pytest.mark.parametrize("failure", [None, ExtractionError("NO_TEXT_LAYER", "No text.")])
async def test_11d_two_readers_at_the_same_step(bench: Bench, failure: Exception | None) -> None:
    """The status can't tell them apart here. Only the attempt number can."""
    job_id = await bench.submit()

    def sleeper(*script: Exception) -> tuple[Worker, asyncio.Event, asyncio.Event]:
        asleep, wake_up = asyncio.Event(), asyncio.Event()

        async def sleep() -> None:
            asleep.set()
            await wake_up.wait()

        return bench.worker(FakeExtractor(*script, before=sleep)), asleep, wake_up

    old, old_asleep, wake_old = sleeper(*([failure] if failure else []))
    new, new_asleep, wake_new = sleeper()
    old_task = asyncio.create_task(run_extract(old, job_id))
    await asyncio.wait_for(old_asleep.wait(), 5)
    await bench.give_up_on_worker(job_id, EXTRACT)
    new_task = asyncio.create_task(run_extract(new, job_id))
    await asyncio.wait_for(new_asleep.wait(), 5)

    wake_old.set()
    assert await old_task is R.LOST
    job = await bench.job(job_id)
    assert (job.status, job.lease_owner) == ("EXTRACTING", new.worker_id)

    wake_new.set()
    assert await new_task is R.DONE


async def test_11c_a_sleeping_embed_worker_cannot_make_the_file_searchable(bench: Bench) -> None:
    """Both workers are at the same step; only the attempt number tells them apart."""
    job_id = await bench.submit()
    await run_extract(bench.worker(), job_id)

    class Sleeps(InMemoryVectorStore):
        def __init__(self) -> None:
            super().__init__()
            self.asleep, self.wake_up = asyncio.Event(), asyncio.Event()

        async def upsert(self, points: Sequence[VectorPoint]) -> None:
            self.asleep.set()
            await self.wake_up.wait()

    old, new = bench.worker(), bench.worker()
    old.store, new.store = first, second = Sleeps(), Sleeps()
    old_task = asyncio.create_task(run_embed(old, job_id))
    await asyncio.wait_for(first.asleep.wait(), 10)
    await bench.give_up_on_worker(job_id, EMBED)
    new_task = asyncio.create_task(run_embed(new, job_id))
    await asyncio.wait_for(second.asleep.wait(), 10)

    first.wake_up.set()
    assert await old_task is R.LOST
    assert (await bench.job(job_id)).status == "INDEXING"
    assert (await bench.version(job_id)).status == "PROCESSING"

    second.wake_up.set()
    assert await new_task is R.DONE
    assert (await bench.version(job_id)).status == "ACTIVE"


async def test_a_heartbeat_that_finds_the_job_gone_stops_the_work(bench: Bench) -> None:
    job_id = await bench.submit()
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    worker = bench.worker(FakeExtractor(before=forever), job_heartbeat_seconds=0.1)
    slow = asyncio.create_task(run_extract(worker, job_id))
    await asyncio.wait_for(started.wait(), 10)
    await bench.give_up_on_worker(job_id, EXTRACT)
    assert await asyncio.wait_for(slow, 10) is R.LOST


async def test_12_a_living_worker_keeps_its_job_longer_than_the_lease(bench: Bench) -> None:
    job_id = await bench.submit()
    expired: list[bool] = []

    async def longer_than_the_lease() -> None:
        for _ in range(15):  # 1.5 s with a lease of 0.6 s
            await asyncio.sleep(0.1)
            async with bench.factory() as session:
                expired.append(
                    await session.scalar(
                        select(IngestionJob.lease_expires_at < func.clock_timestamp()).where(
                            IngestionJob.id == job_id
                        )
                    )
                    or False
                )

    worker = bench.worker(
        FakeExtractor(before=longer_than_the_lease),
        job_lease_seconds=0.6,
        job_heartbeat_seconds=0.1,
    )
    assert await run_extract(worker, job_id) is R.DONE
    assert len(expired) == 15 and not any(expired)


async def test_a_stage_that_hangs_is_stopped(bench: Bench) -> None:
    """Rule 11: a hung worker would otherwise renew its lease forever."""
    job_id = await bench.submit()
    worker = bench.worker(
        FakeExtractor(before=lambda: asyncio.Event().wait()), job_stage_limit_seconds=0.3
    )
    assert await asyncio.wait_for(run_extract(worker, job_id), 5) is R.RETRY
    job = await bench.job(job_id)
    assert (job.error_code, job.failed_tries) == ("STAGE_TIMEOUT", 1)


# ---------------------------------------------------------------- failures


async def test_2_a_file_without_text_fails_at_once(bench: Bench) -> None:
    job_id = await bench.submit()
    extractor = FakeExtractor(ExtractionError("NO_TEXT_LAYER", "The PDF has no text."))
    assert await run_extract(bench.worker(extractor), job_id) is R.FAILED
    job = await bench.job(job_id)
    assert (job.status, job.error_code, job.error_message) == (
        "FAILED",
        "NO_TEXT_LAYER",
        "The PDF has no text.",
    )
    assert extractor.calls == 1
    # FAILED frees the checksum, so the file may be uploaded again (rule 4).
    assert (await bench.version(job_id)).status == "FAILED"


async def test_14_a_file_that_crashes_the_reader_every_time(bench: Bench) -> None:
    bad, good = await bench.submit(), await bench.submit()
    crash = ExtractionError("EXTRACTION_FAILED", "The document could not be read.")
    worker = bench.worker(FakeExtractor(crash, crash, crash))

    assert await run_extract(worker, bad) is R.RETRY
    await bench.put_back_in_line(bad)
    assert await run_extract(worker, bad) is R.RETRY
    await bench.put_back_in_line(bad)
    assert await run_extract(worker, bad) is R.DEAD_LETTER

    job = await bench.job(bad)
    assert (job.status, job.failed_tries, job.lease_owner) == ("DEAD_LETTER", 3, None)
    # Not FAILED: uploading it again must find this job, not start a new one (rule 4).
    assert (await bench.version(bad)).status == "PROCESSING"
    assert await run_extract(worker, good) is R.DONE


async def test_15_an_outage_uses_no_try(bench: Bench) -> None:
    job_id = await bench.submit()
    extractor = FakeExtractor()
    await run_extract(bench.worker(extractor), job_id)
    down = ProviderError("down", retryable=True, status=503)
    bench.provider = FakeEmbeddingProvider(DIMS, outcomes=[down] * 5)

    for _ in range(5):
        assert await run_embed(bench.worker(), job_id) is R.RETRY
        job = await bench.job(job_id)
        assert (job.checkpoint, job.failed_tries) == ("embed", 0)
        assert job.outage_since is not None and job.next_retry_at is not None
        # Not FAILED, as index_version would do: that would free the checksum.
        assert (await bench.version(job_id)).status == "PROCESSING"
        await bench.put_back_in_line(job_id)

    assert await run_embed(bench.worker(), job_id) is R.DONE
    job = await bench.job(job_id)
    assert (job.status, job.failed_tries, job.attempt) == ("COMPLETED", 0, 7)
    assert job.outage_since is None
    assert (job.error_code, job.error_message) == (None, None)  # a done job shows no old error
    assert extractor.calls == 1


async def test_16_an_outage_of_six_hours_dead_letters(bench: Bench) -> None:
    job_id = await bench.submit()
    await run_extract(bench.worker(), job_id)
    bench.store.unavailable = True
    assert await run_embed(bench.worker(), job_id) is R.RETRY
    began = (await bench.job(job_id)).outage_since
    assert began is not None

    await bench.set(job_id, outage_since=began - timedelta(hours=6))
    await bench.put_back_in_line(job_id)
    assert await run_embed(bench.worker(), job_id) is R.DEAD_LETTER
    job = await bench.job(job_id)
    assert (job.status, job.error_code) == ("DEAD_LETTER", "VECTOR_STORE_UNAVAILABLE")


async def test_a_finished_stage_ends_the_outage(bench: Bench) -> None:
    """Six hours without progress, not six hours in all."""
    job_id = await bench.submit()
    began = (await bench.job(job_id)).created_at - timedelta(hours=5)
    await bench.set(job_id, outage_since=began)
    assert await run_extract(bench.worker(), job_id) is R.DONE
    assert (await bench.job(job_id)).outage_since is None


async def test_storage_that_is_down_is_an_outage(bench: Bench) -> None:
    job_id = await bench.submit()
    worker = bench.worker()
    worker.s3 = create_s3_client(
        bench.settings.model_copy(update={"s3_endpoint_url": "http://127.0.0.1:9"})
    )
    assert await run_extract(worker, job_id) is R.RETRY
    job = await bench.job(job_id)
    assert (job.error_code, job.failed_tries) == ("STORAGE_UNAVAILABLE", 0)


async def test_a_stored_file_that_is_missing_needs_a_person(bench: Bench) -> None:
    job_id = await bench.submit(stored=False)
    assert await run_extract(bench.worker(), job_id) is R.DEAD_LETTER
    assert (await bench.job(job_id)).error_code == "STORED_FILE_MISSING"


async def test_a_refused_key_needs_a_person(bench: Bench) -> None:
    job_id = await bench.submit()
    await run_extract(bench.worker(), job_id)
    refused = ProviderError("bad key", retryable=False, status=401)
    bench.provider = FakeEmbeddingProvider(DIMS, outcomes=[refused])
    assert await run_embed(bench.worker(), job_id) is R.DEAD_LETTER
    job = await bench.job(job_id)
    assert (job.error_code, job.failed_tries) == ("EMBEDDING_REJECTED", 0)


async def test_a_surprise_uses_a_try_and_hides_its_details(bench: Bench) -> None:
    job_id = await bench.submit()
    surprise = RuntimeError("password=hunter2 in /srv/secret")
    assert await run_extract(bench.worker(FakeExtractor(surprise)), job_id) is R.RETRY
    job = await bench.job(job_id)
    assert (job.error_code, job.failed_tries) == ("UNEXPECTED_ERROR", 1)
    assert "hunter2" not in (job.error_message or "")


# ---------------------------------------------------------------- saved together


async def test_passages_and_progress_are_saved_together(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule 10: if saving the passages fails, the job isn't CHUNKED, and the reverse."""
    save = save_chunks

    async def save_then_fail(*args: object, **kwargs: object) -> int:
        await save(*args, **kwargs)  # type: ignore[arg-type]
        raise RuntimeError("the database went away")

    job_id = await bench.submit()
    monkeypatch.setattr("app.ingestion.stages.save_chunks", save_then_fail)
    assert await run_extract(bench.worker(), job_id) is R.RETRY
    assert await bench.chunk_count(job_id) == 0


async def test_a_document_deleted_meanwhile_is_not_made_searchable(bench: Bench) -> None:
    job_id = await bench.submit()
    await run_extract(bench.worker(), job_id)
    version = await bench.version(job_id)
    async with bench.factory.begin() as session:
        await session.execute(
            update(Document).where(Document.id == version.document_id).values(status="DELETING")
        )
    assert await run_embed(bench.worker(), job_id) is R.CANCELLED
    assert (await bench.job(job_id)).status == "CANCELLED"
    assert (await bench.version(job_id)).status != "ACTIVE"
    assert bench.store.points == {}
