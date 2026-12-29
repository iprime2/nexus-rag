"""H2 S5: the sweeper and the dead letter (spec rules 14 and 15; tests 4 and 17)."""

import asyncio
import signal
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main as cli_main
from app.core.config import Settings
from app.core.redis import create_redis_client
from app.db.models import DocumentVersion, Tenant
from app.ingestion.dead_letter import RetryResult, dead_jobs, retry_job
from app.ingestion.job_queue import JobSender, QueueUnavailableError
from app.ingestion.job_runner import Stage, StageResult
from app.ingestion.jobs import renew_lease
from app.ingestion.stages import run_embed, run_extract
from app.ingestion.sweeper import Swept, give_up_on_worker, sweep, sweep_forever
from tests.integration.test_job_queue import (
    BrokenQueue,
    RecordingQueue,
    load,
    new_job,
    queue_settings,  # noqa: F401 - a fixture
    worker_env,
)
from tests.integration.test_worker_stages import Bench, bench  # noqa: F401 - a fixture

if TYPE_CHECKING:
    pass

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
R = StageResult


def patient(settings: Settings) -> Settings:
    """Retries wait for hours, so a random wait near zero can't make a job due at once."""
    return settings.model_copy(update={"job_retry_base_seconds": 1e6, "job_retry_cap_seconds": 1e6})


def ago(**time: float) -> datetime:
    return datetime.now(UTC) - timedelta(**time)


# ---------------------------------------------------------------- jobs nobody is working on


@pytest.mark.parametrize(
    ("status", "values", "stage"),
    [
        # Never sent: Redis was down, or the API died after the commit.
        ("PENDING", {"updated_at": ago(seconds=40)}, "extract"),
        ("CHUNKED", {"updated_at": ago(seconds=40)}, "embed"),
        # Sent, but nobody took it: Redis lost the message.
        ("QUEUED", {"queued_at": ago(minutes=16)}, "extract"),
        ("CHUNKED", {"queued_at": ago(minutes=16)}, "embed"),
        # A retry whose time has come.
        ("RETRY_PENDING", {"checkpoint": "extract", "next_retry_at": ago(seconds=1)}, "extract"),
        ("RETRY_PENDING", {"checkpoint": "embed", "next_retry_at": ago(seconds=1)}, "embed"),
    ],
)
async def test_a_forgotten_job_is_sent(
    session_factory: Factory,
    settings: Settings,
    status: str,
    values: dict[str, object],
    stage: str,
) -> None:
    job_id = await new_job(session_factory, status, **values)
    queue = RecordingQueue()
    assert await sweep(session_factory, queue, settings) == Swept(sent=1)
    assert queue.sent == [(stage, job_id)]
    # The next round leaves it alone.
    assert await sweep(session_factory, queue, settings) == Swept()


@pytest.mark.parametrize(
    ("status", "values"),
    [
        ("PENDING", {}),  # the API is probably sending it right now
        ("CHUNKED", {}),
        ("QUEUED", {"queued_at": ago(minutes=13)}),
        ("RETRY_PENDING", {"checkpoint": "embed", "next_retry_at": ago(minutes=-5)}),
        ("COMPLETED", {"updated_at": ago(days=1)}),
        ("FAILED", {"updated_at": ago(days=1)}),
        ("DEAD_LETTER", {"updated_at": ago(days=1)}),
        ("EXTRACTING", {"lease_expires_at": ago(minutes=-4), "lease_owner": "w"}),
    ],
)
async def test_a_job_that_is_fine_is_left_alone(
    session_factory: Factory, settings: Settings, status: str, values: dict[str, object]
) -> None:
    job_id = await new_job(session_factory, status, **values)
    queue = RecordingQueue()
    assert await sweep(session_factory, queue, settings) == Swept()
    assert queue.sent == []
    assert (await load(session_factory, job_id)).status == status


async def test_a_long_line_is_sent_in_one_round(
    session_factory: Factory, settings: Settings
) -> None:
    """After Redis lost everything, jobs don't wait a minute per batch."""
    jobs = [await new_job(session_factory, "PENDING", updated_at=ago(minutes=2)) for _ in range(5)]
    queue = RecordingQueue()
    assert await sweep(session_factory, queue, settings, batch=2) == Swept(sent=5)
    assert [job_id for _, job_id in queue.sent] == jobs  # oldest first


async def test_redis_down_stops_the_sending_for_this_round(
    session_factory: Factory, settings: Settings
) -> None:
    """Otherwise 500 jobs would each wait for a dead Redis."""
    jobs = [await new_job(session_factory, "PENDING", updated_at=ago(minutes=2)) for _ in range(3)]
    asked = 0

    class CountingBrokenQueue:
        async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
            nonlocal asked
            asked += 1
            raise QueueUnavailableError("down")

    assert await sweep(session_factory, CountingBrokenQueue(), settings) == Swept()
    assert asked == 1
    assert {(await load(session_factory, job_id)).status for job_id in jobs} == {"PENDING"}
    assert await sweep(session_factory, RecordingQueue(), settings) == Swept(sent=3)


async def test_one_strange_job_does_not_stop_the_others(
    session_factory: Factory, settings: Settings
) -> None:
    strange, normal = [
        await new_job(session_factory, "PENDING", updated_at=ago(minutes=2)) for _ in range(2)
    ]

    class PickyQueue(RecordingQueue):
        async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
            if job_id == strange:
                raise RuntimeError("surprise")
            await super().send(stage, job_id)

    queue = PickyQueue()
    assert await sweep(session_factory, queue, settings) == Swept(sent=1)
    assert queue.sent == [("extract", normal)]


# ---------------------------------------------------------------- workers that died


@pytest.mark.parametrize(("status", "checkpoint"), [("CHUNKING", "extract"), ("INDEXING", "embed")])
async def test_a_dead_workers_job_gets_its_next_try(
    session_factory: Factory, settings: Settings, status: str, checkpoint: str
) -> None:
    job_id = await new_job(
        session_factory, status, attempt=1, lease_owner="gone", lease_expires_at=ago(seconds=1)
    )
    assert await sweep(session_factory, RecordingQueue(), patient(settings)) == Swept(given_up=1)
    job = await load(session_factory, job_id)
    assert (job.status, job.checkpoint, job.failed_tries) == ("RETRY_PENDING", checkpoint, 1)
    assert (job.error_code, job.lease_owner) == ("WORKER_LOST", None)


async def test_a_job_that_kills_three_workers_goes_to_the_dead_letter(
    session_factory: Factory, settings: Settings
) -> None:
    job_id = await new_job(
        session_factory,
        "EXTRACTING",
        attempt=3,
        failed_tries=2,
        lease_owner="gone",
        lease_expires_at=ago(seconds=1),
    )
    await sweep(session_factory, RecordingQueue(), settings)
    assert (await load(session_factory, job_id)).status == "DEAD_LETTER"


async def test_a_worker_that_renews_in_the_last_moment_keeps_its_job(
    session_factory: Factory, settings: Settings
) -> None:
    """The sweeper saw an expired lease, but the heartbeat was faster than its lock."""
    job_id = await new_job(
        session_factory, "EXTRACTING", attempt=1, lease_owner="w", lease_expires_at=ago(minutes=-5)
    )
    assert not await give_up_on_worker(session_factory, job_id, settings.jobs.retry)
    job = await load(session_factory, job_id)
    assert (job.status, job.failed_tries) == ("EXTRACTING", 0)


async def test_a_worker_renewing_at_the_same_moment_keeps_its_job(
    session_factory: Factory, settings: Settings
) -> None:
    """The renewal isn't committed yet. The sweeper must wait for it, not decide on old data."""
    job_id = await new_job(
        session_factory, "EXTRACTING", attempt=1, lease_owner="w", lease_expires_at=ago(seconds=1)
    )
    async with session_factory.begin() as heartbeat:
        assert await renew_lease(heartbeat, job_id, attempt=1, worker_id="w", lease_seconds=300)
        sweeping = asyncio.create_task(
            give_up_on_worker(session_factory, job_id, settings.jobs.retry)
        )
        await asyncio.sleep(0.3)
        assert not sweeping.done()
    assert await sweeping is False
    assert (await load(session_factory, job_id)).status == "EXTRACTING"


async def test_two_sweepers_count_one_failure(session_factory: Factory, settings: Settings) -> None:
    job_id = await new_job(
        session_factory, "EMBEDDING", attempt=1, lease_owner="w", lease_expires_at=ago(seconds=1)
    )
    rounds = await asyncio.gather(
        *(sweep(session_factory, RecordingQueue(), settings) for _ in range(2))
    )
    assert sum(swept.given_up for swept in rounds) == 1
    assert (await load(session_factory, job_id)).failed_tries == 1


async def test_after_a_crash_the_sweeper_brings_the_file_home(bench: Bench) -> None:  # noqa: F811
    job_id = await bench.submit()
    queue = RecordingQueue()
    await bench.set(  # a worker took it and died
        job_id,
        status="EXTRACTING",
        attempt=1,
        lease_owner="gone",
        lease_expires_at=ago(seconds=1),
    )
    assert await sweep(bench.factory, queue, patient(bench.settings)) == Swept(given_up=1)
    await bench.set(job_id, next_retry_at=ago(seconds=1))
    assert (await sweep(bench.factory, queue, bench.settings)).sent == 1
    assert queue.sent == [("extract", job_id)]

    assert await run_extract(bench.worker(), job_id) is R.DONE
    assert await run_embed(bench.worker(), job_id) is R.DONE
    job = await bench.job(job_id)
    assert (job.status, job.failed_tries) == ("COMPLETED", 1)


async def test_4_a_file_uploaded_while_redis_was_down_completes(
    bench: Bench,  # noqa: F811
) -> None:
    job_id = await bench.submit()
    await bench.set(job_id, status="PENDING", queued_at=None)
    assert not await JobSender(bench.factory, BrokenQueue()).send(job_id)
    await bench.set(job_id, updated_at=ago(seconds=31))

    assert await sweep(bench.factory, RecordingQueue(), bench.settings) == Swept(sent=1)
    assert await run_extract(bench.worker(), job_id) is R.DONE
    assert await run_embed(bench.worker(), job_id) is R.DONE


# ---------------------------------------------------------------- the program


async def test_the_loop_survives_a_round_that_fails(
    session_factory: Factory, settings: Settings
) -> None:
    """Postgres may be away for a minute. The sweeper must still be there afterwards."""
    job_id = await new_job(session_factory, "PENDING", updated_at=ago(minutes=2))
    queue, stop, calls = RecordingQueue(), asyncio.Event(), 0

    def flaky() -> AsyncSession:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("connection refused")
        return session_factory()

    class FlakySessions:
        def __call__(self) -> AsyncSession:
            return flaky()

        def begin(self) -> object:
            return session_factory.begin()

    fast = settings.model_copy(update={"job_sweep_interval_seconds": 0.05})
    running = asyncio.create_task(
        sweep_forever(FlakySessions(), queue, fast, stop)  # type: ignore[arg-type]
    )
    async with asyncio.timeout(5):
        while not queue.sent:  # noqa: ASYNC110 - a test may poll
            await asyncio.sleep(0.02)
        stop.set()
        await running
    assert queue.sent == [("extract", job_id)]


async def test_the_sweeper_program_sends_and_stops(
    session_factory: Factory,
    queue_settings: Settings,  # noqa: F811
    tmp_path: Path,
) -> None:
    job_id = await new_job(session_factory, "PENDING", updated_at=ago(minutes=2))
    log = tmp_path / "sweep.log"
    with log.open("wb") as out:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.worker",
            "sweep",
            env=worker_env(queue_settings),
            stdout=out,
            stderr=out,
        )
    redis = create_redis_client(queue_settings)
    try:
        async with asyncio.timeout(30):
            while not await redis.llen(f"{queue_settings.job_queue_prefix}.extract"):
                assert process.returncode is None, log.read_text()
                await asyncio.sleep(0.1)
            process.send_signal(signal.SIGTERM)
            assert await process.wait() == 0, log.read_text()
    finally:
        await redis.aclose()
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert (await load(session_factory, job_id)).status == "QUEUED"


# ---------------------------------------------------------------- the dead letter


async def dead(bench: Bench) -> uuid.UUID:  # noqa: F811
    job_id = await bench.submit()
    await bench.set(
        job_id,
        status="DEAD_LETTER",
        attempt=3,
        failed_tries=3,
        error_code="EMBEDDING_REJECTED",
        error_message="The key was refused.",
        outage_since=ago(hours=7),
        completed_at=ago(hours=1),
    )
    return job_id


async def test_17_a_dead_job_gets_three_new_tries(bench: Bench) -> None:  # noqa: F811
    job_id, queue = await dead(bench), RecordingQueue()
    assert await retry_job(bench.factory, queue, job_id) is RetryResult.SENT
    assert queue.sent == [("extract", job_id)]
    job = await bench.job(job_id)
    assert (job.status, job.max_attempts - job.failed_tries, job.outage_since) == (
        "QUEUED",
        3,
        None,
    )
    assert job.completed_at is None  # it isn't finished any more

    assert await run_extract(bench.worker(), job_id) is R.DONE
    assert await run_embed(bench.worker(), job_id) is R.DONE
    assert (await bench.job(job_id)).status == "COMPLETED"


async def test_a_retry_while_redis_is_down_is_sent_by_the_sweeper(
    bench: Bench,  # noqa: F811
) -> None:
    job_id = await dead(bench)
    assert await retry_job(bench.factory, BrokenQueue(), job_id) is RetryResult.WAITING
    await bench.set(job_id, updated_at=ago(seconds=31))  # not after 15 minutes
    assert await sweep(bench.factory, RecordingQueue(), bench.settings) == Swept(sent=1)


async def test_only_dead_jobs_can_be_retried(bench: Bench) -> None:  # noqa: F811
    queue = RecordingQueue()
    running = await bench.submit()
    assert await retry_job(bench.factory, queue, running) is RetryResult.NOT_DEAD
    assert await retry_job(bench.factory, queue, uuid.uuid4()) is RetryResult.NOT_FOUND

    # `ingest` repaired the file: working on it again would only cost money.
    repaired = await dead(bench)
    job = await bench.job(repaired)
    async with bench.factory.begin() as session:
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == job.document_version_id)
            .values(status="ACTIVE")
        )
    assert await retry_job(bench.factory, queue, repaired) is RetryResult.ALREADY_REPAIRED
    assert queue.sent == []
    async with bench.factory() as session:
        assert await dead_jobs(session) == []


async def test_the_commands(
    bench: Bench,  # noqa: F811
    queue_settings: Settings,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = await dead(bench), await dead(bench)
    async with bench.factory() as session:
        tenant = await session.get_one(Tenant, (await bench.job(first)).tenant_id)

    async def cli(*args: str) -> tuple[int, str, str]:
        code = await asyncio.to_thread(cli_main, list(args), queue_settings)
        printed = capsys.readouterr()
        return code, printed.out, printed.err

    code, out, _ = await cli("dead-jobs")
    assert code == 0
    assert str(first) in out and str(second) in out
    assert "EMBEDDING_REJECTED" in out and "The key was refused." in out  # the real reason
    _, out, _ = await cli("dead-jobs", "--tenant", tenant.slug)
    assert str(first) in out and str(second) not in out
    assert (await cli("dead-jobs", "--tenant", "nobody"))[0] == 1

    code, out, err = await cli("retry-job", str(first), str(uuid.uuid4()))
    assert code == 1  # one of the two didn't work
    assert f"{first}: sent" in out
    assert "no such job" in err
    assert (await cli("retry-job", str(second)))[0] == 0
    _, out, _ = await cli("dead-jobs")
    assert "no dead jobs" in out
