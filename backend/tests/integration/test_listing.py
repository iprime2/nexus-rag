"""``list-documents`` and ``list-api-keys`` (l3-8, docs/specs/handover-demo.md, rules 1 to 3).

An operator needs a document's number to cancel it and a key's number to block it.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.service import issue_api_key, revoke_api_key
from app.cli import main as cli_main
from app.core.config import Settings
from app.db.models import Tenant
from tests.integration.factories import make_document, make_tenant, make_version

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
Cli = Callable[..., Awaitable[tuple[int, str, str]]]
START = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def cli(db_settings: Settings, capsys: pytest.CaptureFixture[str]) -> Cli:
    async def run(*args: str) -> tuple[int, str, str]:
        code = await asyncio.to_thread(cli_main, list(args), db_settings)
        printed = capsys.readouterr()
        return code, printed.out, printed.err

    return run


async def new_tenant(factory: Factory) -> Tenant:
    async with factory.begin() as session:
        return await make_tenant(session)


async def add(  # one document with one version per status; ``current`` is the version in use
    factory: Factory,
    tenant: Tenant,
    title: str,
    *versions: str,
    current: int | None = None,
    status: str = "ACTIVE",
    day: int = 0,
) -> uuid.UUID:
    async with factory.begin() as session:
        document = await make_document(session, tenant.id)
        document.title, document.status = title, status
        document.created_at = START + timedelta(days=day)
        for number, version_status in enumerate(versions, start=1):
            version = await make_version(
                session, tenant.id, document.id, version_number=number, status=version_status
            )
            if number == current:
                document.current_version_id = version.id
    return document.id


async def test_1_each_document_shows_its_number_and_state(
    session_factory: Factory, cli: Cli
) -> None:
    tenant = await new_tenant(session_factory)
    expected = {
        await add(session_factory, tenant, "Good", "ACTIVE", current=1, day=1): "used for answers",
        await add(session_factory, tenant, "Waiting", "PROCESSING", day=2): "not ready yet",
        await add(
            session_factory, tenant, "Old", "ACTIVE", current=1, status="CANCELLED", day=3
        ): "cancelled",
        await add(session_factory, tenant, "Broken", "FAILED", day=4): "failed",
        # A new version that isn't ready, or failed, doesn't stop the one in use.
        await add(
            session_factory, tenant, "Renewed", "ACTIVE", "PROCESSING", current=1, day=5
        ): "used for answers",
        await add(
            session_factory, tenant, "Kept", "ACTIVE", "FAILED", current=1, day=6
        ): "used for answers",
        # An earlier failure doesn't hide that the file was uploaded again.
        await add(session_factory, tenant, "Again", "FAILED", "PENDING", day=7): "not ready yet",
    }

    code, out, _ = await cli("list-documents", "--tenant", tenant.slug)

    lines = out.splitlines()
    assert code == 0 and len(lines) == len(expected)
    newest_first = list(reversed(expected.items()))
    for line, (document_id, state) in zip(lines, newest_first, strict=True):
        assert line.startswith(str(document_id)) and f"  {state}  " in line
    assert "2026-12-02" in lines[-1] and lines[-1].endswith("Good")


async def test_2_a_customer_sees_nothing_of_another(session_factory: Factory, cli: Cli) -> None:
    tenant_a, tenant_b = await new_tenant(session_factory), await new_tenant(session_factory)
    await add(session_factory, tenant_a, "Secret", "ACTIVE", current=1)
    async with session_factory.begin() as session:
        await issue_api_key(session, tenant_a.id, "key-of-a")

    assert await cli("list-documents", "--tenant", tenant_b.slug) == (0, "no documents\n", "")
    assert await cli("list-api-keys", "--tenant", tenant_b.slug) == (0, "no api keys\n", "")
    assert "Secret" in (await cli("list-documents", "--tenant", tenant_a.slug))[1]
    assert "key-of-a" in (await cli("list-api-keys", "--tenant", tenant_a.slug))[1]


@pytest.mark.parametrize("command", ["list-documents", "list-api-keys"])
async def test_3_an_unknown_customer_is_an_error(cli: Cli, command: str) -> None:
    assert await cli(command, "--tenant", "nobody") == (1, "", "error: no tenant 'nobody'\n")


async def test_4_a_cut_list_says_so(session_factory: Factory, cli: Cli) -> None:
    tenant = await new_tenant(session_factory)
    for day in range(3):
        await add(session_factory, tenant, f"Guide {day}", "ACTIVE", current=1, day=day)

    _, out, _ = await cli("list-documents", "--tenant", tenant.slug, "--limit", "2")
    assert "Guide 2" in out and "Guide 1" in out and "Guide 0" not in out
    assert "only the newest 2 are shown" in out
    _, out, _ = await cli("list-documents", "--tenant", tenant.slug, "--limit", "3")
    assert len(out.splitlines()) == 3  # complete: no note
    with pytest.raises(SystemExit):
        await cli("list-documents", "--tenant", tenant.slug, "--limit", "0")


async def test_5_keys_are_listed_without_the_key(session_factory: Factory, cli: Cli) -> None:
    tenant = await new_tenant(session_factory)
    async with session_factory.begin() as session:
        gone = await issue_api_key(session, tenant.id, "left-in-november")
        works = await issue_api_key(session, tenant.id, "hangar-2")
        gone.api_key.created_at, works.api_key.created_at = START, START + timedelta(days=1)
        await session.flush()
        await revoke_api_key(session, gone.api_key.id)

    code, out, _ = await cli("list-api-keys", "--tenant", tenant.slug)

    assert code == 0
    first, second = out.splitlines()
    assert first.split() == [str(works.api_key.id), "2026-12-02", "active", "hangar-2"]
    assert second.split() == [str(gone.api_key.id), "2026-12-01", "revoked", "left-in-november"]
    for issued in (gone, works):
        assert issued.api_key.key_prefix not in out and issued.api_key.key_hash.hex() not in out
