"""Who is making a request, and how they proved it."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

from oldman.web.session.base import SessionData, attached_session

SESSION_METHOD = "session"


class AnonymousUser:
    """No one. Every permission answers no, whatever else the request carries."""

    __slots__ = ()

    id: None = None
    username = ""
    display_name = ""
    is_authenticated = False
    is_anonymous = True
    is_active = False
    is_staff = False
    is_superuser = False
    role_ids: tuple[int, ...] = ()

    def __repr__(self) -> str:
        return "<AnonymousUser>"


#: The one anonymous user; compare with ``is`` or read ``is_authenticated``.
ANONYMOUS_USER = AnonymousUser()


@dataclass(frozen=True, slots=True)
class RequestUser:
    """A signed-in user as the request knows them: a snapshot, not a database row.

    The snapshot is taken where the credential was issued — at login for a session, at
    signing for a token — and nothing here reads the database again. A change to the user
    reaches requests through revocation: the session or token carrying the old snapshot
    stops being accepted. Code that needs the full row loads it by ``id``.
    """

    id: int
    username: str
    display_name: str = ""
    is_staff: bool = False
    is_superuser: bool = False
    #: The roles held when the credential was issued; permissions come from them.
    role_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if type(self.id) is not int:
            raise TypeError("RequestUser.id must be an int")

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False

    @property
    def is_active(self) -> bool:
        # Inactive users are never authenticated, so a RequestUser always is.
        return True


@dataclass(frozen=True, slots=True)
class Authentication:
    """How the request proved who, or what, it is.

    ``user`` is the signed-in user, or anonymous when the caller is not a user at all — a
    service holding an API key, a network on an allowlist. ``caller`` then names which one.
    ``ambient`` says whether a browser attaches the credential by itself (a cookie, cached
    HTTP Basic, the client's address): such a credential can be carried by a forged
    cross-site request, so CSRF protection still applies. The default is the safe answer.
    ``claims`` are those of an access token, the same object for every request with that token:
    to be read, not changed.
    """

    method: str
    user: RequestUser | AnonymousUser = ANONYMOUS_USER
    caller: str | None = None
    ambient: bool = True
    claims: Mapping[str, Any] | None = None


class Authenticator(Protocol):
    """One way of recognizing a request's credential.

    ``authenticate`` returns None when the request carries no credential of this kind, or
    one it does not accept; the next method is then tried. It never answers the request —
    deciding what an unauthenticated caller may do is the permission layer's job. It may be
    ``async def``; a method that waits for nothing is cheaper as a plain function.
    """

    name: str

    def authenticate(self, request: Any) -> Authentication | None | Awaitable[Authentication | None]: ...


def session_authentication(session: Any) -> Authentication | None:
    """What a signed-in browser session proves, or None when it signs no one in.

    The cookie travels with every request the browser makes, forged or not, so the
    result is ambient and CSRF protection stays on.

    算不算登录由会话自己的 ``is_authenticated()`` 决定：项目的会话模型可以要求更多（例如第二因素）；它把没有用户的访客也算进去时，
    仍然没有用户可言。
    """
    if not isinstance(session, SessionData) or not session.is_authenticated() or session.user_id is None:
        return None
    return _signed_in(
        session.user_id,
        session.username,
        session.display_name or session.username,
        session.is_staff,
        session.is_superuser,
        tuple(session.role_ids),
    )


@lru_cache(maxsize=1024)  # by the values of the user: making a frozen dataclass costs a tenth of a request, and it cannot be changed
def _signed_in(*fields: Any) -> Authentication:
    return Authentication(method=SESSION_METHOD, user=RequestUser(*fields), ambient=True)


def user_from_session(session: Any) -> RequestUser | AnonymousUser:
    """The user a browser session signs in, or anonymous."""
    auth = session_authentication(session)
    return ANONYMOUS_USER if auth is None else auth.user


_REQUEST_USERS = (RequestUser, AnonymousUser)


def request_user(request: Any) -> RequestUser | AnonymousUser:
    """The user recorded for this request, by the session or by whoever asked who is calling.

    Where no method is configured — a bare server application with only the Session extension,
    a test that builds a request by hand — the session, if any, answers. Where some are and
    nobody has asked them, there is no answer yet: that raises rather than passing a caller
    with a valid credential off as anonymous.

    项目可以把自己的对象（例如用户的数据行）放在 ``ctx.user`` 上给视图用，权限仍按认证方式给出的人判断；
    要换成另一个人，写 ``RequestUser`` 或 ``ANONYMOUS_USER``。
    """
    ctx = getattr(request, "ctx", None)
    user = getattr(ctx, "user", None)
    if isinstance(user, _REQUEST_USERS):
        return user
    if user is not None:
        auth = getattr(ctx, "auth", None)
        if isinstance(auth, Authentication):
            return auth.user
    elif getattr(getattr(getattr(request, "app", None), "ctx", None), "authentication", None) is not None:
        raise RuntimeError(
            "Nobody has asked who is calling: use a decorator of oldman.web.auth, or await "
            "oldman.web.authentication.authenticate_request(request) before reading the user"
        )
    return user_from_session(attached_session(request))


def record_authentication(request: Any, authentication: Authentication | None) -> None:
    """Set ``request.ctx.user`` and ``request.ctx.auth`` from one authentication, or anonymous.

    What is on the request already counts as the answer: every permission check goes by it, whoever
    wrote it, and asks no method. So a middleware can turn away or replace the caller for the whole request.
    """
    ctx = request.ctx  # recognize() writes the same two attributes by itself
    ctx.user = ANONYMOUS_USER if authentication is None else authentication.user
    ctx.auth = authentication


def exempt_from_csrf(request: Any) -> bool:
    """Whether this request authenticated with a credential a forged request cannot carry.

    A bearer token or an API key in a header is attached by the client on purpose, never
    by the browser on its own, so a cross-site form cannot send it. A signed-in browser
    session on the same request keeps its protection whatever else came along: the
    session is what a forged request would be riding on.
    """
    ctx = getattr(request, "ctx", None)
    auth = getattr(ctx, "auth", None)
    if not isinstance(auth, Authentication) or auth.ambient:
        return False
    return user_from_session(attached_session(request)).is_anonymous


__all__ = [
    "ANONYMOUS_USER",
    "AnonymousUser",
    "Authentication",
    "Authenticator",
    "RequestUser",
    "SESSION_METHOD",
    "exempt_from_csrf",
    "record_authentication",
    "request_user",
    "session_authentication",
    "user_from_session",
]
