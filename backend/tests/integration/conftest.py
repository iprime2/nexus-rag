"""Integration-test fixtures: a real Postgres database per test session.

Connection details come from ``NEXUS_*`` environment variables or a local
``.env`` (copy ``.env.example``), pointing at ``docker compose up -d`` services
locally or at service containers in CI. Each
run creates a brand-new database ``nexus_test_<random>``, migrates it with
Alembic (the same migrations production uses), and drops it at the end. Runs
never see each other's data, and the developer's own ``nexus`` database is
never touched.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
from app.core.config import Environment, Settings
from app.db.base import Base
from app.db.session import create_engine, create_sessionmaker
from app.storage.s3 import create_s3_client, ensure_bucket
from app.vectorstore.qdrant import create_client, ensure_collection
from tests.integration.factories import make_tenant

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

PROJECT_ROOT = Path(__file__).parents[2]


def alembic_config() -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["configure_logging"] = False  # keep pytest's log capture intact
    return config


def run_alembic(settings: Settings, action: str, revision: str) -> None:
    """Run `alembic upgrade|downgrade <revision>` against the given database."""
    engine = create_sync_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            config = alembic_config()
            config.attributes["connection"] = connection
            getattr(command, action)(config, revision)
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def db_settings() -> Iterator[Settings]:
    base = Settings(environment=Environment.TEST)  # reads env vars and .env, if present
    test_db = f"nexus_test_{uuid.uuid4().hex[:12]}"

    # CREATE/DROP DATABASE can't run inside a transaction, so use AUTOCOMMIT,
    # connected to the default "postgres" maintenance database.
    admin = create_sync_engine(
        base.database_url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{test_db}"'))

    settings = base.model_copy(update={"postgres_db": test_db})
    run_alembic(settings, "upgrade", "head")
    try:
        yield settings
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="session")
def cleanup_engine(db_settings: Settings) -> Iterator[Engine]:
    engine = create_sync_engine(db_settings.database_url)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def empty_tables_afterwards(cleanup_engine: Engine) -> Iterator[None]:
    """Each test leaves empty tables behind, whichever way it wrote to them.

    Autouse, because a test that only runs the CLI opens its own connections and
    would otherwise leave rows for whichever test comes next.
    """
    yield
    # One TRUNCATE over every model table handles foreign keys between them
    # (cheap at this size; revisit when tables grow).
    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    with cleanup_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables}"))


@pytest.fixture
async def engine(db_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(db_settings)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session_factory(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    yield create_sessionmaker(engine)


# Shared by the ingest tests (W2b CLI path and H1 uploads).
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
async def tenant_id(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[uuid.UUID]:
    async with session_factory() as session:
        tenant = await make_tenant(session)
        await session.commit()
        yield tenant.id


@pytest.fixture
async def vector_settings(db_settings: Settings) -> AsyncIterator[Settings]:
    """Settings with a Qdrant collection and alias of this test's own (W4).

    A random prefix keeps tests away from a developer's ``chunks`` data and
    from each other; the collection and alias are removed afterwards.
    """
    settings = db_settings.model_copy(
        update={"qdrant_collection_prefix": f"t_{uuid.uuid4().hex[:10]}"}
    )
    client = create_client(settings)
    await ensure_collection(client, settings.vector_store)
    try:
        yield settings
    finally:
        await client.delete_collection(settings.vector_store.collection)  # drops its alias too
        await client.close()
