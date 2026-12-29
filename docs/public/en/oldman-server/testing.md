# Testing

`app.test_client` is the test client that ships with the package (`oldman_server.testing`). It uses httpx to send HTTP requests and websockets to connect to WebSockets, so a test environment needs httpx installed separately (websockets is a dependency of oldman-server).

Each call really starts a server in the current process: a single process that listens on a port on 127.0.0.1. The client sends one request, gets the response, stops the server, and returns `(request, response)`. The server is the same as with `app.run()`, so on Linux the native host serves (see [Native host and asyncio server](#native-host-and-asyncio-server)).

## A first test

The following uses pytest: a fixture builds a new application for each test and unregisters its name when the test ends, so that the next test can use the same name again (by default, application names must not repeat within one process, see [Application and configuration](application.md)).

```python
import pytest

from oldman_server import OldmanServer
from oldman_server.response import json

@pytest.fixture
def app():
    app = OldmanServer("shop")

    @app.get("/items/<item_id:int>")
    async def item(request, item_id: int):
        return json({"id": item_id, "q": request.args.get("q")})

    yield app
    OldmanServer.unregister_app(app)

def test_item(app):
    request, response = app.test_client.get("/items/7", params={"q": "x"})

    assert request.args.get("q") == "x"
    assert response.status == 200
    assert response.json == {"id": 7, "q": "x"}
```

Each call binds a new port that the system assigns (`app.test_client.port` is the port used by the previous call). To use a fixed port, use `TestClient(app, port=...)`. What a call does to the application is limited to that call: `debug=True` and the access log that it turns on do not carry over to the next call, and the test client registers no error handler on the application, so error pages such as 405 are the same as in production.

Creating a test client sets `OldmanServer.test_mode` to `True`, after which applications with the same name can be created again without the error that the name is already in use.

## Sending requests

`get`, `post`, `put`, `patch`, `delete`, `head`, and `options` each send a request with that method. `request(uri, http_method="patch")` takes the method as an argument (convenient when the method is in a variable), and for `websocket()` see [Testing WebSocket](#testing-websocket). The first argument is the path. The other keyword arguments go to httpx, and the common ones are `params`, `headers`, `json`, `data`, `files`, `cookies`, and `content`.

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("forms")

@app.post("/notes")
async def create_note(request):
    return json({"title": request.json["title"]}, status=201)

@app.post("/upload")
async def upload(request):
    upload = request.files.get("file")
    return json({"name": request.form.get("name"), "file": upload.name, "size": len(upload.body)})

_, response = app.test_client.post("/notes", json={"title": "hello"})
assert response.status == 201
assert response.json == {"title": "hello"}

_, response = app.test_client.post(
    "/upload", data={"name": "report"}, files={"file": ("a.txt", b"hello")}
)
assert response.json == {"name": "report", "file": "a.txt", "size": 5}
```

The test client's own arguments:

| Argument | Effect |
| --- | --- |
| `follow_redirects` / `allow_redirects` | Redirects are followed by default. With `False`, the redirect response itself is returned. The two are synonyms (`follow_redirects` is the httpx name), and giving both with different values raises `TypeError` |
| `gather_request` | `True` by default. With `False`, the request is not collected and `(None, response)` is returned |
| `server_kwargs` | Arguments passed to `app.run()`, `{"auto_reload": False}` by default |
| `debug` | Runs the server of this call in debug mode, for this call only |

## Return values

`request` is the first request object that the server received during the call (when a redirect is followed, it is the original request). You can check its route parameters, `args`, `json`, `headers`, `ctx`, and so on. For how to read them, see [Requests](request.md).

`response` is a subclass of `httpx.Response` with a few extra attributes:

| Attribute | Content |
| --- | --- |
| `status` | The status code, the same as `status_code` |
| `body` | The bytes of the response body, the same as `content` |
| `json` | The parsed JSON, or `None` when the response body is not JSON. It is an attribute, not a method |
| `content_type` | The value of the `Content-Type` header |

Use `text`, `headers`, `cookies`, and so on as in httpx. When you pass `raw_cookies=True` to a call, `response.raw_cookies` is a dictionary from cookie name to `http.cookiejar.Cookie`, where you can check attributes such as `Path` and `Secure`.

```python
from oldman_server import OldmanServer
from oldman_server.response import redirect, text

app = OldmanServer("pages")

@app.get("/old")
async def old(request):
    return redirect("/new")

@app.get("/new")
async def new(request):
    response = text("moved here")
    response.add_cookie("seen", "1", path="/new")
    return response

request, response = app.test_client.get("/old", raw_cookies=True)
assert request.path == "/old"
assert response.text == "moved here"
assert response.json is None
assert response.raw_cookies["seen"].path == "/new"

_, response = app.test_client.get("/old", allow_redirects=False)
assert response.status == 302
assert response.headers["location"] == "/new"
```

The returned `response` is never None (`request` is None with `gather_request=False` or when the server received no request). When no response can be obtained, an exception is raised: when the server cannot start, the exception from its startup is raised. For an error on the client side (a failed connection, or an exception raised inside the `mimic` of a WebSocket test), `app.test_client` raises `ValueError` with the original exception in its message, while `ReusableClient` and `AsyncTestClient` raise the original exception directly.

## Server lifecycle

Each call starts and stops a server completely, so server listeners (`before_server_start`, `after_server_stop`, and so on, see [Middleware and listeners](middleware-and-listeners.md)) run on every call. To have several requests share one startup, use [ReusableClient](#several-requests-on-one-server).

The methods of `app.test_client` are synchronous: the client runs the event loop itself and cannot be called inside an event loop that is already running. Calling it in an `async def` test function (such as a pytest-asyncio test or `IsolatedAsyncioTestCase`) raises `RuntimeError: Cannot run the event loop while another loop is running`. For such tests, use [AsyncTestClient](#testing-inside-a-running-event-loop).

## Native host and asyncio server

The server that the test client uses is the same as with `app.run()`: the native host on Linux when the native extension is available, and the asyncio server otherwise. To run the same tests on the asyncio server, set the environment variable `OLDMAN_SERVER_NATIVE_SERVER` (see [Native host](native-host.md)):

```sh
OLDMAN_SERVER_NATIVE_SERVER=false pytest
```

Alternatively, parameterize the fixture so that each test runs once on each of the two servers (`None` is the default choice, and `False` is the asyncio server):

```python
import pytest

from oldman_server import OldmanServer
from oldman_server.response import json

@pytest.fixture(params=[None, False], ids=["default", "asyncio"])
def app(request):
    app = OldmanServer("shop")
    app.config.NATIVE_SERVER = request.param

    @app.get("/items/<item_id:int>")
    async def item(request, item_id: int):
        return json({"id": item_id})

    yield app
    OldmanServer.unregister_app(app)

def test_item(app):
    _, response = app.test_client.get("/items/7")
    assert response.json == {"id": 7}
```

The two servers behave the same, so tests usually do not need to tell them apart. Through the native host, `request.headers` is a `NativeHeaders`. It is looked up the same way as a `Header`, but it is not an instance of `CIMultiDict` (see [Requests](request.md)).

## Testing WebSocket

`websocket(uri, mimic=...)` opens a WebSocket connection. `mimic` is a coroutine that plays the client, and its argument is the client's connection object (the client protocol of websockets, with `send()`, `recv()`, and `close()`):

```python
from oldman_server import OldmanServer, Request, Websocket

app = OldmanServer("echo")

@app.websocket("/echo")
async def echo(request: Request, ws: Websocket):
    async for message in ws:
        await ws.send(message)

async def client(ws):
    await ws.send("hello")
    await ws.recv()

_, proxy = app.test_client.websocket("/echo", mimic=client)
assert proxy.client_sent == ["hello", ""]
assert proxy.client_received == ["hello"]
```

- It returns `(request, proxy)`. `proxy.client_sent` and `proxy.client_received` record the messages that the client sent and received, and `server_received` and `server_sent` are their aliases.
- After `mimic` returns normally, the test client sends one more empty text message (which is why `client_sent` above ends with `""`) and then closes the connection.
- When the handler finishes on its own and the server closes the connection first, `mimic` has to end by waiting for the close: call `recv()` once more. The test client treats the `ConnectionClosedOK` it raises as a normal end and does not send the empty message. When the handler fails, the connection closes with 1011, `recv()` raises `ConnectionClosedError` instead, and so does the call. If `mimic` returns normally only after the server has closed, the empty message cannot be sent, and the call raises `ConnectionClosedOK`. `app.test_client` wraps both in a `ValueError`.
- It is best to make assertions outside `mimic`, against `proxy`: `app.test_client` wraps a failed assertion inside `mimic` in a `ValueError`.
- Without `mimic`, the connection is closed as soon as it is established. The other keyword arguments go to the `connect()` of websockets, such as `subprotocols=["chat.v2"]` or `additional_headers={"Authorization": "Bearer ..."}`.

An example where the server closes first:

```python
app = OldmanServer("greeter")

@app.websocket("/greet")
async def greet(request: Request, ws: Websocket):
    await ws.send("hi")

async def greeted(ws):
    await ws.recv()
    await ws.recv()  # wait for the server to close: raises ConnectionClosedOK

_, proxy = app.test_client.websocket("/greet", mimic=greeted)
assert proxy.client_received == ["hi"]
```

## Several requests on one server

`ReusableClient` starts the server when the `with` block begins and stops it when the block ends. Every call inside the block goes to the same server, and server listeners run only once. Its methods, arguments, and return values are the same as those of `app.test_client`, and it has `websocket()` as well.

```python
from oldman_server import OldmanServer
from oldman_server.response import json
from oldman_server.testing.reusable import ReusableClient

app = OldmanServer("counter")

@app.get("/items/<item_id:int>")
async def item(request, item_id: int):
    return json({"id": item_id})

with ReusableClient(app) as client:
    for item_id in range(3):
        _, response = client.get(f"/items/{item_id}")
        assert response.json == {"id": item_id}
```

- The system assigns the port by default (`client.port`), and `ReusableClient(app, port=...)` sets it. `host` defaults to `127.0.0.1`.
- `server_kwargs` goes to `app.create_server()`, and `client_kwargs` goes to httpx's `AsyncClient`.
- It creates and sets an event loop of its own, so it cannot be used inside an event loop that is already running either.

## Testing inside a running event loop

When asynchronous tests (`async def` tests of pytest-asyncio, or `unittest.IsolatedAsyncioTestCase`) run, the event loop is already running. Use `AsyncTestClient` (`from oldman_server.testing import AsyncTestClient`, or `app.async_test_client`). It serves the application with oldman-server's own server in the current event loop (the native host on Linux when the native extension is available, and the asyncio server otherwise, as with `app.run()`) and sends real HTTP requests with httpx over a local socket. Its methods, arguments, and return values are the same as those of `app.test_client`, except that you `await` them:

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("orders")

@app.get("/orders/<order_id:int>")
async def order(request, order_id: int):
    return json({"id": order_id})

async def test_order():
    request, response = await app.async_test_client.get("/orders/7")
    assert request.match_info == {"order_id": 7}
    assert response.json == {"id": 7}
```

- Outside `async with`, each call starts a server, sends one request, and stops the server, and the server listeners run every time, as with `app.test_client`.
- Inside `async with`, the whole block shares one server and the listeners run only once, which suits `asyncSetUp` and `asyncTearDown`:

```python
import unittest

from oldman_server import OldmanServer
from oldman_server.response import text
from oldman_server.testing import AsyncTestClient

class OrdersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = OldmanServer("orders_case")

        @self.app.get("/")
        async def index(request):
            return text("ok")

        self.client = AsyncTestClient(self.app)
        await self.client.__aenter__()

    async def asyncTearDown(self):
        await self.client.__aexit__(None, None, None)
        OldmanServer.unregister_app(self.app)

    async def test_index(self):
        _, response = await self.client.get("/")
        self.assertEqual(response.text, "ok")
```

- `AsyncTestClient(app, host="127.0.0.1", port=None, server_kwargs=None, client_kwargs=None)`: the system assigns the port by default (`client.port`), `server_kwargs` goes to `app.create_server()`, and `client_kwargs` goes to httpx's `AsyncClient`.
- When the server cannot start, the exception from its startup is raised, and the server listeners still run in pairs (if `before_server_start` ran, `after_server_stop` runs). When a request gets no response, the httpx exception is raised. The returned `response` is never None.
- `websocket(uri, mimic=...)` is the same as that of `app.test_client` (see [Testing WebSocket](#testing-websocket)) and you have to `await` it as well.

<!-- source: zh/oldman-server/testing.md @ c6d10751 -->
