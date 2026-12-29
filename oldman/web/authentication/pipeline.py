"""Build the configured authentication methods, and ask them who is calling.

Nobody is recognized until somebody asks: the decorators and views of ``oldman.web.auth`` and
``oldman.web.http``, a permission check, or a view that awaits :func:`authenticate_request`. A
request to an endpoint that does not ask pays nothing for the methods a service lists. Sessions
are the exception: the cookie was read already, so their user can be read on every request.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any, cast

from oldman_server import Request
from oldman_server.credentials import KnownCredentials

from oldman.utils.module_loading import build_configured
from oldman.web.authentication.api_key import APIKeyAuthentication
from oldman.web.authentication.base import (
    ANONYMOUS_USER,
    AnonymousUser,
    Authentication,
    Authenticator,
    RequestUser,
    record_authentication,
    session_authentication,
)
from oldman.web.authentication.http_basic import HTTPBasicAuthentication
from oldman.web.authentication.ip_allowlist import IP_ALLOWLIST_METHOD, IPAllowlistAuthentication
from oldman.web.authentication.jwt import JWTAuthentication
from oldman.web.authentication.session import SessionAuthentication
from oldman.web.context import on_first_read
from oldman.web.session.base import SESSION_NAMES, attached_session

#: Where the answer of a session method that has to wait is left for ``ctx.auth``.
_SESSION_ANSWER = "_oldman_session_answer"

#: Methods a service names by a bare word in ``web.auth.authenticators``; anything else
#: there is an import path to a project's own class.
BUILTIN_AUTHENTICATORS: dict[str, Callable[[], Authenticator]] = {
    "session": SessionAuthentication,
    "jwt": JWTAuthentication,
    "api_key": APIKeyAuthentication,
    "http_basic": HTTPBasicAuthentication,
    "ip_allowlist": IPAllowlistAuthentication,
}
#: The framework's own checks whose headers can be told; a method with any other check is not among them.
_CHECKS_BY_HEADER: dict[type, Callable[..., Any]] = {
    method: method.authenticate for method in (SessionAuthentication, JWTAuthentication, APIKeyAuthentication, HTTPBasicAuthentication)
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


def _known_by_header(method: Authenticator) -> dict[str, dict[str, Authentication]] | None:
    """The headers a method looks at, with the values it knows; None where it cannot be told.

    项目自己的方式、内建方式的子类、``authenticate`` 被换掉的（不论换在类上还是实例上），看请求的哪里都不知道。
    """
    check = _CHECKS_BY_HEADER.get(type(method))
    # Not ``vars(method)``: from then on Python calls the methods of that object more slowly, at every request.
    if check is None or getattr(method.authenticate, "__func__", None) is not check:
        return None
    return cast(Any, method)._known_by_header()


def _known_credentials(methods: Sequence[Authenticator]) -> KnownCredentials | None:
    """The fixed credentials these methods accept, for the server to compare without Python; None when there are none.

    说不出看哪里的方式：排在它后面的不能抢在它前面回答，没有标头的请求它也可能认得。
    令牌一开始都不认得，由 JWT 核对过之后告诉 server。只有会话时没有标头可比，所以不给。
    """
    headers: dict[str, dict[str, dict[str, Any]]] = {}
    tokens: list[JWTAuthentication] = []
    complete = True
    for method in methods:
        known = _known_by_header(method)
        if known is None:
            complete = False
            break
        if isinstance(method, JWTAuthentication):
            tokens.append(method)
        for header, callers in known.items():
            values = headers.setdefault(header, {})
            values.update({value: {"user": auth.user, "auth": auth} for value, auth in callers.items()})
    if not headers:
        return None
    credentials = KnownCredentials(headers, decided=(*SESSION_NAMES, "user", "auth"), complete=complete)
    for method in tokens:
        method._remember_in(credentials)
    return credentials


def install_authentication(app: Any, authenticators: Sequence[Authenticator], *, session_enabled: bool) -> None:
    """Give an application its methods; with sessions on, ``request.ctx.user`` is the session's until somebody asks them.

    没有任何识别方法时什么也不装：这样的服务没有登录者可言，``request.ctx`` 上也就没有 ``user`` 和 ``auth``。
    """
    methods: tuple[Authenticator, ...] = tuple(authenticators)
    app.known_credentials = _known_credentials(methods)  # every time: an earlier list may hold a key that was replaced
    if not methods:
        return
    app.ctx.authentication = tuple(method.authenticate for method in methods)
    if not session_enabled:
        return
    # A service that does not list ``session`` takes no session as proof of anything.
    session = next((method for method in methods if isinstance(method, SessionAuthentication)), None)
    ask: Callable[[Any], Any] = (lambda request: None) if session is None else session.authenticate
    if inspect.iscoroutinefunction(ask):
        # A subclass of the project's that has to wait: nobody can wait while an attribute is read.
        async def ask_the_session(request: Any) -> None:
            setattr(request.ctx, _SESSION_ANSWER, await waits(request))

        waits, ask = ask, lambda request: vars(request.ctx).get(_SESSION_ANSWER)
        app.register_middleware(ask_the_session, "request")
    # Neither is kept: only what somebody writes on the context is an answer.
    on_first_read(app, "auth", ask, keep=False)
    on_first_read(app, "user", _user_of_auth, keep=False)


def _user_of_auth(request: Any) -> RequestUser | AnonymousUser:
    auth = request.ctx.auth
    return ANONYMOUS_USER if auth is None else auth.user


def _answered(ctx: Any) -> bool:
    """Whether somebody has written who is calling: a method, a project's middleware, a test that built the request.

    没有人写过时，读 ``ctx.user`` 得到的是会话里的用户；其他方式还没问过，那不是答案。
    """
    if ctx is None:
        return False
    written = vars(ctx)
    return "auth" in written or written.get("user") is not None


def recognize(request: Any) -> Authentication | None | Awaitable[Authentication | None]:
    """Who this request proves to be, or an awaitable of it when a method has to wait.

    What is recognized is recorded on ``request.ctx``; a request nothing recognizes is left
    untouched, so that turning it away costs no more than looking for the credential. Code
    that goes on with such a request asks through :func:`authenticate_request`.
    """
    if not isinstance(request, Request):  # built by hand in a unit test: there is no method to ask
        ctx = getattr(request, "ctx", None)
        return getattr(ctx, "auth", None) if _answered(ctx) else session_authentication(attached_session(request))
    ctx = request._ctx  # as in existing_context, without its call: every refused request comes through here
    if ctx is not None and _answered(ctx):
        return getattr(ctx, "auth", None)
    try:
        configured = request.app.ctx.authentication
    except AttributeError:  # a bare server application
        return session_authentication(attached_session(request))
    for authenticate in configured:
        found = authenticate(request)
        if found is None:
            continue
        if isinstance(found, Authentication):
            ctx = request.ctx  # record_authentication() without its call: every accepted request comes through here
            ctx.user = found.user
            ctx.auth = found
            return found
        return _recognize_waiting(request, found, iter(configured[configured.index(authenticate) + 1 :]))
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
