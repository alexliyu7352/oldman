# 异常、错误处理与日志

handler、中间件或路由过程中抛出的异常都交给应用的错误处理器：注册了对应的处理函数就由它回答，否则按异常的状态码生成一个错误页。日志用标准库的 `logging`，框架自己的消息都在 `oldman_server.*` 这几个日志器下。

## 用异常结束请求

在 handler 里抛出框架的异常，请求就以对应的状态码结束：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import NotFound
from oldman_server.response import json

app = OldmanServer("shop")
PRODUCTS = {1: "keyboard"}

@app.get("/products/<product_id:int>")
async def product(request, product_id):
    if product_id not in PRODUCTS:
        raise NotFound(f"No product {product_id}")
    return json({"id": product_id, "name": PRODUCTS[product_id]})
```

`GET /products/2` 得到 404 和 `{"description": "Not Found", "status": 404, "message": "No product 2"}`。错误页用 JSON 是因为这个 handler 只返回 `json()`，格式的选择见[错误页的格式](#错误页的格式)。

常用的异常都在 `oldman_server.exceptions`：

| 异常 | 状态码 |
|---|---|
| `BadRequest`（别名 `InvalidUsage`）、`HeaderNotFound`、`InvalidHeader` | 400 |
| `Unauthorized` | 401 |
| `Forbidden` | 403 |
| `NotFound`、`FileNotFound` | 404 |
| `MethodNotAllowed` | 405 |
| `RequestTimeout` | 408 |
| `PayloadTooLarge` | 413 |
| `URITooLong` | 414 |
| `RangeNotSatisfiable` | 416 |
| `ExpectationFailed` | 417 |
| `TooManyRequests` | 429（限流；`headers={"Retry-After": "30"}` 给出要等多久） |
| `ServerError` | 500 |
| `ServiceUnavailable` | 503 |
| `OldmanServerException`（以上各类的基类） | 默认 500 |

除了 `ServerError` 和 `OldmanServerException` 本身，上表的异常都是 quiet 的：交给默认处理时不在 `oldman_server.error` 记 traceback。不是框架异常的其他异常（如 `ValueError`、`KeyError`）以 500 结束；生产环境下错误页里的说明换成固定的 “The application encountered an unexpected error and could not continue.”，异常内容只记进日志，不发给请求方。

`Unauthorized` 可以带认证方案和参数，生成 `WWW-Authenticate` 响应头：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import Unauthorized
from oldman_server.response import json

app = OldmanServer("shop")

@app.get("/account")
async def account(request):
    if request.token != "secret":
        raise Unauthorized("Sign in first.", scheme="Bearer", realm="shop")
    return json({"user": "alice"})
```

没有令牌时得到 401，响应头 `WWW-Authenticate: Bearer realm="shop"`。

## 自定义异常

继承 `OldmanServerException`，用类属性给出这类错误的默认值：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import OldmanServerException
from oldman_server.response import json

app = OldmanServer("shop")
SOLD_OUT = {1: "keyboard"}

class OutOfStock(OldmanServerException):
    status_code = 409
    quiet = True
    headers = {"retry-after": "3600"}

    @property
    def message(self):
        return f"{self.extra['name']} is out of stock"

@app.post("/cart/<product_id:int>")
async def add_to_cart(request, product_id):
    if product_id in SOLD_OUT:
        raise OutOfStock(extra={"name": SOLD_OUT[product_id]},
                         context={"product_id": product_id})
    return json({"added": product_id})
```

`POST /cart/1` 得到 409、响应头 `retry-after: 3600`，以及：

```json
{"description": "Conflict", "status": 409, "message": "keyboard is out of stock", "context": {"product_id": 1}}
```

每个属性既可以写在类上，也可以在抛出时作为参数传入（`OutOfStock(status_code=410)`、`NotFound("...", quiet=False)`）：

| 属性 | 作用 |
|---|---|
| `message` | 错误说明，也是异常的文本；不给时用状态码的标准说明（如 `Not Found`）。可以像上例一样写成属性，由 `extra` 拼出 |
| `status_code` | 响应的状态码 |
| `quiet` | 为真时默认处理不记 traceback；设 `NOISY_EXCEPTIONS = True` 则仍然记 |
| `headers` | 加到错误响应上的响应头 |
| `context` | 总是出现在错误页里，给请求方看的补充信息 |
| `extra` | 只在 debug 模式的完整错误页里出现，生产环境不发给请求方；适合拼错误说明、写日志 |

## 错误处理器

`@app.exception(异常类, ...)` 注册处理函数，签名是 `fn(request, exception)`，返回要送出的响应：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import NotFound
from oldman_server.response import json, text

app = OldmanServer("shop")

@app.exception(NotFound)
async def not_found(request, exception):
    return json({"error": "not found", "path": request.path}, status=404)

@app.exception(ValueError, KeyError)
async def bad_input(request, exception):
    return text(f"bad input: {exception}", status=400)

@app.get("/orders/<order_id:int>")
async def order(request, order_id):
    if order_id > 100:
        raise ValueError("order id out of range")
    return json({"id": order_id})
```

`GET /nowhere` 得到 `{"error": "not found", "path": "/nowhere"}`；`GET /orders/500` 得到 400 和 `bad input: order id out of range`。

- 查找处理函数时先找异常本身的类，没有就沿继承链找最近的祖先：上例里 `ValueError` 的子类也由 `bad_input` 处理。
- `Exception` 的处理函数接住所有没有更具体处理函数的异常；`@app.all_exceptions` 是 `@app.exception(Exception)` 的简写，`app.error_handler.add(异常类, fn)` 是不用装饰器的写法。
- 同一个异常类只能注册一个处理函数，第二次注册抛出 `ServerError`。
- 蓝图上注册的处理函数只处理这个蓝图的路由里抛出的异常；没有匹配到路由的请求（`NotFound`、`MethodNotAllowed`）不属于任何蓝图，它们的处理函数注册在应用上。见[蓝图、类视图与装饰器](blueprints-and-views.md)。

处理函数不论是普通函数还是协程，规则相同。返回 None 时按默认方式生成错误页，所以做些事（计数、记日志）之后返回 None 就退回默认的错误页；处理函数已经用 `request.respond()` 自己回应时，返回 None 表示已经回应过了：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import NotFound
from oldman_server.response import text

app = OldmanServer("shop")

@app.exception(NotFound)
async def count_and_fall_back(request, exception):
    request.app.ctx.misses = getattr(request.app.ctx, "misses", 0) + 1

@app.get("/")
async def home(request):
    return text("home")
```

处理函数自己抛出异常时：抛出框架异常（如 `raise NotFound("No such page")`）按这个新异常生成默认错误页；抛出其他异常时记一条错误日志，以 500 和 `An error occurred while handling an error` 结束。`ErrorHandler.default()`（见下一节）可以写成协程，同样会被 await。

响应已经开始送出（例如流式响应已经发出数据）之后才出现的异常无法再换成错误响应：这时错误处理器的处理函数不会被调用来回答请求，异常只记日志。要在这种时候做事，用 `http.lifecycle.exception` 信号，见[信号](middleware-and-listeners.md#内置事件)。

## 替换默认的错误页

没有处理函数的异常由 `ErrorHandler.default()` 生成错误页。要统一换掉它，继承 `ErrorHandler`，在创建应用时传入：

```python
from oldman_server import OldmanServer
from oldman_server.handlers import ErrorHandler
from oldman_server.response import json

class JSONErrorHandler(ErrorHandler):
    def default(self, request, exception):
        self.log(request, exception)
        status = getattr(exception, "status_code", 500)
        message = str(exception) if status < 500 else "internal error"
        return json({"error": message}, status=status)

app = OldmanServer("shop", error_handler=JSONErrorHandler())
```

`self.log()` 按上文 `quiet` 与 `NOISY_EXCEPTIONS` 的规则在 `oldman_server.error` 记 traceback；不调用它就不记。上例把 5xx 的说明换成固定文本，避免把内部信息发给请求方。

## 错误页的格式

默认的错误页有三种格式：HTML、JSON、纯文本。设置 `FALLBACK_ERROR_FORMAT` 决定用哪种，取值 `"auto"`（默认）、`"html"`、`"json"`、`"text"`，其他取值在设置时报错；单个路由可以用 `error_format` 参数单独指定：

```python
from oldman_server import OldmanServer

app = OldmanServer("shop")
app.config.FALLBACK_ERROR_FORMAT = "json"

@app.get("/report", error_format="text")
async def report(request):
    raise ValueError("report generator crashed")

@app.get("/stats")
async def stats(request):
    raise ValueError("stats crashed")
```

`/report` 的错误页是纯文本，以 `⚠️ 500 — Internal Server Error` 开头；`/stats` 的是 JSON。

`"auto"` 时依次这样决定：

1. 路由没有指定 `error_format` 时，看 handler 源码里的 `return`：都返回 `json(...)` 就用 JSON，都返回 `text(...)` 就用纯文本，都返回 `html(...)` 就用 HTML（也认 `content_type=` 参数）；返回的种类不止一种或看不出来时进入下一步。
2. 请求的 `Accept` 明确列出 `application/json`，或请求体的 `Content-Type` 是 JSON 时，用 JSON。
3. 否则按 `Accept` 在纯文本、JSON、HTML 中协商：浏览器（`Accept: text/html,...`）得到 HTML，`Accept: */*`（curl 等）得到纯文本。

生产环境的错误页只有状态、说明和 `context`。debug 模式（`app.run(debug=True)` 或 `dev=True`）下，不是 quiet 的异常得到完整的错误页，另外显示 `extra`、请求路径、查询参数和 traceback；quiet 的异常仍然只显示简要内容。HTML 错误页的页脚是 “powered by oldman-server”。

## 响应中间件里的异常

响应中间件抛出的异常与 handler 抛出的一样交给错误处理器，送出错误处理器生成的响应，这个响应不再经过响应中间件：

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import ServiceUnavailable
from oldman_server.response import json, text

app = OldmanServer("shop")

@app.on_response
async def add_version(request, response):
    response.headers["x-version"] = "1"

@app.on_response
async def save_session(request, response):
    if request.path == "/cart":
        raise ServiceUnavailable("session store unavailable")

@app.exception(ServiceUnavailable)
async def unavailable(request, exception):
    return json({"error": str(exception)}, status=503)

@app.get("/cart")
async def cart(request):
    return text("cart")
```

`GET /cart` 得到 503 和 `{"error": "session store unavailable"}`，没有 `x-version`。handler 抛出异常时则不同：错误处理器的响应照常经过响应中间件。送出错误响应时（包括错误处理器自己调用 `request.respond()`）响应中间件再出错，只记日志，照样送出错误响应。

流式响应在 `request.respond()` 处抛出响应中间件的异常；handler 不接住时同样交给错误处理器，接住之后可以改回别的响应，这个响应不再经过响应中间件。见[响应](response.md)。

## 上报异常

`@app.report_exception` 注册的函数收到应用和异常，用来把异常转给日志或错误追踪服务：

```python
import logging

from oldman_server import OldmanServer
from oldman_server.exceptions import OldmanServerException

app = OldmanServer("shop")
reporter = logging.getLogger("shop.errors")

@app.report_exception
async def report(app, exception):
    if isinstance(exception, OldmanServerException) and exception.status_code < 500:
        return
    reporter.error("unhandled %s: %s", type(exception).__name__, exception)
```

它是 `server.exception.report` 信号的处理函数，在后台任务里执行，不能用来改变响应。每个交给错误处理器的异常都会发出这个信号，包括 `NotFound` 这类 4xx 异常，所以上例先按状态码过滤；后台任务和信号处理函数里抛出的异常也会发出它。

## 日志

### 日志器

| 日志器 | 内容 |
|---|---|
| `oldman_server.root` | 框架的一般消息，包括开始服务时的那一行 |
| `oldman_server.error` | 异常的 traceback 与错误 |
| `oldman_server.access` | 访问日志 |
| `oldman_server.server` | 服务器的消息，例如原生主机不走快速路径的原因 |
| `oldman_server.websockets` | WebSocket 协议的消息，默认只记 WARNING 及以上 |

它们可以从 `oldman_server.log` 导入（`logger`、`error_logger`、`access_logger`、`server_logger`、`websockets_logger`）。应用自己的消息用自己的日志器（`logging.getLogger(__name__)`），便于和框架的消息分开配置。

### 默认配置

创建应用时，框架用 `logging.config.dictConfig` 应用 `oldman_server.log.LOGGING_CONFIG_DEFAULTS`：上面五个日志器级别为 INFO，`error` 写到标准错误，其余写到标准输出。debug 模式下 `oldman_server.root` 的级别调到 DEBUG。输出到终端时带颜色，设 `NO_COLOR = True` 关掉。

`OldmanServer(..., log_config=...)` 换成自己的配置；`configure_logging=False` 则完全不动 `logging`，交给应用或上层框架配置。下面的配置让框架的日志都输出成一行一个 JSON 对象：

```python
import copy

from oldman_server import OldmanServer
from oldman_server.log import LOGGING_CONFIG_DEFAULTS, logger

config = copy.deepcopy(LOGGING_CONFIG_DEFAULTS)
config["formatters"] = {
    "generic": {"class": "oldman_server.logging.formatter.JSONFormatter"},
    "access": {"class": "oldman_server.logging.formatter.JSONAccessFormatter"},
}
app = OldmanServer("shop", log_config=config)
```

这时 `logger.info("stock refreshed")` 输出一行 `{"timestamp":"2026-10-27 15:47:04 -0700","level":"INFO","message":"stock refreshed","name":"oldman_server.root",...}`，后面还有 `levelno`、`pathname`、`module`、`filename`、`lineno` 和记录上的其他字段。`LOGGING_CONFIG_DEFAULTS` 是纯数据（流写成 `"ext://sys.stdout"`，在应用配置时才解析），所以先 `copy.deepcopy` 一份再改，不修改原来的默认配置。

主进程开始服务时在 `oldman_server.root` 记一行 INFO，写出应用名、地址、运行方式与 worker 数，例如：

```text
oldman-server 0.1.10: shop on http://127.0.0.1:8000 (production mode, 1 worker)
```

这一行只在启动服务的进程里记一次，worker 进程和自动重载之后不再记。

### 访问日志

访问日志默认关闭。设 `ACCESS_LOG = True`，或 `app.run(access_log=True)` 打开；debug 模式下没有明确传 `access_log=False` 时自动打开。

```python
app.config.ACCESS_LOG = True
```

每个请求在 `oldman_server.access` 记一条，记录上带有 `host`（请求方地址与端口）、`request`（方法与完整 URL）、`status`、`byte`（响应体的字节数；流式响应取 `Content-Length`，没有时为 `chunked`）、`duration`（处理时间）这几个字段，默认格式输出为：

```text
Main |2026-10-27 15:41:11 -0700 INFO: 127.0.0.1:54960 GET http://shop/?page=2 200 5  0.1ms
```

访问日志让每个请求多一次日志记录。放在 nginx 等前端代理之后时，通常由代理记访问日志，应用这边保持关闭。
