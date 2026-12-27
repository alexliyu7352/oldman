"""Build the configured authentication methods, and ask them who is calling.

Nobody is recognized until somebody asks: the decorators and views of ``oldman.web.auth`` and
``oldman.web.http``, a permission check, or a view that awaits :func:`authenticate_request`. A
request to an endpoint that does not ask pays nothing for the methods a service lists. Sessions
are the exception: the cookie was read already, so their user is on every request.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any

from oldman_server import Request

from oldman.utils.module_loading import build_configured
from oldman.web.authentication.api_key import APIKeyAuthentication
from oldman.web.authentication.base import AnonymousUser, Authentication, Authenticator, record_authentication
from oldman.web.authentication.http_basic import HTTPBasicAuthentication
from oldman.web.authentication.ip_allowlist import IP_ALLOWLIST_METHOD, IPAllowlistAuthentication
from oldman.web.authentication.jwt import JWTAuthentication
from oldman.web.authentication.session import SessionAuthentication, session_authentication

#: Methods a service names by a bare word in ``web.auth.authenticators``; anything else
#: there is an import path to a project's own class.
BUILTIN_AUTHENTICATORS: dict[str, Callable[[], Authenticator]] = {
    "session": SessionAuthentication,
    "jwt": JWTAuthentication,
    "api_key": APIKeyAuthentication,
    "http_basic": HTTPBasicAuthentication,
    "ip_allowlist": IPAllowlistAuthentication,
}


def resolve_authenticators(names: Sequence[str] | None, *, session_enabled: bool) -> tuple[Authenticator, ...]:
    """Build the methods a service tries, in the order they are listed.

    Leaving the list unset means the session alone when sessions are on, and nothing when
    they are off: no method runs that a deployment did not choose. Listing ``session``
    without the Session middleware is refused at startup rather than never matching, and so
    is ``ip_allowlist`` anywhere but last.
    """
    selected = list(names) if names is not None else (["session"] if session_enabled else [])
    if "session" in selected and not session_enabled:
        raise ValueError("web.auth.authenticators lists 'session' but web.session.enabled is false")
    if IP_ALLOWLIST_METHOD in selected and selected[-1] != IP_ALLOWLIST_METHOD:
        # Tried first, an allowed address would stand in for the session or token the same request carries.
        raise ValueError("web.auth.authenticators must list 'ip_allowlist' last")
    authenticators = build_configured(selected, BUILTIN_AUTHENTICATORS, setting="web.auth.authenticators")
    for name, authenticator in zip(selected, authenticators, strict=True):
        if not isinstance(getattr(authenticator, "name", None), str) or not callable(getattr(authenticator, "authenticate", None)):
            raise TypeError(f"{name!r} does not build an authenticator: it needs a name and authenticate(request)")
    return tuple(authenticators)


def install_authentication(app: Any, authenticators: Sequence[Authenticator], *, session_enabled: bool) -> None:
    """Give an application its methods; with sessions on, every request also gets its session's user.

    Request middleware runs in registration order, so this has to come after the Session middleware.

    没有任何识别方法时什么也不装：这样的服务没有登录者可言，``request.ctx`` 上也就没有 ``user`` 和 ``auth``。
    """
    methods: tuple[Authenticator, ...] = tuple(authenticators)
    if not methods:
        return
    app.ctx.authentication = tuple(method.authenticate for method in methods)
    if not session_enabled:
        return
    # A service that does not list ``session`` takes no session as proof of anything.
    session = next((method for method in methods if isinstance(method, SessionAuthentication)), None)

    def record(request: Any, auth: Authentication | None) -> None:
        if session is methods[0] and (auth is not None or len(methods) == 1):
            record_authentication(request, auth)
            return
        # The other methods have not been asked: this is the user until somebody does.
        ctx = request.ctx
        ctx.user = ctx.unasked_user = _NOBODY_YET if auth is None else auth.user
        ctx.auth = auth

    def record_session_user(request: Any) -> Awaitable[None] | None:
        # Asked like every other method: a project's subclass may take a session only under conditions of its own.
        auth = None if session is None else session.authenticate(request)
        if auth is None or isinstance(auth, Authentication):
            return record(request, auth)
        return record_later(request, auth)

    async def record_later(request: Any, pending: Awaitable[Authentication | None]) -> None:
        record(request, await pending)

    app.register_middleware(record_session_user, "request")


#: The user of a request without a signed-in session while the other methods have not been asked. Never
#: the object of an answer: ``ANONYMOUS_USER`` is what they, or a middleware turning the caller away, write.
_NOBODY_YET = AnonymousUser()


def _answered(ctx: Any) -> bool:
    """Whether the user on this context is the answer, and not the session's while other methods are still to be asked.

    看的是「``ctx`` 上写着谁」，不管是谁写的：识别方法、项目自己的中间件，还是单元测试手工组的请求。
    """
    user = getattr(ctx, "user", None)
    return user is not None and user is not getattr(ctx, "unasked_user", None)


def recognize(request: Any) -> Authentication | None | Awaitable[Authentication | None]:
    """Who this request proves to be, or an awaitable of it when a method has to wait.

    What is recognized is recorded on ``request.ctx``; a request nothing recognizes is left
    untouched, so that turning it away costs no more than looking for the credential. Code
    that goes on with such a request asks through :func:`authenticate_request`.
    """
    if not isinstance(request, Request):  # built by hand in a unit test: there is no method to ask
        ctx = getattr(request, "ctx", None)
        return getattr(ctx, "auth", None) if _answered(ctx) else session_authentication(getattr(ctx, "session", None))
    ctx = request._ctx  # as in existing_context, without its call: every refused request comes through here
    if ctx is not None and _answered(ctx):
        return getattr(ctx, "auth", None)
    try:
        configured = request.app.ctx.authentication
    except AttributeError:  # a bare server application
        return session_authentication(getattr(ctx, "session", None))
    methods = iter(configured)
    for authenticate in methods:
        found = authenticate(request)
        if found is None:
            continue
        if isinstance(found, Authentication):
            record_authentication(request, found)
            return found
        return _recognize_waiting(request, found, methods)
    return None


async def _recognize_waiting(
    request: Any,
    pending: Awaitable[Authentication | None],
    methods: Iterator[Callable[[Any], Any]],
) -> Authentication | None:
    """Wait for one method's answer, then go on with the methods behind it."""
    found = await pending
    while found is None:
        authenticate = next(methods, None)
        if authenticate is None:
            return None
        found = authenticate(request)
        if found is not None and not isinstance(found, Authentication):
            found = await found
    record_authentication(request, found)
    return found


async def authenticate_request(request: Any) -> Authentication | None:
    """Ask who is calling, once per request; ``request.ctx.user`` and ``request.ctx.auth`` are set from here on.

    The first method of ``web.auth.authenticators`` to recognize a credential decides; a
    request none of them recognizes is anonymous. The permission checks ask by themselves. A
    public endpoint that serves everybody and still wants to know who came awaits this first.
    """
    ctx = request.ctx
    if _answered(ctx):
        return getattr(ctx, "auth", None)
    found = recognize(request)
    if found is not None and not isinstance(found, Authentication):
        found = await found
    record_authentication(request, found)
    return found


__all__ = ["BUILTIN_AUTHENTICATORS", "authenticate_request", "install_authentication", "recognize", "resolve_authenticators"]
