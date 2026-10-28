"""Cross-origin (CORS) response headers from ``web.cors``."""

from __future__ import annotations

from typing import Any

from oldman_server import OldmanServer

from oldman.conf.schemas import CORSConfig

_REQUEST_METHOD = "access-control-request-method"
_REQUEST_HEADERS = "access-control-request-headers"


def install_cors(app: OldmanServer, config: CORSConfig) -> None:
    """Add CORS headers to ``app``'s responses for the origins ``config`` allows.

    没有允许的来源时什么都不装，每个请求零成本。装上之后：请求没有 ``Origin`` 头立即返回；来源不在名单里
    不加任何头（浏览器因此拒绝读取）；在名单里（``*`` 也一样）原样回写这个来源并在 ``Vary`` 里加上
    ``origin``。预检（OPTIONS 且带 ``Access-Control-Request-Method``）另外给出这条路径的方法、允许的请求头和
    ``Access-Control-Max-Age``；不带这个头的 OPTIONS 不是预检，不加 CORS 头。带 Cookie 或 Authorization 的请求，
    ``*`` 不再当通配：请求头取申请的与允许的交集，暴露头原样列出。
    """
    if not config.allowed_origins:
        return
    any_origin = "*" in config.allowed_origins
    origins = frozenset(config.allowed_origins)
    allowed_headers = frozenset(header.lower() for header in config.allowed_headers)
    exposed_headers = ",".join(config.exposed_headers)
    max_age = str(config.max_age)

    async def add_cors_headers(request: Any, response: Any) -> None:
        origin = request.headers.get("origin")
        if not origin or not (any_origin or origin in origins):
            return
        preflight = request.method == "OPTIONS"
        if preflight and not request.headers.get(_REQUEST_METHOD):
            return
        headers = response.headers
        headers["access-control-allow-origin"] = origin
        vary = headers.get("vary")
        if not vary:
            headers["vary"] = "origin"
        elif "origin" not in {part.strip().lower() for part in vary.split(",")}:
            headers["vary"] = f"{vary}, origin"
        with_credentials = bool(request.headers.get("authorization") or request.cookies)
        if config.allow_credentials:
            headers["access-control-allow-credentials"] = "true"
        if exposed_headers:
            headers["access-control-expose-headers"] = "*" if not with_credentials and "*" in config.exposed_headers else exposed_headers
        if not preflight:
            return
        headers["access-control-max-age"] = max_age
        if not with_credentials and "*" in allowed_headers:
            headers["access-control-allow-headers"] = "*"
        else:
            requested = {header.strip().lower() for header in request.headers.get(_REQUEST_HEADERS, "").split(",")}
            granted = sorted(requested & allowed_headers)
            if granted:
                headers["access-control-allow-headers"] = ",".join(granted)
        group = request.app.router.groups.get(request.route.segments) if request.route is not None else None
        if group is not None:
            headers["access-control-allow-methods"] = ",".join(sorted(method.upper() for method in group.methods))

    app.register_middleware(add_cors_headers, "response")


__all__ = ["install_cors"]
