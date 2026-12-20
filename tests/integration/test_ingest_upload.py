"""H1 upload ingest against real Postgres and object storage (lessons L3-L5, U3, U5, P1)."""

import asyncio
import hashlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import Document, DocumentChunk, DocumentVersion
from app.ingestion.extraction import ExtractedDocument, ExtractionError, PageText
from app.ingestion.extraction.isolated import ExtractionLimits, IsolatedExtractor
from app.ingestion.ingest import Extractor, UploadResult, ingest_upload
from app.ingestion.upload import ReceivedUpload
from tests.integration.factories import WordCounter, make_tenant

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

PARAGRAPH = (
    "Torque each fitting to the value in the table, then apply a witness mark across the nut "
    "and the fitting so a later inspection can see at a glance whether it has moved."
)
CONTENT = "\f".join(f"Page {n}. {PARAGRAPH}" for n in range(1, 4)).encode()
LIMITS = ExtractionLimits(timeout_seconds=30, memory_bytes=1024 * 1024 * 1024)


class SlowExtractor:
    """Returns fixed pages after a pause, so two uploads overlap (lesson L3)."""

    def __init__(self, pause: float = 0.0) -> None:
        self.pause = pause
        self.calls = 0

    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument:
        self.calls += 1
        await asyncio.sleep(self.pause)
        return ExtractedDocument(pages=[PageText(1, PARAGRAPH)])


class FailingExtractor:
    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument:
        raise ExtractionError("CORRUPT_DOCUMENT", "The PDF could not be read.")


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


async def upload(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    file: ReceivedUpload,
    extractor: Extractor,
) -> UploadResult:
    async with session_factory() as session:
        result = await ingest_upload(
            session,
            s3,
            settings,
            tenant_id=tenant_id,
            upload=file,
            extractor=extractor,
            counter=WordCounter(),
        )
        await session.commit()
        return result


async def count(session_factory: Factory, model: type[object]) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


def stored_keys(s3: "S3Client", settings: Settings) -> list[str]:
    listing = s3.list_objects_v2(Bucket=settings.s3_bucket)
    return [item["Key"] for item in listing.get("Contents", [])]


async def test_a_new_file_is_extracted_in_a_child_stored_and_chunked(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    file = received(tmp_path)
    result = await upload(session_factory, s3, settings, tenant_id, file, IsolatedExtractor(LIMITS))

    assert result.outcome == "created"
    async with session_factory() as session:
        version = await session.get(DocumentVersion, result.version_id)
        document = await session.get(Document, result.document_id)
    assert version is not None and document is not None
    assert version.original_filename == "torque.txt"
    assert document.title == "torque"
    assert version.size_bytes == len(CONTENT)
    assert version.page_count == 3
    stored = s3.get_object(Bucket=settings.s3_bucket, Key=version.storage_key)
    assert stored["Body"].read() == CONTENT
    assert await count(session_factory, DocumentChunk) > 0


async def test_a_duplicate_returns_the_existing_document_without_parsing(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    first = await upload(
        session_factory, s3, settings, tenant_id, received(tmp_path), SlowExtractor()
    )
    extractor = SlowExtractor()
    second = await upload(session_factory, s3, settings, tenant_id, received(tmp_path), extractor)

    assert second.outcome == "duplicate"
    assert (second.document_id, second.version_id) == (first.document_id, first.version_id)
    assert extractor.calls == 0  # P1: no re-processing
    assert await count(session_factory, Document) == 1


async def test_two_identical_uploads_at_once_make_one_document(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    # Both pass the duplicate lookup before either commits; the partial unique
    # index decides the race and the loser answers "duplicate" (lesson L3).
    extractor = SlowExtractor(pause=0.3)
    results = await asyncio.gather(
        upload(session_factory, s3, settings, tenant_id, received(tmp_path), extractor),
        upload(session_factory, s3, settings, tenant_id, received(tmp_path), extractor),
    )

    assert extractor.calls == 2  # proves both really raced past the lookup
    assert sorted(result.outcome for result in results) == ["created", "duplicate"]
    assert results[0].document_id == results[1].document_id
    assert await count(session_factory, Document) == 1
    assert await count(session_factory, DocumentVersion) == 1


async def test_another_tenants_identical_file_is_its_own_document(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    async with session_factory() as session:
        other = await make_tenant(session)
        await session.commit()
    mine = await upload(
        session_factory, s3, settings, tenant_id, received(tmp_path), SlowExtractor()
    )
    theirs = await upload(
        session_factory, s3, settings, other.id, received(tmp_path), SlowExtractor()
    )

    assert (mine.outcome, theirs.outcome) == ("created", "created")
    assert mine.document_id != theirs.document_id


async def test_a_failed_extraction_writes_nothing(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    with pytest.raises(ExtractionError) as caught:
        await upload(
            session_factory, s3, settings, tenant_id, received(tmp_path), FailingExtractor()
        )

    assert caught.value.code == "CORRUPT_DOCUMENT"
    assert await count(session_factory, Document) == 0
    assert stored_keys(s3, settings) == []  # U5: no poison file kept


async def test_other_integrity_errors_are_not_reported_as_duplicates(
    session_factory: Factory, s3: "S3Client", settings: Settings, tmp_path: Path
) -> None:
    missing_tenant = uuid.uuid4()  # violates the tenant foreign key, not the checksum index
    with pytest.raises(IntegrityError):
        await upload(
            session_factory, s3, settings, missing_tenant, received(tmp_path), SlowExtractor()
        )
