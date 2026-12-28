"""``request.ctx`` whose framework values - language, session, user, messages - are worked out when somebody first reads them.

大多数请求只读其中几项，返回 JSON 的往往一项也不读。照中间件的做法，每个请求都先把全部算好，没人读的也算；
这里只登记“怎么算”，读到哪一项才算哪一项。对读的人没有差别：``request.ctx.locale`` 随时都在。
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from weakref import ref

from oldman_server import OldmanServer
from oldman_server import Request as ServerRequest


class RequestContext(SimpleNamespace):
    """What handlers and middleware put on a request, and behind it what the application works out on the first reading.

    写上去的值永远优先：``vars(ctx)`` 里有的就是有人写过或已经算出来的，``__getattr__`` 只在没有时才执行。
    """

    __slots__ = ("_request",)

    #: The language of the address and the path without it, where ``i18n.use_i18n_path`` found one.
    detected_lang: str | None = None
    clean_path: str | None = None
    original_path: str | None = None

    def __init__(self, request: ServerRequest) -> None:
        self._request = ref(request)  # weak: a request and its context would otherwise wait for the garbage collector

    def __getattr__(self, name: str) -> Any:
        request = self._request()
        work_out = None if request is None else getattr(request.app.ctx, "request_values", {}).get(name)
        if work_out is None:
            raise AttributeError(f"nothing has put {name!r} on this request")
        return work_out(request)


class Request(ServerRequest):
    """The server's request with a context of ours; overriding anything else of it but ``generate_id()`` would leave the server's fast path."""

    __slots__ = ()

    def make_context(self) -> RequestContext:  # pyrefly: ignore[bad-override] -- the server calls it on the request
        return RequestContext(self)


def _use_request_context(app: OldmanServer) -> None:
    """Give the application's requests our context; what a request class of the project adds stays.

    ``request.ctx`` 的类型项目不能换：语言、会话、用户都在它上面，换了就没有人读得到，所以启动时就拒绝。
    """
    own = app.request_class
    for cls in own.__mro__:
        if "make_context" in vars(cls) and cls not in (Request, ServerRequest):
            raise TypeError(
                f"{cls.__module__}.{cls.__qualname__} overrides make_context(), but request.ctx holds what Oldman puts on a request. "
                "Write your values on it (request.ctx.name = value), or register them with oldman.web.context.on_first_read()"
            )
    if not issubclass(own, Request):
        names = {"__module__": own.__module__, "__qualname__": own.__qualname__}  # the server's log names the class
        app.request_class = Request if own is ServerRequest else type(own.__name__, (Request, own), names)


def on_first_read(app: OldmanServer, name: str, work_out: Callable[[Any], Any], *, keep: bool = True) -> None:
    """``request.ctx.<name>`` is ``work_out(request)``, asked for when it is first read and then kept on the context.

    ``keep=False``：每次读都重新问，也不算有人写过。

    要在服务开始接请求之前登记（``init()``，或 ``before_server_start`` 监听器）：原生主机启动时读一次请求类，之后才第一次登记的值读不到。
    """

    def work_out_and_keep(request: Any) -> Any:
        value = work_out(request)
        setattr(request.ctx, name, value)
        return value

    _use_request_context(app)
    values = getattr(app.ctx, "request_values", None)
    if values is None:
        values = app.ctx.request_values = {}
    values[name] = work_out_and_keep if keep else work_out


__all__ = ["Request", "RequestContext", "on_first_read"]
