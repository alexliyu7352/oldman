# WebSocket

WebSocket 路由和普通路由一样注册在应用或蓝图上，handler 除了请求对象，还接收一个 `Websocket` 对象，用它收发消息。原生主机和 asyncio 服务器都支持 WebSocket，接口与设置相同。

## 注册路由

```python
from oldman_server import OldmanServer, Request, Websocket

app = OldmanServer("chat")

@app.websocket("/echo")
async def echo(request: Request, ws: Websocket):
    async for message in ws:
        await ws.send(message)
```

不用装饰器时，用 `app.add_websocket_route(handler, uri)` 注册同一种函数。路径参数的写法与普通路由相同（见[路由](routing.md)），以关键字参数传给 handler：

```python
async def room(request: Request, ws: Websocket, name: str):
    await ws.send(f"joined {name}")

app.add_websocket_route(room, "/rooms/<name:str>")
```

- handler 至少要有两个参数（请求和 `Websocket`），少于两个时注册就抛 `ValueError`。
- `websocket()` 与 `add_websocket_route()` 接受普通路由的 `host`、`strict_slashes`、`version`、`version_prefix`、`name`、`error_format` 和 `ctx_*` 参数，另有 `subprotocols`（见[子协议](#子协议)），没有 `methods`。
- 没有 `Upgrade: websocket` 的普通请求访问 WebSocket 路由，得到 426 Upgrade Required。
- 请求先照常经过请求中间件，再开始握手。请求中间件返回响应时，这个响应作为普通的 HTTP 响应送出，连接不会升级为 WebSocket，所以认证可以放在请求中间件里（见[中间件与监听器](middleware-and-listeners.md)）。
- 注册了 WebSocket 路由的应用自动启用 WebSocket 支持，不需要调用 `app.enable_websocket()`。

蓝图上用 `bp.websocket()` 注册，路径加上蓝图的 `url_prefix`，路由名带蓝图名前缀（见[蓝图与类视图](blueprints-and-views.md)）。WebSocket 路由的外部地址用 `ws` 协议：`SERVER_NAME` 以 `https://` 开头时为 `wss`。

```python
from oldman_server import Blueprint

feeds = Blueprint("feeds", url_prefix="/feeds")

@feeds.websocket("/live")
async def live(request: Request, ws: Websocket):
    await ws.send(request.url_for("feeds.live"))

app.blueprint(feeds)
```

`/feeds/live` 上的这个 handler 送出的是 `ws://<主机>:<端口>/feeds/live`。

## 收发消息

| 方法或属性 | 作用 |
| --- | --- |
| `await ws.send(data)` | `str` 作为文本帧送出，`bytes`、`bytearray`、`memoryview` 作为二进制帧送出。传入 dict 抛 `TypeError`；传入其他可迭代对象（分片消息）抛 `NotImplementedError`；连接已经关闭或正在关闭时抛 `WebsocketClosed`（`oldman_server.exceptions`） |
| `await ws.recv(timeout=None)` | 下一条完整的消息：文本帧得到 `str`，二进制帧得到 `bytes`。给了 `timeout` 时，这么多秒内没有消息就返回 `None`；`timeout=0` 只看是否已有消息到达。超时或被取消（`asyncio.wait_for`）不丢消息，之后照常可用。连接结束时，先交出关闭前已收到的消息，之后抛 `WebsocketClosed`，与 `send()` 相同；要分辨结束的方式时，它同时是 `websockets.exceptions` 的 `ConnectionClosedOK`（正常关闭）或 `ConnectionClosedError`（断开或协议错误）。两个任务同时等待消息时，后一个抛 `ServerError` |
| `async for message in ws` | 逐条取消息。正常关闭时取完已收到的消息后循环结束，之后的代码照常执行；连接断开时抛 `ConnectionClosedError` |
| `await ws.recv_burst(max_recv=256)` | 已经到达、还没读的消息，最多 `max_recv` 条，作为列表返回；一条都没有时返回空列表。连接结束后先交出剩下的消息，之后与 `recv()` 一样抛 `WebsocketClosed` |
| `ws.recv_streaming()` | 异步迭代器，逐帧取出下一条消息的各个分片；要迭代完，否则连接无法再用 |
| `await ws.ping(data=None)` | 发送 ping，返回一个收到对应 pong 时完成的 future，不需要等时可以不理会它 |
| `await ws.pong(data=b"")` | 发送一个 pong |
| `await ws.close(code=1000, reason="")` | 关闭握手；连接已经关闭时什么都不做 |
| `ws.subprotocol` | 握手时选定的子协议，没有时为 `None` |

下面的 handler 每秒没有收到消息就发一条 `tick`，收到 `stop` 就返回：

```python
@app.websocket("/ticker")
async def ticker(request: Request, ws: Websocket):
    while True:
        message = await ws.recv(timeout=1.0)
        if message is None:
            await ws.send("tick")
        elif message == "stop":
            break
```

## 连接的结束

- handler 返回后，服务器发起关闭握手，关闭码 1000。
- handler 抛出异常时，错误处理器把异常记入日志，派发 `websocket.handler.exception` 信号，然后以 1011（内部错误）关闭连接，客户端可以据此与正常结束区分；handler 自己已经关闭的连接保留它给的关闭码。握手之后已经不能再送 HTTP 响应，错误处理器的响应不会送出。
- 客户端关闭连接或断开时，关闭前已收到的消息照常交给 handler：handler 正在等消息（`recv()`、`async for`）或还有没读的消息时，读完之后 `recv()` 抛 `ConnectionClosedOK`（正常关闭：`async for` 结束，之后派发 `websocket.handler.after`）或 `ConnectionClosedError`（断开：handler 就此结束，不记错误日志，不派发信号）。
- 连接结束时 handler 没有在读（在等别的事情）、也没有没读的消息，它被取消，在当前的 `await` 处收到 `CancelledError`，与请求方断开时的请求 handler 相同；之后 `send()` 遇到已关闭的连接抛 `WebsocketClosed`，handler 因此结束时同样按请求方离开处理，不派发 `websocket.handler.exception`。
- 服务器停止时，`before_server_stop` 阶段取消所有还在运行的 WebSocket handler，handler 在当前的 `await` 处收到 `CancelledError`，连接随之结束。此后还没关闭的连接上新来的 WebSocket 握手得到 503。

连接结束的方式不止一种（正常关闭、断开、被取消、服务器停止），所以要做的清理（登记的在线连接、打开的订阅）写在 `finally` 里，每一种都会执行：

```python
online: set[Websocket] = set()

@app.websocket("/presence")
async def presence(request: Request, ws: Websocket):
    online.add(ws)
    try:
        async for message in ws:
            await ws.send(f"{len(online)} online")
    finally:
        online.discard(ws)
```

不要在 handler 里吞掉 `CancelledError`：被取消时连接已经结束或服务器正在停止，之后的 `send()` 与 `recv()` 都抛 `WebsocketClosed`。

自己写 `recv()` 循环、又要在一条错误的消息之后继续时，先接 `WebsocketClosed` 并离开循环。它是 `OldmanServerException` 的子类，只写后者就会把连接的结束也当成一条错误的消息，循环永远不结束，并占用大半个 CPU 核：

```python
from oldman_server.exceptions import BadRequest, OldmanServerException, WebsocketClosed

def order_number(message: str | bytes) -> int:
    if not message.isdigit():
        raise BadRequest("an order is a number")
    return int(message)

@app.websocket("/orders")
async def orders(request: Request, ws: Websocket):
    while True:
        try:
            await ws.send(f"ordered {order_number(await ws.recv())}")
        except WebsocketClosed:
            break
        except OldmanServerException as exc:
            await ws.send(f"error: {exc}")
```

handler 前后各有信号：`websocket.handler.before`（握手完成、handler 开始之前）、`websocket.handler.after`（handler 正常返回或读到正常关闭之后）、`websocket.handler.exception`（handler 抛出异常之后），参数是 `request`、`websocket`，异常信号另有 `exception`（信号的用法见[中间件与监听器](middleware-and-listeners.md)）：

```python
import logging

logger = logging.getLogger("chat")

@app.signal("websocket.handler.exception")
async def on_ws_error(request: Request, websocket: Websocket, exception: Exception):
    logger.warning("websocket %s failed: %r", request.path, exception)
```

## 子协议

`subprotocols` 列出服务器支持的子协议，按偏好排序：

```python
@app.websocket("/chat", subprotocols=["chat.v2", "chat.v1"])
async def chat(request: Request, ws: Websocket):
    await ws.send(f"using {ws.subprotocol}")
```

- 客户端提供的子协议里有服务器支持的，选服务器列表里排在最前的那一个。
- 路由列了子协议而客户端一个都没提供，或者没有共同的子协议时，握手失败，回 400。
- 路由没有列子协议时，不管客户端提供什么，都不选子协议，`ws.subprotocol` 为 `None`。

## 设置

| 设置 | 默认值 | 作用 |
| --- | --- | --- |
| `WEBSOCKET_MAX_SIZE` | `2**20`（1 MiB） | 一条消息的上限，超过时以 1009（message too big）关闭连接 |
| `WEBSOCKET_PING_INTERVAL` | 20 | 每隔这么多秒发一次 ping；`None` 或 0 不发 |
| `WEBSOCKET_PING_TIMEOUT` | 20 | 发出 ping 后等 pong 的秒数，超时以 1011 断开连接并记一条警告；`None` 不等 |

在服务器启动之前设置（设置的写法见[应用与配置](application.md)）。连接升级为 WebSocket 之后，`REQUEST_TIMEOUT`、`RESPONSE_TIMEOUT` 和 `KEEP_ALIVE_TIMEOUT` 不再作用于这条连接，空闲连接靠 ping 发现。

## 在原生主机上

握手（检查升级请求、选子协议、回 101）在 Python 里完成；之后这条连接上的字节由原生主机收发，WebSocket 帧的解析、组装与 ping 仍由事件循环线程里的 `Websocket` 对象处理，所以上面的接口、信号和设置在两种服务器上相同。

测试 WebSocket handler 见[测试](testing.md#测试-websocket)。
