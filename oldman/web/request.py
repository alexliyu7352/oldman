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


def bearer_credential(request: Any) -> str | None:
    """The token of an ``Authorization: Bearer`` header, or None.

    头部由服务器的 ``parse_credentials`` 解析（方案名不分大小写）。不用 ``request.token``：它还接受 ``Token`` 方案和不带方案的裸值，
    oldman 只认 Bearer。
    """
    headers = getattr(request, "headers", None) or {}
    scheme, token = parse_credentials(headers.get("authorization"), ("Bearer",))
    return token if scheme == "Bearer" else None


def basic_credentials(request: Any) -> tuple[str, str] | None:
    """The username and password of an ``Authorization: Basic`` header, or None.

    解析与解码都是服务器的（``parse_credentials`` 与 ``Credentials``，RFC 7617）：方案名不分大小写，值必须是 UTF-8 文本的合法 base64，
    在第一个冒号处分开，所以密码里可以有冒号。任何格式不对都得到 None 而不是报错：读不懂的凭据认不出任何人。
    """
    headers = getattr(request, "headers", None) or {}
    scheme, encoded = parse_credentials(headers.get("authorization"), ("Basic",))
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
    content_type = str((getattr(request, "headers", None) or {}).get("content-type", "")).partition(";")[0].strip().lower()
    return content_type == "application/json" or content_type.endswith("+json")


def request_accepts_json(request: Request) -> bool:
    """Return whether the request Accept header includes JSON."""
    accept = str((getattr(request, "headers", {}) or {}).get("accept", "")).lower()
    return "application/json" in accept


__all__ = [
    "basic_credentials",
    "bearer_credential",
    "first_arg_value",
    "get_arg",
    "iter_args",
    "request_accepts_json",
    "request_sends_json",
]
