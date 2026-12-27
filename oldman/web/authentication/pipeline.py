"""Build the configured authentication methods, and ask them who is calling.

Nobody is recognized until somebody asks: the decorators and views of ``oldman.web.auth`` and
``oldman.web.http``, a permission check, or a view that awaits :func:`authenticate_request`. A
request to an endpoint that does not ask pays nothing for the methods a service lists. Sessions
are the exception: the cookie was read already, so their user is on every request.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any

from oldman.utils.module_loading import build_configured
from oldman.web.authentication.api_key import APIKeyAuthentication
from oldman.web.authentication.base import ANONYMOUS_USER, Authentication, Authenticator, record_authentication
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


class ConfiguredMethods:
    """The methods one application asks, in order; the Web runtime keeps it at ``app.ctx.authentication``."""

    __slots__ = ("authenticate", "look_first")

    def __init__(self, methods: Sequence[Authenticator], *, session_enabled: bool) -> None:
        self.authenticate = tuple(method.authenticate for method in methods)
        # The built-in methods read the request and give the same answer twice, so without a session
        # they are simply asked again. A project's own method may use its credential up.
        # 查一次「问过没有」就要建立 request.ctx；没带凭据的请求只为得到 401，不该付这个钱。
        self.look_first = session_enabled or any(type(method) not in BUILTIN_AUTHENTICATORS.values() for method in methods)


def install_authentication(app: Any, authenticators: Sequence[Authenticator], *, session_enabled: bool) -> None:
    """Give an application its methods; with sessions on, every request also gets its session's user.

    Request middleware runs in registration order, so this has to come after the Session middleware.

    没有任何识别方法时什么也不装：这样的服务没有登录者可言，``request.ctx`` 上也就没有 ``user`` 和 ``auth``。
    """
    methods = tuple(authenticators)
    if not methods:
        return
    app.ctx.authentication = ConfiguredMethods(methods, session_enabled=session_enabled)
    if not session_enabled:
        return
    session_listed = any(isinstance(method, SessionAuthentication) for method in methods)
    session_first = isinstance(methods[0], SessionAuthentication)
    nothing_else = session_first and len(methods) == 1

    def record_session_user(request: Any) -> None:
        # A service that does not list ``session`` takes no session as proof of anything.
        auth = session_authentication(getattr(request.ctx, "session", None)) if session_listed else None
        if nothing_else or (session_first and auth is not None):
            record_authentication(request, auth)
            return
        # The other methods have not been asked: this is the user until somebody does.
        request.ctx.user = ANONYMOUS_USER if auth is None else auth.user
        request.ctx.auth = auth

    app.register_middleware(record_session_user, "request")


def recognize(request: Any) -> Authentication | None | Awaitable[Authentication | None]:
    """Who this request proves to be, or an awaitable of it when a method has to wait.

    What is recognized is recorded on ``request.ctx``; a request nothing recognizes is left
    untouched, so that turning it away costs no more than looking for the credential. Code
    that goes on with such a request asks through :func:`authenticate_request`.
    """
    try:
        configured = request.app.ctx.authentication
    except AttributeError:
        # A bare server application, or a request built by hand.
        ctx = getattr(request, "ctx", None)
        return getattr(ctx, "auth", None) if hasattr(ctx, "user") else session_authentication(getattr(ctx, "session", None))
    if configured.look_first and getattr(request.ctx, "authentication_asked", False):
        return request.ctx.auth
    methods = iter(configured.authenticate)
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
    if getattr(ctx, "authentication_asked", False):
        return ctx.auth
    found = recognize(request)
    if found is not None and not isinstance(found, Authentication):
        found = await found
    # A request built by hand may name its user without saying how it was recognized; that stays.
    if not hasattr(ctx, "user") or getattr(getattr(request.app, "ctx", None), "authentication", None) is not None:
        record_authentication(request, found)
    return found


__all__ = ["BUILTIN_AUTHENTICATORS", "authenticate_request", "install_authentication", "recognize", "resolve_authenticators"]
