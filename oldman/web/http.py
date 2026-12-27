"""Base HTTP view for Oldman backend components.

Oldman 后端组件 HTTP 视图基类。
"""

from __future__ import annotations

import inspect
from functools import lru_cache
from typing import Any, Literal
from urllib.parse import quote

from oldman_server import Request, json, redirect, text
from oldman_server.exceptions import Forbidden
from oldman_server.views import HTTPMethodView as ServerHTTPMethodView

import oldman.conf as conf
from oldman.i18n import gettext
from oldman.i18n.translations import TranslationCatalog, current_translations
from oldman.i18n.utils import original_request_path
from oldman.web.api import ApiErrorCode, DefaultApiResponse
from oldman.web.authentication import authenticate_request, request_user
from oldman.web.errors import render_html_error_response
from oldman.web.i18n.paths import localized_path, path_in_language
from oldman.web.request import bearer_credential, existing_context, get_arg, request_accepts_json, request_header

ResponseMode = Literal["auto", "html", "json"]


def resolve_response_mode(request: Any, default: ResponseMode = "auto") -> Literal["html", "json"]:
    """Resolve response mode from response_mode first, falling back to Accept.

    按 response_mode 参数优先、Accept 兜底解析响应模式。

    出示了 Bearer 令牌的请求来自 API 客户端:令牌过期时它要的是 JSON 401,不是跳转到登录页的 302。
    只认 Bearer,不认任意 Authorization——代理在测试站前面加的 HTTP Basic 不该把整站变成 JSON。
    """
    if not isinstance(request, Request) or request.query_string:  # reading ``args`` parses them, also when there are none
        value = str(get_arg(getattr(request, "args", None), "response_mode", "") or "").lower()
        if value in {"html", "json"}:
            return value  # type: ignore[return-value]
    if default in {"html", "json"}:
        return default  # type: ignore[return-value]
    if bearer_credential(request) is not None:
        return "json"
    return "json" if request_accepts_json(request) else "html"


def build_login_url(request: Any, login_url: str | None = None) -> str:
    """Build a sign-in redirect preserving path/query, defaulting login_url to site web.account.login_url.

    构造包含原始 path/query 的登录跳转地址;`login_url` 省略时用站点的 `web.account.login_url`。
    开了语言路径时,登录页和登录后返回的地址都保留浏览器所用的语言前缀。
    """
    if login_url is None:
        login_url = conf.settings.web.account.login_url
    login_url = localized_path(request, login_url)
    path = original_request_path(request)
    query_string = str(getattr(request, "query_string", "") or "")
    next_url = f"{path}?{query_string}" if query_string else path
    separator = "&" if "?" in login_url else "?"
    return f"{login_url}{separator}next={quote(next_url, safe='')}"


@lru_cache(maxsize=256)  # one entry per language and login page
def authentication_required_text(catalog: TranslationCatalog | None, login_url: str | None) -> str:
    """The JSON of a 401 in the language of ``catalog``, written once; without ``login_url`` it answers a program."""
    message = "Authentication required" if catalog is None else catalog.gettext("Authentication required")
    data = {} if login_url is None else {"login_url": login_url}
    body = json(DefaultApiResponse(error_code=ApiErrorCode.AUTHENTICATION_REQUIRED, message=message, data=data).to_dict()).body
    assert body is not None
    return body.decode()


def authentication_required_response(
    request: Any,
    response_mode: Literal["html", "json"],
    *,
    login_url: str | None = None,
):
    """Return an unauthenticated response, defaulting login_url to site web.account.login_url.

    返回未登录响应;`login_url` 省略时用站点的 `web.account.login_url`。
    """
    if login_url is None:
        login_url = conf.settings.web.account.login_url
    if response_mode == "json" or str(request_header(request, "x-requested-with") or "").lower() == "xmlhttprequest":
        # The request's own catalog and language, as gettext(request=...) and localized_path() find them.
        ctx = existing_context(request)
        catalog = getattr(ctx, "translations", None)
        if catalog is None:
            catalog = current_translations.get()
        body = authentication_required_text(catalog, path_in_language(login_url, getattr(ctx, "detected_lang", None)))
        return text(body, status=401, content_type="application/json")
    return redirect(build_login_url(request, login_url), status=302)


async def permission_denied_response(request: Any, response_mode: Literal["html", "json"], *, message: str | None = None):
    """Return JSON 403 or project-overridable HTML 403, defaulting to translated Permission denied.

    返回 JSON 403 或项目可覆盖的 HTML 403 页面;没给 message 时用翻译后的"没有权限"。
    """
    message = message or gettext("Permission denied", request=request)
    if response_mode == "json":
        payload = DefaultApiResponse(error_code=ApiErrorCode.PERMISSION_DENIED, message=message)
        return json(payload.to_dict(), status=403)
    return await render_html_error_response(request, Forbidden(message))


async def access_denied_response(request: Any, *, login_url: str | None = None, response_mode: ResponseMode = "auto"):
    """Turn away a request a page's own check refused: 403 when signed in, the login protocol otherwise.

    For checks the decorators do not express, such as the built-in Admin's "may use the Admin at
    all" or an account page's `allow`. `login_url` omitted, the site's `web.account.login_url`.
    """
    resolved_mode = resolve_response_mode(request, response_mode)
    await authenticate_request(request)
    if request_user(request).is_authenticated:
        return await permission_denied_response(request, resolved_mode)
    return authentication_required_response(request, resolved_mode, login_url=login_url)


class HTTPMethodView(ServerHTTPMethodView):
    """The server's HTTPMethodView with Oldman sign-in protocols and permission hooks.

    服务器的 HTTPMethodView 加上 Oldman 的登录协议与权限钩子。

    分派时依次:先问清楚请求者是谁(之后都能读 ``request.ctx.user``);``require_authenticated`` 为真而请求未登录时走登录协议(401 或跳登录页);
    ``check_permission`` 拒绝时 403;都通过才进入处理方法。``check_permission`` 在解析参数、
    打开数据库会话之前执行,放不查数据就能判断的整体拒绝(staff、角色权限、路由参数)。
    ``require_authenticated`` 默认关闭,此时行为与服务器的原类相同。
    """

    require_authenticated = False
    response_mode: ResponseMode = "auto"

    async def before_dispatch(self, request: Any, *args: object, **kwargs: object) -> Any:
        """Check sign-in, then permissions, before the method handler; a response returned here answers instead of it.

        服务器先找出方法 handler（HEAD 没有 ``head`` 时用 ``get``），再以同样的参数调这里，返回 None 才进入 handler。
        拒绝时的 hook 必须给出响应：None 在这里的意思是“放行”，所以 hook 返回 None 时报错，而不是把被拒的请求交给 handler。
        """
        self.request = request
        await authenticate_request(request)
        method_name = str(getattr(request, "method", "")).lower()
        response_mode = resolve_response_mode(request, self.response_mode)

        if self.require_authenticated and not self.is_authenticated(request):
            refusal = await self.resolve_hook_response(self.on_authentication_required(request, response_mode, method_name=method_name))
            return self._refusal_or_error(refusal, "on_authentication_required")

        allowed, message = await self.check_permission(request, method_name=method_name, route_kwargs=dict(kwargs))
        if not allowed:
            refusal = await self.resolve_hook_response(
                self.on_permission_denied(
                    request, response_mode, message=message or gettext("Permission denied", request=request), method_name=method_name
                )
            )
            return self._refusal_or_error(refusal, "on_permission_denied")
        return None

    def _refusal_or_error(self, refusal: Any, hook: str) -> Any:
        if refusal is None:
            raise RuntimeError(f"{type(self).__qualname__}.{hook} returned no response; a refused request needs one")
        return refusal

    def is_authenticated(self, request: Any) -> bool:
        """Check whether a user is signed in, regardless of authentication method.

        判断请求是否来自已登录用户,不论它凭什么认证。
        """
        return request_user(request).is_authenticated

    async def check_permission(self, request: Any, *, method_name: str, route_kwargs: dict[str, object]) -> tuple[bool, str | None]:
        """Check endpoint permissions, allowing by default and returning an allowed flag and denial message.

        endpoint 级权限 hook,默认允许;返回 (是否允许, 拒绝时的提示)。

        只在登录检查之后执行,所以不必再判断是否登录;要 staff 就看 ``request_user(request).is_staff``,
        要某个权限就 ``await has_perm(request, PERMISSION)``。
        """
        del request, method_name, route_kwargs
        return True, None

    async def resolve_hook_response(self, response: Any) -> Any:
        """Support synchronous and asynchronous permission-response hooks.

        兼容同步和异步权限响应 hook。
        """
        if inspect.isawaitable(response):
            return await response
        return response

    def on_authentication_required(self, request: Any, response_mode: Literal["html", "json"], *, method_name: str) -> Any:
        """Return an unauthenticated response directly or as an awaitable, both supported by dispatch.

        未登录响应 hook;可以返回响应,也可以返回待 await 的响应(分派时两种都接受)。
        """
        del method_name
        return authentication_required_response(request, response_mode)

    async def on_permission_denied(self, request: Any, response_mode: Literal["html", "json"], *, message: str, method_name: str):
        """Return a permission-denied response.

        无权限响应 hook。
        """
        del method_name
        return await permission_denied_response(request, response_mode, message=message)


__all__ = [
    "HTTPMethodView",
    "access_denied_response",
    "authentication_required_response",
    "build_login_url",
    "permission_denied_response",
    "resolve_response_mode",
]
