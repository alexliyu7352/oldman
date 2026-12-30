# Middleware, listeners, signals, and background tasks

Middleware and path rewriting apply to every request. Listeners apply to the startup and shutdown of the server. Signals hand fixed points in request handling and in the server lifecycle to the application, and they can also pass custom events around inside the application. A background task is an asyncio task attached to the application: the framework registers it and cleans it up on shutdown.

Every example below is a complete module. Add `app.run()` (see [getting started](getting-started.md)) to run it, or send requests to it directly with the [test client](testing.md).

## Middleware

Request middleware runs before the handler, with the signature `fn(request)`. Response middleware runs after the handler returns a response and before the response is sent, with the signature `fn(request, response)`. Both can be ordinary functions or coroutine functions.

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

A request for `/` with `x-user: alice` returns `hello alice`, and the response headers include `x-handled-for: alice`. `request.ctx` is a namespace that belongs to one request. The handler and later middleware can read the attributes that middleware writes into it.

Besides `@app.on_request` and `@app.on_response`, there are two equivalent ways to register middleware:

```python
async def log_path(request):
    request.ctx.logged = True

app.register_middleware(log_path, "request")

@app.middleware("response")
async def add_version(request, response):
    response.headers["x-version"] = "1"
```

Middleware registered on the application applies to all routes. Middleware registered on a blueprint applies only to the routes of that blueprint; see [blueprints, class-based views, and decorators](blueprints-and-views.md).

For a route that does not stream, the request body has been read before request middleware runs, so request middleware can use `request.body`, `request.json`, and `request.form` directly. For a route with `stream=True`, the request body has not been read yet when the middleware runs; see [requests](request.md).

### Responding early

When request middleware returns a response, the remaining request middleware and the handler do not run, and the response goes through response middleware as usual. Returning None continues with the next step.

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

A request for `/admin/report` without `Authorization` gets 401 and `{"error": "token required"}`, and the response headers also include `cache-control: no-store`. With `Authorization: Bearer <token>`, the handler answers.

Response middleware can modify the `response` passed to it directly (add or remove response headers, change the status code). When it returns a new response, that response replaces the original one, and the response middleware that has not run yet does not run:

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

Response middleware runs in the reverse order of registration (see the next section), so `replace_server_errors` runs first. `/fail` gets 503 and has no `x-version`, because `add_version` did not run. `/ok` answers normally with `x-version: 1`.

Response middleware runs only once per request, including when the handler calls `request.respond()` itself.

### Execution order

Request middleware runs in the order of registration, and response middleware runs in the reverse order. The larger the `priority` (0 by default), the further out the middleware is: it runs earlier as request middleware and later as response middleware. Middleware with the same `priority` follows the order described above.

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

After one `GET /` has been handled, `order` contains `request outer`, `request first`, `handler`, `response third`, `response second`, and `response outer`, in that order.

A request that matches no route (404, 405) also goes through the middleware of the application: request middleware runs as usual, and the response that the error handler produces then goes through response middleware. When the application above handles `GET /missing`, `order` has the same order, only without `handler`.

### Run only when needed

Some middleware, such as session middleware, concerns only part of the requests. With `needs_cookie` and `needs_ctx`, the framework does not call it when a request has no use for it:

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

A request for `/` without a cookie returns `visitor`, and neither middleware function runs. With `Cookie: session_id=abc` it returns `alice`, and the response carries `cache-control: private`.

- `needs_cookie` is for request middleware: it is not called when the request has no cookie with this name.
- `needs_ctx` is for response middleware: it is not called when nobody has set this attribute of `request.ctx` by the time its turn comes. An attribute set in the handler counts too.

They only save calls, so the middleware must still check for itself. It is also called when the `Cookie` header contains the name somewhere else, inside a value or as part of a longer name. A cookie that `request.cookies.get()` can find is never missed.

Give `needs_cookie` the name that the client sends. `request.cookies.session_id` reads the cookie named `session-id`, so the matching form is `needs_cookie="session-id"`.

Request middleware can be registered with `needs_cookie`, and response middleware with `needs_ctx`. This holds for `middleware()`, `on_request()`, and `on_response()` of the application, of blueprints, and of blueprint groups, and for `app.register_middleware()`; the wrong one of the two raises `TypeError`. They cannot be used when the request class changes where cookies come from or defines `ctx` itself. Middleware that is not called does not send the `http.middleware.before` and `http.middleware.after` signals either.

### Exceptions in middleware

An exception raised by request middleware goes to the error handler, just like one raised by a handler. An exception raised by response middleware also goes to the error handler, and the response that the error handler produces is sent. That response does not go through response middleware again. See [exceptions, error handling, and logging](errors-and-logging.md#exceptions-in-response-middleware).

## Rewriting the path

A function registered with `@app.rewrite_path` runs for every request before routing and all middleware. It returns a new path (starting with `/`) or None (keep the original path). Several rewrite functions run one after another in the order of registration, and each one sees the path as rewritten by the previous one. After that, the `path` of the request and routing both use the new path. The query string is kept, and `raw_url` is still exactly what the client sent.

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

`GET /zh/products?page=2` returns `{"language": "zh", "path": "/products", "page": "2", "raw_url": "/zh/products?page=2"}`. `GET /products` is not rewritten, and the language is `en`. `/fr/products` is not rewritten and matches no route, so it gets 404.

A rewrite function is an ordinary function and cannot be a coroutine. When the returned path does not start with `/`, the request ends with 500. An exception raised by a rewrite function goes to the error handler.

For needs such as telling languages or tenants apart by path prefix, rewrite the path instead of using a custom request class: rewriting the path in a request class takes the application off the fast path of the native host, and `@app.rewrite_path` does not; see [native host](native-host.md).

## Listeners

A listener is a function that runs at a fixed point when the server starts and stops. Its signature is `fn(app)`, and it can be an ordinary function or a coroutine function.

| Event | Process it runs in | When |
|---|---|---|
| `main_process_start` | Main process, once | Before serving starts, before the listening socket is bound |
| `main_process_ready` | Main process, once | After the listening socket is bound and before the server processes start; with multiple workers, `app.manager` is available from this point on |
| `main_process_stop` | Main process, once | When the server ends |
| `before_server_start` | Every server process | Before the server starts accepting connections |
| `after_server_start` | Every server process | After the server starts serving |
| `before_server_stop` | Every server process | When shutdown begins, before the server closes |
| `after_server_stop` | Every server process | After the server has stopped |
| `reload_process_start`, `reload_process_stop` | Auto-reload process | Only when `auto_reload` (or `dev`) is on, when the reload process starts and stops |
| `before_reload_trigger`, `after_reload_trigger` | Auto-reload process | After a file change is detected: before and after the server processes are restarted; an `after_reload_trigger` listener also receives a keyword argument `changed`, the changed files |

When the server runs as a single process, that process is both the main process and the only server process, and both groups of listeners run in it. The order is `main_process_start`, `main_process_ready`, `before_server_start`, `after_server_start`, `before_server_stop`, `after_server_stop`, `main_process_stop`. With `single_process=True`, the three `main_process_*` events do not occur. With multiple workers, the four events such as `before_server_start` run once in each worker process, and run again when a worker is restarted.

Listeners of the main process do not run on the event loop that serves requests. Create resources that are bound to an event loop, such as connection pools and clients used by requests, in `before_server_start`, and close them in `after_server_stop`:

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

The example uses `sqlite3` from the standard library to show where to open and close. A real project replaces it with a connection pool of an asynchronous driver, written the same way. With multiple workers, each worker process opens its own copy. `app.ctx` is the namespace of the application, and handlers read it through `request.app.ctx`.

Besides decorators such as `@app.before_server_start`, you can write `@app.listener("before_server_start")` or `app.register_listener(fn, "before_server_start")`. A misspelled event name raises an error at registration.

### Execution order

Events of the startup phase run from the largest `priority` to the smallest (0 by default). With the same `priority`, listeners on the application run before those on blueprints, and then the order of registration applies. Events of the shutdown phase run in exactly the reverse order, so the resource created first is released last. Every listener decorator accepts `priority` (`@app.after_server_stop(priority=10)`), and you can also write `@app.listener(event_name, priority=...)`:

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

After one startup and shutdown, `calls` is `load settings`, `connect cache`, `disconnect cache`, `drop settings`.

Events of the main process follow the same rule: `main_process_start` and `main_process_ready` run in the order of registration, and `main_process_stop` runs in the reverse order.

Events of the main process and of the auto-reload process do not support `priority`. Setting a `priority` on them logs a warning, and the setting has no effect.

### When a listener fails

The four listeners of a server process run in pairs, so a failure does not skip the cleanup:

- When `before_server_start` fails, `after_server_stop` still runs.
- When `after_server_start` fails, the server stops as usual and runs `before_server_stop` and `after_server_stop`.
- When `before_server_stop` fails, the cleanup of the server and `after_server_stop` still run.
- The failure is still raised in the end: when the server fails to start, `app.run()` raises the exception.

When a stop signal arrives during startup, the startup listener that is running is cancelled at its next await, and the remaining startup steps do not run. The shutdown listeners that pair with what has already run do run as usual (when `before_server_start` is cancelled, `after_server_stop` runs; when `after_server_start` is cancelled, `before_server_stop` and `after_server_stop` run). This is a normal shutdown and does not count as a startup failure: one INFO record is logged (Startup interrupted by a stop signal), and the process exits normally.

With multiple workers, when a worker fails before it starts serving (`after_server_start` fails, or the native host fails to start), the main process ends the whole server. When a worker that has already served fails while stopping (on restart or scale-down), the error is only logged. When a restarted worker fails before it acknowledges its startup (for example, auto-reload reads a file with a syntax error), an error is logged and the other workers keep serving; one that fails after that (in `after_server_start`) still ends the whole service. When the replacement of a worker that ended unexpectedly fails to start, at whatever step, the other workers keep serving and the main process tries again after a while, see [Deployment](deployment.md#when-a-worker-ends-unexpectedly).

## Signals

A signal is an event with a name. The event name has three parts separated by dots, for example `shop.order.created`. Register a handler with `@app.signal(event_name)` and send the event with `await app.dispatch(event_name, context={...})`. The keys and values in `context` are passed to the handler as keyword arguments:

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

By default, `dispatch()` runs the handlers in a background task and returns that `asyncio.Task` without waiting for them to finish. With `inline=True` it waits until they have run. When the server stops, the handlers in the background still have time to finish, see [When the server stops](#when-the-server-stops). A handler that never ends by itself makes every stop take the whole limit; use `app.tasks.add()` for such work. When one event has several handlers, they run in the order of registration. When a handler returns a truthy value, the later handlers do not run, and that value is what `dispatch()` returns with `inline=True`. An exception raised by a handler sends `server.exception.report`; see [reporting exceptions](errors-and-logging.md#reporting-exceptions).

The rules for event names (a name that does not follow them raises `InvalidSignal` at registration):

- It must have exactly three parts.
- The `http`, `server`, and `websocket` namespaces are reserved for built-in events, so custom events cannot use them.
- Only the third part can be a parameter, written like a path parameter of a route, for example `shop.order.<status>`.

### Events with parameters and waiting for events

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

`dispatch("shop.order.paid")` matches `shop.order.<status>`, and the handler receives `status="paid"`. `await app.event(event_name)` waits until the event is next sent and returns the context of that dispatch (which also contains the values of the parameters). When you wait for an event with a parameter, write `*` as the third part to wait for any value, or write a specific value (`shop.order.paid`) to wait only for that one. Waiting for an event that has no registered handler raises `NotFound`. With `EVENT_AUTOREGISTER = True`, the event is registered automatically before waiting. `event()` also accepts `timeout` (in seconds). The wait stays pending until the event arrives, so put it in a background task and not in a handler.

A condition can be given at registration: `@app.signal("shop.stock.changed", condition={"warehouse": "east"})` runs only on `dispatch(..., condition={"warehouse": "east"})`, and does not run when there is no condition or the condition differs. If you add `exclusive=False` at registration, a `dispatch()` without a condition runs it too.

Blueprints can register signals as well (`@bp.signal(...)`). `app.dispatch()` runs the handlers on the application and on each blueprint, while `bp.dispatch()` runs only the ones on that blueprint.

### Built-in events

The framework sends the events below during request handling and the server lifecycle. The second column lists the keyword arguments that handlers receive. You can also name a built-in event with a member of `oldman_server.signals.Event` (such as `Event.HTTP_HANDLER_BEFORE`).

| Event | Arguments | When |
|---|---|---|
| `http.lifecycle.request` | `request` | After the request object is created |
| `http.lifecycle.handle` | `request` | When handling of the request begins |
| `http.routing.before` | `request` | Before path rewriting and routing |
| `http.routing.after` | `request`, `route`, `kwargs`, `handler` | After a route is found |
| `http.middleware.before`, `http.middleware.after` | `request`, `response` | Before and after each middleware runs; registered with the condition `{"attach_to": "request"}` or `{"attach_to": "response"}` |
| `http.handler.before`, `http.handler.after` | `request` | Before and after the handler runs |
| `http.lifecycle.response` | `request`, `response` | Before the response is sent |
| `http.lifecycle.exception` | `request`, `exception` | Before an exception goes to the error handler |
| `server.init.before`, `server.init.after`, `server.shutdown.before`, `server.shutdown.after` | `app`, `loop` | The points of the `before_server_start`, `after_server_start`, `before_server_stop`, and `after_server_stop` listeners |
| `server.exception.report` | `exception` | See [reporting exceptions](errors-and-logging.md#reporting-exceptions) |
| `websocket.handler.before`, `websocket.handler.after`, `websocket.handler.exception` | | See [WebSocket](websockets.md) |

The five connection and transfer events `http.lifecycle.begin`, `http.lifecycle.read_head`, `http.lifecycle.read_body`, `http.lifecycle.send`, and `http.lifecycle.complete` are sent only by the asyncio server. The native host does not send them.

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

These handlers run in order in the request's own Task (the framework waits for them to finish when it sends built-in events), and they can read and write `request.ctx`. Registrations like the ones above do not affect the fast path of the native host. When you register an `http.*` event with a parameter (such as `http.lifecycle.<step>`), the native host handles this application on the full path instead and logs one INFO record to `oldman_server.server` at startup to explain why; see [native host](native-host.md).

## Background tasks

`app.tasks` runs coroutines outside requests: `spawn()` runs one once, and `add()` keeps one running with the server. Both methods take a coroutine function and its arguments, not a coroutine object: write `spawn(send_receipt, order_id)`, not `spawn(send_receipt(order_id))`.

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

With multiple workers, each server process runs its own copy of the `add()` tasks. An exception raised by a `spawn()` or `add()` task (other than cancellation) is written with its traceback to the `oldman_server.error` log and sends `server.exception.report`; see [reporting exceptions](errors-and-logging.md#reporting-exceptions).

### Run once: spawn()

`app.tasks.spawn(func, *args, name=None, **kwargs)` starts the function right away and returns its `asyncio.Task`. You do not have to keep it: `app.tasks` holds a reference to it until it ends. When `name` is given and a task with the same name is still running, it raises `ValueError`.

Call it on the event loop, for example in handlers, listeners, and other tasks; otherwise it raises `RuntimeError`. From another thread, use `loop.call_soon_threadsafe(app.tasks.spawn, func)`.

### Run with the server: add()

`app.tasks.add(name, func, *args, restart_delay=30, max_restarts=-1, **kwargs)` can be called before the application runs, and the function then starts after the `before_server_start` listeners; when the server is already running, it starts right away.

After the function ends, it is started again, whether it returned normally or failed, and two starts are at least `restart_delay` seconds apart. So the function can contain its own loop (and is started again after an error), or do its work once and return, like `refresh_rates` above, which runs every 60 seconds. `max_restarts` limits the number of times it is started again, and 0 means it is not started again.

- `await app.tasks.stop(name)` cancels the task and waits for it to end, and the registration is kept; when it is called in a `before_server_start` listener, the task does not start.
- `await app.tasks.start(name)` starts a task that is not running; a running one is stopped and then started afresh.
- `await app.tasks.remove(name)` stops the task and removes the registration.
- `app.tasks.status()` gives, by name, the `status` (`running`, `restarting`, `stopped`, `completed`, `failed`), `restarts`, and `started_at` of each task.

### When the server stops

Until all requests have finished (or were cancelled because the time was up), tasks keep running, and requests can still start new ones. After that, the `add()` tasks are cancelled. The `spawn()` tasks may run to completion, and so may the signal handlers that `await app.dispatch(...)` runs in the background; those still running more than `GRACEFUL_SHUTDOWN_TIMEOUT` (15 seconds by default) after the `before_server_stop` listeners have finished are cancelled too, and the log contains their names.

A cancelled task can clean up in its `finally` block, and the server waits for at most one `GRACEFUL_SHUTDOWN_TIMEOUT`; a `spawn()` task that was cancelled because its time was up has at least 1 second. The server does not wait any longer for tasks that have not ended by then, and logs a warning. `after_server_stop` runs next, so tasks can still use the connections opened in listeners while they clean up, provided that they finish within that time.

Work that must not be lost even when the process is forcibly killed belongs in a queue outside the process, such as a database table or a message queue.

### Sanic's app.add_task()

`app.add_task(task, name=None)`, together with `app.get_task(name)`, `await app.cancel_task(name)`, and `app.purge_tasks()`, works as before, on top of the same manager. `task` can be a coroutine object, or a callable such as a coroutine function: a callable that accepts one argument is called with the application; otherwise it is called without arguments. These tasks run only once. When the server stops, they are cancelled and not waited for to finish their work: named ones are cancelled as soon as the stop begins, and the others after the last request, with the same time limit for cleaning up. An exception they raise only sends `server.exception.report`; the server does not write it to the error log.

When `add_task()` is called before the application runs, it returns None, and the task starts in each server process after it starts serving (at `after_server_start`). In this case it cannot have a `name`; passing one raises `RuntimeError`. Pass a coroutine function rather than a coroutine object, so that each server process gets its own new coroutine.

<!-- source: zh/oldman-server/middleware-and-listeners.md @ 7060f6e8 -->
