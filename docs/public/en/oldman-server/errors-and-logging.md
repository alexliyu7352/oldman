# Exceptions, error handling, and logging

Every exception raised in a handler, in middleware, or during routing goes to the error handler of the application. If a handler function is registered for it, that function answers; otherwise an error page is generated according to the status code of the exception. Logging uses `logging` from the standard library, and all messages of the framework are under the `oldman_server.*` loggers.

## Ending a request with an exception

When a handler raises an exception of the framework, the request ends with the corresponding status code:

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

`GET /products/2` gets 404 and `{"description": "Not Found", "status": 404, "message": "No product 2"}`. The error page is JSON because this handler only returns `json()`; how the format is chosen is described in [error page formats](#error-page-formats).

The common exceptions are all in `oldman_server.exceptions`:

| Exception | Status code |
|---|---|
| `BadRequest` (alias `InvalidUsage`), `HeaderNotFound`, `InvalidHeader` | 400 |
| `Unauthorized` | 401 |
| `Forbidden` | 403 |
| `NotFound`, `FileNotFound` | 404 |
| `MethodNotAllowed` | 405 |
| `RequestTimeout` | 408 |
| `PayloadTooLarge` | 413 |
| `URITooLong` | 414 |
| `RangeNotSatisfiable` | 416 |
| `ExpectationFailed` | 417 |
| `TooManyRequests` | 429 (rate limiting; `headers={"Retry-After": "30"}` says how long to wait) |
| `ServerError` | 500 |
| `ServiceUnavailable` | 503 |
| `OldmanServerException` (the base class of all of the above) | 500 by default |

Apart from `ServerError` and `OldmanServerException` itself, the exceptions in the table above are quiet: with the default handling, no traceback is logged to `oldman_server.error`. Other exceptions that are not framework exceptions (such as `ValueError` and `KeyError`) end with 500. In production, the description on the error page is replaced with the fixed text "The application encountered an unexpected error and could not continue.", and the content of the exception only goes to the log and is not sent to the requester.

`Unauthorized` can take an authentication scheme and parameters, which produce the `WWW-Authenticate` response header:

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

Without a token the request gets 401 with the response header `WWW-Authenticate: Bearer realm="shop"`.

## Custom exceptions

Subclass `OldmanServerException` and use class attributes to give the defaults for this kind of error:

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

`POST /cart/1` gets 409, the response header `retry-after: 3600`, and the following:

```json
{"description": "Conflict", "status": 409, "message": "keyboard is out of stock", "context": {"product_id": 1}}
```

Each attribute can be written on the class or passed as an argument when you raise the exception (`OutOfStock(status_code=410)`, `NotFound("...", quiet=False)`):

| Attribute | Effect |
|---|---|
| `message` | The error description, which is also the text of the exception. When not given, the standard phrase of the status code is used (such as `Not Found`). It can be written as a property, as in the example above, and assembled from `extra` |
| `status_code` | The status code of the response |
| `quiet` | When true, the default handling logs no traceback. With `NOISY_EXCEPTIONS = True`, it is logged anyway |
| `headers` | Response headers added to the error response |
| `context` | Additional information for the requester; it always appears on the error page |
| `extra` | Appears only on the full error page in debug mode and is not sent to the requester in production. It is suited for assembling the error description and writing logs |

## Error handlers

`@app.exception(ExceptionClass, ...)` registers a handler function with the signature `fn(request, exception)`, which returns the response to send:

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

`GET /nowhere` returns `{"error": "not found", "path": "/nowhere"}`, and `GET /orders/500` gets 400 and `bad input: order id out of range`.

- To find a handler function, the class of the exception itself is looked up first; if there is none, the nearest ancestor along the inheritance chain is used. In the example above, subclasses of `ValueError` are also handled by `bad_input`.
- A handler function for `Exception` catches every exception that has no more specific handler function. `@app.all_exceptions` is shorthand for `@app.exception(Exception)`, and `app.error_handler.add(ExceptionClass, fn)` is the way to register without a decorator.
- Only one handler function can be registered for each exception class. A second registration raises `ServerError`.
- A handler function registered on a blueprint handles only exceptions raised in the routes of that blueprint. Requests that match no route (`NotFound`, `MethodNotAllowed`) belong to no blueprint, so register their handler functions on the application. See [blueprints, class-based views, and decorators](blueprints-and-views.md).

The rules are the same whether a handler function is an ordinary function or a coroutine. When it returns None, the error page is generated in the default way, so you can do something (count, write a log) and then return None to fall back to the default error page. When the handler function has already answered by itself with `request.respond()`, returning None means that the response has been given:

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

When a handler function itself raises an exception, the result depends on the exception. A framework exception (for example `raise NotFound("No such page")`) produces the default error page for this new exception. Any other exception logs an error and ends with 500 and `An error occurred while handling an error`. `ErrorHandler.default()` (see the next section) can be written as a coroutine, and it is awaited as well.

An exception that occurs after the response has started to be sent (for example, a streaming response has already sent data) can no longer be replaced with an error response. In this case the handler functions of the error handler are not called to answer the request, and the exception is only logged. To do something at that point, use the `http.lifecycle.exception` signal; see [signals](middleware-and-listeners.md#built-in-events).

## Replacing the default error page

For an exception that has no handler function, `ErrorHandler.default()` generates the error page. To replace it everywhere, subclass `ErrorHandler` and pass an instance when you create the application:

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

`self.log()` logs the traceback to `oldman_server.error` according to the `quiet` and `NOISY_EXCEPTIONS` rules above. If you do not call it, nothing is logged. The example above replaces the description of 5xx errors with a fixed text, to avoid sending internal information to the requester.

## Error page formats

The default error page has three formats: HTML, JSON, and plain text. The `FALLBACK_ERROR_FORMAT` setting decides which one is used. It accepts `"auto"` (the default), `"html"`, `"json"`, and `"text"`, and any other value raises an error when it is set. A single route can set its own format with the `error_format` parameter:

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

The error page of `/report` is plain text that starts with `⚠️ 500 — Internal Server Error`; that of `/stats` is JSON.

With `"auto"`, the format is decided in this order:

1. When the route does not set `error_format`, the `return` statements in the source of the handler are examined: if they all return `json(...)`, JSON is used; if they all return `text(...)`, plain text is used; if they all return `html(...)`, HTML is used (the `content_type=` argument is also recognized). When more than one kind is returned or the kind cannot be determined, go to the next step.
2. When the `Accept` of the request explicitly lists `application/json`, or the `Content-Type` of the request body is JSON, JSON is used.
3. Otherwise plain text, JSON, or HTML is negotiated according to `Accept`: a browser (`Accept: text/html,...`) gets HTML, and `Accept: */*` (curl and the like) gets plain text.

In production, the error page contains only the status, the description, and `context`. In debug mode (`app.run(debug=True)` or `dev=True`), an exception that is not quiet gets the full error page, which also shows `extra`, the request path, the query parameters, and the traceback. A quiet exception still shows only the brief content. The footer of the HTML error page reads "powered by oldman-server".

## Exceptions in response middleware

An exception raised by response middleware goes to the error handler, just like one raised by a handler, and the response that the error handler produces is sent. That response does not go through response middleware again:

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

`GET /cart` gets 503 and `{"error": "session store unavailable"}`, without `x-version`. It is different when a handler raises an exception: the response of the error handler goes through response middleware as usual. When response middleware fails again while an error response is being sent (including when the error handler calls `request.respond()` itself), the failure is only logged and the error response is sent anyway.

For a streaming response, the exception of response middleware is raised at `request.respond()`. If the handler does not catch it, it goes to the error handler in the same way. After catching it, the handler can return a different response instead, and that response does not go through response middleware again. See [responses](response.md).

## Reporting exceptions

A function registered with `@app.report_exception` receives the application and the exception. Use it to forward exceptions to logs or to an error tracking service:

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

It is a handler of the `server.exception.report` signal and runs in a background task, so it cannot be used to change the response. Every exception that goes to the error handler sends this signal, including 4xx exceptions such as `NotFound`, which is why the example above filters by status code first. Exceptions raised in background tasks and signal handlers send it too.

## Logging

### Loggers

| Logger | Content |
|---|---|
| `oldman_server.root` | General messages of the framework, including the line logged when serving starts |
| `oldman_server.error` | Tracebacks of exceptions, and errors |
| `oldman_server.access` | The access log |
| `oldman_server.server` | Messages of the server, for example why the native host does not take the fast path |
| `oldman_server.websockets` | Messages of the WebSocket protocol; by default only WARNING and above are logged |

They can be imported from `oldman_server.log` (`logger`, `error_logger`, `access_logger`, `server_logger`, `websockets_logger`). Use your own logger (`logging.getLogger(__name__)`) for the messages of your application, so that they can be configured separately from those of the framework.

### Default configuration

When the application is created, the framework applies `oldman_server.log.LOGGING_CONFIG_DEFAULTS` with `logging.config.dictConfig`: the five loggers above are at the INFO level, `error` writes to standard error, and the others write to standard output. In debug mode, the level of `oldman_server.root` is lowered to DEBUG. Output to a terminal is colored; set `NO_COLOR = True` to turn the colors off.

`OldmanServer(..., log_config=...)` replaces this with your own configuration. `configure_logging=False` leaves `logging` completely untouched, for the application or a higher-level framework to configure. The following configuration makes all log messages of the framework come out as one JSON object per line:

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

With it, `logger.info("stock refreshed")` writes one line such as `{"timestamp":"2026-10-27 15:47:04 -0700","level":"INFO","message":"stock refreshed","name":"oldman_server.root",...}`, followed by `levelno`, `pathname`, `module`, `filename`, `lineno`, and the other fields of the record. `LOGGING_CONFIG_DEFAULTS` is plain data (the streams are written as `"ext://sys.stdout"` and resolved only when the configuration is applied), so make a copy with `copy.deepcopy` before changing it, which leaves the original default configuration unmodified.

When the main process starts serving, it logs one INFO line to `oldman_server.root` with the application name, the address, the run mode, and the number of workers, for example:

```text
oldman-server 0.1.1: shop on http://127.0.0.1:8000 (production mode, 1 worker)
```

This line is logged only once, by the process that starts the server. It is not logged again by worker processes or after an auto-reload.

### Access log

The access log is off by default. Turn it on with `ACCESS_LOG = True` or `app.run(access_log=True)`. In debug mode it is turned on automatically unless `access_log=False` is passed explicitly.

```python
app.config.ACCESS_LOG = True
```

Each request logs one record to `oldman_server.access`. The record has the fields `host` (the address and port of the requester), `request` (the method and the full URL), `status`, `byte` (the number of bytes of the response body; for a streaming response it is taken from `Content-Length`, and is `chunked` when there is none), and `duration` (the processing time). With the default format it looks like this:

```text
Main |2026-10-27 15:41:11 -0700 INFO: 127.0.0.1:54960 GET http://shop/?page=2 200 5  0.1ms
```

The access log adds one more log record to every request. Behind a front proxy such as nginx, the proxy usually writes the access log, and you keep it off on the application side.

<!-- source: zh/oldman-server/errors-and-logging.md @ daefe689 -->
