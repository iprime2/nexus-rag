"""The commands for people: create, list, new password, block (login spec, rule 2).

Part of ``python -m app.cli``. There is no default person and no default password: the
first admin is created here by hand (ADR-0017, WA6).
"""

import argparse
import getpass
import sys

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import hash_password, why_refused
from app.auth.service import get_tenant_by_slug
from app.auth.users import block_user, change_password, get_user, list_users, normalize_email
from app.db.models import Tenant, User, UserRole

COMMANDS = frozenset({"create-user", "list-users", "set-password", "block-user"})


class _InputError(Exception):
    """Something the operator can put right. The text is shown as it is."""


def add_user_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    create = commands.add_parser("create-user", help="add a person who logs in with a password")
    create.add_argument("--tenant", required=True, help="tenant slug")
    create.add_argument("--email", required=True)
    create.add_argument("--role", required=True, choices=[role.value for role in UserRole])

    users = commands.add_parser("list-users", help="list a tenant's people: date, role, state")
    users.add_argument("--tenant", required=True, help="tenant slug")

    password = commands.add_parser(
        "set-password", help="give a person a new password; logs them out everywhere"
    )
    password.add_argument("--email", required=True)

    block = commands.add_parser("block-user", help="a person can't log in any more, at once")
    block.add_argument("--email", required=True)
    block.add_argument("--undo", action="store_true", help="let the person log in again")


async def run_user_command(session: AsyncSession, args: argparse.Namespace) -> int:
    try:
        if args.command == "create-user":
            await _create(session, args.tenant, args.email, args.role)
        elif args.command == "list-users":
            await _list(session, args.tenant)
        elif args.command == "set-password":
            await _set_password(session, args.email)
        else:
            await _block(session, args.email, undo=args.undo)
    except _InputError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


async def _create(session: AsyncSession, slug: str, typed_email: str, role: str) -> None:
    tenant = await _tenant(session, slug)
    email = normalize_email(typed_email)
    if email is None:
        raise _InputError(f"{typed_email!r} is not an email address")
    if await get_user(session, email):
        raise _InputError(f"{email} already has an account")
    user = User(tenant_id=tenant.id, email=email, role=role)
    user.password_hash = _ask_password(email, tenant.slug)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as error:  # created by somebody else while the password was typed
        raise _InputError(f"{email} already has an account") from error
    print(f"created {role} {email} for {tenant.slug}")


async def _list(session: AsyncSession, slug: str) -> None:
    users = await list_users(session, (await _tenant(session, slug)).id)
    for user in users:
        state = "blocked" if user.blocked_at else "active"
        print(f"{user.created_at:%Y-%m-%d}  {user.role:<6}  {state:<7}  {user.email}")
    if not users:
        print("no users")


async def _set_password(session: AsyncSession, typed_email: str) -> None:
    user = await _user(session, typed_email)
    tenant = await session.get_one(Tenant, user.tenant_id)
    await change_password(session, user, _ask_password(user.email, tenant.slug))
    await session.commit()
    print(f"new password set for {user.email}; logged out everywhere")
    if user.blocked_at:
        print("still blocked; to let the person in: block-user --undo")


async def _block(session: AsyncSession, typed_email: str, *, undo: bool) -> None:
    user = await _user(session, typed_email)
    if undo:
        user.blocked_at = None
    else:
        await block_user(session, user)
    await session.commit()
    print(f"{user.email} can log in again" if undo else f"blocked {user.email}; logged out")


async def _tenant(session: AsyncSession, slug: str) -> Tenant:
    tenant = await get_tenant_by_slug(session, slug)
    if tenant is None:
        raise _InputError(f"no tenant {slug!r}")
    return tenant


async def _user(session: AsyncSession, typed_email: str) -> User:
    user = await get_user(session, normalize_email(typed_email) or "")
    if user is None:
        raise _InputError(f"no user {typed_email!r}")
    return user


def _ask_password(email: str, slug: str) -> str:
    """Typed hidden and twice, or one line on stdin for scripts. Returns only the hash.

    Never an argument: arguments stay in the shell's history and are visible to other
    programs on the machine.
    """
    if sys.stdin.isatty():
        password = getpass.getpass("New password (at least 15 characters): ")
        if getpass.getpass("The same again: ") != password:
            raise _InputError("the two passwords are different; nothing was changed")
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    refused = why_refused(password, email=email, tenant_slug=slug)
    if refused:
        raise _InputError(refused)
    return hash_password(password)
