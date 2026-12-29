# 测试

`app.test_client` 是随包提供的测试客户端（`oldman_server.testing`），用 httpx 发 HTTP 请求、用 websockets 连 WebSocket，所以测试环境要另装 httpx（websockets 是 oldman-server 的依赖）。

每次调用都在当前进程里真正启动一次服务器：单进程，监听 127.0.0.1 上的一个端口，发出一个请求，拿到响应后停止服务器，返回 `(request, response)`。服务器与 `app.run()` 相同，所以在 Linux 上由原生主机服务（见[原生主机与 asyncio 服务器](#原生主机与-asyncio-服务器)）。

## 第一个测试

下面用 pytest：fixture 为每个测试建一个新应用，测试结束后注销它的名字，下一个测试就能再用同一个名字（同一进程里的应用名默认不能重复，见[应用与配置](application.md)）。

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

每次调用绑定一个由系统分配的新端口（`app.test_client.port` 是上一次调用用的端口）；要固定端口时用 `TestClient(app, port=...)`。一次调用对应用的影响只在这次调用之内：`debug=True` 与它打开的访问日志不会留到下一次调用，测试客户端也不在应用上登记任何错误处理函数，405 等错误页与生产环境相同。

创建测试客户端会把 `OldmanServer.test_mode` 设为 `True`，之后同名的应用可以重复创建，不再报名字已被使用。

## 发出请求

`get`、`post`、`put`、`patch`、`delete`、`head`、`options` 各发一种方法的请求，`request(uri, http_method="patch")` 用参数指定方法（方法在变量里时方便），`websocket()` 见[测试 WebSocket](#测试-websocket)。第一个参数是路径；其余关键字参数交给 httpx，常用的有 `params`、`headers`、`json`、`data`、`files`、`cookies`、`content`。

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

测试客户端自己的参数：

| 参数 | 作用 |
| --- | --- |
| `follow_redirects` / `allow_redirects` | 默认跟随重定向；`False` 时返回重定向响应本身。两者同义（`follow_redirects` 是 httpx 的名字），同时给出又不一致时抛 `TypeError` |
| `gather_request` | 默认 `True`；`False` 时不收集请求，返回 `(None, response)` |
| `server_kwargs` | 交给 `app.run()` 的参数，默认 `{"auto_reload": False}` |
| `debug` | 以 debug 模式运行这次的服务器，只作用于这一次调用 |

## 返回值

`request` 是服务器在这次调用里收到的第一个请求对象（跟随了重定向时，是最初的那个请求），可以检查路由参数、`args`、`json`、`headers`、`ctx` 等，读法见[请求](request.md)。

`response` 是 `httpx.Response` 的子类，另有几个属性：

| 属性 | 内容 |
| --- | --- |
| `status` | 状态码，与 `status_code` 相同 |
| `body` | 响应体的 bytes，与 `content` 相同 |
| `json` | 解析后的 JSON；响应体不是 JSON 时为 `None`。这是属性，不是方法 |
| `content_type` | `Content-Type` 头的值 |

`text`、`headers`、`cookies` 等照 httpx 使用。调用时加 `raw_cookies=True`，`response.raw_cookies` 是 Cookie 名到 `http.cookiejar.Cookie` 的字典，可以检查 `Path`、`Secure` 等属性。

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

返回的 `response` 永远不是 None（`request` 在 `gather_request=False` 或服务器没收到请求时为 None）。拿不到响应时抛出异常：服务器起不来时抛它启动时的异常；客户端这一侧出错（连接失败，或 WebSocket 测试的 `mimic` 里抛出的异常）时，`app.test_client` 抛 `ValueError`，消息里带着原来的异常，`ReusableClient` 与 `AsyncTestClient` 直接抛原来的异常。

## 服务器的生命周期

每次调用都完整地启动、停止一次服务器，所以服务器监听器（`before_server_start`、`after_server_stop` 等，见[中间件与监听器](middleware-and-listeners.md)）在每次调用时都执行一遍。要让多个请求共用一次启动，用 [ReusableClient](#多个请求共用一个服务器)。

`app.test_client` 的方法是同步的：它自己运行事件循环，不能在已经运行的事件循环里调用。在 `async def` 测试函数（例如 pytest-asyncio 的测试、`IsolatedAsyncioTestCase`）里调用会抛 `RuntimeError: Cannot run the event loop while another loop is running`；这类测试用 [AsyncTestClient](#在运行中的事件循环里测试)。

## 原生主机与 asyncio 服务器

测试客户端用的服务器与 `app.run()` 相同：Linux 上有原生扩展时是原生主机，否则是 asyncio 服务器。要在 asyncio 服务器上跑同一组测试，设环境变量 `OLDMAN_SERVER_NATIVE_SERVER`（见[原生主机](native-host.md)）：

```sh
OLDMAN_SERVER_NATIVE_SERVER=false pytest
```

或者让 fixture 带参数，每个测试在两种服务器上各跑一次（`None` 是默认的选择，`False` 是 asyncio 服务器）：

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

两种服务器的行为相同，测试一般不需要区分。经原生主机时 `request.headers` 是 `NativeHeaders`，查法与 `Header` 相同，但不是 `CIMultiDict` 的实例，见[请求](request.md)。

## 测试 WebSocket

`websocket(uri, mimic=...)` 打开一个 WebSocket 连接，`mimic` 是扮演客户端的协程，参数是客户端的连接对象（websockets 的客户端协议，用 `send()`、`recv()`、`close()`）：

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

- 返回 `(request, proxy)`。`proxy.client_sent`、`proxy.client_received` 记录客户端发出、收到的消息，`server_received`、`server_sent` 是它们的别名。
- `mimic` 正常返回后，测试客户端再发一条空文本消息（所以上面的 `client_sent` 末尾有 `""`），然后关闭连接。
- handler 自己结束、服务器先关闭连接时，`mimic` 要以等待关闭结束：再调用一次 `recv()`，它抛出的 `ConnectionClosedOK` 被测试客户端当作正常结束，也不再发那条空消息。handler 出错时连接以 1011 关闭，`recv()` 抛出的是 `ConnectionClosedError`，调用随之抛出它。`mimic` 在服务器关闭之后才正常返回的话，那条空消息发不出去，调用抛 `ConnectionClosedOK`。`app.test_client` 把这两种都包成 `ValueError`。
- 断言最好放在 `mimic` 外面，对 `proxy` 做：`mimic` 里的断言失败在 `app.test_client` 上会被包成 `ValueError`。
- 不给 `mimic` 时连上就关闭。其余关键字参数交给 websockets 的 `connect()`，例如 `subprotocols=["chat.v2"]`、`additional_headers={"Authorization": "Bearer ..."}`。

服务器先关闭的例子：

```python
app = OldmanServer("greeter")

@app.websocket("/greet")
async def greet(request: Request, ws: Websocket):
    await ws.send("hi")

async def greeted(ws):
    await ws.recv()
    await ws.recv()  # 等服务器关闭：抛 ConnectionClosedOK

_, proxy = app.test_client.websocket("/greet", mimic=greeted)
assert proxy.client_received == ["hi"]
```

## 多个请求共用一个服务器

`ReusableClient` 在 `with` 块开始时启动服务器、结束时停止，块里的每次调用都发给同一个服务器，服务器监听器只执行一次。方法、参数与返回值和 `app.test_client` 相同，也有 `websocket()`。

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

- 端口默认由系统分配（`client.port`），用 `ReusableClient(app, port=...)` 指定。`host` 默认 `127.0.0.1`。
- `server_kwargs` 交给 `app.create_server()`，`client_kwargs` 交给 httpx 的 `AsyncClient`。
- 它新建并设定自己的事件循环，同样不能在已经运行的事件循环里使用。

## 在运行中的事件循环里测试

异步测试（pytest-asyncio 的 `async def` 测试、`unittest.IsolatedAsyncioTestCase`）运行时事件循环已经在跑，用 `AsyncTestClient`（`from oldman_server.testing import AsyncTestClient`，或 `app.async_test_client`）。它在当前的事件循环里用 oldman-server 自己的服务器服务应用（Linux 上有原生扩展时是原生主机，否则是 asyncio 服务器，与 `app.run()` 相同），经本机 socket 用 httpx 发真实的 HTTP 请求。方法、参数与返回值和 `app.test_client` 相同，只是要 `await`：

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

- 不在 `async with` 里时，每次调用启动一次服务器、发一个请求、再停止，服务器监听器每次都执行，与 `app.test_client` 相同。
- 在 `async with` 里时，整段共用一个服务器，监听器只执行一次，适合放在 `asyncSetUp` / `asyncTearDown` 里：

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

- `AsyncTestClient(app, host="127.0.0.1", port=None, server_kwargs=None, client_kwargs=None)`：端口默认由系统分配（`client.port`），`server_kwargs` 交给 `app.create_server()`，`client_kwargs` 交给 httpx 的 `AsyncClient`。
- 服务器起不来时抛它启动时的异常，服务器监听器照样成对执行（`before_server_start` 执行过就执行 `after_server_stop`）；请求得不到响应时抛 httpx 的异常。返回的 `response` 永远不是 None。
- `websocket(uri, mimic=...)` 与 `app.test_client` 的相同（见[测试 WebSocket](#测试-websocket)），也要 `await`。
