"""People who log in (docs/specs/login-and-rights.md). Business logic, no HTTP.

Like ``service.py``: functions take an ``AsyncSession`` and leave committing to the
caller, so "new password" and "end every session" happen together or not at all.
"""

import hashlib
import re
import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LoginFailure, User, UserSession

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def normalize_email(text: str) -> str | None:
    """Lower case, no spaces around it; ``None`` when it can't be an email.

    Only the shape is checked. Whether the address exists shows when somebody writes to it.
    """
    email = text.strip().lower()
    return email if len(email) <= 254 and _EMAIL.fullmatch(email) else None


def email_hash(email: str) -> bytes:
    """The key of ``login_failures``. Hashed, because people sometimes type their
    password into the email field, and that table also keeps unknown emails."""
    return hashlib.sha256(email.encode()).digest()


async def get_user(session: AsyncSession, email: str) -> User | None:
    user: User | None = await session.scalar(select(User).where(User.email == email))
    return user


async def list_users(session: AsyncSession, tenant_id: uuid.UUID) -> Sequence[User]:
    users = await session.scalars(
        select(User).where(User.tenant_id == tenant_id).order_by(User.email)
    )
    return users.all()


async def change_password(session: AsyncSession, user: User, password_hash: str) -> None:
    """Also ends every session (rule 9) and the pause after wrong tries (rule 6)."""
    user.password_hash = password_hash
    await _end_sessions(session, user)
    await session.execute(
        delete(LoginFailure).where(LoginFailure.email_hash == email_hash(user.email))
    )


async def block_user(session: AsyncSession, user: User) -> None:
    user.blocked_at = func.now()
    await _end_sessions(session, user)


async def _end_sessions(session: AsyncSession, user: User) -> None:
    await session.execute(delete(UserSession).where(UserSession.user_id == user.id))
