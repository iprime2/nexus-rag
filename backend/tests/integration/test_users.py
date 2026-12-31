"""The commands for people (login spec, rules 1, 2, 3 and 9). S1: nobody can log in yet."""

import asyncio
import io
import uuid
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.passwords import verify_password
from app.auth.users import email_hash
from app.cli import main as cli_main
from app.core.config import Settings
from app.db.models import LoginFailure, Tenant, User, UserSession
from tests.integration.factories import make_tenant

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
Cli = Callable[..., Awaitable[tuple[int, str, str]]]
PASSWORD = "green torque wrench 7"  # noqa: S105 - only for these tests
OTHER = "seven yellow ladders"


@pytest.fixture
def cli(
    db_settings: Settings, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Cli:
    async def run(*args: str, typed: str = "") -> tuple[int, str, str]:
        monkeypatch.setattr("sys.stdin", io.StringIO(typed))
        code = await asyncio.to_thread(cli_main, list(args), db_settings)
        printed = capsys.readouterr()
        return code, printed.out, printed.err

    return run


@pytest.fixture
async def tenant(session_factory: Factory) -> Tenant:
    async with session_factory.begin() as session:
        return await make_tenant(session)


async def create(cli: Cli, tenant: Tenant, email: str, role: str = "admin") -> tuple[int, str, str]:
    return await cli(
        "create-user", "--tenant", tenant.slug, "--email", email, "--role", role, typed=PASSWORD
    )


async def the_user(factory: Factory) -> User:
    async with factory() as session:
        return (await session.scalars(select(User))).one()


async def add_session_and_failures(factory: Factory, user: User) -> None:
    async with factory.begin() as session:
        session.add(UserSession(token_hash=b"x" * 32, user_id=user.id))
        session.add(LoginFailure(email_hash=email_hash(user.email), failures=5))


async def count(factory: Factory, model: type) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_create_user_stores_a_hash_and_shows_neither(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    code, out, err = await create(cli, tenant, " Sara@SkyBridge.example ", role="member")

    assert code == 0
    user = await the_user(session_factory)
    assert (user.email, user.role, user.tenant_id) == (
        "sara@skybridge.example",
        "member",
        tenant.id,
    )
    assert verify_password(user.password_hash, PASSWORD)
    for secret in (PASSWORD, user.password_hash, "argon2"):
        assert secret not in out + err


async def test_one_email_is_one_person_also_in_another_company(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    async with session_factory.begin() as session:
        other = await make_tenant(session)
    await create(cli, tenant, "sara@skybridge.example")

    code, _, err = await create(cli, other, "SARA@skybridge.example")

    assert code == 1
    assert "already" in err
    assert await count(session_factory, User) == 1


@pytest.mark.parametrize(
    ("email", "typed", "message"),
    [
        ("sara@skybridge.example", "Summer2026!", "at least 15"),
        ("sara@skybridge.example", "", "at least 15"),
        ("sara", PASSWORD, "email"),
        ("sara lee@skybridge.example", PASSWORD, "email"),
    ],
)
async def test_create_user_refuses_bad_input(
    cli: Cli, tenant: Tenant, session_factory: Factory, email: str, typed: str, message: str
) -> None:
    code, _, err = await cli(
        "create-user", "--tenant", tenant.slug, "--email", email, "--role", "admin", typed=typed
    )
    assert code == 1
    assert message in err
    assert await count(session_factory, User) == 0


async def test_an_unknown_company_or_role_is_an_error(cli: Cli, tenant: Tenant) -> None:
    code, _, err = await cli(
        "create-user", "--tenant", "nobody", "--email", "a@b.example", "--role", "admin"
    )
    assert code == 1
    assert "nobody" in err
    with pytest.raises(SystemExit):
        await create(cli, tenant, "a@b.example", role="owner")


async def test_list_users_shows_one_company_without_hashes(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    async with session_factory.begin() as session:
        other = await make_tenant(session)
    await create(cli, tenant, "sara@skybridge.example", role="member")
    await create(cli, tenant, "quality@skybridge.example")
    await create(cli, other, "someone@else.example")
    await cli("block-user", "--email", "sara@skybridge.example")

    code, out, _ = await cli("list-users", "--tenant", tenant.slug)

    assert code == 0
    lines = {line.split()[-1]: line for line in out.splitlines() if "@" in line}
    assert set(lines) == {"sara@skybridge.example", "quality@skybridge.example"}
    assert "member" in lines["sara@skybridge.example"]
    assert "blocked" in lines["sara@skybridge.example"]
    assert "admin" in lines["quality@skybridge.example"]
    assert "blocked" not in lines["quality@skybridge.example"]
    assert "argon2" not in out


async def test_blocking_ends_every_session_and_can_be_undone(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    await create(cli, tenant, "sara@skybridge.example")
    await add_session_and_failures(session_factory, await the_user(session_factory))

    code, _, _ = await cli("block-user", "--email", "Sara@skybridge.example")

    assert code == 0
    assert (await the_user(session_factory)).blocked_at is not None
    assert await count(session_factory, UserSession) == 0

    code, _, _ = await cli("block-user", "--email", "sara@skybridge.example", "--undo")

    assert code == 0
    assert (await the_user(session_factory)).blocked_at is None


async def test_a_new_password_ends_every_session_and_the_pause(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    await create(cli, tenant, "sara@skybridge.example")
    await add_session_and_failures(session_factory, await the_user(session_factory))

    code, _, _ = await cli("set-password", "--email", "sara@skybridge.example", typed=OTHER)

    assert code == 0
    user = await the_user(session_factory)
    assert verify_password(user.password_hash, OTHER)
    assert not verify_password(user.password_hash, PASSWORD)
    assert await count(session_factory, UserSession) == 0
    assert await count(session_factory, LoginFailure) == 0


async def test_a_refused_new_password_changes_nothing(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    await create(cli, tenant, "sara@skybridge.example")
    await add_session_and_failures(session_factory, await the_user(session_factory))

    code, _, err = await cli("set-password", "--email", "sara@skybridge.example", typed="short")

    assert code == 1
    assert "at least 15" in err
    assert verify_password((await the_user(session_factory)).password_hash, PASSWORD)
    assert await count(session_factory, UserSession) == 1


async def test_an_unknown_person_is_an_error(cli: Cli, tenant: Tenant) -> None:
    for command in ("set-password", "block-user"):
        code, _, err = await cli(command, "--email", "nobody@b.example", typed=PASSWORD)
        assert code == 1
        assert "nobody@b.example" in err


@pytest.mark.parametrize(
    "change",
    ["email = 'Sara@skybridge.example'", "role = 'owner'", "tenant_id = gen_random_uuid()"],
)
async def test_the_database_refuses_what_the_code_should_never_write(
    cli: Cli, tenant: Tenant, session_factory: Factory, change: str
) -> None:
    await create(cli, tenant, "sara@skybridge.example")
    with pytest.raises(IntegrityError):
        async with session_factory.begin() as session:
            await session.execute(text(f"UPDATE users SET {change}"))  # noqa: S608 - fixed text


async def test_deleting_a_company_deletes_its_people_and_their_sessions(
    cli: Cli, tenant: Tenant, session_factory: Factory
) -> None:
    await create(cli, tenant, "sara@skybridge.example")
    await add_session_and_failures(session_factory, await the_user(session_factory))
    async with session_factory.begin() as session:
        await session.execute(
            text("DELETE FROM tenants WHERE id = :id"), {"id": uuid.UUID(str(tenant.id))}
        )
    assert await count(session_factory, User) == 0
    assert await count(session_factory, UserSession) == 0
