# Requests

The first argument of a route handler is a `Request` (`from oldman_server import Request`). The parameter is conventionally named `request`, but any name works. Each request runs in its own asyncio Task, and the request object belongs only to that Task. For path parameters, methods and how to write routes, see [Routing](routing.md), and for what to return, see [Responses](response.md).

## Query parameters

`request.args` holds the query parameters grouped by name: `get(name, default=None)` takes the first value, `getlist(name)` takes all values (an empty list if there are none), and indexing by name (`request.args["tag"]`) also gives the list of all values. `request.query_args` is a list of `(name, value)` pairs in the original order, and `request.query_string` is the raw string after the question mark (an empty string if there is none).

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/search")
async def search(request: Request):
    query = request.args.get("q")
    if not query:
        return json({"error": "missing parameter q"}, status=400)
    return json({
        "q": query,
        "tags": request.args.getlist("tag"),
        "pairs": request.query_args,
        "raw": request.query_string,
    })
```

Requesting `/search?q=python&tag=a&tag=b` returns `{"q": "python", "tags": ["a", "b"], "pairs": [["q", "python"], ["tag", "a"], ["tag", "b"]], "raw": "q=python&tag=a&tag=b"}`.

Parameters with empty values (the `a` in `?a=&b=1`) are dropped by default. To keep them, call `request.get_args(keep_blank_values=True)`; `request.get_query_args(...)` works the same way. Both also accept `strict_parsing`, `encoding` and `errors`, with the same meaning as in `urllib.parse.parse_qs` from the standard library, and the result for each set of arguments is cached for the duration of the request.

```python
@app.get("/filters")
async def filters(request: Request):
    return json({
        "default": request.args,
        "with_blank": request.get_args(keep_blank_values=True),
    })
```

Requesting `/filters?a=&b=1` returns `{"default": {"b": ["1"]}, "with_blank": {"a": [""], "b": ["1"]}}`.

## Request line and route information

| Attribute | Contents |
|---|---|
| `request.method` | The method, in uppercase, such as `"GET"` |
| `request.path` | The path (a decoded str, without the query string) |
| `request.url` | The full URL. For where the scheme and host come from, see [Client and server addresses](#client-and-server-addresses) below |
| `request.raw_url` | The target in the request line, as it was sent (bytes) |
| `request.version` | The HTTP version, such as `"1.1"` |
| `request.route` and `request.name` | The matched route object and the route name (`app_name.handler_name`, or `app_name.blueprint_name.handler_name` under a blueprint) |
| `request.uri_template` | The path template in the route definition, such as `/items/<item_id:int>` |
| `request.match_info` | A dictionary of path parameters, the same as the keyword arguments passed to the handler |

For a request whose path `@app.rewrite_path` has rewritten, `path` and routing use the new path, while `raw_url` is still what the client sent. See [Middleware and listeners](middleware-and-listeners.md).

## Request body

A route that is not streaming has received the whole request body before the handler runs, and `request.body` holds it as bytes (`b""` when there is no body). The parsers below run on first access, and their results are cached for the duration of the request.

The size of the request body is limited by `REQUEST_MAX_SIZE` (100 MB by default), and exceeding it gets 413. A request body that is still arriving is flow-controlled by `REQUEST_BUFFER_SIZE`: the part handed to Python that the handler has not yet read never exceeds it, so a slow handler makes the connection receive slowly. For the settings, see [Application and configuration](application.md).

When a request carries `Expect: 100-continue` and the body has not arrived yet, the native host answers `100 Continue` before handing the request to Python. It does not when the body has already arrived in full with the request headers.

### JSON

`request.json` parses the request body with orjson:

- It is `None` when the body is empty. A body that is not valid JSON raises `BadRequest`, and the error handler answers 400.
- Integers wider than 64 bits become `float` (losing precision), and `NaN` and `Infinity` are not accepted (400).
- For exact big integers, call `request.load_json(loads=json.loads)` (the standard library) for this request, or pass `OldmanServer(..., loads=json.loads)` when you create the application. The latter is set on the `Request` class and applies to every application in the same process.

```python
import json as stdlib_json

from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/items")
async def create_item(request: Request):
    data = request.json
    if not isinstance(data, dict) or "name" not in data:
        return json({"error": "a JSON object with name is required"}, status=400)
    return json({"name": data["name"]}, status=201)

@app.post("/orders")
async def create_order(request: Request):
    data = request.load_json(loads=stdlib_json.loads)
    return json({"id": str(data["id"])}, status=201)
```

Sending `{"id": 123456789012345678901234567890}` to `/orders` gives the exact `id` `"123456789012345678901234567890"`. Reading the same body with `request.json` gives `1.2345678901234568e+29`.

### Forms and uploaded files

`request.form` parses request bodies of type `application/x-www-form-urlencoded` and `multipart/form-data`, and `request.files` holds the multipart parts that carry files. Both are grouped by name (`get`, `getlist`) like `request.args`. Each file is a `File` (`from oldman_server.request import File`) with three fields: `name` (the file name), `type` (the Content-Type in the part header) and `body` (bytes). Request bodies of other types give an empty `form` and `files`.

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/upload")
async def upload(request: Request):
    attachment = request.files.get("attachment")
    if attachment is None:
        return json({"error": "missing file attachment"}, status=400)
    return json({
        "title": request.form.get("title"),
        "filename": attachment.name,
        "type": attachment.type,
        "size": len(attachment.body),
    })
```

On the native host, multipart forms are parsed in C++. Forms that need Python decoding or Unicode handling (non-ASCII part headers, non-UTF-8 fields, `filename*`, parts without a name, malformed input) are handled by the Python parser, with the same results.

When parsing fails, an error is logged (`oldman_server.error`), `form` and `files` are empty, and no exception is raised. Fields left empty are in `form` too, with the value `""`, for both kinds of form, so an input that was cleared can be told from one that the form does not have. Check a field that may be empty before converting it: `int(request.form.get("age", 0))` fails on `""`. To drop the empty fields of an urlencoded form, set `FORM_KEEP_BLANK_VALUES = False`, or call `request.get_form(keep_blank_values=False)` for this one request. In an oldman project the setting also applies to the form classes: an input that is cleared while editing a record then keeps the old value, see [Forms](../developers/forms.md#binding-and-cleaning).

Look at the content type before reading `form`, and do not decide by whether `form` is empty: JSON sent with the urlencoded content type (as `curl -d '{"a": 1}'` does) gives a `form` with one empty field.

### Streaming the request body

A large upload can be processed while it is being received: add `stream=True` to the route (`app.post`, `app.put`, `app.patch`, `app.route` and `app.add_route` all take this argument). The body has not been read when the handler starts, and `request.body` is empty. Each `await request.stream.read()` returns a chunk of bytes and returns `None` when the body is finished. You can also use `async for chunk in request.stream`. When you only want the whole body, call `await request.receive_body()`, after which `request.body` holds all of it.

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/ingest", stream=True)
async def ingest(request: Request):
    received = 0
    while True:
        chunk = await request.stream.read()
        if chunk is None:
            break
        received += len(chunk)
    return json({"received": received})

@app.put("/blob", stream=True)
async def put_blob(request: Request):
    await request.receive_body()
    return json({"size": len(request.body)})
```

A handler with `stream=True` is not bound by `REQUEST_MAX_SIZE`, so check the size yourself. On the native host, when the request body exceeds `REQUEST_MAX_SIZE`, the connection is closed after the response to this request. For how to write this on a class-based view (`@stream`), see [Blueprints and class-based views](blueprints-and-views.md).

## Request headers

`request.headers` is case-insensitive: `request.headers["x-tag"]` (raises `KeyError` if missing), `get(name, default=None)` and `getone(name)` take the first value, `getall(name)` takes all values (raises `KeyError` if the header is missing and no default is given), and `name in request.headers` tests whether it exists. Attribute access turns underscores into hyphens and returns a string of all the values joined by commas, or an empty string if the header is missing: `request.headers.user_agent`.

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/headers")
async def show_headers(request: Request):
    return json({
        "first": request.headers.get("X-Tag"),
        "all": request.headers.getall("x-tag", []),
        "has_auth": "authorization" in request.headers,
        "user_agent": request.headers.user_agent,
        "content_type": request.content_type,
    })
```

When a request carries two `X-Tag` headers (`a` and `b`), `first` is `"a"` and `all` is `["a", "b"]`. `request.content_type` is the request's Content-Type, or `application/octet-stream` when there is none.

Header values are stripped of whitespace at both ends. Iterating `request.headers` (or `items()`) gives lowercase names.

On the native host, `request.headers` is a `NativeHeaders`. The lookups above query the native request directly. Iteration, `items()`, `len()`, `==`, `copy()` and modification build a `Header` (a subclass of `multidict.CIMultiDict`) the first time one of them is used, and everything afterwards works on it, with the same results as `Header`. It is a `multidict.MultiMapping` (and also a `Mapping`) but not a `CIMultiDict`: `isinstance(request.headers, CIMultiDict)` is False, so use `Mapping` for type checks.

`request.head`, `request.raw_headers` and `request.request_line` are the request line and request headers as bytes. On the native host, they are rebuilt from the parsed request line and fields (one space after the colon, values stripped of whitespace at both ends, names keeping the client's case), so they are not the original bytes the client sent.

### Content negotiation

`request.accept` is the Accept list ordered by the client's preference (`*/*` when there is no Accept header). `request.accept.match(*mimes)` picks, from the types you give, the one the client wants most. The returned object, used as a string, is the matched type, or an empty string (which is falsy) when nothing matches.

```python
from oldman_server import OldmanServer, Request, html, json

app = OldmanServer("example")

@app.get("/report")
async def report(request: Request):
    chosen = request.accept.match("application/json", "text/html")
    if chosen == "text/html":
        return html("<p>ok</p>")
    return json({"status": "ok"})
```

A request with `Accept: text/html,application/json;q=0.9` gets HTML, and one with `Accept: application/json` or without Accept gets JSON.

### Authentication headers

`request.token` reads the credential of the `Bearer` or `Token` scheme from the `Authorization` header: the scheme is the first word of the header, compared case-insensitively. Other schemes (such as `Basic`) give `None`. A scheme name without a credential (`Authorization: Bearer`) also gives `None`. A single token without a scheme is treated as a token. Any whitespace between the scheme and the credential (such as a tab) counts as a separator.

`request.credentials` recognizes the three schemes `Basic`, `Bearer` and `Token` and returns a `Credentials`: `auth_type` is the scheme name (`None` for a single token without a scheme), and `token` is the credential. With `Basic` there are also `username` and `password`, and the password may contain colons. It is `None` when there is no usable credential, or when the Basic base64 is invalid or has no colon after decoding.

To accept only one scheme, use `oldman_server.headers.parse_credentials(header, ("Bearer",))`. It returns `(scheme, credential)`: when the scheme is in the given list, you get `("Bearer", credential)` (the credential is `None` when there is only a scheme name); a single token without a scheme gives `(None, token)`; other schemes give `(None, None)`. So besides checking the credential, check the returned scheme as well.

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/whoami")
async def whoami(request: Request):
    credentials = request.credentials
    if credentials is None:
        return json({"error": "not authenticated"}, status=401)
    if credentials.auth_type == "Basic":
        return json({"scheme": "Basic", "user": credentials.username})
    return json({"scheme": credentials.auth_type, "token": request.token})
```

`Authorization: Bearer abc` returns `{"scheme": "Bearer", "token": "abc"}`. `Basic` with the base64 of `alice:p:w` returns `{"scheme": "Basic", "user": "alice"}` (the password is `p:w`).

### Request ID

`request.id` is taken from the request header `X-Request-ID` (its name is set by `REQUEST_ID_HEADER`) and converted to a UUID or an integer when possible. When the request does not carry it, `Request.generate_id()` generates one, by default `uuid.uuid4()`.

```python
from oldman_server import OldmanServer, Request, text

app = OldmanServer("example")

@app.get("/id")
async def show_id(request: Request):
    return text(str(request.id))

@app.on_response
async def add_request_id(request: Request, response):
    response.headers["X-Request-ID"] = str(request.id)
```

For a request with `X-Request-ID: 42`, `request.id` is the integer `42`. Without it, every request gets a new UUID, which the response middleware writes back into the response headers. For middleware, see [Middleware and listeners](middleware-and-listeners.md).

## Cookies

`request.cookies` is grouped by name like `request.args`: `get(name, default=None)` takes the first value, `getlist(name)` takes all values, and indexing by name gives the list of all values. When you read the cookie called `name` (with `get`, `getlist`, indexing or attribute access alike), `__Host-name` is looked up first, then `__Secure-name`, and only then `name` itself: cookies with these prefixes are constrained by the browser (only the same host can set them, over HTTPS), so they are more trustworthy. For writing cookies, see [Responses](response.md#cookies).

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/prefs")
async def prefs(request: Request):
    return json({
        "theme": request.cookies.get("theme", "light"),
        "session": request.cookies.get("session"),
    })
```

A request with `Cookie: theme=dark; __Host-session=abc` returns `{"theme": "dark", "session": "abc"}`. With `Cookie: session=plain; __Host-session=abc`, `session` is also `"abc"`, because the prefixed cookie takes precedence.

## Client and server addresses

| Attribute | Contents |
|---|---|
| `request.ip` and `request.port` | Address and port of the peer of this connection (the proxy's when there is a proxy) |
| `request.remote_addr` | The client address derived from the proxy's forwarding headers, or an empty string when there are no trusted forwarding headers |
| `request.client_ip` | `remote_addr`, or `ip` when that is empty: use this to determine the client's address |
| `request.scheme` | `http`, `https`, `ws` or `wss`: taken from the setting `SERVER_NAME` when it is a full URL, otherwise from the protocol in the forwarding headers, otherwise from the connection itself |
| `request.host` | The effective host (possibly with a port): `SERVER_NAME`, otherwise the host in the forwarding headers, otherwise the request's `Host` header |
| `request.server_name` and `request.server_port` | Host name and port split from `host`. Without a port, 80 or 443 is used according to the scheme |
| `request.forwarded` | The parsed forwarding information (`for`, `proto`, `host`, `port`, `path` and so on) |

Forwarding headers have no effect by default: you have to set `PROXIES_COUNT` (which entry of `X-Forwarded-For` to take, counting from the right), `REAL_IP_HEADER` (take a particular header directly) or `FORWARDED_SECRET` (only trust a `Forwarded` header that carries this secret). When `TRUSTED_PROXIES` is set, forwarding headers take effect only on connections from those addresses, and `remote_addr` is empty on other connections. For the full configuration of a deployment behind a proxy, see [Deployment](deployment.md).

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")
app.config.PROXIES_COUNT = 1

@app.get("/where")
async def where(request: Request):
    return json({
        "peer": request.ip,
        "client": request.client_ip,
        "scheme": request.scheme,
        "url": request.url,
    })
```

For a direct request from the same machine, both `peer` and `client` are `127.0.0.1`. With `X-Forwarded-For: 203.0.113.9` and `X-Forwarded-Proto: https`, `client` is `203.0.113.9`, `scheme` is `https` and `url` also starts with `https://`, while `peer` is still `127.0.0.1`.

`request.url_for(name, **kwargs)` builds the full URL of another route with the request's scheme and host, see [Routing](routing.md). A client can forge the `Host` header. If you do not trust it, use `app.url_for` and set `SERVER_NAME`.

## Request context

`request.ctx` is this request's own `types.SimpleNamespace`, used to pass data between middleware and the handler (such as the authenticated user). oldman-server puts nothing on it. Objects shared by all requests belong on `app.ctx`, see [Application and configuration](application.md).

To get the current request outside a handler (in utility functions or logging), use `Request.get_current()`. It works only in the Task that handles this request (and in Tasks derived from it that copied the contextvars). Calling it anywhere else raises `ServerError("No current request")`.

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

def current_user_id() -> str | None:
    return Request.get_current().ctx.user_id

@app.on_request
async def load_user(request: Request):
    request.ctx.user_id = request.headers.get("x-user-id")

@app.get("/me")
async def me(request: Request):
    return json({"user_id": current_user_id()})
```

Requests on the same keep-alive connection share `request.conn_info.ctx` (also a `SimpleNamespace`), which is discarded when the connection closes. A proxy may send requests from several users over one upstream connection, so do not put data that belongs to a particular user here.

```python
from oldman_server import OldmanServer, Request, text

app = OldmanServer("example")

@app.get("/count")
async def count(request: Request):
    ctx = request.conn_info.ctx
    ctx.requests = getattr(ctx, "requests", 0) + 1
    return text(str(ctx.requests))
```

Three consecutive requests on the same connection get `1`, `2` and `3` in turn.

### A custom request class

When you create the application, you can pass `request_class=` to use a subclass of `Request`, for example to override the static method `make_context()` so that `request.ctx` is an object with type annotations. A class that only overrides `make_context()` or `generate_id()`, or only adds names that `Request` does not have, keeps the fast path of the native host; overriding anything else leaves it (an INFO record in `oldman_server.server` at startup says why), and each request takes a few microseconds longer. In an Oldman project the framework provides `request.ctx`, so `make_context()` cannot be overridden; see [Worked out on the first reading](../developers/web.md#worked-out-on-the-first-reading-the-values-on-requestctx). If you only need to put data on the request, use `request.ctx` with request middleware, and to rewrite the path, use `@app.rewrite_path`; both keep the fast path. For the fast path, see [Native host](native-host.md).

```python
from dataclasses import dataclass

from oldman_server import OldmanServer, Request, json

@dataclass
class RequestContext:
    user_id: str | None = None

class AppRequest(Request):
    @staticmethod
    def make_context() -> RequestContext:
        return RequestContext()

app = OldmanServer("example", request_class=AppRequest)

@app.on_request
async def load_user(request: AppRequest):
    request.ctx.user_id = request.headers.get("x-user-id")

@app.get("/me")
async def me(request: AppRequest):
    return json({"user_id": request.ctx.user_id})
```

<!-- source: zh/oldman-server/request.md @ c4d6c496 -->
