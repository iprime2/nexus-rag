"""H2 S4: an upload becomes a stored file, its rows and one job (spec rules 1, 4 and 6)."""

import asyncio
import hashlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import Document, DocumentVersion, IngestionJob
from app.ingestion.ingest import DocumentBusyError, ingest_file
from app.ingestion.submission import (
    Submission,
    TooManyJobsError,
    submit_upload,
)
from app.ingestion.upload import ReceivedUpload
from app.storage.s3 import StorageError, create_s3_client
from tests.integration.factories import WordCounter, make_tenant

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
CONTENT = b"Torque each fitting to the value in the table, then apply a witness mark. " * 5


def received(tmp_path: Path, content: bytes = CONTENT, name: str = "torque.txt") -> ReceivedUpload:
    path = tmp_path / f"upload-{uuid.uuid4().hex}"
    path.write_bytes(content)
    return ReceivedUpload(
        path=path,
        filename=name,
        claimed_type="text/plain",
        mime_type="text/plain",
        size_bytes=len(content),
        checksum_sha256=hashlib.sha256(content).digest(),
    )


async def submit(
    factory: Factory, s3: "S3Client", settings: Settings, tenant: uuid.UUID, file: ReceivedUpload
) -> Submission:
    async with factory() as session:
        result = await submit_upload(session, s3, settings, tenant_id=tenant, upload=file)
        await session.commit()
        return result


async def count(factory: Factory, model: type[object]) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def set_job(factory: Factory, job_id: uuid.UUID | None, status: str) -> None:
    async with factory.begin() as session:
        await session.execute(
            update(IngestionJob).where(IngestionJob.id == job_id).values(status=status)
        )


async def test_a_new_file_is_stored_and_gets_a_waiting_job(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    result = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))

    assert result.outcome == "accepted"
    async with session_factory() as session:
        document = await session.get_one(Document, result.document_id)
        version = (await session.scalars(select(DocumentVersion))).one()
        job = (await session.scalars(select(IngestionJob))).one()
    assert document.title == "torque"
    assert (version.document_id, version.status) == (document.id, "PROCESSING")
    assert (version.original_filename, version.size_bytes) == ("torque.txt", len(CONTENT))
    assert job.id == result.job_id
    assert (job.document_version_id, job.tenant_id) == (version.id, tenant_id)
    assert (job.status, job.queued_at) == ("PENDING", None)  # sent after the commit
    stored = s3.get_object(Bucket=settings.s3_bucket, Key=version.storage_key)
    assert stored["Body"].read() == CONTENT


@pytest.mark.parametrize("status", ["PENDING", "EXTRACTING", "DEAD_LETTER", "COMPLETED"])
async def test_the_same_file_gets_the_same_ticket(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
    status: str,
) -> None:
    first = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    await set_job(session_factory, first.job_id, status)
    second = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))

    assert second == Submission("duplicate", first.document_id, first.job_id)
    assert await count(session_factory, IngestionJob) == 1


async def test_a_failed_file_may_be_uploaded_again(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    first = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    await set_job(session_factory, first.job_id, "FAILED")
    async with session_factory.begin() as session:
        await session.execute(update(DocumentVersion).values(status="FAILED"))

    second = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    assert second.outcome == "accepted"
    assert second.job_id != first.job_id


async def test_a_file_from_the_command_line_is_a_duplicate_without_a_job(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    path = tmp_path / "torque.txt"
    path.write_bytes(CONTENT)
    async with session_factory.begin() as session:
        ingested = await ingest_file(
            session, s3, settings, tenant_id=tenant_id, path=path, counter=WordCounter()
        )
    result = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    assert result == Submission("duplicate", ingested.document_id, None)


async def test_5_two_identical_uploads_at_once_make_one_job(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    """Both pass the duplicate check before either is saved; the unique index decides."""
    both_storing = asyncio.Barrier(2)
    loop = asyncio.get_running_loop()

    class MeetingStorage:
        """Waits until both uploads are here, which proves that they really raced."""

        def upload_file(self, *args: Any, **kwargs: Any) -> None:
            asyncio.run_coroutine_threadsafe(both_storing.wait(), loop).result(10)
            s3.upload_file(*args, **kwargs)

    storage: Any = MeetingStorage()
    results = await asyncio.gather(
        *(submit(session_factory, storage, settings, tenant_id, received(tmp_path)) for _ in "ab")
    )
    assert sorted(result.outcome for result in results) == ["accepted", "duplicate"]
    assert results[0].job_id == results[1].job_id
    assert await count(session_factory, Document) == 1
    assert await count(session_factory, IngestionJob) == 1


async def test_another_tenants_identical_file_is_its_own_document(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    async with session_factory.begin() as session:
        other = (await make_tenant(session)).id
    mine = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    theirs = await submit(session_factory, s3, settings, other, received(tmp_path))
    assert (mine.outcome, theirs.outcome) == ("accepted", "accepted")
    assert mine.document_id != theirs.document_id


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"s3_endpoint_url": AnyHttpUrl("http://127.0.0.1:9")}, "STORAGE_UNAVAILABLE"),
        ({"s3_secret_access_key": SecretStr("wrong")}, "STORAGE_REJECTED"),
    ],
)
async def test_3_no_ticket_if_the_file_cant_be_saved(
    session_factory: Factory,
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
    change: dict[str, object],
    code: str,
) -> None:
    broken = settings.model_copy(update=change)
    with pytest.raises(StorageError) as caught:
        await submit(
            session_factory, create_s3_client(broken), broken, tenant_id, received(tmp_path)
        )
    assert caught.value.code == code
    assert await count(session_factory, Document) == 0
    assert await count(session_factory, IngestionJob) == 0


async def test_7_a_full_line_is_refused_for_this_tenant_only(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    small = settings.model_copy(update={"max_unfinished_jobs_per_tenant": 2})
    first = await submit(session_factory, s3, small, tenant_id, received(tmp_path, b"one " * 20))
    await submit(session_factory, s3, small, tenant_id, received(tmp_path, b"two " * 20))
    third = received(tmp_path, b"three " * 20)
    with pytest.raises(TooManyJobsError):
        await submit(session_factory, s3, small, tenant_id, third)
    stored = s3.list_objects_v2(Bucket=small.s3_bucket)
    assert stored["KeyCount"] == 2  # refused before the file was saved

    # The same file again still gets its ticket, and other tenants aren't affected.
    again = await submit(session_factory, s3, small, tenant_id, received(tmp_path, b"one " * 20))
    assert again == Submission("duplicate", first.document_id, first.job_id)
    async with session_factory.begin() as session:
        other = (await make_tenant(session)).id
    assert (await submit(session_factory, s3, small, other, third)).outcome == "accepted"

    # Finished work makes room.
    await set_job(session_factory, first.job_id, "DEAD_LETTER")
    assert (await submit(session_factory, s3, small, tenant_id, third)).outcome == "accepted"


async def test_other_integrity_errors_are_not_reported_as_duplicates(
    session_factory: Factory, s3: "S3Client", settings: Settings, tmp_path: Path
) -> None:
    missing_tenant = uuid.uuid4()  # violates the tenant foreign key, not the checksum index
    with pytest.raises(IntegrityError):
        await submit(session_factory, s3, settings, missing_tenant, received(tmp_path))


# ---------------------------------------------------------------- the command line (rule 16)


@pytest.mark.parametrize(
    ("status", "refused"),
    [("PENDING", True), ("EMBEDDING", True), ("RETRY_PENDING", True), ("DEAD_LETTER", False)],
)
async def test_18_ingest_leaves_a_file_to_its_worker(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
    status: str,
    refused: bool,
) -> None:
    submitted = await submit(session_factory, s3, settings, tenant_id, received(tmp_path))
    await set_job(session_factory, submitted.job_id, status)
    path = tmp_path / "torque.txt"
    path.write_bytes(CONTENT)

    async def ingest() -> uuid.UUID:
        async with session_factory.begin() as session:
            result = await ingest_file(
                session, s3, settings, tenant_id=tenant_id, path=path, counter=WordCounter()
            )
            return result.document_id

    if not refused:
        assert await ingest() == submitted.document_id
        return
    with pytest.raises(DocumentBusyError) as caught:
        await ingest()
    assert (caught.value.job_id, caught.value.status) == (submitted.job_id, status)
    async with session_factory() as session:
        version = (await session.scalars(select(DocumentVersion))).one()
    assert (version.status, version.page_count) == ("PROCESSING", None)  # nothing changed
