"""Connects Celery's threads with our async code.

Celery runs each task as a normal function in one of its threads. Our stages
are async and share one database engine, and an async engine belongs to one
event loop. So a worker process has a single loop in a thread of its own, and
each task hands its stage to that loop and waits:

    Celery thread 1 ─┐
    Celery thread 2 ─┼─ run_coroutine_threadsafe ─→ one event loop: all stages, heartbeats
    Celery thread 3 ─┘

The number of Celery threads is the number of jobs at once. Slow work stays off
the loop: a PDF is read in a child process, passages are cut in a thread.
"""

import asyncio
import os
import signal
import socket
import threading
import uuid
from collections.abc import Coroutine
from typing import Any

import structlog
from celery import Celery, signals

from app.core.config import Settings
from app.core.logging import warn_about_fake_parts
from app.db.session import create_engine, create_sessionmaker
from app.ingestion.chunking import TiktokenCounter
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.extraction.isolated import ExtractionLimits, IsolatedExtractor
from app.ingestion.job_queue import put_in_line
from app.ingestion.job_runner import EMBED, EXTRACT, Sessions, Stage, StageResult
from app.ingestion.stages import EmbedDeps, ExtractDeps, run_embed, run_extract
from app.ingestion.sweeper import sweep_forever
from app.storage.s3 import create_s3_client
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from app.worker.celery_app import CeleryJobQueue, create_celery, queue_name, task_name

log = structlog.get_logger(__name__)


class LoopThread:
    """One event loop in a background thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="jobs", daemon=True)
        self._thread.start()

    def run[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Called from another thread: run ``work`` on the loop and wait for it."""
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)


def _keep_our_logging(**_: object) -> None:
    """Celery sets up its own logging unless something listens to this signal."""


def run_worker(stage: Stage, settings: Settings) -> int:
    """Work until SIGTERM, then finish the running jobs. Returns the exit code.

    A job cut off by a hard stop is safe: its lease runs out and it is tried again.
    """
    celery = create_celery(settings)
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    worker_id = f"{stage.name}-{socket.gethostname()}-{os.getpid()}"
    loop = LoopThread()
    try:
        if stage is EXTRACT:
            jobs_at_once = settings.max_concurrent_extractions
            _register_extract(celery, settings, sessions, worker_id, loop)
        else:
            jobs_at_once = settings.max_concurrent_embeddings
            warn_about_fake_parts([p for p in settings.fake_parts if p == "fake_embeddings"])
            _register_embed(celery, settings, sessions, worker_id, loop)

        signals.setup_logging.connect(_keep_our_logging, weak=False)
        worker = celery.Worker(
            hostname=f"{worker_id}@{socket.gethostname()}",
            queues=[queue_name(settings, stage)],
            pool="threads",  # ADR-0002, Amendment 1: prefork can't start our PDF reader
            concurrency=jobs_at_once,
            loglevel=settings.log_level,
            quiet=True,
            # Workers don't need to know about each other: Postgres coordinates them.
            without_gossip=True,
            without_mingle=True,
            without_heartbeat=True,
        )
        log.info("worker.started", stage=stage.name, worker_id=worker_id, jobs=jobs_at_once)
        worker.start()  # returns after SIGTERM, once the running jobs have ended
        log.info("worker.stopped", stage=stage.name, worker_id=worker_id)
        return int(worker.exitcode or 0)
    finally:
        loop.run(engine.dispose())
        loop.close()


def _register_extract(
    celery: Celery, settings: Settings, sessions: Sessions, worker_id: str, loop: LoopThread
) -> None:
    deps = ExtractDeps(
        sessions=sessions,
        settings=settings,
        worker_id=worker_id,
        s3=create_s3_client(settings),
        extractor=IsolatedExtractor(
            ExtractionLimits(
                timeout_seconds=settings.extraction_timeout_seconds,
                memory_bytes=settings.extraction_memory_mb * 1024 * 1024,
            ),
            max_concurrent=settings.max_concurrent_extractions,
        ),
        counter=TiktokenCounter(settings.tokenizer_encoding),
    )
    queue = CeleryJobQueue(celery, settings)

    async def extract(job_id: uuid.UUID) -> None:
        if await run_extract(deps, job_id) is StageResult.DONE:
            # The passages are saved. If this message can't be sent, the sweeper sends it.
            await put_in_line(sessions, queue, job_id)

    @celery.task(name=task_name(EXTRACT))  # type: ignore[untyped-decorator]
    def extract_task(job_id: str) -> None:
        loop.run(extract(uuid.UUID(job_id)))


def _register_embed(
    celery: Celery, settings: Settings, sessions: Sessions, worker_id: str, loop: LoopThread
) -> None:
    deps = EmbedDeps(
        sessions=sessions,
        settings=settings,
        worker_id=worker_id,
        store=QdrantVectorStore(create_client(settings), settings.vector_store),
        provider=create_embedding_provider(settings),
    )

    @celery.task(name=task_name(EMBED))  # type: ignore[untyped-decorator]
    def embed_task(job_id: str) -> None:
        loop.run(run_embed(deps, uuid.UUID(job_id)))


def run_sweeper(settings: Settings) -> int:
    """No Celery worker: a plain loop that needs no Redis to run (ADR-0002, Amendment 1)."""

    async def run() -> None:
        stop = asyncio.Event()
        for name in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(name, stop.set)
        engine = create_engine(settings)
        try:
            queue = CeleryJobQueue(create_celery(settings), settings)
            log.info("sweeper.started", interval=settings.job_sweep_interval_seconds)
            await sweep_forever(create_sessionmaker(engine), queue, settings, stop)
            log.info("sweeper.stopped")
        finally:
            await engine.dispose()

    asyncio.run(run())
    return 0
