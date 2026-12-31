# WebSocket

WebSocket routes are registered on the application or a blueprint like ordinary routes. Besides the request object, the handler also receives a `Websocket` object, which it uses to send and receive messages. Both the native host and the asyncio server support WebSocket, with the same interface and settings.

## Registering a route

```python
from oldman_server import OldmanServer, Request, Websocket

app = OldmanServer("chat")

@app.websocket("/echo")
async def echo(request: Request, ws: Websocket):
    async for message in ws:
        await ws.send(message)
```

Without the decorator, use `app.add_websocket_route(handler, uri)` to register the same kind of function. Path parameters are written as in ordinary routes (see [Routing](routing.md)) and passed to the handler as keyword arguments:

```python
async def room(request: Request, ws: Websocket, name: str):
    await ws.send(f"joined {name}")

app.add_websocket_route(room, "/rooms/<name:str>")
```

- The handler needs at least two parameters (the request and the `Websocket`). With fewer than two, registration raises `ValueError`.
- `websocket()` and `add_websocket_route()` accept the `host`, `strict_slashes`, `version`, `version_prefix`, `name`, `error_format`, and `ctx_*` arguments of ordinary routes, plus `subprotocols` (see [Subprotocols](#subprotocols)). They have no `methods`.
- An ordinary request without `Upgrade: websocket` to a WebSocket route gets 426 Upgrade Required.
- The request first goes through request middleware as usual, and the handshake starts after that. When request middleware returns a response, that response is sent as an ordinary HTTP response and the connection is not upgraded to WebSocket, so authentication can live in request middleware (see [Middleware and listeners](middleware-and-listeners.md)).
- An application that registers a WebSocket route enables WebSocket support automatically, and you do not need to call `app.enable_websocket()`.

On a blueprint, register with `bp.websocket()`. The path gets the blueprint's `url_prefix`, and the route name is prefixed with the blueprint name (see [Blueprints and class-based views](blueprints-and-views.md)). The external URL of a WebSocket route uses the `ws` scheme, or `wss` when `SERVER_NAME` starts with `https://`.

```python
from oldman_server import Blueprint

feeds = Blueprint("feeds", url_prefix="/feeds")

@feeds.websocket("/live")
async def live(request: Request, ws: Websocket):
    await ws.send(request.url_for("feeds.live"))

app.blueprint(feeds)
```

This handler on `/feeds/live` sends `ws://<host>:<port>/feeds/live`.

## Sending and receiving messages

| Method or attribute | Effect |
| --- | --- |
| `await ws.send(data)` | A `str` is sent as a text frame, and `bytes`, `bytearray`, or `memoryview` as a binary frame. Passing a dict raises `TypeError`. Passing another iterable (a fragmented message) raises `NotImplementedError`. When the connection is closed or closing, it raises `WebsocketClosed` (`oldman_server.exceptions`) |
| `await ws.recv(timeout=None)` | The next complete message: a `str` for a text frame and `bytes` for a binary frame. When `timeout` is given and no message arrives within that many seconds, it returns `None`. `timeout=0` only checks whether a message has already arrived. A timeout or a cancellation (`asyncio.wait_for`) loses no message, and the method works as usual afterwards. When the connection ends, it first delivers the messages received before the close and then raises `WebsocketClosed`, as `send()` does. To tell how it ended, it is also the `ConnectionClosedOK` (normal close) or `ConnectionClosedError` (disconnect or protocol error) of `websockets.exceptions`. When two tasks wait for messages at the same time, the second raises `ServerError` |
| `async for message in ws` | Takes messages one by one. On a normal close, the loop ends after the received messages have been taken, and the code after it runs as usual. When the connection drops, it raises `ConnectionClosedError` |
| `await ws.recv_burst(max_recv=256)` | The messages that have arrived but have not been read yet, at most `max_recv` of them, returned as a list. It returns an empty list when there are none. After the connection has ended, it first delivers the remaining messages and then raises `WebsocketClosed` as `recv()` does |
| `ws.recv_streaming()` | An asynchronous iterator that yields the fragments of the next message frame by frame. Iterate it to the end, otherwise the connection cannot be used any more |
| `await ws.ping(data=None)` | Sends a ping and returns a future that completes when the matching pong arrives. You can ignore it when you do not need to wait |
| `await ws.pong(data=b"")` | Sends a pong |
| `await ws.close(code=1000, reason="")` | Performs the closing handshake. It does nothing when the connection is already closed |
| `ws.subprotocol` | The subprotocol selected during the handshake, or `None` when there is none |

The handler below sends a `tick` for every second without a message and returns when it receives `stop`:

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

## How a connection ends

- After the handler returns, the server starts the closing handshake with close code 1000.
- When the handler raises an exception, the error handler logs it, dispatches the `websocket.handler.exception` signal, and then closes the connection with 1011 (internal error), which lets the client tell it from a normal end. A connection that the handler has already closed itself keeps the code it gave. No HTTP response can be sent after the handshake, so the response of the error handler is not sent.
- When the client closes the connection or disconnects, the messages received before the close are still delivered to the handler: if the handler is waiting for a message (`recv()`, `async for`) or has unread messages, then once they are read, `recv()` raises `ConnectionClosedOK` (normal close: `async for` ends, and `websocket.handler.after` is dispatched afterwards) or `ConnectionClosedError` (disconnect: the handler ends there, no error is logged, and no signal is dispatched).
- When the connection ends while the handler is not reading (it is waiting for something else) and has no unread messages, the handler is cancelled and receives `CancelledError` at its current `await`, just like a request handler when the client disconnects. A later `send()` finds the connection closed and raises `WebsocketClosed`. A handler that ends because of this is also treated as the client leaving, and `websocket.handler.exception` is not dispatched.
- When the server stops, all WebSocket handlers that are still running are cancelled during the `before_server_stop` phase. Each handler receives `CancelledError` at its current `await`, and its connection ends. After that, a WebSocket handshake that arrives on a connection that is still open gets a 503.

A connection can end in more than one way (normal close, disconnect, cancellation, or server stop), so put the cleanup you need (registered online connections, open subscriptions) in `finally`, which runs in every case:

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

Do not swallow `CancelledError` in a handler: when it is cancelled, the connection has ended or the server is stopping, and a later `send()` or `recv()` raises `WebsocketClosed`.

When you write a `recv()` loop of your own that goes on after a bad message, catch `WebsocketClosed` first and leave the loop. It is a subclass of `OldmanServerException`: with only the latter, the end of the connection counts as one more bad message, and the loop never ends and takes most of a CPU core:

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

There is a signal before and after the handler: `websocket.handler.before` (the handshake is complete and the handler has not started yet), `websocket.handler.after` (the handler has returned normally or has read a normal close), and `websocket.handler.exception` (the handler has raised an exception). Their arguments are `request` and `websocket`, and the exception signal also has `exception` (for how to use signals, see [Middleware and listeners](middleware-and-listeners.md)):

```python
import logging

logger = logging.getLogger("chat")

@app.signal("websocket.handler.exception")
async def on_ws_error(request: Request, websocket: Websocket, exception: Exception):
    logger.warning("websocket %s failed: %r", request.path, exception)
```

## Subprotocols

`subprotocols` lists the subprotocols that the server supports, in order of preference:

```python
@app.websocket("/chat", subprotocols=["chat.v2", "chat.v1"])
async def chat(request: Request, ws: Websocket):
    await ws.send(f"using {ws.subprotocol}")
```

- When the client offers subprotocols that the server supports, the one that comes first in the server's list is selected.
- When the route lists subprotocols and the client offers none, or there is no common subprotocol, the handshake fails with 400.
- When the route lists no subprotocols, none is selected whatever the client offers, and `ws.subprotocol` is `None`.

## Settings

| Setting | Default | Effect |
| --- | --- | --- |
| `WEBSOCKET_MAX_SIZE` | `2**20` (1 MiB) | The maximum size of a message. A larger one closes the connection with 1009 (message too big) |
| `WEBSOCKET_PING_INTERVAL` | 20 | Sends a ping every this many seconds. `None` or 0 sends none |
| `WEBSOCKET_PING_TIMEOUT` | 20 | The number of seconds to wait for a pong after sending a ping. On timeout, the connection is dropped with 1011 and a warning is logged. `None` does not wait |

Set them before the server starts (for how to write settings, see [Application and configuration](application.md)). Once a connection has been upgraded to WebSocket, `REQUEST_TIMEOUT`, `RESPONSE_TIMEOUT`, and `KEEP_ALIVE_TIMEOUT` no longer apply to it, and idle connections are detected by ping.

## On the native host

The handshake (checking the upgrade request, selecting a subprotocol, and answering with 101) happens in Python. After that, the native host sends and receives the bytes on the connection, while the `Websocket` object on the event loop thread still parses and assembles the WebSocket frames and handles pings. The interface, signals, and settings above are therefore the same on both servers.

For testing WebSocket handlers, see [Testing](testing.md#testing-websocket).

<!-- source: zh/oldman-server/websockets.md @ c6d10751 -->
