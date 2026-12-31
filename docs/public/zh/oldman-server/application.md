# 应用与配置

每个服务从一个 `OldmanServer` 对象开始：路由、中间件、监听器、错误处理和配置都挂在它上面。本章说明怎样创建和取得应用对象、在哪里存放服务期间共用的对象，以及配置从哪里来、有哪些常用设置。运行方式见[入门](getting-started.md)，原生主机自己的设置见[原生主机](native-host.md)。

## 创建应用

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")
```

名字是必填的，以字母或下划线开头，只能包含字母、数字、`_` 和 `-`，否则抛出 `OldmanServerException`。 同一个进程里名字不能重复：再创建一个同名的应用会抛出 `OldmanServerException: App name "billing" already in use.`。

应用对象不接受新属性：`app.db = ...` 会抛出 `AttributeError`，自己的对象放在 [`app.ctx`](#应用上下文-ctx) 上。

应用要在模块顶层创建，不要放进 `if __name__ == "__main__":`。启动 worker 进程的运行会在每个 worker 里重新导入模块、按名字取回应用（或者由 [AppLoader](getting-started.md#用-apploader-创建应用) 创建），路由、中间件、监听器也都要在模块导入时登记好。

构造参数：

| 参数 | 含义 |
|---|---|
| `name` | 应用名，见上文；也出现在启动日志和 worker 的进程名里 |
| `config` | 自己创建的 `Config` 对象，见[自定义 Config](#自定义-config) |
| `ctx` | 代替默认的 `SimpleNamespace` 作为 `app.ctx`，见[应用上下文](#应用上下文-ctx) |
| `env_prefix` | 读取环境变量的前缀，默认 `OLDMAN_SERVER_`；`None` 表示不读，见[环境变量](#环境变量) |
| `request_class` | `Request` 的子类，每个请求用它创建，见[自定义请求类](#自定义请求类) |
| `error_handler` | `ErrorHandler` 的实例，见[异常与错误处理](errors-and-logging.md) |
| `strict_slashes` | 路由默认是否区分路径结尾的 `/`，默认 `False`，见[路由](routing.md) |
| `log_config`、`configure_logging` | 日志的 `dictConfig` 配置与是否由应用配置日志，见[异常与错误处理](errors-and-logging.md) |
| `dumps`、`loads` | 编码与解析 JSON 的函数，见 [JSON 函数](#json-函数) |
| `router`、`signal_router` | 换用自己的路由器或信号路由器 |

换掉 `router`，或者换上改变了 `Request` 行为的 `request_class`（只加新名字、只覆写 `make_context()` 或 `generate_id()` 的不算）后，原生主机不能为这个应用走快速路径，改用一般路径处理每个请求，行为相同但每个请求多花几微秒；启动时 `oldman_server.server` 记一条 INFO 说明原因（见[原生主机](native-host.md)）。

## 取得已创建的应用

创建的应用按名字登记，在拿不到应用对象的模块里用 `OldmanServer.get_app()` 取回：

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

# 另一个模块里
same = OldmanServer.get_app("billing")
assert same is app

# 进程里只有一个应用时，可以不写名字
assert OldmanServer.get_app() is app
```

名字不存在时抛出 `OldmanServerException`；`get_app("reports", force_create=True)` 则在不存在时创建一个新应用。没有写名字而进程里有多个应用（或一个也没有）时同样抛出 `OldmanServerException`。

## 应用上下文 ctx

`app.ctx` 存放服务期间共用的对象，如数据库连接池、HTTP 客户端、缓存。默认是一个空的 `SimpleNamespace`，属性随意添加。最好在 `before_server_start` 监听器里创建这些对象，在 `after_server_stop` 里关闭：监听器在开始接受请求之前、在每个服务进程里各执行一次（监听器见[中间件与监听器](middleware-and-listeners.md)）。

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("billing")

class Counter:
    def __init__(self) -> None:
        self.value = 0

@app.before_server_start
async def create_counter(app: OldmanServer) -> None:
    app.ctx.counter = Counter()

@app.get("/hits")
async def hits(request: Request):
    request.app.ctx.counter.value += 1
    return json({"hits": request.app.ctx.counter.value})
```

`app.ctx` 是每个进程自己的对象：多个 worker 时，每个 worker 各有一个 `Counter`，计数互不相干。要在 worker 之间共享数据，见下一节，或者用数据库、Redis 这类外部存储。

也可以在创建时传入自己的上下文对象，便于类型检查：

```python
from oldman_server import OldmanServer

class Context:
    def __init__(self) -> None:
        self.started = False

app = OldmanServer("billing", ctx=Context())
assert isinstance(app.ctx, Context)
```

传入的对象即使为空（如空字典 `{}`）也照用。

## 进程间共享：shared_ctx

`app.shared_ctx` 用来在同一个服务的各个 worker 进程之间共享 `multiprocessing` 与 `ctypes` 的对象（`Value`、`Array`、`Queue`、`Lock` 等）。这些对象必须在主进程的 `main_process_start` 监听器里创建，之后每个 worker 的 `app.shared_ctx` 上都能取到：

```python
from multiprocessing import Value

from oldman_server import OldmanServer, Request, json

app = OldmanServer("billing")

@app.main_process_start
async def create_total(app: OldmanServer) -> None:
    app.shared_ctx.total = Value("i", 0)

@app.get("/total")
async def total(request: Request):
    shared = request.app.shared_ctx.total
    with shared.get_lock():
        shared.value += 1
        return json({"total": shared.value})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=2)
```

- 普通对象（`int`、`dict`、`list` 等）放进 `shared_ctx` 不会被共享，每个进程拿到的是各自的副本；放入时记一条警告。
- 只能在 `main_process_start` 里放入。worker 进程里（以及单进程运行开始服务之后）再给 `shared_ctx` 赋值会抛 `RuntimeError`；只属于一个进程的对象放在 `app.ctx`。
- 只在同一个主进程管理的 worker 之间共享，不跨机器，也不跨服务。
- 单进程运行（Linux 上 `app.run()` 的默认方式）时 `main_process_start` 同样执行，`shared_ctx` 照常可用，服务期间同样不可再写，运行结束后解锁。

## 配置

`app.config` 是一个字典，也可以用属性方式读写。设置名一律用大写：从文件、对象和环境变量载入时只取大写的名字。

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

app.config.DB_NAME = "billing"
app.config["DB_USER"] = "billing_app"
app.config.update({"DB_HOST": "localhost", "DB_PORT": 5432})

assert app.config.DB_HOST == app.config["DB_HOST"] == "localhost"
```

读一个不存在的设置时，属性方式抛出 `AttributeError: Config has no 'X'`，字典方式抛出 `KeyError`。

### 从文件或对象载入

`app.update_config()` 接受 Python 文件的路径、字典、类或实例，只取其中大写的名字：

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

# settings.py 的内容：
#   DB_HOST = "db.internal"
#   DB_PORT = 5432
#   debug_note = "lowercase names are ignored"
app.update_config("${BILLING_HOME}/settings.py")

app.update_config({"PAGE_SIZE": 50})

class Limits:
    MAX_ITEMS = 1000

app.update_config(Limits)
app.update_config(Limits())
```

路径里的 `${环境变量}` 会被替换成它的值（`$变量` 不替换）；文件不存在时抛出错误。

### 环境变量

创建应用时，以 `OLDMAN_SERVER_` 开头、全大写的环境变量去掉前缀后载入配置：

```sh
export OLDMAN_SERVER_REQUEST_TIMEOUT=10
export OLDMAN_SERVER_FEATURE_REPORTS=yes
export OLDMAN_SERVER_DB_HOST=db.internal
```

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")
assert app.config.REQUEST_TIMEOUT == 10
assert app.config.FEATURE_REPORTS is True
assert app.config.DB_HOST == "db.internal"
```

值按顺序尝试转换成 `int`、`float`、`bool`，都不行就是字符串。`bool` 不分大小写地接受 `y`、`yes`、`yep`、`yup`、`t`、`true`、`on`、`enable`、`enabled`（真）与 `n`、`no`、`f`、`nope`、`false`、`off`、`disable`、`disabled`（假）；`1`、`0` 先被转换成整数。

环境变量只在创建 `Config` 时读一次，之后再改环境变量不影响已有的应用；需要时可以调用 `app.config.load_environment_vars(prefix)` 再读一次。

换一个前缀，或者完全不读环境变量：

```python
from oldman_server import OldmanServer

billing = OldmanServer("billing", env_prefix="BILLING_")   # 读 BILLING_REQUEST_TIMEOUT 等
isolated = OldmanServer("isolated", env_prefix=None)      # 不读环境变量
```

除了内置的转换，还可以加自己的转换函数：函数接收字符串，转换不了时抛出 `ValueError`，交给下一个转换（自己加的先试）。需要知道变量名或默认值时，继承 `DetailedConverter`。要让不合规的值使创建应用失败，抛出 `ValueError` 以外的异常：

```python
from uuid import UUID

from oldman_server import Config, OldmanServer
from oldman_server.config import DetailedConverter

class PortConverter(DetailedConverter):
    def __call__(self, full_key: str, config_key: str, value: str, defaults: dict):
        if not config_key.endswith("_PORT"):
            raise ValueError
        port = int(value)
        if not 1 <= port <= 65535:
            raise TypeError(f"{full_key}: invalid port {port}")
        return port

app = OldmanServer("billing", config=Config(converters=[UUID, PortConverter()]))
```

转换函数在创建 `Config` 时就要给出，后加的（`app.config.register_type(...)`）只对之后再读的环境变量起作用。

### 自定义 Config

需要自己的默认值时，在 `Config` 的子类上用大写的类属性写出来，或者用 `Config(defaults=...)`。子类上大写的类属性就是默认设置（与 `update_config(类)` 读类的规则相同）：`config.FOO`、`config.get("FOO")`、迭代与原生主机读到的都是它，环境变量与之后的赋值覆盖它；子类的子类可以再覆盖。小写的属性与方法照常属于类。

```python
from oldman_server import Config, OldmanServer

class BillingConfig(Config):
    PAGE_SIZE = 50
    CURRENCY = "CNY"

app = OldmanServer("billing", config=BillingConfig())
other = OldmanServer("other", config=Config(defaults={"PAGE_SIZE": 20}))
```

传了 `config` 就不能再传 `env_prefix`，否则抛出 `OldmanServerException`；要改前缀，写在 `Config(env_prefix="BILLING_")` 里。

### 常用设置

下表是请求处理、超时与运行相关的设置及默认值。原生主机自己的 `NATIVE_*` 设置见[原生主机](native-host.md)；代理与客户端地址的设置（`PROXIES_COUNT`、`REAL_IP_HEADER`、`FORWARDED_SECRET`、`FORWARDED_FOR_HEADER`、`TRUSTED_PROXIES`、`UNIX_SOCKET_MODE`）见[部署](deployment.md)；日志相关的设置见[异常与错误处理](errors-and-logging.md)；`WEBSOCKET_*` 见 [WebSocket](websockets.md)。

| 设置 | 默认 | 含义 |
|---|---|---|
| `REQUEST_MAX_SIZE` | `100000000` | 请求体上限（字节），在 handler 读取时检查，`stream=True` 的 handler 不受它约束 |
| `REQUEST_MAX_HEADER_SIZE` | `8192` | 请求头上限（字节），最大 16384 |
| `REQUEST_BUFFER_SIZE` | `65536` | 还在到达的请求体按它流控：交给 Python 而 handler 还没读走的部分不超过它，handler 读得慢，连接就收得慢 |
| `REQUEST_TIMEOUT` | `60` | 请求头到达期间的期限（秒），到期由错误处理器回 408 |
| `RESPONSE_TIMEOUT` | `60` | handler 运行期间（包括请求体还在到达时）的期限（秒），到期取消 handler，由错误处理器回 503 “Response Timeout”；请求体还在到达时，每收到数据就重新计时。`0` 或 `None` 表示不限，这时请求体发到一半就停下的客户端也不会被切断 |
| `KEEP_ALIVE` | `True` | 是否保持连接 |
| `KEEP_ALIVE_TIMEOUT` | `120` | 两个请求之间空闲连接保留的时间（秒） |
| `GRACEFUL_SHUTDOWN_TIMEOUT` | `15.0` | 停止时不再接受连接、关闭空闲满一秒的连接，在这段时间内等在途请求结束、响应写完，之后取消与切断剩下的。`spawn()` 的任务与信号处理函数也在这段时间内做完，见[后台任务](middleware-and-listeners.md#服务器停止时) |
| `GRACEFUL_TCP_CLOSE_TIMEOUT` | `5.0` | 与 `KEEP_ALIVE_TIMEOUT` 相加作为写出的期限：请求方这么久不接收响应（一次写出，大响应按每 1 MiB 计）就断开连接，handler 被取消（两种服务器相同）；asyncio 服务器关闭还有数据没写完的连接时也用这个期限 |
| `FORM_KEEP_BLANK_VALUES` | `True` | `request.form` 是否包含 urlencoded 表单里留空的字段，见[请求](request.md) |
| `REQUEST_ID_HEADER` | `"X-Request-ID"` | `request.id` 取自这个请求头，见[请求](request.md) |
| `FALLBACK_ERROR_FORMAT` | `"auto"` | 未处理异常的错误页格式，见[异常与错误处理](errors-and-logging.md) |
| `ACCESS_LOG` | `False` | 是否记访问日志；`debug=True` 时没有明确设置就打开 |
| `HTTP_AUTO_HEAD` | `True` | 路径有 GET 而没有 HEAD 时，HEAD 请求由 GET 的路由回答，见[路由](routing.md#注册路由) |
| `HTTP_AUTO_OPTIONS` | `True` | 路径有路由而没有 OPTIONS 时，OPTIONS 请求得到 204 与 `Allow`，见[路由](routing.md#注册路由) |
| `AUTO_RELOAD` | `False` | 源文件改动时重启 worker，由 `run(auto_reload=True)` 或 `dev=True` 设置 |
| `EVENT_AUTOREGISTER` | `False` | `app.event()` 等一个没有登记过的信号时自动登记它，而不是抛出 `NotFound`，见[中间件与监听器](middleware-and-listeners.md) |
| `USE_UVLOOP` | 不设 | `app.run()` 时是否换用 uvloop：不设时除 Windows 外都用；`create_server()` 沿用已有的事件循环，这个设置不起作用 |
| `DEPRECATION_FILTER` | `"once"` | oldman-server 的 `DeprecationWarning` 的 `warnings` 过滤动作 |
| `PRELOAD` | `None` | 启动时要放进 `LD_PRELOAD` 的库，见[原生主机](native-host.md) |
| `WORKER_HEALTH_TIMEOUT` | `None` | worker 的事件循环这么多秒没有心跳就由 worker manager 重启，至少 1；不设不监视，见[部署](deployment.md#worker-存活监视) |

原生主机执行这些超时的细节（小于 0.1 秒按 0.1 秒、请求头的期限从第一个字节起计、流式响应开始后不再受 `RESPONSE_TIMEOUT` 约束等）见[原生主机](native-host.md)。

## 自定义请求类

`request_class` 让每个请求用自己的 `Request` 子类创建，例如加属性或换掉请求编号的生成方式。`request.id` 先取请求头 `X-Request-ID`（`REQUEST_ID_HEADER`），没有时才调用 `generate_id()`：

```python
import time

from oldman_server import OldmanServer, Request, text

class NanoRequest(Request):
    def generate_id(self):
        return time.time_ns()

app = OldmanServer("billing", request_class=NanoRequest)

@app.get("/")
async def index(request: NanoRequest):
    return text(str(request.id))
```

这样的请求类保留快速路径；覆写 `Request` 的其他方法或属性就会离开它（见[原生主机](native-host.md)）。只想在路由之前改写请求路径时，用 `@app.rewrite_path`（见[中间件与监听器](middleware-and-listeners.md)），它不影响快速路径。

## JSON 函数

`json()` 响应、`request.json`、JSON 错误页默认用 orjson 编码与解析。`dumps` 与 `loads` 换成别的函数：

```python
import json
from functools import partial

from oldman_server import OldmanServer

# 超过 64 位的整数按原值解析，而不是变成 float
app = OldmanServer("billing", loads=json.loads)

# json() 响应改用标准库编码，保留中文字符
pretty = OldmanServer("pretty", dumps=partial(json.dumps, ensure_ascii=False, indent=2))
```

`dumps` 设在响应类上、`loads` 设在 `Request` 类上，所以对同一进程里的所有应用生效，不只是这一个。只想在个别地方换，用 `json(..., dumps=...)` 与 `request.load_json(loads=...)`，见[响应](response.md)与[请求](request.md)。

orjson 的编码规则（`datetime`、`UUID`、`dataclass` 可直接编码，`Decimal` 编码成数字）与 `json()` 的其他参数见[响应](response.md)。
