"""Celery, reduced to what we use: carry a job number to a worker (ADR-0002).

Celery doesn't know a job's state, its retries or its time limit. Those live in
Postgres and in app/ingestion/job_runner.py, so losing Redis loses no work.
"""

import asyncio
import uuid
from urllib.parse import quote

from celery import Celery
from kombu.exceptions import OperationalError
from redis.exceptions import RedisError

from app.core.config import Settings
from app.ingestion.job_queue import QueueUnavailableError
from app.ingestion.job_runner import Stage

# Longer than any stage may take (15 min), so a message isn't delivered a second
# time while its job is still being worked on. If it is, the claim refuses it.
_VISIBILITY_MARGIN_SECONDS = 2700


def queue_name(settings: Settings, stage: Stage) -> str:
    return f"{settings.job_queue_prefix}.{stage.name}"


def task_name(stage: Stage) -> str:
    return f"nexus.{stage.name}"


def _broker_url(settings: Settings) -> str:
    password = settings.redis_password
    login = f":{quote(password.get_secret_value(), safe='')}@" if password else ""
    return f"redis://{login}{settings.redis_host}:{settings.redis_port}/{settings.redis_db}"


def create_celery(settings: Settings) -> Celery:
    """Creating it opens no connection."""
    app = Celery("nexus", broker=_broker_url(settings), set_as_current=False)
    app.conf.update(
        # A message is removed after its task has ended, and one worker thread
        # reserves one message: a crash never takes a pile of messages with it.
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        # Job state is in Postgres (ADR-0004), so there are no Celery results.
        task_ignore_result=True,
        # JSON only: unpickling a message would run whatever code it contains.
        task_serializer="json",
        accept_content=["json"],
        broker_connection_retry_on_startup=True,
        broker_transport_options={
            "visibility_timeout": settings.job_stage_limit_seconds + _VISIBILITY_MARGIN_SECONDS,
            "socket_connect_timeout": settings.readiness_timeout_seconds,
            "socket_timeout": 5,
            # Sending gives up quickly: an upload is waiting, and the sweeper tries again.
            "max_retries": 0,
        },
        # Nobody controls workers through Redis, so nobody can stop them through it.
        worker_enable_remote_control=False,
        # Logs go through app/core/logging.py.
        worker_hijack_root_logger=False,
        worker_redirect_stdouts=False,
    )
    return app


class CeleryJobQueue:
    """The real ``JobQueue``."""

    def __init__(self, celery: Celery, settings: Settings) -> None:
        self._celery = celery
        self._settings = settings

    async def send(self, stage: Stage, job_id: uuid.UUID) -> None:
        # Celery's client is synchronous; in a thread it can't stall other requests.
        await asyncio.to_thread(self._send, stage, job_id)

    def _send(self, stage: Stage, job_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(
                task_name(stage),
                args=[str(job_id)],
                queue=queue_name(self._settings, stage),
                retry=False,
            )
        except (OperationalError, RedisError, OSError) as error:
            raise QueueUnavailableError(type(error).__name__) from error
