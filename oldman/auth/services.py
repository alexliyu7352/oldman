"""Authentication services shared by Web and non-Web applications."""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import StatementError

from oldman.auth.base import AbstractUser
from oldman.auth.contracts import UserModelContractError
from oldman.auth.registry import get_user_model
from oldman.auth.security import run_dummy_verification
from oldman.auth.settings import AuthSettings
from oldman.db.session import DatabaseManager
from oldman.db.session import db_manager as default_db_manager
from oldman.i18n import gettext_noop
from oldman.security import require_user_id
from oldman.utils.date import naive_utcnow


class UserIdentityError(ValueError):
    """Report an unavailable or unsupported configured User identity."""


def _auth_settings(auth_settings: AuthSettings | None) -> AuthSettings:
    """Resolve explicit settings or the Auth App instance bound at bootstrap."""
    if auth_settings is not None:
        return auth_settings

    from oldman.auth.apps import app as auth_app

    return auth_app.settings


def _db_manager(db_manager: DatabaseManager | None) -> DatabaseManager:
    """Resolve the process database singleton unless a manager was supplied."""
    return db_manager if db_manager is not None else default_db_manager


async def get_user_by_username(
    username: str,
    *,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> AbstractUser | None:
    """Return the configured User matching a normalized username."""
    normalized_username = username.strip()
    if not normalized_username:
        return None

    user_model = get_user_model(_auth_settings(auth_settings))
    manager = _db_manager(db_manager)
    async with manager.get_read_session() as session:
        result = await session.exec(select(user_model).where(user_model.username == normalized_username))
        return result.one_or_none()


async def get_user_by_id(
    user_id: int,
    *,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> AbstractUser | None:
    """Return the configured User for one integer database identity."""
    identity = require_user_id(user_id)
    user_model = get_user_model(_auth_settings(auth_settings))

    manager = _db_manager(db_manager)
    async with manager.get_read_session() as session:
        try:
            return await session.get(user_model, identity)
        except OverflowError:
            return None
        except StatementError as exc:
            # Some drivers wrap an out-of-range integer conversion rather than
            # raising OverflowError directly.
            if isinstance(exc.orig, OverflowError):
                return None
            raise


async def check_user_password(user: AbstractUser, raw_password: str) -> bool:
    """Whether the password is the user's, checked in a worker thread.

    校验一次密码要连续计算几十毫秒，直接在事件循环里算，这个 worker 的其他请求都得等。搬到线程里的是 ``user.check_password`` 本身，
    项目可以覆写它，但里面不能做异步操作，也不能访问数据库。
    """
    return bool(await asyncio.to_thread(user.check_password, raw_password))


async def set_user_password(user: AbstractUser, raw_password: str) -> None:
    """Hash a new password in a worker thread and put it on the user; the caller commits.

    与 ``check_user_password`` 同理。换掉已有账户的密码并写进数据库用 ``change_user_password``。
    """
    await asyncio.to_thread(user.set_password, raw_password)


async def authenticate_user(
    username: str,
    password: str,
    *,
    accept_inactive: bool = False,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> AbstractUser | None:
    """Authenticate one active User without applying staff authorization.

    With `accept_inactive` a disabled account whose password is right comes back too, and the caller
    decides what to do about it.
    """
    user = await get_user_by_username(
        username,
        auth_settings=auth_settings,
        db_manager=db_manager,
    )
    if user is None or not (accept_inactive or bool(user.is_active)):
        # Hash anyway, so that "no such account" takes as long to answer as "wrong
        # password". Skipping it would let a caller read the existence of a username off
        # the response time, which is what the single shared error message denies it.
        await asyncio.to_thread(run_dummy_verification, password)
        return None
    if not await check_user_password(user, password):
        return None
    return user


async def change_user_password(
    user_id: int,
    raw_password: str,
    *,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> AbstractUser | None:
    """Change one configured User password in a single write transaction."""
    identity = require_user_id(user_id)
    user_model = get_user_model(_auth_settings(auth_settings))

    manager = _db_manager(db_manager)
    async with manager.get_session() as session:
        try:
            user = await session.get(user_model, identity)
        except OverflowError:
            return None
        except StatementError as exc:
            if isinstance(exc.orig, OverflowError):
                return None
            raise
        if user is None:
            return None
        await set_user_password(user, raw_password)
        return user


def user_identity(user: AbstractUser) -> int:
    """Return one persisted User's integer primary-key value unchanged."""
    if not isinstance(user, AbstractUser):
        raise UserIdentityError("User must be an AbstractUser instance")
    identity = user.id
    if identity is None:
        raise UserIdentityError("User identity is not available before persistence")
    if isinstance(identity, bool) or not isinstance(identity, int):
        raise UserModelContractError("mapped User identity value must be an integer")
    return identity


async def touch_last_login(
    user_id: int,
    *,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> None:
    """Persist the current UTC time for one configured User identity."""
    identity = require_user_id(user_id)
    user_model = get_user_model(_auth_settings(auth_settings))

    manager = _db_manager(db_manager)
    async with manager.get_session() as session:
        try:
            user = await session.get(user_model, identity)
        except OverflowError:
            return
        except StatementError as exc:
            if isinstance(exc.orig, OverflowError):
                return
            raise
        if user is not None:
            # SQLAlchemy's portable DateTime column is timezone-naive here, so
            # store a naive value whose clock is explicitly UTC.
            user.last_login_at = naive_utcnow()


def has_staff_access(user: Any | None, *, require_superuser: bool = False) -> bool:
    """Return whether an active User satisfies the reusable staff policy."""
    if user is None or not bool(user.is_active) or not bool(user.is_staff):
        return False
    return not require_superuser or bool(user.is_superuser)


class UserManagementError(ValueError):
    """A rejected user-management operation (self-disable, deleting a superuser, ...).

    The message is the untranslated msgid, marked so `i18n extract` collects it; the views that
    show it pass it through `gettext` with the request.
    """


def user_identity_matches(user: Any, user_id: int | None) -> bool:
    """Compare one mapped User with the current integer Session identity."""
    if type(user_id) is not int:
        return False
    try:
        identity = user_identity(user)
    except UserIdentityError:
        return False
    return identity == user_id


def is_ordinary_user(user: Any) -> bool:
    """Neither staff nor superuser: the only accounts someone who is not a superuser may manage."""
    return not (bool(user.is_staff) or bool(user.is_superuser))


def set_user_active(user: Any, is_active: bool, *, current_user_id: int | None) -> None:
    """Change the active state without letting the current User disable itself."""
    if not is_active and user_identity_matches(user, current_user_id):
        raise UserManagementError(gettext_noop("cannot disable current user"))
    user.is_active = bool(is_active)


_ACCESS_FLAGS = ("is_active", "is_staff", "is_superuser")


def user_access_flags(user: Any) -> tuple[bool, ...]:
    """The flags a login copies when it opens: sessions and access tokens carry them.

    Once any of them changes, every login the user holds carries stale access. Code that
    saves a user compares this before and after, and ends the user's logins when it differs.
    """
    return tuple(bool(getattr(user, name)) for name in _ACCESS_FLAGS)


def validate_user_delete(user: Any, *, current_user_id: int | None) -> None:
    """Reject deleting the current User or any superuser."""
    if user_identity_matches(user, current_user_id):
        raise UserManagementError(gettext_noop("cannot delete current user"))
    if bool(user.is_superuser):
        raise UserManagementError(gettext_noop("cannot delete superuser"))


def normalize_email(value: str | None) -> str | None:
    """One spelling per address: stripped and lowercased; blank becomes None. Every writer of User.email uses it."""
    if value is None:
        return None
    normalized = value.strip().lower()
    return normalized or None


async def ensure_superuser(
    username: str,
    password: str,
    email: str | None = None,
    *,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
) -> AbstractUser:
    """Create or update one configured User as an active superuser."""
    normalized_username = username.strip()
    if not normalized_username:
        raise ValueError("Superuser username must not be blank")

    user_model = get_user_model(_auth_settings(auth_settings))
    manager = _db_manager(db_manager)
    async with manager.get_session() as session:
        result = await session.exec(select(user_model).where(user_model.username == normalized_username))
        user = result.one_or_none()
        created = user is None
        if created:
            user = user_model(username=normalized_username)
            session.add(user)

        if email:
            user.email = normalize_email(email)
        if created:
            user.display_name = normalized_username
        user.is_active = True
        user.is_staff = True
        user.is_superuser = True
        if created or password:
            user.set_password(password)
        return user


__all__ = [
    "UserIdentityError",
    "authenticate_user",
    "change_user_password",
    "check_user_password",
    "ensure_superuser",
    "UserManagementError",
    "normalize_email",
    "set_user_active",
    "set_user_password",
    "user_identity_matches",
    "validate_user_delete",
    "get_user_by_id",
    "get_user_by_username",
    "has_staff_access",
    "is_ordinary_user",
    "touch_last_login",
    "user_access_flags",
    "user_identity",
]
