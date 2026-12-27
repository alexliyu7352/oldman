"""Authenticate callers by the network they call from, a named entry of ``web.auth.ip_allowlist``."""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from typing import Any

import oldman.conf as conf
from oldman.web.authentication.base import Authentication

IP_ALLOWLIST_METHOD = "ip_allowlist"


@lru_cache(maxsize=1024)
def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as the server reports it, plain or IPv6 in brackets; a socket path or a proxy's obfuscated name is None."""
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    # A server listening on "::" sees an IPv4 caller as ::ffff:a.b.c.d.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


class IPAllowlistAuthentication:
    """A request whose addresses fall in one entry of ``web.auth.ip_allowlist``.

    检查两个地址，两个都要落在同一个条目里：连接的对端 ``request.ip``，和服务器按代理设置（``web.trusted_proxies``、
    ``real_ip_header``、``proxies_count``、``forwarded_secret``）得出的客户端地址 ``request.client_ip``。代理头任何客户端都能发，
    设了 ``real_ip_header`` 或 ``proxies_count`` 而没列 ``trusted_proxies`` 时，服务器不看是谁发的；同时要求对端在名单里，
    能直连服务端口的人伪造代理头也进不来。

    服务在代理后面时，条目要把代理的地址和客户端的写在一起，而对端总是代理，挡不挡得住要看 ``client_ip`` 是不是真实的客户端地址：
    取不到时它退回成代理的地址，所有人都会被认出。这是部署前提，这里检查不了，两边都要对。服务要把代理连过来的每个地址列进
    ``trusted_proxies``，``proxies_count`` 要等于实际层数（一层时可以不设）：少了取到外层代理的地址，它在名单里时经过它的客户端都会被认出；
    多了或是 0 时取不到，或者取到客户端自己写的内容。代理要写上真实地址：只列了 ``trusted_proxies`` 或设了 ``proxies_count`` 时追加到
    ``X-Forwarded-For``，设了 ``real_ip_header`` 时覆盖那个头，没写的话客户端自带的头原样传进来就能冒充。

    unix socket 连接没有对端地址，永远不会被认出。

    调用方不是用户：``request.ctx.user`` 仍是匿名，``request.ctx.auth.caller`` 是条目名。名单内的浏览器每个请求都带着自己的地址，
    所以凭据是自动带上的（ambient），照常校验 CSRF。排在别的方式前面时，名单内的已登录用户会被当成这个网段，
    所以 ``resolve_authenticators`` 要求它排在最后。
    """

    name = IP_ALLOWLIST_METHOD

    def __init__(self) -> None:
        entries = conf.settings.web.auth.ip_allowlist
        if not entries:
            raise ValueError("web.auth.authenticators lists 'ip_allowlist' but web.auth.ip_allowlist is empty")
        self._entries = tuple(
            (tuple(ipaddress.ip_network(network) for network in networks), Authentication(method=self.name, caller=caller, ambient=True))
            for caller, networks in entries.items()
        )

    def authenticate(self, request: Any) -> Authentication | None:
        peer = _address(str(getattr(request, "ip", None) or ""))
        client = _address(request.client_ip)
        if peer is None or client is None:
            return None
        for networks, authentication in self._entries:
            if any(peer in network for network in networks) and any(client in network for network in networks):
                return authentication
        return None


__all__ = ["IP_ALLOWLIST_METHOD", "IPAllowlistAuthentication"]
