"""W2b ingest: file → object storage → extract → chunk → Postgres, against real services.

Uses a plain-text file with form feeds (page breaks) instead of a PDF, so the
test controls the exact text. The PDF path shares every step after extraction.
"""

import asyncio
import hashlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import AnyHttpUrl
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main as cli_main
from app.core.config import Settings
from app.db.models import Document, DocumentChunk, DocumentVersion, VersionStatus
from app.ingestion.chunk_store import chunk_id
from app.ingestion.extraction import ExtractionError
from app.ingestion.ingest import IngestResult, ingest_file
from app.vectorstore.qdrant import create_client
from tests.integration.factories import WordCounter, make_job, make_tenant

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
    vector_settings: Settings,
    manual: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CLI wires the real tokenizer, S3 and Qdrant; asyncio.run needs its own thread."""
    # This test's own Qdrant collection, and fake vectors (VD7): no API key in CI.
    cli_settings = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
        }
    )

    def cli(*args: str) -> int:
        return cli_main(list(args), cli_settings)

    assert await asyncio.to_thread(cli, "create-tenant", "--slug", "faa-co", "--name", "FAA") == 0
    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "faa-co") == 0
    first = capsys.readouterr().out
    assert "status:      new" in first
    assert "pages:       3" in first
    assert "version ACTIVE" in first

    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "faa-co") == 0
    assert "already ingested" in capsys.readouterr().out

    # H2 rule 16: a worker has the file now.
    async with session_factory.begin() as session:
        version = (await session.scalars(select(DocumentVersion))).one()
        await make_job(session, version.tenant_id, version.id, status="QUEUED")
    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "faa-co") == 1
    assert "JOB_UNFINISHED" in capsys.readouterr().err

    assert await asyncio.to_thread(cli, "ingest", str(manual), "--tenant", "nope") == 1
    assert await asyncio.to_thread(cli, "ingest", "missing.pdf", "--tenant", "faa-co") == 1
    assert await count(session_factory, DocumentVersion) == 1


async def test_cli_cancels_and_restores_a_document(
    session_factory: Factory,
    s3: "S3Client",
    settings: Settings,
    vector_settings: Settings,
    manual: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CG spec tests 2 and 4 to 6 through the real commands (docs/specs/cg-cancelled-guides.md)."""
    up = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
        }
    )
    down = up.model_copy(
        update={"qdrant_url": AnyHttpUrl("http://127.0.0.1:9"), "qdrant_timeout_seconds": 1}
    )

    async def cli(*args: str, using: Settings = up) -> tuple[int, str, str]:
        code = await asyncio.to_thread(cli_main, list(args), using)
        printed = capsys.readouterr()
        return code, printed.out, printed.err

    async def vectors() -> int:
        client = create_client(up)
        try:
            return (await client.count(up.vector_store.alias, exact=True)).count
        finally:
            await client.close()

    await cli("create-tenant", "--slug", "faa-co", "--name", "FAA")
    await cli("create-tenant", "--slug", "other-co", "--name", "Other")
    await cli("ingest", str(manual), "--tenant", "faa-co")
    async with session_factory() as session:
        document_id = str(await session.scalar(select(Document.id)))
    indexed = await vectors()
    assert indexed > 0

    # Another tenant can't, and an unknown tenant is named.
    code, _, err = await cli("cancel-document", document_id, "--tenant", "other-co")
    assert (code, "DOCUMENT_NOT_FOUND" in err) == (1, True)
    code, _, err = await cli("cancel-document", document_id, "--tenant", "nope")
    assert (code, "no tenant 'nope'" in err) == (1, True)
    assert await vectors() == indexed

    # Qdrant down: the mark is saved, and the exit code says the work isn't finished.
    code, _, err = await cli("cancel-document", document_id, "--tenant", "faa-co", using=down)
    assert code == 1
    assert "no longer used for answers" in err and "run the same command again" in err
    assert await vectors() == indexed

    code, out, _ = await cli("cancel-document", document_id, "--tenant", "faa-co")
    assert (code, f"cancelled document {document_id}" in out) == (0, True)
    assert await vectors() == 0

    # Ingesting the file again doesn't bring it back; the message says what does.
    code, _, err = await cli("ingest", str(manual), "--tenant", "faa-co")
    assert code == 1
    assert "DOCUMENT_CANCELLED" in err
    assert f"restore-document {document_id} --tenant faa-co" in err
    assert await vectors() == 0

    code, _, err = await cli("restore-document", document_id, "--tenant", "faa-co", using=down)
    assert (code, "was not restored" in err) == (1, True)

    code, out, _ = await cli("restore-document", document_id, "--tenant", "faa-co")
    assert (code, f"restored document {document_id}: {indexed} vectors" in out) == (0, True)
    assert await vectors() == indexed
    code, out, _ = await cli("restore-document", document_id, "--tenant", "faa-co")
    assert (code, "already active" in out) == (0, True)
