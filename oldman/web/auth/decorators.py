"""Authentication and permission decorators for Oldman Web handlers.

Each one asks who is calling (``oldman.web.authentication.recognize``) and then either turns the
request away or hands it to the handler, with ``request.ctx.user`` and ``request.ctx.auth`` set.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Collection, Mapping
from functools import cache, wraps
from types import CoroutineType
from typing import Any

from oldman_server import text
from oldman_server.credentials import credential_guard

import oldman.conf as conf
from oldman.i18n import gettext
from oldman.utils.decorators import is_method, optional_arguments
from oldman.web.authentication import (
    ANONYMOUS_USER,
    API_KEY_METHOD,
    HTTP_BASIC_METHOD,
    JWT_METHOD,
    AnonymousUser,
    Authentication,
    RequestUser,
    http_basic_challenge,
    recognize,
    request_user,
)
from oldman.web.http import (
    ResponseMode,
    authentication_required_response,
    authentication_required_text,
    permission_denied_response,
    resolve_response_mode,
)
from oldman.web.request import existing_context

#: Given the request and how it authenticated (None: no way at all), the answer that turns it away - a
#: response or a coroutine of one - or None to let it through.
type Refusal = Callable[[Any, Authentication | None], Any]


def _current_user(request: Any, auth: Authentication | None) -> RequestUser | AnonymousUser:
    """``request_user``, and before anybody has written a user on the request the one just recognized."""
    ctx = existing_context(request)
    written = None if ctx is None else vars(ctx).get("user")
    if auth is not None and (written is None or written is auth.user):
        return auth.user
    return ANONYMOUS_USER if written is None else request_user(request)


def _guard(handler: Callable[..., Any], refuse: Refusal, *, user_keyword: str | None = None) -> Callable[..., Any]:
    """Put one permission check in front of a function or method view.

    请求通过后直接返回 handler 自己的协程，中间不再套一层。对外仍是一个协程函数：被拒绝时也返回可等待的对象，
    所以套在外面的装饰器照常 ``await`` 它。
    """
    position = 1 if is_method(handler) else 0

    def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            request = args[position]
        except IndexError:
            request = kwargs["request"]
        auth = recognize(request)
        if auth is not None and not isinstance(auth, Authentication):
            return recognized_later(request, auth, args, kwargs)
        answer = refuse(request, auth)
        if answer is not None:
            return answer if type(answer) is CoroutineType else _to_await(answer)
        if user_keyword is not None:
            kwargs[user_keyword] = _current_user(request, auth).id
        return handler(*args, **kwargs)

    async def recognized_later(request: Any, pending: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        auth = await pending
        answer = refuse(request, auth)
        if answer is None:
            if user_keyword is not None:
                kwargs[user_keyword] = _current_user(request, auth).id
            answer = handler(*args, **kwargs)
        return await answer if inspect.isawaitable(answer) else answer

    if inspect.iscoroutinefunction(handler):
        return inspect.markcoroutinefunction(wraps(handler)(guarded))

    @wraps(handler)
    async def guarded_plain_handler(*args: Any, **kwargs: Any) -> Any:
        answer = guarded(*args, **kwargs)
        return await answer if inspect.isawaitable(answer) else answer

    return guarded_plain_handler


async def _to_await(response: Any) -> Any:
    return response


def _server_first(
    handler: Callable[..., Any],
    check: Callable[..., Any],
    refuse: Refusal,
    admits: Callable[[Mapping[str, Any]], bool],
) -> Callable[..., Any]:
    """Have the server compare the credential before ``check``: a fixed value, or a token found good before.

    它判断不了的请求照旧走 ``check``。``admits`` 看的是认出来之后要写到 ``request.ctx`` 上的 ``user`` 与 ``auth``，答案要和 ``refuse`` 一致。
    """
    return credential_guard(handler, check, admits=admits, refuse=lambda request: _to_await(refuse(request, None)))


def _user_required(
    login_url: str | None,
    response_mode: ResponseMode,
    user_keyword: str | None,
    *,
    lacks: Callable[[Any, Any], str | None] | None = None,
    for_programs: bool = False,
):
    """Require a signed-in user; ``lacks(request, user)`` then names what the user is missing, or None.

    ``lacks`` 只能看 ``user``，``request`` 只用来翻译文字：server 比对时没有请求，给的是 None，并且会记住这个人的答案。
    ``for_programs``：401 用设置里那一段固定文字，不按请求的语言翻译。
    """

    def refuse(request: Any, auth: Authentication | None) -> Any:
        user = _current_user(request, auth)
        if not user.is_authenticated:
            mode = resolve_response_mode(request, response_mode)
            fixed = conf.settings.web.auth.unauthenticated_message if for_programs else None
            return authentication_required_response(request, mode, login_url=login_url, message=fixed)
        message = None if lacks is None else lacks(request, user)
        if message is None:
            return None
        return permission_denied_response(request, resolve_response_mode(request, response_mode), message=message)

    def admits(written: Mapping[str, Any]) -> bool:
        user = written["user"]
        return user.is_authenticated and (lacks is None or lacks(None, user) is None)

    def decorate(handler: Callable[..., Any]) -> Callable[..., Any]:
        check = _guard(handler, refuse, user_keyword=user_keyword)
        # The server calls the view as it was called, and does not know the keyword.
        return check if user_keyword is not None else _server_first(handler, check, refuse, admits)

    return decorate


def _login_required(
    login_url: str | None = None,
    *,
    response_mode: ResponseMode = "auto",
    user_keyword: str | None = None,
):
    """Require a signed-in user for one Web handler, however the request authenticated."""
    return _user_required(login_url, response_mode, user_keyword)


def _api_login_required(*, user_keyword: str | None = None):
    """Require authentication and answer with the JSON 401 for programs, worded by ``web.auth.unauthenticated_message``."""
    return _user_required(None, "json", user_keyword, for_programs=True)


def _staff_required(
    login_url: str | None = None,
    *,
    response_mode: ResponseMode = "auto",
    user_keyword: str | None = None,
):
    """Require a signed-in staff user."""

    def lacks(request: Any, user: Any) -> str | None:
        return None if user.is_staff else gettext("Staff permission required", request=request)

    return _user_required(login_url, response_mode, user_keyword, lacks=lacks)


def _superuser_required(
    login_url: str | None = None,
    *,
    response_mode: ResponseMode = "auto",
    user_keyword: str | None = None,
):
    """Require a signed-in staff user with superuser permission."""

    def lacks(request: Any, user: Any) -> str | None:
        return None if user.is_staff and user.is_superuser else gettext("Superuser permission required", request=request)

    return _user_required(login_url, response_mode, user_keyword, lacks=lacks)


def _authenticated_by(
    *methods: str,
    callers: Collection[str] | None = None,
    login_url: str | None = None,
    response_mode: ResponseMode | None = None,
):
    """Admit a request only when it authenticated by one of ``methods``.

    For endpoints other services, scripts or internal networks call, where "is someone signed
    in" is the wrong question: ``authenticated_by("api_key")`` admits any configured key,
    ``authenticated_by("api_key", callers={"monitor"})`` only that one. ``callers`` restricts
    callers — the key, account or network a method recognized — and not users, so listing
    ``session`` or ``jwt`` beside them admits signed-in users as before.

    A request that authenticated no way at all gets 401; one that authenticated some other
    way, or as a caller not listed, gets 403. Where ``session`` is listed the answers follow
    the page's response mode like ``login_required``, a browser page going to the login page;
    otherwise they are JSON, since the callers are programs: the 401 says
    ``web.auth.unauthenticated_message`` in every language, and carries a
    ``WWW-Authenticate: Basic`` challenge when ``http_basic`` is listed.
    """
    if not methods:
        raise ValueError("authenticated_by needs at least one method")
    allowed_callers = None if callers is None else frozenset(callers)
    serves_browsers = "session" in methods
    challenges_basic = HTTP_BASIC_METHOD in methods and not serves_browsers
    mode: ResponseMode = response_mode or ("auto" if serves_browsers else "json")

    @cache  # on the first refusal: the settings may not be loaded yet when a view is decorated, and do not change later
    def refusal() -> tuple[str, dict[str, str] | None]:
        # Asking for Basic credentials is what makes a browser show its sign-in prompt.
        headers = {"WWW-Authenticate": http_basic_challenge()} if challenges_basic else None
        return authentication_required_text(conf.settings.web.auth.unauthenticated_message, None), headers

    def refuse(request: Any, auth: Authentication | None) -> Any:
        if auth is None:
            if serves_browsers:
                return authentication_required_response(request, resolve_response_mode(request, mode), login_url=login_url)
            body, headers = refusal()
            return text(body, 401, headers, "application/json")
        # What ``admits`` says, written out: every accepted token passes here, and a call would cost it one percent.
        if auth.method in methods and (allowed_callers is None or auth.caller is None or auth.caller in allowed_callers):
            return None
        return permission_denied_response(request, resolve_response_mode(request, mode))

    def admits(written: Mapping[str, Any]) -> bool:
        auth = written["auth"]
        return auth.method in methods and (allowed_callers is None or auth.caller is None or auth.caller in allowed_callers)

    def decorate(handler: Callable[..., Any]) -> Callable[..., Any]:
        """Put the check in front, and the server before it; a view for sessions alone has no header it could compare."""
        check = _guard(handler, refuse)
        if {API_KEY_METHOD, HTTP_BASIC_METHOD, JWT_METHOD}.isdisjoint(methods):
            return check
        return _server_first(handler, check, refuse, admits)

    return decorate


login_required = optional_arguments(_login_required)
api_login_required = optional_arguments(_api_login_required)
staff_required = optional_arguments(_staff_required)
superuser_required = optional_arguments(_superuser_required)
authenticated_by = optional_arguments(_authenticated_by)

__all__ = [
    "api_login_required",
    "authenticated_by",
    "login_required",
    "staff_required",
    "superuser_required",
]
