"""W2b ingest: file → object storage → extract → chunk → Postgres, against real services.

Uses a plain-text file with form feeds (page breaks) instead of a PDF, so the
test controls the exact text. The PDF path shares every step after extraction.
"""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main as cli_main
from app.core.config import Settings
from app.db.models import Document, DocumentChunk, DocumentVersion, VersionStatus
from app.ingestion.chunk_store import chunk_id
from app.ingestion.extraction import ExtractionError
from app.ingestion.ingest import IngestResult, ingest_file
from app.storage.s3 import create_s3_client, ensure_bucket
from tests.integration.factories import make_tenant

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

PARAGRAPH = (
    "Inspect each rivet for looseness, corrosion and cracks in the surrounding skin. "
    "Replace any rivet that shows smoking or working before the next flight."
)
TEXT = "\f".join(f"Page {n}. {PARAGRAPH} {PARAGRAPH}" for n in range(1, 4))
CONTENT = TEXT.encode("utf-8")


class WordCounter:
    """Fake tokenizer (1 word = 1 token): keeps this test off the network."""

    def count(self, text: str) -> int:
        return len(text.split())


@pytest.fixture
def settings(db_settings: Settings) -> Settings:
    # Small chunks so three short pages produce several chunks.
    bucket = f"{db_settings.postgres_db.replace('_', '-')}-ingest"
    return db_settings.model_copy(
        update={"s3_bucket": bucket, "chunk_size": 20, "chunk_overlap": 4}
    )


@pytest.fixture
def s3(settings: Settings) -> Iterator["S3Client"]:
    client = create_s3_client(settings)
    ensure_bucket(client, settings.s3_bucket)
    yield client
    for item in client.list_objects_v2(Bucket=settings.s3_bucket).get("Contents", []):
        client.delete_object(Bucket=settings.s3_bucket, Key=item["Key"])
    client.delete_bucket(Bucket=settings.s3_bucket)


@pytest.fixture
async def tenant_id(session_factory: Factory) -> AsyncIterator[uuid.UUID]:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        await session.commit()
        yield tenant.id


@pytest.fixture
def manual(tmp_path: Path) -> Path:
    path = tmp_path / "rivet-manual.txt"
    path.write_bytes(CONTENT)
    return path


async def ingest(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    path: Path,
) -> IngestResult:
    async with session_factory() as session:
        result = await ingest_file(
            session, s3, settings, tenant_id=tenant_id, path=path, counter=WordCounter()
        )
        await session.commit()
        return result


async def count(session_factory: Factory, model: type[object]) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_first_ingest_registers_uploads_and_saves_chunks(
    session_factory: Factory, s3: "S3Client", settings: Settings, tenant_id: uuid.UUID, manual: Path
) -> None:
    result = await ingest(session_factory, s3, settings, tenant_id, manual)

    assert result.reused is False
    assert result.page_count == 3
    assert len(result.chunks) > 3

    async with session_factory() as session:
        version = await session.get_one(DocumentVersion, result.version_id)
        document = await session.get_one(Document, result.document_id)
    assert version.tenant_id == document.tenant_id == tenant_id
    assert version.checksum_sha256 == hashlib.sha256(CONTENT).digest()
    assert version.status == VersionStatus.PROCESSING  # ACTIVE only after W4 indexes vectors
    assert version.page_count == 3
    assert version.storage_key == f"tenants/{tenant_id}/documents/{document.id}/{version.id}"
    assert document.title == "rivet-manual"

    stored = s3.get_object(Bucket=settings.s3_bucket, Key=version.storage_key)
    assert stored["Body"].read() == CONTENT
    assert await count(session_factory, DocumentChunk) == len(result.chunks)


async def test_same_file_twice_reuses_the_version(
    session_factory: Factory, s3: "S3Client", settings: Settings, tenant_id: uuid.UUID, manual: Path
) -> None:
    first = await ingest(session_factory, s3, settings, tenant_id, manual)
    second = await ingest(session_factory, s3, settings, tenant_id, manual)

    assert second.reused is True
    assert (second.document_id, second.version_id) == (first.document_id, first.version_id)
    assert await count(session_factory, Document) == 1
    assert await count(session_factory, DocumentVersion) == 1

    async with session_factory() as session:
        query = select(DocumentChunk.id).order_by(DocumentChunk.chunk_index)
        ids = list(await session.scalars(query))
    assert ids == [chunk_id(first.version_id, i) for i in range(len(first.chunks))]


async def test_same_file_in_another_tenant_is_a_separate_document(
    session_factory: Factory, s3: "S3Client", settings: Settings, tenant_id: uuid.UUID, manual: Path
) -> None:
    async with session_factory() as session:
        other = await make_tenant(session)
        await session.commit()

    mine = await ingest(session_factory, s3, settings, tenant_id, manual)
    theirs = await ingest(session_factory, s3, settings, other.id, manual)

    assert theirs.reused is False
    assert theirs.version_id != mine.version_id
    assert await count(session_factory, DocumentVersion) == 2


async def test_file_without_text_writes_nothing(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    tenant_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    empty = tmp_path / "scan.txt"
    empty.write_text("1\f2\f3", encoding="utf-8")  # page numbers only: no real text

    with pytest.raises(ExtractionError, match="NO_TEXT_LAYER"):
        await ingest(session_factory, s3, settings, tenant_id, empty)

    assert await count(session_factory, Document) == 0
    assert s3.list_objects_v2(Bucket=settings.s3_bucket).get("KeyCount", 0) == 0


async def test_cli_ingest_prints_a_summary(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    manual: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CLI wires the real tokenizer and S3 client; asyncio.run needs its own thread."""

    def cli(*args: str) -> int:
        return cli_main(list(args), settings)

    assert await asyncio.to_thread(cli, "create-tenant", "--slug", "faa-co", "--name", "FAA") == 0
    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "faa-co") == 0
    first = capsys.readouterr().out
    assert "status:      new" in first
    assert "pages:       3" in first

    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "faa-co") == 0
    assert "already ingested" in capsys.readouterr().out

    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "nope") == 1
    assert await asyncio.to_thread(cli, "ingest", "missing.pdf", "--tenant", "faa-co") == 1
    assert await count(session_factory, DocumentVersion) == 1
