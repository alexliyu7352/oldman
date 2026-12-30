"""Request helpers oldman adds: single values from query arguments, the authorization header, content negotiation."""

from __future__ import annotations

from typing import Any

from oldman_server import Request
from oldman_server.headers import parse_credentials
from oldman_server.models.http_types import Credentials


def first_arg_value(value: object, default: object = None) -> object:
    """Reduce a multi-value request parameter to its first value.

    An empty sequence means the parameter was not supplied, so it yields the default
    rather than None - the two spellings of this helper used to disagree on that.
    """
    if isinstance(value, (list, tuple)):
        return value[0] if value else default
    return value


# The highest page number a list accepts. A database takes the number of rows to skip as a 64-bit integer and refuses anything larger.
MAX_PAGE = 2**31 - 1


def get_arg(args: object, key: str, default: object = None) -> object:
    """Read a single value from request args or a plain mapping."""
    getter = getattr(args, "get", None)
    if getter is None:
        return default
    return first_arg_value(getter(key, default), default)


def iter_args(args: object) -> list[tuple[str, object]]:
    """Walk request args as single-valued pairs."""
    items = getattr(args, "items", None)
    if items is None:
        return []
    return [(key, first_arg_value(value)) for key, value in items()]


def query_args(request: Any) -> Any:
    """``request.args``, without having the server build it for an address that has no query string."""
    if isinstance(request, Request) and not request.query_string:
        return {}
    return getattr(request, "args", None) or {}


def request_cookies(request: Any) -> Any:
    """``request.cookies``, without having the server build them for a request that brought none.

    和 ``query_args()`` 一样，只对服务器的请求走捷径；测试里手工造的请求照旧读它的 ``cookies``。没带 Cookie 标头，
    却由代码往 ``request.cookies`` 里放了值的请求，这里看不到那些值。
    """
    if isinstance(request, Request) and request.headers.get("cookie") is None:
        return {}
    return getattr(request, "cookies", None) or {}


def existing_context(request: Any) -> Any:
    """``request.ctx`` if somebody has already put something there, else None; looking does not make one.

    没有 ``ctx`` 就没有人写过什么。只为了看一眼就读 ``request.ctx`` 会当场建立一个，比查请求头还贵，
    而没带凭据的请求多半只为得到 401。公开的 ``has_ctx`` 是 Python 的 property，每次多一层调用，这里每个被拒绝的请求都要走，所以看 ``_ctx``。
    """
    return request._ctx if isinstance(request, Request) else getattr(request, "ctx", None)


def request_header(request: Any, name: str) -> str | None:
    """One header of a request, or None; also for a request built by hand that has no headers.

    不要写成 ``request.headers or {}``：判断一次真假，服务器就要把全部请求头复制一遍。
    """
    headers = getattr(request, "headers", None)
    return None if headers is None else headers.get(name)


def bearer_credential(request: Any) -> str | None:
    """The token of the request's ``Authorization: Bearer`` header, or None."""
    value = request_header(request, "authorization")
    return None if value is None else bearer_token(value)


def bearer_token(authorization: str) -> str | None:
    """The token of one ``Authorization`` header value, or None when its scheme is not Bearer.

    头部由服务器的 ``parse_credentials`` 解析（方案名不分大小写）。不用 ``request.token``：它还接受 ``Token`` 方案和不带方案的裸值，
    oldman 只认 Bearer。
    """
    scheme, token = parse_credentials(authorization, ("Bearer",))
    return token if scheme == "Bearer" else None


def basic_credentials(request: Any) -> tuple[str, str] | None:
    """The username and password of an ``Authorization: Basic`` header, or None.

    解析与解码都是服务器的（``parse_credentials`` 与 ``Credentials``，RFC 7617）：方案名不分大小写，值必须是 UTF-8 文本的合法 base64，
    在第一个冒号处分开，所以密码里可以有冒号。任何格式不对都得到 None 而不是报错：读不懂的凭据认不出任何人。
    """
    scheme, encoded = parse_credentials(request_header(request, "authorization"), ("Basic",))
    if scheme != "Basic" or encoded is None:
        return None
    try:
        credentials = Credentials(auth_type="Basic", token=encoded)
    except ValueError:
        return None
    username, password = credentials.username, credentials.password
    # Always set for Basic; typed Optional because the other schemes carry neither.
    if username is None or password is None:
        return None
    return username, password


def request_sends_json(request: Any) -> bool:
    """Whether the request body is JSON, by its Content-Type: ``application/json`` or a ``+json`` type.

    The server's ``request.json`` parses the body the moment it is read, so ask this first.
    """
    content_type = str(request_header(request, "content-type") or "").partition(";")[0].strip().lower()
    return content_type == "application/json" or content_type.endswith("+json")


def request_accepts_json(request: Request) -> bool:
    """Return whether the request Accept header includes JSON."""
    return "application/json" in str(request_header(request, "accept") or "").lower()


def request_sent_by_script(request: Any) -> bool:
    """Whether a script on the page sent it, as the frontend package does, and not the browser itself (a link, a plain form).

    框架前端的公共 HTTP Client 每个请求都带 ``X-Requested-With``。只看 Accept 分不出来：浏览器自己提交表单时也接受 ``text/html``。
    """
    return str(request_header(request, "x-requested-with") or "").lower() == "xmlhttprequest"


__all__ = [
    "basic_credentials",
    "bearer_credential",
    "bearer_token",
    "first_arg_value",
    "get_arg",
    "iter_args",
    "request_accepts_json",
    "request_header",
    "request_sends_json",
    "request_sent_by_script",
]
