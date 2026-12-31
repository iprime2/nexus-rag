"""Operator command line (tenants, API keys, local ingestion and checks).

    uv run python -m app.cli create-tenant --slug acme --name "Acme Corp"
    uv run python -m app.cli create-api-key --tenant acme --name ci-uploader
    uv run python -m app.cli list-api-keys --tenant acme
    uv run python -m app.cli revoke-api-key <key-id>
    uv run python -m app.cli create-user --tenant acme --email sara@acme.example --role admin
    uv run python -m app.cli list-users --tenant acme
    uv run python -m app.cli set-password --email sara@acme.example
    uv run python -m app.cli block-user --email sara@acme.example [--undo]
    uv run python -m app.cli extract path/to/file.pdf
    uv run python -m app.cli ingest path/to/file.pdf --tenant acme
    uv run python -m app.cli list-documents --tenant acme
    uv run python -m app.cli cancel-document <document-id> --tenant acme
    uv run python -m app.cli restore-document <document-id> --tenant acme
    uv run python -m app.cli dead-jobs [--tenant acme]
    uv run python -m app.cli retry-job <job-id> [<job-id> ...]
    uv run python -m app.cli search "how often are rivets inspected?" --top-k 5
    uv run python -m app.cli check-golden-set [eval/golden_set.jsonl]
    uv run python -m app.cli evaluate --label baseline

In Docker Compose: ``docker compose exec api python -m app.cli …``.

Tenant creation is an operator action, not a public API endpoint (see
docs/api-specification.md §2).

``search`` asks for an API key (hidden prompt, or one line on stdin) and takes
the tenant from it, exactly like the API: never from a slug or an argument
(W4 spec invariant 2). A key on the command line would end up in shell history.
"""

import argparse
import asyncio
import csv
import getpass
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from qdrant_client import AsyncQdrantClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import (
    create_tenant,
    get_tenant_by_slug,
    issue_api_key,
    list_api_keys,
    lookup_api_key,
    revoke_api_key,
)
from app.cli_users import COMMANDS as USER_COMMANDS
from app.cli_users import add_user_commands, run_user_command
from app.core.config import Settings, get_settings
from app.core.tracing import Tracing, create_tracing
from app.db.session import create_engine, create_sessionmaker
from app.evaluation.corpus import CorpusError, ManifestDocument, load_corpus
from app.evaluation.golden_set import validate_golden_set
from app.evaluation.report import RunInfo, render
from app.evaluation.runner import run_questions
from app.evaluation.scores import score
from app.generation.service import AnswerError, AnswerService, AnswerSettings
from app.ingestion.cancellation import CancellationError, cancel_document, restore_document
from app.ingestion.chunking import TiktokenCounter
from app.ingestion.dead_letter import RetryResult, dead_jobs, retry_job
from app.ingestion.documents import list_documents
from app.ingestion.embedding import EmbeddingError, ProviderError
from app.ingestion.embedding.factory import create_embedding_provider
from app.ingestion.embedding.provider import EmbeddingProvider
from app.ingestion.extraction import MIME_TYPES_BY_SUFFIX, ExtractionError, extract_document
from app.ingestion.indexing import IndexingError, IndexResult, index_version
from app.ingestion.ingest import (
    DocumentBusyError,
    DocumentCancelledError,
    IngestResult,
    ingest_file,
    pipeline_version,
)
from app.ingestion.job_runner import Sessions
from app.llm.chain import LLMClient
from app.llm.factory import create_llm_client
from app.llm.models import LLMError
from app.llm.prompts import PROMPT_VERSION
from app.retrieval import SearchError, search
from app.retrieval.chunks import PostgresChunkReader
from app.storage.s3 import create_s3_client
from app.vectorstore.qdrant import QdrantVectorStore, create_client
from app.worker.celery_app import CeleryJobQueue, create_celery


def positive_int(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    tenant = commands.add_parser("create-tenant", help="create a tenant")
    tenant.add_argument("--slug", required=True, help="lowercase, digits and hyphens")
    tenant.add_argument("--name", required=True)

    key = commands.add_parser("create-api-key", help="issue an API key (printed once)")
    key.add_argument("--tenant", required=True, help="tenant slug")
    key.add_argument("--name", required=True, help="label, e.g. ci-uploader")

    keys = commands.add_parser(
        "list-api-keys", help="list a tenant's API keys: number, date, state, label"
    )
    keys.add_argument("--tenant", required=True, help="tenant slug")

    revoke = commands.add_parser("revoke-api-key", help="revoke an API key")
    revoke.add_argument("key_id", type=uuid.UUID)

    add_user_commands(commands)

    extract = commands.add_parser(
        "extract", help="show the cleaned text extracted from a local PDF or TXT file"
    )
    extract.add_argument("path", type=Path)

    ingest = commands.add_parser(
        "ingest", help="store, extract, chunk and save a local PDF or TXT file for a tenant"
    )
    ingest.add_argument("path", type=Path)
    ingest.add_argument("--tenant", required=True, help="tenant slug")

    listing = commands.add_parser(
        "list-documents", help="list a tenant's documents: number, date, state, title"
    )
    listing.add_argument("--tenant", required=True, help="tenant slug")
    listing.add_argument("--limit", type=positive_int, default=50, help="newest first (default 50)")

    cancel = commands.add_parser(
        "cancel-document", help="stop using a document for answers; its text and file are kept"
    )
    restore = commands.add_parser(
        "restore-document", help="make a cancelled document searchable again (embeds it again)"
    )
    for command in (cancel, restore):
        command.add_argument("document_id", type=uuid.UUID)
        command.add_argument("--tenant", required=True, help="tenant slug")

    shelf = commands.add_parser("dead-jobs", help="list jobs that need a person, oldest first")
    shelf.add_argument("--tenant", help="tenant slug (default: all tenants)")
    shelf.add_argument("--limit", type=int, default=50)
    again = commands.add_parser(
        "retry-job", help="start dead jobs again, after the cause has been fixed"
    )
    again.add_argument("job_ids", type=uuid.UUID, nargs="+", metavar="job-id")

    find = commands.add_parser(
        "search", help="vector search as an API key's tenant (the key is asked for, not passed)"
    )
    find.add_argument("question")
    find.add_argument("--top-k", type=int, default=5, help="results wanted, 1-10")

    ask = commands.add_parser(
        "ask", help="answer a question with citations, as an API key's tenant (W5)"
    )
    ask.add_argument("question")
    ask.add_argument("--top-k", type=int, default=5, help="passages searched, 1-10")

    golden = commands.add_parser(
        "check-golden-set", help="validate the evaluation question set and print a summary"
    )
    golden.add_argument("path", type=Path, nargs="?", default=Path("eval/golden_set.jsonl"))
    golden.add_argument("--manifest", type=Path, default=Path("datasets/faa/manifest.csv"))

    evaluate = commands.add_parser(
        "evaluate", help="ask the golden questions as an API key's tenant and write a report"
    )
    evaluate.add_argument("--label", required=True, help="names the report, e.g. baseline")
    evaluate.add_argument(
        "--split",
        choices=("tuning", "final"),
        default="tuning",
        help="'final' is the sealed exam: once, after the settings are chosen",
    )
    evaluate.add_argument("--top-k", type=int, default=5, help="passages searched, 1-10")
    evaluate.add_argument(
        "--pause", type=float, default=5.0, help="seconds between questions (model rate limits)"
    )
    evaluate.add_argument("--golden-set", type=Path, default=Path("eval/golden_set.jsonl"))
    evaluate.add_argument("--manifest", type=Path, default=Path("datasets/faa/manifest.csv"))
    evaluate.add_argument("--out", type=Path, default=Path("eval/reports"))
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
    by_split = Counter(q.split for q in questions)
    print(f"{len(questions)} questions: {verified} verified, {len(questions) - verified} draft")
    print("by type: " + (", ".join(f"{t}: {n}" for t, n in sorted(by_type.items())) or "-"))
    print(f"split: tuning {by_split['tuning']}, final check {by_split['final']}")
    print(f"written by owner: {by_author['owner']}, claude: {by_author['claude']}")
    return 1 if errors else 0


def read_api_key() -> str:
    """Hidden prompt on a terminal; one line from stdin when piped (scripts, tests)."""
    if sys.stdin.isatty():
        return getpass.getpass("API key: ").strip()
    return sys.stdin.readline().strip()


async def run_search(session: AsyncSession, settings: Settings, question: str, top_k: int) -> int:
    found = await lookup_api_key(session, read_api_key())
    if found is None or not found.tenant_active:
        print("error: invalid, revoked or inactive API key", file=sys.stderr)
        return 1
    try:
        provider = create_embedding_provider(settings)
        # One request, no retries: a CLI user can simply run it again.
        ((_, vector),) = await provider.embed([question])
    except EmbeddingError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    except ProviderError as error:
        print(f"error: EMBEDDING_FAILED: {error}", file=sys.stderr)
        return 1

    qdrant = create_client(settings)
    try:
        results = await search(
            QdrantVectorStore(qdrant, settings.vector_store),
            PostgresChunkReader(session),
            found.context,
            vector,
            top_k=top_k,
            dimensions=settings.embedding_dimensions,
        )
    except SearchError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    finally:
        await qdrant.close()

    print(f"tenant: {found.context.tenant_slug} · {len(results)} result(s)")
    for rank, hit in enumerate(results, start=1):
        pages = f"p. {hit.page_start}" + (
            f"-{hit.page_end}" if hit.page_end != hit.page_start else ""
        )
        snippet = " ".join(hit.content.split())[:160]
        print(f"{rank}. {hit.score:.3f}  {hit.title or '(untitled)'}, {pages}  [{hit.chunk_id}]")
        print(f"   {snippet}")
    return 0


async def _answer_service(
    session: AsyncSession,
    settings: Settings,
    embedder: EmbeddingProvider,
    llm: LLMClient,
    qdrant: AsyncQdrantClient,
    tracing: Tracing,
) -> AnswerService:
    return AnswerService(
        embedder=embedder,
        store=QdrantVectorStore(qdrant, settings.vector_store),
        chunks=PostgresChunkReader(session),
        llm=llm,
        counter=await asyncio.to_thread(TiktokenCounter, settings.tokenizer_encoding),
        tracing=tracing,
        settings=AnswerSettings(
            dimensions=settings.embedding_dimensions,
            embedding_model=settings.embedding_model,
            assembly=settings.assembly,
            max_output_tokens=settings.llm_max_output_tokens,
            fake_parts=settings.fake_parts,
        ),
    )


async def run_ask(session: AsyncSession, settings: Settings, question: str, top_k: int) -> int:
    found = await lookup_api_key(session, read_api_key())
    if found is None or not found.tenant_active:
        print("error: invalid, revoked or inactive API key", file=sys.stderr)
        return 1
    try:
        embedder = create_embedding_provider(settings)
        llm = create_llm_client(settings)
    except (EmbeddingError, LLMError) as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1

    qdrant = create_client(settings)
    tracing = create_tracing(settings)
    try:
        service = await _answer_service(session, settings, embedder, llm, qdrant, tracing)
        result = await service.answer(found.context, question, top_k=top_k)
    except AnswerError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    finally:
        await qdrant.close()
        await asyncio.to_thread(tracing.shutdown)  # a short process must send before it ends

    print(result.answer)
    print()
    for citation in result.citations:
        pages = f"p. {citation.page_start}" + (
            f"-{citation.page_end}" if citation.page_end != citation.page_start else ""
        )
        print(f"[{citation.source_id}] {citation.title or '(untitled)'}, {pages}")
    if result.usage is None:
        print("(no model call: the documents hold no strong enough evidence)")
    else:
        usage = result.usage
        print(
            f"model: {usage.provider}/{usage.model} · tokens in {usage.input_tokens}"
            f" out {usage.output_tokens} · {result.timings_ms.get('total')} ms"
        )
    if result.uncited:
        print("warning: the answer cites no valid source", file=sys.stderr)
    if result.invalid_citations_removed:
        print(
            f"warning: removed {result.invalid_citations_removed} citation(s) to unknown sources",
            file=sys.stderr,
        )
    if result.degraded:
        print(f"degraded: {', '.join(result.degraded)}", file=sys.stderr)
    return 0


def _git(*args: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            ["git", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


def _commit(*paths: str) -> str:
    """The commit that ``paths`` (or the whole checkout) are at, marked when edited since."""
    commit = _git("log", "-1", "--format=%h", "--", *paths)
    if not commit:
        return "unknown"
    changed = _git("status", "--porcelain", "--untracked-files=no", "--", *paths)
    return f"{commit} plus uncommitted changes" if changed else commit


async def run_evaluate(session: AsyncSession, settings: Settings, args: argparse.Namespace) -> int:
    """Everything that can fail for free is checked before the first paid call."""
    day = datetime.now(UTC).date()
    report = args.out / f"{day}-{args.label}.md"
    if report.exists():  # a report is a record: never edited or replaced after the run
        print(f"error: {report} exists; choose another --label", file=sys.stderr)
        return 1
    with args.manifest.open(newline="", encoding="utf-8") as f:
        manifest = list(csv.DictReader(f))
    golden, errors = validate_golden_set(
        args.golden_set.read_text(encoding="utf-8").splitlines(),
        {row["doc_id"]: row["status"] for row in manifest},
    )
    if errors:
        print("error: the golden set has errors; run check-golden-set", file=sys.stderr)
        return 1
    questions = [q for q in golden if q.is_verified and q.split == args.split]
    if not questions:
        print(f"error: no verified {args.split} questions", file=sys.stderr)
        return 1

    found = await lookup_api_key(session, read_api_key())
    if found is None or not found.tenant_active:
        print("error: invalid, revoked or inactive API key", file=sys.stderr)
        return 1
    try:
        corpus = await load_corpus(
            session,
            found.context.tenant_id,
            [
                ManifestDocument(row["doc_id"], row["sha256"], row["status"] == "cancelled")
                for row in manifest
            ],
            pipeline_version(settings),
        )
        embedder = create_embedding_provider(settings)
        llm = create_llm_client(settings)
    except CorpusError as error:
        print(f"error: wrong documents for this tenant: {error}", file=sys.stderr)
        return 1
    except (EmbeddingError, LLMError) as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1

    # Read before the run: a commit made during it must not end up in the report.
    code_commit = await asyncio.to_thread(_commit)
    golden_set_commit = await asyncio.to_thread(_commit, str(args.golden_set))
    print(f"asking {len(questions)} {args.split} questions, {args.pause:g} s apart")
    qdrant = create_client(settings)
    tracing = create_tracing(settings)
    try:
        outcomes = await run_questions(
            await _answer_service(session, settings, embedder, llm, qdrant, tracing),
            found.context,
            corpus,
            questions,
            top_k=args.top_k,
            pause_seconds=args.pause,
        )
    except AnswerError as error:
        print(f"error: {error.code}: {error.message} Nothing was scored.", file=sys.stderr)
        return 1
    finally:
        await qdrant.close()
        await asyncio.to_thread(tracing.shutdown)

    scores = score(outcomes, corpus.cancelled, k=args.top_k)
    info = RunInfo(
        label=args.label,
        day=day,
        split=args.split,
        commit=code_commit,
        golden_set_commit=golden_set_commit,
        settings={
            "cancelled documents in the search": ", ".join(sorted(corpus.cancelled_searchable))
            or "none",
            "chunking": corpus.pipeline_version,
            "top k": str(args.top_k),
            "score limit": str(settings.evidence_threshold),
            "context token budget": str(settings.context_token_budget),
            "embedding model": f"{settings.embedding_provider}/{settings.embedding_model}",
            "answer model": ", then ".join(f"{p.name}/{p.model}" for p in llm.providers),
            "thinking level": llm.providers[0].thinking_level or "default",
            "prompt version": PROMPT_VERSION,
        },
    )
    text = render(info, scores, outcomes)
    args.out.mkdir(parents=True, exist_ok=True)
    report.write_text(text, encoding="utf-8")
    print(text.split("## What ran")[0].rstrip())
    print(f"\nreport: {report}")
    if scores.errors:
        print(f"warning: {scores.errors} question(s) ended in an error", file=sys.stderr)
        return 1
    return 0


async def run_cancellation(
    session: AsyncSession, settings: Settings, args: argparse.Namespace
) -> int:
    """``cancel-document`` and ``restore-document`` (CG)."""
    tenant = await get_tenant_by_slug(session, args.tenant)
    if tenant is None:
        print(f"error: no tenant {args.tenant!r}", file=sys.stderr)
        return 1
    ids = {"tenant_id": tenant.id, "document_id": args.document_id}
    await session.rollback()  # ends the read; both functions open their own transactions

    cancelling = args.command == "cancel-document"
    qdrant = create_client(settings)
    store = QdrantVectorStore(qdrant, settings.vector_store)
    try:
        if cancelling:
            if not await cancel_document(session, store, **ids):
                print(
                    f"warning: document {args.document_id} is cancelled and no longer used for "
                    "answers, but the vector store is unavailable, so its vectors are still "
                    "there; run the same command again later",
                    file=sys.stderr,
                )
                return 1
            print(f"cancelled document {args.document_id}")
            return 0
        provider = create_embedding_provider(settings)
        written = await restore_document(session, store, provider, settings, **ids)
    except (CancellationError, EmbeddingError) as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        if isinstance(error, CancellationError) and error.retryable:
            print(
                "The document was not restored; run the same command again later.",
                file=sys.stderr,
            )
        return 1
    finally:
        await qdrant.close()
    if written:
        print(f"restored document {args.document_id}: {written} vectors")
    else:
        print(f"document {args.document_id} is already active")
    return 0


async def run_list_documents(session: AsyncSession, slug: str, limit: int) -> int:
    tenant = await get_tenant_by_slug(session, slug)
    if tenant is None:
        print(f"error: no tenant {slug!r}", file=sys.stderr)
        return 1
    documents = await list_documents(session, tenant.id, limit + 1)  # one more: is there more?
    for document in documents[:limit]:
        print(
            f"{document.id}  {document.created_at:%Y-%m-%d}  {document.state:<16}  {document.title}"
        )
    if not documents:
        print("no documents")
    elif len(documents) > limit:
        print(f"only the newest {limit} are shown; use --limit for more")
    return 0


async def run_list_api_keys(session: AsyncSession, slug: str) -> int:
    tenant = await get_tenant_by_slug(session, slug)
    if tenant is None:
        print(f"error: no tenant {slug!r}", file=sys.stderr)
        return 1
    keys = await list_api_keys(session, tenant.id)
    for key in keys:
        state = "revoked" if key.revoked_at else "active"
        print(f"{key.id}  {key.created_at:%Y-%m-%d}  {state:<7}  {key.name}")
    if not keys:
        print("no api keys")
    return 0


async def run_dead_jobs(session: AsyncSession, slug: str | None, limit: int) -> int:
    tenant_id = None
    if slug is not None:
        found = await get_tenant_by_slug(session, slug)
        if found is None:
            print(f"error: no tenant {slug!r}", file=sys.stderr)
            return 1
        tenant_id = found.id
    jobs = await dead_jobs(session, tenant_id=tenant_id, limit=limit)
    for job in jobs:
        since = f"{job.since:%Y-%m-%d %H:%M} UTC" if job.since else "-"
        print(f"{job.job_id}  {job.tenant_slug}  {job.filename}")
        print(f"   {job.error_code}: {job.error_message} (since {since})")
    if not jobs:
        print("no dead jobs")
    elif len(jobs) == limit:
        print(f"only the first {limit} are shown; use --limit for more")
    return 0


async def run_retry_jobs(sessions: Sessions, settings: Settings, job_ids: list[uuid.UUID]) -> int:
    queue = CeleryJobQueue(create_celery(settings), settings)
    problems = {
        RetryResult.NOT_FOUND: "no such job",
        RetryResult.NOT_DEAD: "not in the dead letter, so there is nothing to retry",
        RetryResult.ALREADY_REPAIRED: "its file was already repaired or replaced",
    }
    code = 0
    for job_id in job_ids:
        result = await retry_job(sessions, queue, job_id)
        if result in problems:
            print(f"error: {job_id}: {problems[result]}", file=sys.stderr)
            code = 1
        elif result is RetryResult.WAITING:
            print(f"{job_id}: in line; Redis is down, so the sweeper sends it later")
        else:
            print(f"{job_id}: sent")
    return code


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

            elif args.command in USER_COMMANDS:
                return await run_user_command(session, args)

            elif args.command == "ingest":
                if not args.path.is_file():
                    print(f"error: no such file {args.path}", file=sys.stderr)
                    return 1
                found = await get_tenant_by_slug(session, args.tenant)
                if found is None:
                    print(f"error: no tenant {args.tenant!r}", file=sys.stderr)
                    return 1
                try:
                    # Before anything is written: a missing key stops here (VD7).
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
                except DocumentCancelledError as error:
                    print(
                        "error: DOCUMENT_CANCELLED: this file belongs to a cancelled document. "
                        "To use it again, run: restore-document "
                        f"{error.document_id} --tenant {args.tenant}",
                        file=sys.stderr,
                    )
                    return 1
                except DocumentBusyError as error:
                    print(
                        "error: JOB_UNFINISHED: a worker still has this file "
                        f"(job {error.job_id}, {error.status}). Nothing was changed.",
                        file=sys.stderr,
                    )
                    return 1
                await session.commit()  # transaction 1: registration + chunks
                qdrant = create_client(settings)
                try:
                    indexed = await index_version(  # transaction 2 inside (VD5)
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

            elif args.command == "list-documents":
                return await run_list_documents(session, args.tenant, args.limit)
            elif args.command == "list-api-keys":
                return await run_list_api_keys(session, args.tenant)
            elif args.command in ("cancel-document", "restore-document"):
                return await run_cancellation(session, settings, args)
            elif args.command == "dead-jobs":
                return await run_dead_jobs(session, args.tenant, args.limit)
            elif args.command == "retry-job":
                return await run_retry_jobs(create_sessionmaker(engine), settings, args.job_ids)
            elif args.command == "search":
                return await run_search(session, settings, args.question, args.top_k)
            elif args.command == "ask":
                return await run_ask(session, settings, args.question, args.top_k)
            elif args.command == "evaluate":
                return await run_evaluate(session, settings, args)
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
