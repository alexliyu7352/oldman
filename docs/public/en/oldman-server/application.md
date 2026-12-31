# Application and configuration

Every service starts with an `OldmanServer` object: routes, middleware, listeners, error handling and configuration all hang on it. This chapter explains how to create and get the application object, where to keep the objects that are shared while the service runs, where configuration comes from, and which settings are commonly used. For the ways of running, see [Getting started](getting-started.md). For the native host's own settings, see [Native host](native-host.md).

## Creating an application

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")
```

The name is required. It starts with a letter or an underscore and may contain only letters, digits, `_` and `-`; otherwise `OldmanServerException` is raised. Names must be unique within a process: creating a second application with the same name raises `OldmanServerException: App name "billing" already in use.`.

The application object does not accept new attributes: `app.db = ...` raises `AttributeError`. Keep your own objects on [`app.ctx`](#application-context-ctx).

Create the application at the top level of a module, not inside `if __name__ == "__main__":`. A run that starts worker processes imports the module again in each worker and gets the application back by name (or has [AppLoader](getting-started.md#creating-the-application-with-apploader) create it), so routes, middleware and listeners must also be registered by the time the module has been imported.

Constructor arguments:

| Argument | Meaning |
|---|---|
| `name` | The application name, see above. It also appears in the startup log and in the workers' process names |
| `config` | A `Config` object that you create yourself, see [A custom Config](#a-custom-config) |
| `ctx` | Used as `app.ctx` instead of the default `SimpleNamespace`, see [Application context](#application-context-ctx) |
| `env_prefix` | Prefix of the environment variables to read, `OLDMAN_SERVER_` by default. `None` means none are read, see [Environment variables](#environment-variables) |
| `request_class` | A subclass of `Request` that is used to create each request, see [A custom request class](#a-custom-request-class) |
| `error_handler` | An instance of `ErrorHandler`, see [Exceptions and error handling](errors-and-logging.md) |
| `strict_slashes` | Whether routes distinguish a trailing `/` by default, `False` by default, see [Routing](routing.md) |
| `log_config` and `configure_logging` | The `dictConfig` configuration for logging and whether the application configures logging, see [Exceptions and error handling](errors-and-logging.md) |
| `dumps` and `loads` | Functions that encode and parse JSON, see [JSON functions](#json-functions) |
| `router` and `signal_router` | Replace the router or the signal router with your own |

After you replace `router`, or pass a `request_class` that changes what `Request` does (one that only adds new names, or only overrides `make_context()` or `generate_id()`, does not), the native host cannot use the fast path for this application and handles each request on the full path instead. The behavior is the same, but each request takes a few microseconds longer. At startup, `oldman_server.server` logs an INFO record that says why (see [Native host](native-host.md)).

## Getting an existing application

A created application is registered under its name. In a module that has no access to the application object, get it back with `OldmanServer.get_app()`:

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

# In another module
same = OldmanServer.get_app("billing")
assert same is app

# When the process has only one application, the name can be omitted
assert OldmanServer.get_app() is app
```

A name that does not exist raises `OldmanServerException`. `get_app("reports", force_create=True)` instead creates a new application if none exists. Omitting the name when the process has several applications (or none) also raises `OldmanServerException`.

## Application context: ctx

`app.ctx` holds the objects shared while the service runs, such as database connection pools, HTTP clients and caches. By default it is an empty `SimpleNamespace`, and you can add any attributes you like. It is best to create these objects in a `before_server_start` listener and close them in `after_server_stop`: each listener runs once in every server process, the first one before requests are accepted (for listeners, see [Middleware and listeners](middleware-and-listeners.md)).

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

`app.ctx` belongs to each process: with multiple workers, each worker has its own `Counter`, and the counts are independent of each other. To share data between workers, see the next section, or use external storage such as a database or Redis.

You can also pass in your own context object when you create the application, which helps type checking:

```python
from oldman_server import OldmanServer

class Context:
    def __init__(self) -> None:
        self.started = False

app = OldmanServer("billing", ctx=Context())
assert isinstance(app.ctx, Context)
```

The object you pass in is used even if it is empty (such as an empty dictionary `{}`).

## Sharing between processes: shared_ctx

`app.shared_ctx` shares `multiprocessing` and `ctypes` objects (`Value`, `Array`, `Queue`, `Lock` and so on) between the worker processes of one service. These objects must be created in a `main_process_start` listener in the main process. After that, every worker can get them from its `app.shared_ctx`:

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

- Ordinary objects (`int`, `dict`, `list` and so on) that you put in `shared_ctx` are not shared: each process gets its own copy. Putting one in logs a warning.
- You can add objects only in `main_process_start`. Assigning to `shared_ctx` in a worker process (or in a single-process run once serving has started) raises `RuntimeError`. Keep objects that belong to only one process on `app.ctx`.
- Objects are shared only between workers managed by the same main process, not across machines or services.
- A single-process run (the default way `app.run()` runs on Linux) also executes `main_process_start`, so `shared_ctx` works as usual. It likewise cannot be written while the application is serving, and it is unlocked after the run ends.

## Configuration

`app.config` is a dictionary that can also be read and written as attributes. Setting names are always uppercase: loading from files, objects and environment variables takes only uppercase names.

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

app.config.DB_NAME = "billing"
app.config["DB_USER"] = "billing_app"
app.config.update({"DB_HOST": "localhost", "DB_PORT": 5432})

assert app.config.DB_HOST == app.config["DB_HOST"] == "localhost"
```

Reading a setting that does not exist raises `AttributeError: Config has no 'X'` with attribute access and `KeyError` with dictionary access.

### Loading from a file or an object

`app.update_config()` accepts the path of a Python file, a dictionary, a class or an instance, and takes only the uppercase names from it:

```python
from oldman_server import OldmanServer

app = OldmanServer("billing")

# Contents of settings.py:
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

`${VARIABLE}` in a path is replaced with the value of that environment variable (`$VARIABLE`, without braces, is not replaced). A file that does not exist raises an error.

### Environment variables

When an application is created, environment variables that start with `OLDMAN_SERVER_` and are all uppercase are loaded into the configuration with the prefix removed:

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

A value is converted by trying `int`, `float` and `bool` in that order, and it stays a string if none of them works. `bool` accepts `y`, `yes`, `yep`, `yup`, `t`, `true`, `on`, `enable` and `enabled` (true) and `n`, `no`, `f`, `nope`, `false`, `off`, `disable` and `disabled` (false), ignoring case. `1` and `0` are converted to integers first.

Environment variables are read only once, when the `Config` is created, so changing them afterwards does not affect existing applications. You can call `app.config.load_environment_vars(prefix)` to read them again when needed.

To use another prefix, or to read no environment variables at all:

```python
from oldman_server import OldmanServer

billing = OldmanServer("billing", env_prefix="BILLING_")   # reads BILLING_REQUEST_TIMEOUT and so on
isolated = OldmanServer("isolated", env_prefix=None)      # reads no environment variables
```

Besides the built-in conversions, you can add your own conversion functions. A function receives the string and raises `ValueError` if it cannot convert it, which passes the string on to the next conversion (your own are tried first). If you need to know the variable name or the default values, subclass `DetailedConverter`. To make an invalid value fail the creation of the application, raise an exception other than `ValueError`:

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

Conversion functions have to be given when the `Config` is created. Ones added later (`app.config.register_type(...)`) only affect environment variables that are read afterwards.

### A custom Config

When you need your own defaults, write them as uppercase class attributes on a subclass of `Config`, or use `Config(defaults=...)`. The uppercase class attributes of the subclass are default settings (by the same rule that `update_config()` uses to read a class): `config.FOO`, `config.get("FOO")`, iteration and the native host all read them, and environment variables and later assignments override them. A subclass of the subclass can override them again. Lowercase attributes and methods belong to the class as usual.

```python
from oldman_server import Config, OldmanServer

class BillingConfig(Config):
    PAGE_SIZE = 50
    CURRENCY = "CNY"

app = OldmanServer("billing", config=BillingConfig())
other = OldmanServer("other", config=Config(defaults={"PAGE_SIZE": 20}))
```

If you pass `config`, you cannot also pass `env_prefix`; doing so raises `OldmanServerException`. To change the prefix, write it in `Config(env_prefix="BILLING_")`.

### Common settings

The following table lists the settings related to request handling, timeouts and running, with their defaults. For the native host's own `NATIVE_*` settings, see [Native host](native-host.md). For the settings for proxies and client addresses (`PROXIES_COUNT`, `REAL_IP_HEADER`, `FORWARDED_SECRET`, `FORWARDED_FOR_HEADER`, `TRUSTED_PROXIES`, `UNIX_SOCKET_MODE`), see [Deployment](deployment.md). For logging settings, see [Exceptions and error handling](errors-and-logging.md), and for `WEBSOCKET_*`, see [WebSocket](websockets.md).

| Setting | Default | Meaning |
|---|---|---|
| `REQUEST_MAX_SIZE` | `100000000` | Request body limit in bytes, checked as the handler reads. Handlers with `stream=True` are not bound by it |
| `REQUEST_MAX_HEADER_SIZE` | `8192` | Request header limit in bytes, at most 16384 |
| `REQUEST_BUFFER_SIZE` | `65536` | Flow control for a request body that is still arriving: the part handed to Python that the handler has not yet read never exceeds it, so a slow handler makes the connection receive slowly |
| `REQUEST_TIMEOUT` | `60` | Deadline in seconds for the request headers to arrive. When it expires, the error handler answers 408 |
| `RESPONSE_TIMEOUT` | `60` | Deadline in seconds while the handler runs (including while the request body is still arriving). When it expires, the handler is cancelled and the error handler answers 503 "Response Timeout". While the request body is still arriving, the clock restarts each time data is received. `0` or `None` means no limit; a client that stops halfway through its request body is then not cut off either |
| `KEEP_ALIVE` | `True` | Whether to keep connections alive |
| `KEEP_ALIVE_TIMEOUT` | `120` | How long in seconds an idle connection is kept between two requests |
| `GRACEFUL_SHUTDOWN_TIMEOUT` | `15.0` | On stop, the server stops accepting connections, closes connections that have been idle for a second, waits this long for in-flight requests to finish and their responses to be written, then cancels and cuts off the rest. `spawn()` tasks and signal handlers have the same time to finish, see [background tasks](middleware-and-listeners.md#when-the-server-stops) |
| `GRACEFUL_TCP_CLOSE_TIMEOUT` | `5.0` | Added to `KEEP_ALIVE_TIMEOUT` to form the write deadline: if the client does not receive the response for that long (one write; a large response is counted per 1 MiB), the connection is closed and the handler is cancelled (the same for both servers). The asyncio server applies the same deadline when it closes a connection that still has data to write |
| `FORM_KEEP_BLANK_VALUES` | `True` | Whether `request.form` has the fields of an urlencoded form that were left empty, see [Requests](request.md) |
| `REQUEST_ID_HEADER` | `"X-Request-ID"` | `request.id` is taken from this request header, see [Requests](request.md) |
| `FALLBACK_ERROR_FORMAT` | `"auto"` | Format of the error page for unhandled exceptions, see [Exceptions and error handling](errors-and-logging.md) |
| `ACCESS_LOG` | `False` | Whether to write an access log. With `debug=True`, it is turned on unless you set it explicitly |
| `HTTP_AUTO_HEAD` | `True` | When a path has GET but no HEAD, a HEAD request is answered by the GET route, see [Routing](routing.md#registering-routes) |
| `HTTP_AUTO_OPTIONS` | `True` | When a path has routes but no OPTIONS, an OPTIONS request gets 204 with `Allow`, see [Routing](routing.md#registering-routes) |
| `AUTO_RELOAD` | `False` | Restart the workers when source files change. It is set by `run(auto_reload=True)` or `dev=True` |
| `EVENT_AUTOREGISTER` | `False` | When `app.event()` waits for a signal that has not been registered, register it automatically instead of raising `NotFound`, see [Middleware and listeners](middleware-and-listeners.md) |
| `USE_UVLOOP` | Unset | Whether `app.run()` switches to uvloop: when unset, it is used everywhere except Windows. `create_server()` keeps the existing event loop, and this setting has no effect there |
| `DEPRECATION_FILTER` | `"once"` | The `warnings` filter action for oldman-server's `DeprecationWarning` |
| `PRELOAD` | `None` | Libraries to put in `LD_PRELOAD` at startup, see [Native host](native-host.md) |
| `WORKER_HEALTH_TIMEOUT` | `None` | The worker manager restarts a worker whose event loop has had no heartbeat for this many seconds, at least 1. When unset, workers are not monitored, see [Deployment](deployment.md#worker-health-monitoring) |

For how the native host applies these timeouts (anything below 0.1 seconds counts as 0.1 seconds, the deadline for request headers starts at the first byte, a streaming response is no longer bound by `RESPONSE_TIMEOUT` once it has started, and so on), see [Native host](native-host.md).

## A custom request class

With `request_class`, each request is created from your own subclass of `Request`, for example to add attributes or to change how the request ID is generated. `request.id` first takes the request header `X-Request-ID` (`REQUEST_ID_HEADER`) and calls `generate_id()` only when there is none:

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

Such a request class keeps the fast path; overriding any other method or attribute of `Request` leaves it (see [Native host](native-host.md)). If you only want to rewrite the request path before routing, use `@app.rewrite_path` (see [Middleware and listeners](middleware-and-listeners.md)), which does not affect the fast path.

## JSON functions

`json()` responses, `request.json` and JSON error pages are encoded and parsed with orjson by default. You can replace `dumps` and `loads` with other functions:

```python
import json
from functools import partial

from oldman_server import OldmanServer

# Parse integers wider than 64 bits exactly instead of turning them into float
app = OldmanServer("billing", loads=json.loads)

# Encode json() responses with the standard library and keep Chinese characters
pretty = OldmanServer("pretty", dumps=partial(json.dumps, ensure_ascii=False, indent=2))
```

`dumps` is set on the response class and `loads` on the `Request` class, so they apply to every application in the same process, not just this one. To change them only in particular places, use `json(..., dumps=...)` and `request.load_json(loads=...)`, see [Responses](response.md) and [Requests](request.md).

For orjson's encoding rules (`datetime`, `UUID` and `dataclass` values encode directly, and `Decimal` encodes as a number) and the other arguments of `json()`, see [Responses](response.md).

<!-- source: zh/oldman-server/application.md @ 7060f6e8 -->
