"""Operator command line (tenants, API keys, local ingestion and checks).

    uv run python -m app.cli create-tenant --slug acme --name "Acme Corp"
    uv run python -m app.cli create-api-key --tenant acme --name ci-uploader
    uv run python -m app.cli revoke-api-key <key-id>
    uv run python -m app.cli extract path/to/file.pdf
    uv run python -m app.cli ingest path/to/file.pdf --tenant acme
    uv run python -m app.cli check-golden-set [eval/golden_set.jsonl]

In Docker Compose: ``docker compose exec api python -m app.cli …``.

Tenant creation is an operator action, not a public API endpoint (see
docs/api-specification.md §2).
"""

import argparse
import asyncio
import csv
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from app.auth.service import create_tenant, get_tenant_by_slug, issue_api_key, revoke_api_key
from app.core.config import Settings, get_settings
from app.db.session import create_engine, create_sessionmaker
from app.evaluation.golden_set import validate_golden_set
from app.ingestion.chunking import TiktokenCounter
from app.ingestion.embedding import EmbeddingError
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.extraction import MIME_TYPES_BY_SUFFIX, ExtractionError, extract_document
from app.ingestion.indexing import IndexingError, IndexResult, index_version
from app.ingestion.ingest import IngestResult, ingest_file
from app.storage.s3 import create_s3_client
from app.vectorstore.qdrant import QdrantVectorStore, create_client


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    tenant = commands.add_parser("create-tenant", help="create a tenant")
    tenant.add_argument("--slug", required=True, help="lowercase, digits and hyphens")
    tenant.add_argument("--name", required=True)

    key = commands.add_parser("create-api-key", help="issue an API key (printed once)")
    key.add_argument("--tenant", required=True, help="tenant slug")
    key.add_argument("--name", required=True, help="label, e.g. ci-uploader")

    revoke = commands.add_parser("revoke-api-key", help="revoke an API key")
    revoke.add_argument("key_id", type=uuid.UUID)

    extract = commands.add_parser(
        "extract", help="show the cleaned text extracted from a local PDF or TXT file"
    )
    extract.add_argument("path", type=Path)

    ingest = commands.add_parser(
        "ingest", help="store, extract, chunk and save a local PDF or TXT file for a tenant"
    )
    ingest.add_argument("path", type=Path)
    ingest.add_argument("--tenant", required=True, help="tenant slug")

    golden = commands.add_parser(
        "check-golden-set", help="validate the evaluation question set and print a summary"
    )
    golden.add_argument("path", type=Path, nargs="?", default=Path("eval/golden_set.jsonl"))
    golden.add_argument("--manifest", type=Path, default=Path("datasets/faa/manifest.csv"))
    return parser


def run_extract(path: Path) -> int:
    """Extract → clean → guard on a local file and print the result (no database)."""
    mime = MIME_TYPES_BY_SUFFIX.get(path.suffix.lower())
    if mime is None:
        print(f"error: unsupported file type {path.suffix!r} (use .pdf or .txt)", file=sys.stderr)
        return 1
    try:
        document = extract_document(path, mime)
    except ExtractionError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    print(f"pages: {document.page_count}")
    print(f"removed headers/footers: {sorted(document.removed_boilerplate) or 'none'}")
    print(f"pages without text: {document.pages_without_text or 'none'}")
    for page in document.pages:
        print(f"\n----- page {page.page_number} -----\n{page.text}")
    return 0


def run_check_golden_set(path: Path, manifest: Path) -> int:
    """Validate the golden set against the dataset manifest (no database)."""
    with manifest.open(newline="", encoding="utf-8") as f:
        doc_status = {row["doc_id"]: row["status"] for row in csv.DictReader(f)}
    questions, errors = validate_golden_set(
        path.read_text(encoding="utf-8").splitlines(), doc_status
    )
    for error in errors:
        print(f"error: {error}", file=sys.stderr)

    verified = sum(q.is_verified for q in questions)
    by_type = Counter(q.type for q in questions)
    by_author = Counter(q.written_by for q in questions)
    print(f"{len(questions)} questions: {verified} verified, {len(questions) - verified} draft")
    print("by type: " + (", ".join(f"{t}: {n}" for t, n in sorted(by_type.items())) or "-"))
    print(f"written by owner: {by_author['owner']}, claude: {by_author['claude']}")
    return 1 if errors else 0


def print_ingest_summary(result: IngestResult, indexed: IndexResult) -> None:
    tokens = [chunk.token_count for chunk in result.chunks]
    print(f"document id: {result.document_id}")
    print(f"version id:  {result.version_id}")
    print("status:      " + ("already ingested, chunks rebuilt" if result.reused else "new"))
    print(f"pages:       {result.page_count}")
    print(f"chunks:      {len(tokens)}")
    if tokens:
        average = sum(tokens) / len(tokens)
        print(f"tokens:      min {min(tokens)}, avg {average:.0f}, max {max(tokens)}")
    print(f"indexed:     {indexed.points} vectors, version ACTIVE (searchable)")
    if indexed.superseded_version_id is not None:
        print(f"superseded:  {indexed.superseded_version_id}")


async def run(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session:
            if args.command == "create-tenant":
                try:
                    tenant = await create_tenant(session, args.slug, args.name)
                    await session.commit()
                except IntegrityError:
                    print(
                        f"error: tenant {args.slug!r} exists or the slug is invalid",
                        file=sys.stderr,
                    )
                    return 1
                print(f"created tenant {tenant.slug} ({tenant.id})")

            elif args.command == "create-api-key":
                found = await get_tenant_by_slug(session, args.tenant)
                if found is None:
                    print(f"error: no tenant {args.tenant!r}", file=sys.stderr)
                    return 1
                issued = await issue_api_key(session, found.id, args.name)
                await session.commit()
                print(f"api key id: {issued.api_key.id}")
                print(f"api key:    {issued.plaintext}")
                print("Store this key now. It is not saved and cannot be shown again.")

            elif args.command == "revoke-api-key":
                revoked = await revoke_api_key(session, args.key_id)
                await session.commit()
                if not revoked:
                    print("error: key not found or already revoked", file=sys.stderr)
                    return 1
                print(f"revoked api key {args.key_id}")

            elif args.command == "ingest":
                if not args.path.is_file():
                    print(f"error: no such file {args.path}", file=sys.stderr)
                    return 1
                found = await get_tenant_by_slug(session, args.tenant)
                if found is None:
                    print(f"error: no tenant {args.tenant!r}", file=sys.stderr)
                    return 1
                try:
                    # Before anything is written: a missing key stops here (E3).
                    provider = create_embedding_provider(settings)
                    result = await ingest_file(
                        session,
                        create_s3_client(settings),
                        settings,
                        tenant_id=found.id,
                        path=args.path,
                        counter=TiktokenCounter(settings.tokenizer_encoding),
                    )
                except (EmbeddingError, ExtractionError) as error:
                    print(f"error: {error.code}: {error.message}", file=sys.stderr)
                    return 1
                await session.commit()  # transaction 1: registration + chunks
                qdrant = create_client(settings)
                try:
                    indexed = await index_version(  # transaction 2 inside (E1)
                        session,
                        QdrantVectorStore(qdrant, settings.vector_store),
                        provider,
                        settings,
                        tenant_id=found.id,
                        document_id=result.document_id,
                        version_id=result.version_id,
                        chunks=result.chunks,
                    )
                except IndexingError as error:
                    print(f"error: {error.code}: {error.message}", file=sys.stderr)
                    if error.retryable:
                        print(
                            "The file is stored; run the same command again later.", file=sys.stderr
                        )
                    return 1
                finally:
                    await qdrant.close()
                print_ingest_summary(result, indexed)
        return 0
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "extract":  # local-only: needs no settings or database
        return run_extract(args.path)
    if args.command == "check-golden-set":
        return run_check_golden_set(args.path, args.manifest)
    return asyncio.run(run(args, settings or get_settings()))


if __name__ == "__main__":
    sys.exit(main())
