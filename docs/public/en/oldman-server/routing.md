# Routing and static files

Routing maps the method and path of a request to a handler. This page covers how to register routes, how path parameters are matched and converted, how to build URLs by name, and how to serve files directly with `app.static()`. For blueprints and class-based views, see [Blueprints, class-based views, and decorators](blueprints-and-views.md), and for WebSocket routes, see [WebSocket](websockets.md).

## Registering routes

`route()` on the application object and the methods named after HTTP methods, `get()`, `post()`, `put()`, `patch()`, `delete()`, `head()` and `options()`, are all decorators. `add_route()` is for functions that are already written. The first argument of a handler is the request object, and the handler returns a response. It can be an `async def` or a plain function.

```python
from oldman_server import OldmanServer, text

app = OldmanServer("shop")

@app.get("/health")
async def health(request):
    return text("ok")

@app.route("/items", methods=["GET", "POST"])
async def items(request):
    return text(f"{request.method} items")

async def legacy(request):
    return text("legacy")

app.add_route(legacy, "/legacy", methods=["GET", "PUT"])
```

- `route()` and `add_route()` accept only GET when `methods` is not given. A path that does not start with `/` gets one added.
- When the path matches but the method is not among the registered ones, the answer is 405, and the response header `Allow` lists the methods allowed for the path (including the automatically answered HEAD and OPTIONS described below, in sorted order). When the path does not match, the answer is 404.
- You do not need to register HEAD and OPTIONS. When a path has GET but no HEAD, a HEAD request is answered by the GET route: the same handler, middleware (including the blueprint's) and decorators, `request.method` is `"HEAD"`, and no response body is sent. When a path has routes but no OPTIONS, an OPTIONS request gets 204 with `Allow` and passes only through the application-level middleware. These are not separate routes and take no names. If you register `@app.head()` or `@app.options()` yourself, yours is used. WebSocket routes have neither. Set `HTTP_AUTO_HEAD` or `HTTP_AUTO_OPTIONS` (both `True` by default) to `False` to turn them off. For CORS preflight, see [Cross-origin requests (CORS)](cors.md).
- Registering the same path and method twice raises `RouteExists` at the line that registers it.
- A handler with no parameters at all raises `ValueError` at registration.

### Request bodies

Routes registered with `get()`, `head()` and `options()` do not read the request body before the handler by default (`ignore_body=True`), and `request.body` is empty. The other methods read the whole request body before calling the handler. When such a route really needs the request body, read it in the handler:

```python
from oldman_server import OldmanServer, text

app = OldmanServer("search")

@app.get("/search")
async def search(request):
    await request.receive_body()
    return text(request.body.decode())
```

You can also write `ignore_body=False` at registration so that the body is read before the handler, as with other methods. For a request body that is processed while it arrives (`stream=True`), see [Requests](request.md).

## Path parameters

`<name>` in a path matches one path segment, and the matched value is passed to the handler as a keyword argument with that name. `<name:type>` also restricts what can match and converts the value to that type.

```python
from uuid import UUID

from oldman_server import OldmanServer, json

app = OldmanServer("params")

@app.get("/tags/<tag>")
async def tag(request, tag):
    return json({"tag": tag})

@app.get("/orders/<order_id:int>")
async def order(request, order_id):
    return json({"order_id": order_id, "next": order_id + 1})

@app.get("/users/<user_id>")
async def user(request, user_id: UUID):
    return json({"user_id": str(user_id), "version": user_id.version})
```

- `GET /orders/7` returns `{"order_id": 7, "next": 8}`. `GET /orders/abc` and `GET /orders/1.5` do not match and get 404.
- For a parameter written without a type, if the handler's parameter is annotated `str`, `int`, `float` or `UUID`, the value is matched and converted according to the annotation (`user_id` in the example above). The annotation must be the type object itself: when a module starts with `from __future__ import annotations`, annotations are strings and no type is inferred from them. In that case, state it in the path, as in `<user_id:uuid>`.
- A handler can also get all the parameters (a dictionary of converted values) from `request.match_info`.
- A parameter name cannot start with `__`; the application raises an error at startup.

The available types:

| Type | Matches | Passed to the handler |
|---|---|---|
| `str` (default) | One non-empty segment without `/` | `str` |
| `strorempty` | Like `str`, but may also be empty | `str` |
| `int` | `-?\d+`, such as `10` or `-10`; not decimals or hexadecimal | `int` |
| `float` | `10`, `-10`, `1.5` | `float` |
| `alpha` | Letters only | `str` |
| `slug` | Lowercase letters, digits and hyphens, such as `some-news-story` | `str` |
| `path` | The whole rest of the path, which may contain `/`, such as `hello/world.txt` | `str` |
| `ymd` | A date like `2021-03-28` | `datetime.date` |
| `uuid` | A UUID | `uuid.UUID` |
| `ext` | A file name with an extension, see below | Two arguments, the file name and the extension |
| Regular expression | Your own regular expression, see below | `str` |

`path` matches across `/` and may capture requests that other routes should handle. When you use it to build a file path, you have to guard against path traversal such as `..` yourself.

### File names and extensions

The `ext` type splits the last segment into a file name and an extension, and the extension is passed in as a parameter named `ext`. After `=` you can restrict the extensions, and the file name part can also have a type:

```python
from oldman_server import OldmanServer, json

app = OldmanServer("images")

@app.get("/images/<name=int:ext=jpg|png>")
async def image(request, name, ext):
    return json({"name": name, "ext": ext})
```

`GET /images/123.png` returns `{"name": 123, "ext": "png"}`, and `GET /images/123.gif` gets 404. The possible forms:

| Definition | Request | File name | Extension |
|---|---|---|---|
| `<file:ext>` | `page.txt` | `"page"` | `"txt"` |
| `<file:ext=jpg>` | `cat.jpg` | `"cat"` | `"jpg"` |
| `<file:ext=jpg\|png\|gif\|svg>` | `cat.jpg` | `"cat"` | `"jpg"` |
| `<file=int:ext>` | `123.txt` | `123` | `"txt"` |
| `<file=int:ext=jpg\|png\|gif\|svg>` | `123.svg` | `123` | `"svg"` |
| `<file=float:ext=tar.gz>` | `3.14.tar.gz` | `3.14` | `"tar.gz"` |

The file name part cannot use the `path` type.

The restrictions on the extension and on the file name type are part of the match: a request that does not satisfy them does not match this route. The router then tries the other routes at the same position (for example, with both `/docs/<file:ext=pdf>` and `/docs/<name>`, `/docs/a.txt` is answered by the latter), and it answers 404 only if none of them matches. `ext` routes that differ only in their restrictions can be registered together (`<file:ext=pdf>` and `<file:ext=txt|md>`), and when both can match the same request, a restricted one comes before an unrestricted one.

### Regular expressions

When you write a regular expression in place of the type, the segment is matched against it, and the value is a string. To take only part of the segment, use a named group with the same name as the parameter:

```python
from oldman_server import OldmanServer, text

app = OldmanServer("regex")

@app.get(r"/codes/<code:[A-Z]{3}>")
async def code(request, code):
    return text(code)

@app.get(r"/photos/<photo_id:(?P<photo_id>\d+)\.jpg>")
async def photo(request, photo_id):
    return text(photo_id)
```

`GET /codes/ABC` returns `ABC`, and `GET /codes/abc` gets 404. `GET /photos/123.jpg` returns `123`. The name of the named group must be the same as the parameter name.

### Custom parameter types

`app.router.register_pattern(name, function, regex)` registers a parameter type: the path segment must first match the regular expression and is then passed to the function, whose return value is the value of the parameter. When the function raises `ValueError`, the segment does not match, and the router goes on to try other routes.

```python
import re

from oldman_server import OldmanServer, text

app = OldmanServer("types")

def even(value: str) -> int:
    number = int(value)
    if number % 2:
        raise ValueError(value)
    return number

app.router.register_pattern("even", even, re.compile(r"^\d+$"))

@app.get("/seats/<seat:even>")
async def seat(request, seat):
    return text(str(seat))
```

`GET /seats/4` returns `4`, and `GET /seats/5` gets 404.

The function may be expensive (a database query, for example), so for routes that use such a type, the native host keeps the match results of the latest 4096 different paths (setting `NATIVE_ROUTE_CACHE_SIZE`; paths longer than 1024 characters are not kept), and does not call the function again when the same path is requested again. When the result of the function changes over time, or also depends on something other than the path (such as `Host`), write `cache_match=False` on the route, and every request will call it.

### Percent-encoding

By default, parameter values stay as they are in the request, without percent-decoding: for `/tags/Python%203`, `tag` is `"Python%203"`. With `unquote=True` at registration, parameter values are decoded first:

```python
from oldman_server import OldmanServer, text

app = OldmanServer("unquote")

@app.get("/files/<name>", unquote=True)
async def file_name(request, name):
    return text(name)
```

`GET /files/Python%203` returns `Python 3`. `unquote` applies only to the route that sets it and does not affect other routes. Matching is done on the raw (undecoded) path segments, and decoding happens after the route has been chosen. Type checks (such as `int` and `alpha`) therefore see the value as it was sent, and decoding applies only to text parameter values (including the file name and extension of `ext` and regular expression parameters).

## Trailing slashes

By default, a trailing `/` in the path makes no difference: the route for `/health` also answers `/health/`. With `strict_slashes=True`, only the form as written matches. You can set it on the application, a blueprint group, a blueprint or a single route, and the more specific one wins (route > blueprint > blueprint group > application).

```python
from oldman_server import OldmanServer, text

app = OldmanServer("slashes", strict_slashes=True)

@app.get("/exact")
async def exact(request):
    return text("exact")

@app.get("/loose", strict_slashes=False)
async def loose(request):
    return text("loose")
```

Here `GET /exact/` gets 404, and `GET /loose/` is answered as usual. A path with an extra slash gets 404 whatever the method; it does not get 405 just because the route accepts only POST.

## Routing by host

`host` makes a route answer only requests whose `Host` header is the given value (or any value in the list). One path can go to different handlers by host, in which case you have to give them different names:

```python
from oldman_server import OldmanServer, text

app = OldmanServer("hosts")

@app.get("/", host="example.com")
async def main_site(request):
    return text("main")

@app.get("/", host=["api.example.com", "api.example.org"], name="api_root")
async def api_root(request):
    return text("api")
```

A `Host` that is none of these gets 404.

## Route names and building URLs

Every route has a name, which by default is the application name, a dot and the handler's function name (`app_name.handler_function_name`). Inside a blueprint it is `app_name.blueprint_name.function_name`. You can set a name with `name=`. If two routes have the same name, the application raises `ServerError` ("Duplicate route names detected") at startup.

`app.url_for(name, **params)` builds the path by name. You can omit the application name prefix. For a route in a blueprint, write `blueprint_name.function_name`:

```python
from oldman_server import OldmanServer, redirect, text

app = OldmanServer("blog")

@app.get("/")
async def index(request):
    return redirect(app.url_for("post", post_id=5))

@app.get("/posts/<post_id:int>")
async def post(request, post_id):
    return text(f"post {post_id}")

@app.get("/feed", name="feed")
async def rss(request):
    return text("feed")
```

```python
assert app.url_for("post", post_id=5) == "/posts/5"
assert app.url_for("post", post_id=5, page=2, tag=["a", "b"]) == "/posts/5?page=2&tag=a&tag=b"
assert app.url_for("post", post_id=5, _anchor="comments") == "/posts/5#comments"
assert app.url_for("feed", _external=True, _server="example.com") == "http://example.com/feed"
assert app.url_for("feed", _external=True, _scheme="https", _server="example.com") == "https://example.com/feed"
```

- Keyword arguments that are not path parameters become the query string, and a list value repeats the key.
- `_external=True` builds a full URL with a scheme and a host. The host comes from `_server`, or from the setting `SERVER_NAME` when `_server` is not given. `_scheme` can only be used with `_external=True`; otherwise `ValueError` is raised.
- A missing path parameter, or a value that does not fit its type (such as `"abc"` for an `int` parameter), raises `URLBuildError`.
- A name that cannot be found also raises `URLBuildError`.
- In a handler, `request.url_for(name, **params)` builds a full URL, with the scheme and host taken from the current request.

## Cross-origin requests

Every registration method (`route()`, `get()` and the others, `add_route()`, `static()`) accepts `cors=`, which sets the cross-origin policy for that route: leave it out to inherit the blueprint's or the application's, pass `False` to do nothing, or pass `CORS(...)` to override. See [Cross-origin requests (CORS)](cors.md).

## Route context

Keyword arguments that start with `ctx_` in a route registration go into that route's `ctx`, and middleware and handlers read them from `request.route.ctx`. Any other unknown keyword argument makes registration raise `TypeError`.

```python
from oldman_server import OldmanServer, text

app = OldmanServer("ctx")

@app.get("/reports", ctx_audit=True)
async def reports(request):
    return text("reports")

@app.get("/ping")
async def ping(request):
    return text("pong")

@app.on_response
async def audit(request, response):
    if request.route and getattr(request.route.ctx, "audit", False):
        response.headers["x-audited"] = "1"
```

The response to `GET /reports` carries `x-audited: 1`, and the response to `GET /ping` does not. For a request that did not match any route (such as a 404), `request.route` is None.

## Versions

`version` adds a version segment in front of the path, with the prefix `/v` by default, which `version_prefix` replaces. The version can be an integer, a float or a string (`1`, `1.1`, `"v1"`).

```python
from oldman_server import OldmanServer, text

app = OldmanServer("versions")

@app.get("/text", version=1)
async def text_v1(request):
    return text("v1")

@app.get("/text", version=2)
async def text_v2(request):
    return text("v2")

@app.get("/status", version=1, version_prefix="/api/v")
async def status(request):
    return text("ok")
```

The resulting paths are `/v1/text`, `/v2/text` and `/api/v1/status`, and `/text` without a version gets 404. You can also set the version and the prefix on blueprints and blueprint groups, and the final path is version prefix + version + blueprint prefix + route path. See [Blueprints, class-based views, and decorators](blueprints-and-views.md#versions).

## Static files

`app.static(path, file_or_directory)` registers a route that answers GET and HEAD and serves files from disk directly (a HEAD response has the same headers as GET, only without the body):

```python
from pathlib import Path

from oldman_server import OldmanServer

BASE = Path(__file__).resolve().parent

app = OldmanServer("site")
app.static("/assets", BASE / "assets", name="assets")
app.static("/favicon.ico", BASE / "assets" / "favicon.ico", name="favicon")
app.static("/", BASE / "public", index="index.html", name="public")
```

- When the second argument is a directory, `/assets/css/app.css` answers with `css/app.css` in that directory. When it is a file, the path answers with that one file only. You can also state it explicitly with `resource_type="file"` or `"dir"`; if that does not match what is on disk, registration raises `TypeError`.
- `index` is the file name to answer with when the directory itself is requested. It can be one name or several that are tried in order (`index=["index.html", "index.htm"]`). When the directory has none of these files, or `index` is not set, a request for a directory gets 404: a directory itself is not a resource that can be served. GET and HEAD behave the same (HEAD returns the headers of the index file).
- A file that the server has no permission to read gets 403, and a WARNING is logged to `oldman_server.error` (without a traceback): this is a configuration problem on the server and is not treated like a directory or a missing file.
- A missing file gets 404. A request path containing `..`, and any path that ends up outside the directory, also gets 404. A symbolic link in the directory that points outside it gets 404 by default as well. To allow them, set `follow_external_symlink_files=True` (links to files) and `follow_external_symlink_dirs=True` (links to directories). Symbolic links that point inside the directory always work.
- Responses carry `Last-Modified`, and a request whose `If-Modified-Since` is not earlier than it gets 304, also for an `index` file (turn this off with `use_modified_since=False`). `Content-Type` is inferred from the extension, and `charset=utf-8` is added for text types. You can set it with `content_type=`.
- `name` defaults to `"static"`. When you register several static routes, give each one its own name, or the names collide and the application raises an error at startup.

To build the URL of a static file, always use the name `"static"`, say which static route you mean with `name=`, and give the file within the directory with `filename=`:

```python
assert app.url_for("static", name="assets", filename="css/app.css") == "/assets/css/app.css"
assert app.url_for("static", name="favicon") == "/favicon.ico"
```

`bp.static()` on a blueprint works the same way, and the name is written `blueprint_name.static_name`, see [Blueprints, class-based views, and decorators](blueprints-and-views.md#static-files).

### Range requests and large files

```python
app.static("/downloads", BASE / "downloads", name="downloads", use_content_range=True, stream_large_files=True)
```

- With `use_content_range=True`, responses carry `Accept-Ranges: bytes`, and `Range` is evaluated according to RFC 9110:
  - A single byte range gets 206 with `Content-Range`. An end position past the end of the file is cut to the end (`bytes=8-60` on a 10-byte file is `bytes 8-9/10`), and a suffix longer than the file means the whole file (`bytes=-50`).
  - A start position not smaller than the file length, an empty suffix (`bytes=-0`), or a malformed range (such as an end before the start, or something that is not a number) gets 416 with `Content-Range: bytes */length`, where `length` is the file length.
  - For an unknown unit, multiple ranges (`bytes=0-1,5-6`) or an empty file, `Range` is ignored, and the answer is 200 with the whole file.
  - With `If-Range`, `Range` is honored only if its date equals the file's `Last-Modified`; otherwise the answer is 200 with the whole file (this package does not send an ETag, so an `If-Range` given as an entity tag never matches).
- With `stream_large_files=True`, files of 1 MiB or more are sent as streaming responses (`file_stream()`). An integer value is used as the threshold in bytes.

When the native host serves, its file threads do the stat and reading of files, so reading from disk does not block the shards. Files of 128 KiB or more and files sent by streaming are read by a file thread and written directly to the connection by the shard, without going through Python. See [Native host](native-host.md#files) for details.

### Custom directory responses

`directory_handler=` accepts an instance of `DirectoryHandler` (`from oldman_server.handlers.directory import DirectoryHandler`) or of a subclass of it, to change what happens when a directory is requested. In this case, `index` is written in `DirectoryHandler(uri, directory, index=...)`, and giving it together with the `index` of `app.static()` raises `ValueError`. An `index` file that a symbolic link leads out of the directory is not served by default. To allow it, set `follow_external_symlink_files=True` here as well (the `index` file itself is a link), or `follow_external_symlink_dirs=True` (its directory is a link; `app.static()` needs the setting too). To keep the `index` file from being answered with 304, set `use_modified_since=False` here as well. When the requested path is a directory, the static route calls its `handle(request, path)`, and the returned response is the answer. To give a directory a different answer (such as 403), override `handle`.

## Fixed redirects

You can register a set of fixed redirects in a loop, giving each route its own name:

```python
from oldman_server import OldmanServer, redirect

app = OldmanServer("redirects")

REDIRECTS = {
    "/old-home": "/",
    "/docs": "/docs/index.html",
}

def redirect_to(target):
    async def handler(request):
        return redirect(target)

    return handler

for number, (source, target) in enumerate(REDIRECTS.items()):
    app.add_route(redirect_to(target), source, name=f"redirect_{number}")
```

`GET /old-home` gets 302 with `Location: /`.

<!-- source: zh/oldman-server/routing.md @ 7060f6e8 -->
