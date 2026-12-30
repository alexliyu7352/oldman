# 中间件、监听器、信号与后台任务

中间件和路径改写作用在每个请求上；监听器作用在服务的启动与停止上；信号把请求处理和服务生命周期里的固定时点交给应用，也可以在应用内部传递自定义事件；后台任务是挂在应用上、由框架登记并在停止时收尾的 asyncio 任务。

下面的例子都是完整的模块：加上 `app.run()`（见[入门](getting-started.md)）即可运行，也可以直接用[测试客户端](testing.md)发请求。

## 中间件

请求中间件在 handler 之前执行，签名是 `fn(request)`；响应中间件在 handler 返回响应之后、响应送出之前执行，签名是 `fn(request, response)`。两者都可以是普通函数或协程函数。

```python
from oldman_server import OldmanServer
from oldman_server.response import text

app = OldmanServer("shop")

@app.on_request
async def attach_user(request):
    request.ctx.user = request.headers.get("x-user", "anonymous")

@app.on_response
async def tag_response(request, response):
    response.headers["x-handled-for"] = request.ctx.user

@app.get("/")
async def index(request):
    return text(f"hello {request.ctx.user}")
```

带 `x-user: alice` 请求 `/` 得到 `hello alice`，响应头里有 `x-handled-for: alice`。`request.ctx` 是每个请求自己的命名空间，中间件写进去的属性在 handler 和之后的中间件里都能读到。

除了 `@app.on_request` 与 `@app.on_response`，还有两种等价的注册写法：

```python
async def log_path(request):
    request.ctx.logged = True

app.register_middleware(log_path, "request")

@app.middleware("response")
async def add_version(request, response):
    response.headers["x-version"] = "1"
```

注册在应用上的中间件作用于所有路由，注册在蓝图上的只作用于这个蓝图的路由，见[蓝图、类视图与装饰器](blueprints-and-views.md)。

非流式的路由在请求中间件执行之前已经读完请求体，请求中间件里可以直接用 `request.body`、`request.json`、`request.form`；`stream=True` 的路由在中间件执行时请求体还没有读，见[请求](request.md)。

### 提前回应

请求中间件返回一个响应时，后面的请求中间件和 handler 都不再执行，这个响应照常经过响应中间件。返回 None 则继续往下处理。

```python
from oldman_server import OldmanServer
from oldman_server.response import json, text

app = OldmanServer("shop")

@app.on_request
async def require_token(request):
    if request.path.startswith("/admin/") and request.token is None:
        return json({"error": "token required"}, status=401)

@app.on_response
async def no_store(request, response):
    response.headers["cache-control"] = "no-store"

@app.get("/admin/report")
async def report(request):
    return text("report")
```

不带 `Authorization` 请求 `/admin/report` 得到 401 和 `{"error": "token required"}`，响应头里同样有 `cache-control: no-store`；带 `Authorization: Bearer <令牌>` 时由 handler 回答。

响应中间件可以直接修改传入的 `response`（增删响应头、改状态码）。返回一个新的响应时，就用它代替原来的响应，并且还没执行的响应中间件不再执行：

```python
from oldman_server import OldmanServer
from oldman_server.response import text

app = OldmanServer("shop")

@app.on_response
async def add_version(request, response):
    response.headers["x-version"] = "1"

@app.on_response
async def replace_server_errors(request, response):
    if response.status >= 500:
        return text("Service temporarily unavailable", status=503)

@app.get("/fail")
async def fail(request):
    return text("boom", status=500)

@app.get("/ok")
async def ok(request):
    return text("fine")
```

响应中间件按注册的倒序执行（见下一节），所以 `replace_server_errors` 先执行：`/fail` 得到 503，并且没有 `x-version`，因为 `add_version` 没有执行；`/ok` 带着 `x-version: 1` 正常回答。

每个请求的响应中间件只执行一次，包括 handler 自己调用 `request.respond()` 的情况。

### 执行顺序

请求中间件按注册顺序执行，响应中间件按注册的倒序执行。`priority`（默认 0）越大，中间件越靠外层：作为请求中间件越先执行，作为响应中间件越后执行；`priority` 相同的按前面的顺序。

```python
from oldman_server import OldmanServer
from oldman_server.response import text

app = OldmanServer("shop")
order = []

@app.on_request
async def first(request):
    order.append("request first")

@app.on_request(priority=10)
async def outer(request):
    order.append("request outer")

@app.on_response
async def second(request, response):
    order.append("response second")

@app.on_response(priority=10)
async def outer_response(request, response):
    order.append("response outer")

@app.on_response
async def third(request, response):
    order.append("response third")

@app.get("/")
async def index(request):
    order.append("handler")
    return text("done")
```

处理一次 `GET /` 之后，`order` 依次是 `request outer`、`request first`、`handler`、`response third`、`response second`、`response outer`。

没有路由匹配的请求（404、405）同样经过应用上的中间件：请求中间件照常执行，错误处理器生成的响应再经过响应中间件。上面的应用处理 `GET /missing` 时，`order` 是同样的顺序，只是少了 `handler`。

### 只在需要时执行

会话之类的中间件只与一部分请求有关。`needs_cookie` 与 `needs_ctx` 让框架在请求用不到它时不调用：

```python
from oldman_server import OldmanServer
from oldman_server.response import text

app = OldmanServer("shop")
SESSIONS = {"abc": {"user": "alice"}}

@app.on_request(needs_cookie="session_id")
async def load_session(request):
    session = SESSIONS.get(request.cookies.get("session_id"))
    if session is not None:
        request.ctx.session = session

@app.on_response(needs_ctx="session")
async def mark_private(request, response):
    response.headers["cache-control"] = "private"

@app.get("/")
async def index(request):
    session = getattr(request.ctx, "session", None)
    return text(session["user"] if session else "visitor")
```

不带 cookie 请求 `/` 得到 `visitor`，两个中间件都没有执行；带 `Cookie: session_id=abc` 得到 `alice`，响应头里有 `cache-control: private`。

- `needs_cookie` 用于请求中间件：请求没有这个名称的 cookie 时不调用。
- `needs_ctx` 用于响应中间件：轮到它时还没有人设置过 `request.ctx` 的这个属性，就不调用。handler 里设置的也算。

它们只用来省去调用，中间件自己仍要检查。`Cookie` 头在别处含有这个名称时（在某个值里，或是更长名称的一部分）也会调用；`request.cookies.get()` 找得到的 cookie 绝不会漏掉。

`needs_cookie` 写客户端发送的名称。`request.cookies.session_id` 读的是名为 `session-id` 的 cookie，对应的写法是 `needs_cookie="session-id"`。

登记请求中间件时可以写 `needs_cookie`，登记响应中间件时可以写 `needs_ctx`；应用、蓝图与蓝图组的 `middleware()`、`on_request()`、`on_response()` 以及 `app.register_middleware()` 都是这样，写反了会抛出 `TypeError`。请求类改写了 cookie 的来源或自己定义了 `ctx` 时，不能使用它们。没有调用的中间件也不发送 `http.middleware.before` 与 `http.middleware.after` 信号。

### 中间件里的异常

请求中间件抛出的异常与 handler 抛出的一样，交给错误处理器。响应中间件抛出的异常也交给错误处理器，送出错误处理器生成的响应，这个响应不再经过响应中间件。见[异常、错误处理与日志](errors-and-logging.md#响应中间件里的异常)。

## 改写路径

`@app.rewrite_path` 注册的函数在路由与所有中间件之前对每个请求执行，返回新路径（以 `/` 开头）或 None（保持原路径）。多个改写函数按注册顺序依次执行，每个看到的是上一个改写后的路径。之后请求的 `path` 和路由都用新路径，查询字符串保留，`raw_url` 仍是请求方发来的原样。

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("shop")
LANGUAGES = {"en", "zh"}

@app.rewrite_path
def strip_language(request):
    language, _, rest = request.path[1:].partition("/")
    if language in LANGUAGES:
        request.ctx.language = language
        return "/" + rest
    request.ctx.language = "en"
    return None

@app.get("/products")
async def products(request):
    return json({
        "language": request.ctx.language,
        "path": request.path,
        "page": request.args.get("page"),
        "raw_url": request.raw_url.decode(),
    })
```

`GET /zh/products?page=2` 得到 `{"language": "zh", "path": "/products", "page": "2", "raw_url": "/zh/products?page=2"}`；`GET /products` 不改写，语言是 `en`；`/fr/products` 不改写，也没有路由匹配，回 404。

改写函数是普通函数，不能是协程。返回的路径不以 `/` 开头时，这个请求以 500 结束；改写函数抛出的异常交给错误处理器。

按路径前缀区分语言、租户这类需求，用改写路径而不是自定义请求类：在请求类里改写路径会让应用离开原生主机的快速路径，`@app.rewrite_path` 不会，见[原生主机](native-host.md)。

## 监听器

监听器是在服务启动和停止的固定时点执行的函数，签名是 `fn(app)`，可以是普通函数或协程函数。

| 事件 | 在哪个进程执行 | 时点 |
|---|---|---|
| `main_process_start` | 主进程，一次 | 开始服务之前，绑定监听 socket 之前 |
| `main_process_ready` | 主进程，一次 | 监听 socket 已经绑定、服务进程启动之前；多 worker 时 `app.manager` 从这时起可用 |
| `main_process_stop` | 主进程，一次 | 服务结束时 |
| `before_server_start` | 每个服务进程 | 服务器开始接受连接之前 |
| `after_server_start` | 每个服务进程 | 服务器开始服务之后 |
| `before_server_stop` | 每个服务进程 | 开始停止、服务器关闭之前 |
| `after_server_stop` | 每个服务进程 | 服务器停止之后 |
| `reload_process_start`、`reload_process_stop` | 自动重载进程 | 只在开启 `auto_reload`（或 `dev`）时，重载进程启动与停止时 |
| `before_reload_trigger`、`after_reload_trigger` | 自动重载进程 | 发现文件改动、重启服务进程之前与之后；`after_reload_trigger` 的监听器多收到一个关键字参数 `changed`，即改动的文件 |

单进程运行时，这个进程既是主进程也是唯一的服务进程，两组监听器都在它里面执行，顺序是 `main_process_start`、`main_process_ready`、`before_server_start`、`after_server_start`、`before_server_stop`、`after_server_stop`、`main_process_stop`；写了 `single_process=True` 时没有 `main_process_*` 这三个。多 worker 时，`before_server_start` 等四个事件在每个 worker 进程里各执行一次，worker 重启时也再执行一次。

主进程的监听器不在服务请求的事件循环上执行。给请求用的连接池、客户端这类与事件循环绑定的资源，在 `before_server_start` 里建立，在 `after_server_stop` 里关闭：

```python
import sqlite3

from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("shop")

@app.before_server_start
async def open_database(app):
    app.ctx.db = sqlite3.connect("shop.db")

@app.after_server_stop
async def close_database(app):
    app.ctx.db.close()

@app.get("/tables")
async def tables(request):
    (count,) = request.app.ctx.db.execute("select count(*) from sqlite_master").fetchone()
    return json({"tables": count})
```

例子用标准库的 `sqlite3` 演示打开与关闭的位置；真实项目换成异步驱动的连接池，写法相同。多 worker 时每个 worker 进程各自打开一份。`app.ctx` 是应用的命名空间，handler 里经 `request.app.ctx` 读取。

除了 `@app.before_server_start` 这样的装饰器，也可以写 `@app.listener("before_server_start")` 或 `app.register_listener(fn, "before_server_start")`；事件名写错时注册就报错。

### 执行顺序

启动阶段的事件按 `priority` 从大到小执行（默认 0），`priority` 相同时应用上的监听器先于蓝图上的，再按注册顺序；停止阶段的事件按完全相反的顺序执行，所以先建立的资源最后释放。每个监听器装饰器都可以带 `priority`（`@app.after_server_stop(priority=10)`），也可以写 `@app.listener(事件名, priority=...)`：

```python
from oldman_server import OldmanServer

app = OldmanServer("shop")
calls = []

@app.before_server_start
async def connect_cache(app):
    calls.append("connect cache")

@app.before_server_start(priority=10)
async def load_settings(app):
    calls.append("load settings")

@app.after_server_stop
async def disconnect_cache(app):
    calls.append("disconnect cache")

@app.after_server_stop(priority=10)
async def drop_settings(app):
    calls.append("drop settings")
```

一次启动和停止之后，`calls` 是 `load settings`、`connect cache`、`disconnect cache`、`drop settings`。

主进程的事件也按这个规则：`main_process_start`、`main_process_ready` 按注册顺序，`main_process_stop` 按注册的倒序。

主进程与自动重载进程的事件不支持 `priority`：给它们设 `priority` 时记一条警告，设置不生效。

### 监听器失败时

服务进程的四个监听器成对执行，失败也不会漏掉收尾：

- `before_server_start` 失败时，`after_server_stop` 仍然执行；
- `after_server_start` 失败时，服务器照常停止，并执行 `before_server_stop` 与 `after_server_stop`；
- `before_server_stop` 失败时，服务器的清理与 `after_server_stop` 仍然执行；
- 失败最后照样抛出：服务器启动失败时 `app.run()` 抛出异常。

启动期间收到停止信号时，正在执行的启动监听器在下一个 await 处被取消，之后的启动步骤不再执行；与已执行部分配对的停止监听器照常执行（`before_server_start` 被取消时执行 `after_server_stop`，`after_server_start` 被取消时执行 `before_server_stop` 与 `after_server_stop`）。这是正常的停止，不算启动失败：记一条 INFO（Startup interrupted by a stop signal），进程正常退出。

多 worker 时，一个 worker 在开始服务之前失败（`after_server_start` 失败，或原生主机启动失败），主进程结束整个服务。已经服务过的 worker 在停止时（重启、缩减）出错只记日志；重启的 worker 在确认启动之前失败时（例如自动重载读到有语法错误的文件）记一条错误，其他 worker 照常服务；确认之后才失败的（`after_server_start`）仍然结束整个服务。替换意外结束的 worker 的进程不论在哪一步启动失败，其他 worker 都照常服务，主进程隔一会儿再试，见[部署](deployment.md#worker-意外结束时)。

## 信号

信号是带名字的事件。事件名是用点分开的三段，例如 `shop.order.created`。用 `@app.signal(事件名)` 注册处理函数，用 `await app.dispatch(事件名, context={...})` 发出事件，`context` 里的键值作为关键字参数传给处理函数：

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("shop")
receipts = []

@app.signal("shop.order.created")
async def send_receipt(order_id, email):
    receipts.append((order_id, email))

@app.post("/orders")
async def create_order(request):
    order_id = 42
    await request.app.dispatch(
        "shop.order.created",
        context={"order_id": order_id, "email": request.json["email"]},
    )
    return json({"id": order_id}, status=201)
```

`dispatch()` 默认把处理函数放进一个后台任务执行，返回这个 `asyncio.Task`，不等处理函数完成；传 `inline=True` 时等它们执行完。服务器停止时，后台的处理函数还有时间做完，见[服务器停止时](#服务器停止时)；不会自己结束的处理函数会让每次停止都等满时限，这种工作用 `app.tasks.add()`。同一事件有多个处理函数时按注册顺序执行，某个处理函数返回真值时，后面的处理函数不再执行，这个值就是 `inline=True` 时 `dispatch()` 的返回值。处理函数抛出的异常会发出 `server.exception.report`，见[上报异常](errors-and-logging.md#上报异常)。

事件名的规则（不符合时注册就抛出 `InvalidSignal`）：

- 必须正好三段；
- `http`、`server`、`websocket` 三个命名空间留给内置事件，自定义事件不能用；
- 只有第三段可以是参数，写法与路由的路径参数相同，例如 `shop.order.<status>`。

### 带参数的事件与等待事件

```python
import logging

from oldman_server import OldmanServer
from oldman_server.response import text

app = OldmanServer("shop")
payments = logging.getLogger("shop.payments")

@app.signal("shop.order.<status>")
async def record_status(status, order_id):
    payments.info("order %s is %s", order_id, status)

async def watch_payments(app):
    while True:
        context = await app.event("shop.order.*")
        if context["status"] == "paid":
            payments.info("paid: %s", context["order_id"])

@app.after_server_start
async def start_watcher(app):
    app.add_task(watch_payments, name="watch_payments")

@app.post("/orders/<order_id:int>/pay")
async def pay(request, order_id):
    await request.app.dispatch("shop.order.paid", context={"order_id": order_id})
    return text("ok")
```

`dispatch("shop.order.paid")` 匹配 `shop.order.<status>`，处理函数收到 `status="paid"`。`await app.event(事件名)` 等到这个事件下一次被发出，返回那次的上下文（参数的值也在里面）；等带参数的事件时，第三段写 `*` 等任意一个值，或者写具体的值（`shop.order.paid`）只等这一个。等待一个没有注册处理函数的事件会抛出 `NotFound`，设 `EVENT_AUTOREGISTER = True` 时自动登记这个事件再等。`event()` 还接受 `timeout`（秒）。等待会一直挂起，所以放在后台任务里，不要放在 handler 里。

注册时可以带条件：`@app.signal("shop.stock.changed", condition={"warehouse": "east"})` 只在 `dispatch(..., condition={"warehouse": "east"})` 时执行，不带条件或条件不同时都不执行；注册时加 `exclusive=False`，则不带条件的 `dispatch()` 也会执行它。

蓝图也可以注册信号（`@bp.signal(...)`）。`app.dispatch()` 会执行应用和各蓝图上的处理函数，`bp.dispatch()` 只执行这个蓝图上的。

### 内置事件

框架在请求处理和服务生命周期中发出下面这些事件，处理函数收到的关键字参数见第二列。内置事件名也可以用 `oldman_server.signals.Event` 的成员（如 `Event.HTTP_HANDLER_BEFORE`）。

| 事件 | 参数 | 时点 |
|---|---|---|
| `http.lifecycle.request` | `request` | 请求对象建好之后 |
| `http.lifecycle.handle` | `request` | 开始处理请求 |
| `http.routing.before` | `request` | 改写路径与路由之前 |
| `http.routing.after` | `request`、`route`、`kwargs`、`handler` | 找到路由之后 |
| `http.middleware.before`、`http.middleware.after` | `request`、`response` | 每个中间件执行前后；注册时带条件 `{"attach_to": "request"}` 或 `{"attach_to": "response"}` |
| `http.handler.before`、`http.handler.after` | `request` | handler 执行前后 |
| `http.lifecycle.response` | `request`、`response` | 送出响应之前 |
| `http.lifecycle.exception` | `request`、`exception` | 异常交给错误处理器之前 |
| `server.init.before`、`server.init.after`、`server.shutdown.before`、`server.shutdown.after` | `app`、`loop` | 即 `before_server_start`、`after_server_start`、`before_server_stop`、`after_server_stop` 四个监听器的时点 |
| `server.exception.report` | `exception` | 见[上报异常](errors-and-logging.md#上报异常) |
| `websocket.handler.before`、`websocket.handler.after`、`websocket.handler.exception` | | 见 [WebSocket](websockets.md) |

`http.lifecycle.begin`、`http.lifecycle.read_head`、`http.lifecycle.read_body`、`http.lifecycle.send`、`http.lifecycle.complete` 这五个连接与收发层面的事件只由 asyncio 服务器发出，原生主机不发出。

```python
import logging
import time

from oldman_server import OldmanServer
from oldman_server.response import text
from oldman_server.signals import Event

app = OldmanServer("shop")
slow_log = logging.getLogger("shop.slow")

@app.signal(Event.HTTP_HANDLER_BEFORE)
async def start_timer(request):
    request.ctx.started = time.perf_counter()

@app.signal(Event.HTTP_HANDLER_AFTER)
async def report_slow(request):
    elapsed = time.perf_counter() - request.ctx.started
    if elapsed > 0.5:
        slow_log.warning("%s took %.3f s", request.path, elapsed)
```

这些处理函数在请求自己的 Task 里按顺序执行（框架发出内置事件时等它们完成），可以读写 `request.ctx`。上面这类注册不影响原生主机的快速路径；注册带参数的 `http.*` 事件（如 `http.lifecycle.<step>`）时，原生主机对这个应用改走一般路径，并在启动时于 `oldman_server.server` 记一条 INFO 说明原因，见[原生主机](native-host.md)。

## 后台任务

`app.tasks` 在请求之外运行协程：`spawn()` 运行一次，`add()` 随服务器一直运行。两个方法收的都是协程函数和它的参数，不是协程对象：写 `spawn(send_receipt, order_id)`，不写 `spawn(send_receipt(order_id))`。

```python
import asyncio
import logging

from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("shop")
shop_log = logging.getLogger("shop")

@app.before_server_start
async def prepare(app):
    app.ctx.rates = {}

async def refresh_rates():
    app.ctx.rates = {"USD": 1.0, "EUR": 0.92}

app.tasks.add("refresh_rates", refresh_rates, restart_delay=60)

async def send_receipt(order_id):
    await asyncio.sleep(0.2)
    shop_log.info("receipt for order %s sent", order_id)

@app.post("/orders/<order_id:int>")
async def order(request, order_id):
    request.app.tasks.spawn(send_receipt, order_id)
    return json({"accepted": order_id})

@app.get("/rates")
async def rates(request):
    return json(request.app.ctx.rates)

@app.get("/tasks")
async def tasks(request):
    return json(request.app.tasks.status())
```

有多个 worker 时，每个服务进程各自运行一份 `add()` 的任务。`spawn()` 与 `add()` 的任务抛出的异常（取消除外）连同堆栈写入 `oldman_server.error` 日志，并发出 `server.exception.report`，见[上报异常](errors-and-logging.md#上报异常)。

### 只运行一次：spawn()

`app.tasks.spawn(func, *args, name=None, **kwargs)` 立即启动函数，返回它的 `asyncio.Task`；不必自己保存，结束之前由 `app.tasks` 引用。给了 `name` 时，同名的任务还在运行就抛出 `ValueError`。

它要在事件循环上调用，例如在 handler、监听器和其他任务里，否则抛出 `RuntimeError`；在别的线程里用 `loop.call_soon_threadsafe(app.tasks.spawn, func)`。

### 随服务器运行：add()

`app.tasks.add(name, func, *args, restart_delay=30, max_restarts=-1, **kwargs)` 可以在应用运行之前调用，函数在 `before_server_start` 监听器之后启动；服务器已经在运行时立即启动。

函数结束后会再次启动，正常返回和出错都一样，两次启动至少间隔 `restart_delay` 秒。所以函数可以自己带循环（出错后重新启动），也可以做完一次就返回，像上面的 `refresh_rates` 那样每 60 秒运行一次。`max_restarts` 限制再次启动的次数，0 表示不再启动。

- `await app.tasks.stop(name)` 取消任务并等它结束，登记保留；在 `before_server_start` 监听器里调用时，任务不会启动。
- `await app.tasks.start(name)` 启动没有在运行的任务，正在运行的则停下后重新开始。
- `await app.tasks.remove(name)` 停止任务并移除登记。
- `app.tasks.status()` 按名称给出每个任务的 `status`（`running`、`restarting`、`stopped`、`completed`、`failed`）、`restarts` 和 `started_at`。

### 服务器停止时

请求全部结束（或者因超时被取消）之前，任务继续运行，请求也可以启动新的任务。之后 `add()` 的任务被取消；`spawn()` 的任务可以做完，`await app.dispatch(...)` 在后台运行的信号处理函数也可以，从 `before_server_stop` 监听器执行完算起超过 `GRACEFUL_SHUTDOWN_TIMEOUT`（默认 15 秒）仍在运行的也被取消，日志里有它们的名称。

被取消的任务可以在 `finally` 里收尾，服务器最多等一个 `GRACEFUL_SHUTDOWN_TIMEOUT`；因为超时才被取消的 `spawn()` 任务至少有 1 秒。到时还没有结束的任务不再等，日志里有一条警告。随后执行 `after_server_stop`，所以任务收尾时还能用监听器里建立的连接，条件是在期限内完成。

进程被强制结束时也不能丢的工作，要放进进程之外的队列，例如数据库表或消息队列。

### Sanic 的 app.add_task()

`app.add_task(task, name=None)` 与 `app.get_task(name)`、`await app.cancel_task(name)`、`app.purge_tasks()` 照旧可用，底层是同一个管理器。`task` 可以是协程对象，也可以是协程函数等可调用对象：可调用对象接受一个参数时以应用调用它，否则不带参数调用。它们只运行一次；服务器停止时被取消，不会等到做完：有名称的在停止一开始就取消，其余的在最后一个请求之后取消，收尾的期限与上面相同。它们抛出的异常只发出 `server.exception.report`，服务器不写错误日志。

应用运行之前调用 `add_task()` 返回 None，任务在每个服务进程开始服务之后（`after_server_start` 时）启动；这时不能带 `name`，带了会抛出 `RuntimeError`。传协程函数而不是协程对象，每个服务进程才各自得到一个新的协程。
