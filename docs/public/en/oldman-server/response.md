# Responses

A handler returns a response object (an `HTTPResponse` or one of its subclasses), and oldman-server writes the status line, the response headers, and the response body from it. If you want to send the body while you are still producing it, get a response from `request.respond()` and send data through it directly, as described under [streaming responses](#streaming-responses) below. When request middleware returns a response, the handler no longer runs. Response middleware can modify or replace the response of the handler; see [middleware, listeners, signals, and background tasks](middleware-and-listeners.md). The request object is described in [requests](request.md).

## Helper functions

Common responses have helper functions, which you can import from `oldman_server` (`file_stream` is only available from `oldman_server.response`):

| Function | Default status | Default Content-Type | Purpose |
|---|---|---|---|
| `text(body)` | 200 | `text/plain; charset=utf-8` | Plain text. `body` must be a str, otherwise `TypeError` is raised |
| `html(body)` | 200 | `text/html; charset=utf-8` | HTML. `body` is a str, bytes, or an object with `__html__()` / `_repr_html_()` |
| `json(body)` | 200 | `application/json` | JSON encoded with orjson, described below |
| `raw(body)` | 200 | `application/octet-stream` | Bytes sent as they are |
| `redirect(to)` | 302 | `text/html; charset=utf-8` | Redirect. `Location` is `to` (a relative path or a full URL; characters that a URL cannot contain are escaped as `%xx`, so a space becomes `%20`) |
| `empty()` | 204 | None | Empty response |
| `await file(path)` | 200 | Guessed from the extension | A file, described below |
| `await file_stream(path)` | 200 | Guessed from the extension | A file sent in chunks, described below |

To replace the default Content-Type, pass `content_type=` to `text`, `json`, `raw`, and `redirect`, or `mime_type=` to `file` and `file_stream`. All of them accept `status=` and `headers=`. `headers=` can be any Mapping (a dictionary, a read-only `MappingProxyType`, or a multidict, whose multiple values are kept). The response takes a copy, so changing the response headers later does not affect the object you passed in, and one dictionary can be reused for several responses.

```python
from oldman_server import OldmanServer, Request, empty, html, json, raw, redirect, text

app = OldmanServer("example")

@app.get("/hello")
async def hello(request: Request):
    return text("Hello")

@app.get("/page")
async def page(request: Request):
    return html("<h1>Hello</h1>")

@app.get("/data")
async def data(request: Request):
    return json({"ok": True})

@app.get("/bytes")
async def get_bytes(request: Request):
    return raw(b"\x00\x01")

@app.get("/old-page")
async def old_page(request: Request):
    return redirect("/page", status=301)

@app.delete("/items/<item_id:int>")
async def delete_item(request: Request, item_id: int):
    return empty()
```

You can also construct `HTTPResponse(body, status, headers, content_type)` directly (`from oldman_server import HTTPResponse`), where `body` is a str or bytes.

## Status codes and response headers

`status=` sets the status code and `headers=` adds response headers. After the response is constructed, you can change `response.status` and `response.headers` (like request headers, the names are case-insensitive). oldman-server writes `Content-Length`, `Content-Type`, `Connection`, and `Transfer-Encoding` automatically according to the response, so you usually do not need to set them yourself. A response with `content_type=None` does not send `Content-Type`.

```python
from oldman_server import OldmanServer, Request, json, raw

app = OldmanServer("example")

@app.post("/items")
async def create_item(request: Request):
    response = json({"id": 7}, status=201, headers={"Location": "/items/7"})
    response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/opaque")
async def opaque(request: Request):
    return raw(b"...", content_type=None)
```

On the native host, one response can have at most 128 response header fields, about 8 KiB in total (not counting `Content-Length`). When a response exceeds this, it goes to the error handler (500), and the response of the error handler is sent instead. Behind nginx, note that the default `proxy_buffer_size` of nginx also holds only 4 or 8 KiB of upstream response headers.

## JSON

`json()` encodes with orjson by default:

- The output is compact UTF-8, and non-ASCII characters are written as they are (not converted to `\uXXXX`).
- `datetime`, `UUID`, dataclasses, and enums can be encoded directly. Dictionary keys that are not str are converted to strings.
- Integers larger than 64 bits raise `TypeError`. `NaN` and `Infinity` are written as `null`.
- `Decimal` (DECIMAL columns from database drivers) is encoded as a JSON number (through `float`, so it has the precision of a double). To keep the exact decimal value, encode it as a string with `default=str`.
- For an object the encoder does not know, its `__json__()` or `toDict()` is not called. Such objects, and strings that contain lone surrogates, raise `TypeError`. When a handler raises these exceptions, the error handler answers 500.

Any extra keyword arguments of `json()` go to orjson: `default=` is the function called when the encoder does not know an object (for example `default=str`; when you pass `default=`, `Decimal` is no longer handled by the rule above), and `option=` holds the orjson options (for example `orjson.OPT_SORT_KEYS`).

```python
import dataclasses
import datetime
import decimal
import uuid

import orjson

from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@dataclasses.dataclass
class Order:
    id: uuid.UUID
    created: datetime.datetime

@app.get("/order")
async def order(request: Request):
    created = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    return json(Order(uuid.UUID(int=1), created))

@app.get("/price")
async def price(request: Request):
    return json({"total": decimal.Decimal("9.90"), "currency": "CNY"},
                default=str, option=orjson.OPT_SORT_KEYS)
```

`/order` returns `{"id":"00000000-0000-0000-0000-000000000001","created":"2026-01-01T00:00:00+00:00"}`, and `/price` returns `{"currency":"CNY","total":"9.90"}`.

To use a different encoder, pass `dumps=` to `json()` (the other keyword arguments are passed to it), or pass `OldmanServer(..., dumps=...)` when you create the application. The latter is set on the response class, so it applies to all applications in the same process. `oldman_server.response.json_dumps` is the default encoding function, and it returns bytes.

```python
import json as stdlib_json

from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/pretty")
async def pretty(request: Request):
    return json({"a": 1}, dumps=stdlib_json.dumps, indent=2)
```

`json()` returns a `JSONResponse`. It remembers the object as it was before encoding (`raw_body`). In middleware, you can replace it with `set_body(obj)` (other keyword arguments go to the encoder, such as `option=` of orjson) or by assigning to `raw_body`, or modify it according to the type of the root object with `update()` (objects), `append()`, `extend()` (arrays), and `pop()`. The response body is then encoded again. Do not modify the object inside `raw_body` directly, because the response body is not updated that way.

```python
from oldman_server import OldmanServer, Request, json
from oldman_server.response import JSONResponse

app = OldmanServer("example")

@app.get("/status")
async def status(request: Request):
    return json({"status": "ok"})

@app.on_response
async def add_version(request: Request, response):
    if isinstance(response, JSONResponse) and isinstance(response.raw_body, dict):
        response.update({"version": "1.0"})
```

`/status` returns `{"status":"ok","version":"1.0"}`.

## Files

`await file(path)` responds with a file:

- The Content-Type is guessed from the extension (text types get `charset=utf-8`; when it cannot be guessed, it is `text/plain; charset=utf-8`). You can also set it with `mime_type=`.
- By default the response carries `Last-Modified` (the modification time of the file) and `Cache-Control: no-cache`. `max_age=` changes the latter to `public, max-age=…` and adds `Expires`, and `no_store=True` changes it to `no-store`.
- `filename=` adds `Content-Disposition: attachment`, so the browser treats the response as a download.
- When you pass `request_headers=request.headers` and the `If-Modified-Since` of the request is not earlier than the modification time of the file, the answer is 304 and no content is sent.
- When the file cannot be opened (it does not exist, or there is no permission), an `OSError` such as `FileNotFoundError` is raised in the handler. If you do not handle it, the error handler answers 500.

```python
import tempfile
from pathlib import Path

from oldman_server import OldmanServer, Request, file, json

app = OldmanServer("example")
REPORT = Path(tempfile.gettempdir()) / "report.csv"
REPORT.write_text("id,name\n1,pen\n")

@app.get("/report.csv")
async def report(request: Request):
    try:
        return await file(REPORT, filename="report.csv", max_age=3600,
                          request_headers=request.headers)
    except FileNotFoundError:
        return json({"error": "the report has not been generated yet"}, status=404)
```

On the native host, the file threads of the native host do the stat and the reading of the file (they run on the CPUs available to the shard, and reading from disk does not block the shard). The content of a file of 128 KiB or more is not read into Python: the handler only opens the file (if it cannot be opened, the exception is still raised in the handler), and when the response is sent, the native host reads from the file and writes straight to the connection. In this case response middleware sees `response.body` as `None`. If middleware sets a different body, that body is sent. `Content-Length` is the size of the file when it was opened. If the file becomes shorter afterwards, the connection is closed after the data that has already been sent. Such a response is not limited by `NATIVE_MAX_RESPONSE_SIZE`. Smaller files are read into `response.body`, which is cheaper.

`await file_stream(path)` (`from oldman_server.response import file_stream`) sends a file in chunks, without `Content-Length` and with chunked encoding. It suits large files and cases where the client should start receiving as early as possible. `chunk_size=` is the number of bytes in each chunk (4096 by default). `mime_type=`, `filename=`, and `headers=` work as they do in `file()`, and so do the rules for the Content-Type. On the native host, the file threads read the file and the shard writes it straight to the connection, with the same chunk size. The function returns a `ResponseStream` (`from oldman_server.response import ResponseStream`). Response middleware can change its status and response headers. Its `body` is None (the content is read from the file only when it is sent), and `processed_headers` holds the response headers that it is going to send.

```python
import tempfile
from pathlib import Path

from oldman_server import OldmanServer, Request
from oldman_server.response import file_stream

app = OldmanServer("example")
VIDEO = Path(tempfile.gettempdir()) / "clip.mp4"
VIDEO.write_bytes(b"\x00" * 300_000)

@app.get("/clip")
async def clip(request: Request):
    return await file_stream(VIDEO, chunk_size=64 * 1024, mime_type="video/mp4")
```

`file()` and `file_stream()` do not handle the `Range` header of the request. For static files in a directory, use `app.static()`, which handles Range, `If-Modified-Since`, and index files; see [routing and static files](routing.md).

## Streaming responses

`response = await request.respond(status=200, headers=None, content_type=None)` creates the response right away. After that, each `await response.send(data)` (str or bytes) sends one chunk, and `await response.eof()` ends the response. If you do not call `eof()`, the response ends automatically after the handler returns. A handler like this does not return a response (it returns `None`). You can also write `async with await request.respond(...) as send:`, and the response ends when you leave the `async with` block.

```python
from oldman_server import OldmanServer, Request

app = OldmanServer("example")

async def fetch_rows():
    for row_id, name in [(1, "pen"), (2, "ink")]:
        yield row_id, name

@app.get("/export.csv")
async def export(request: Request):
    response = await request.respond(content_type="text/csv; charset=utf-8")
    await response.send("id,name\n")
    async for row_id, name in fetch_rows():
        await response.send(f"{row_id},{name}\n")
    await response.eof()
```

A few rules:

- You can call `respond()` only once per request. A second call raises `ServerError`.
- Response middleware runs during `respond()`. It can modify the status and the response headers, and the first chunk is sent only after that. An exception raised by middleware is raised at the `respond()` call, and if the handler does not catch it, it goes to the error handler. After catching it, the handler can return a different response instead (which does not go through response middleware again).
- The response body uses chunked encoding. If you give `Content-Length` in `headers=`, the body is sent with that length and is not chunked.
- `RESPONSE_TIMEOUT` covers only the time until the response starts (the first send). Once a streaming response has started, this timeout no longer applies. When the client does not receive the data and a single write waits longer than `KEEP_ALIVE_TIMEOUT` + `GRACEFUL_TCP_CLOSE_TIMEOUT`, the connection is closed and the handler is cancelled. Both servers behave the same.
- Calling `send()` with data after `eof()` raises `ServerError`.

### Aborting a response

When part of the data has been sent but the rest cannot be produced (for example, the upstream connection is lost), call `response.abort()`. The connection is closed after the data already sent and the response is left incomplete (there is no terminating chunk, or the body is shorter than Content-Length), so the client knows that the content is incomplete. A later `send()` raises an exception, and the handler is cancelled at its next await (the same as when the client disconnects). If no data has been sent yet, `abort()` raises `ServerError`; in that case, raise an exception or return an error response. If the response has already ended, it does nothing.

```python
from oldman_server import OldmanServer, Request

app = OldmanServer("example")

async def upstream_chunks():
    yield b"part 1\n"
    raise ConnectionError("upstream disconnected")

@app.get("/relay")
async def relay(request: Request):
    response = await request.respond(content_type="text/plain")
    try:
        async for chunk in upstream_chunks():
            await response.send(chunk)
    except ConnectionError:
        response.abort()
        return
    await response.eof()
```

The client receives `part 1` and then the connection is closed. The chunked response has no terminating chunk, so an HTTP client reports that the response is incomplete.

## Cookies

`response.add_cookie(key, value, ...)` adds a `Set-Cookie`. All the other parameters are keyword arguments:

| Parameter | Default | Meaning |
|---|---|---|
| `path` | `"/"` | The path it applies to |
| `domain` | `None` | The domain it applies to |
| `secure` | `True` | Sent only over HTTPS (browsers also send it over HTTP to `localhost`) |
| `httponly` | `False` | Keeps page scripts from reading it |
| `samesite` | `"Lax"` | `"Lax"`, `"Strict"`, or `"None"`; `None` means the attribute is not written |
| `max_age` / `expires` | `None` | Lifetime in seconds / expiry time (a `datetime`; one with a time zone is converted to UTC, one without is taken as UTC); with neither, it is a session cookie |
| `partitioned` | `False` | A partitioned cookie; `host_prefix=True` must be set as well |
| `host_prefix` / `secure_prefix` | `False` | Adds the `__Host-` / `__Secure-` prefix to the name; `__Host-` requires `path="/"`, no `domain`, and `secure=True` |
| `comment` | `None` | A comment |

`response.delete_cookie(key, path="/", domain=None, secure=True, samesite=None, host_prefix=False, secure_prefix=False)` writes a cookie of the same name with `Max-Age=0` so that the browser deletes it. These parameters must be the same as when the cookie was set, or it may stay: on a page served over HTTP (other than `localhost`) the browser refuses a deletion with `Secure`, and in the response to a cross-site request other than a navigation it refuses one without `SameSite=None`. A cookie with `Partitioned` is deleted with `add_cookie()`: the same parameters as when it was set, and `max_age=0`. When the requirements of a prefix are not met, `add_cookie` raises `ServerError`. To read cookies, see [requests](request.md#cookies).

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/login")
async def login(request: Request):
    response = json({"ok": True})
    response.add_cookie("session", "abc123", httponly=True, max_age=3600)
    return response

@app.post("/logout")
async def logout(request: Request):
    response = json({"ok": True})
    response.delete_cookie("session")
    return response
```

The response header of `/login` is `Set-Cookie: session=abc123; Path=/; Max-Age=3600; SameSite=Lax; Secure; HttpOnly`, and that of `/logout` is `Set-Cookie: session=""; Path=/; Max-Age=0; Secure`.

<!-- source: zh/oldman-server/response.md @ 38fbf6b3 -->
