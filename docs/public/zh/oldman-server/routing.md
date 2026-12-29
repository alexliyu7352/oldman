# 路由与静态文件

路由把请求的方法和路径对应到 handler。本页讲怎样注册路由、路径参数怎样匹配和转换、怎样按名字生成 URL，以及怎样用 `app.static()` 直接服务文件。蓝图与类视图见[蓝图、类视图与装饰器](blueprints-and-views.md)，WebSocket 路由见 [WebSocket](websockets.md)。

## 注册路由

应用对象上的 `route()` 与按方法命名的 `get()`、`post()`、`put()`、`patch()`、`delete()`、`head()`、`options()` 都是装饰器；`add_route()` 用于已经写好的函数。handler 的第一个参数是请求对象，返回一个响应；`async def` 与普通函数都可以。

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

- `route()` 与 `add_route()` 不写 `methods` 时只接受 GET。 路径不以 `/` 开头时自动补上。
- 路径匹配而方法不在其中时回 405，响应头 `Allow` 列出这条路径允许的方法（包括下面自动回答的 HEAD 与 OPTIONS，排好序）；路径不匹配时回 404。
- HEAD 与 OPTIONS 不必注册：路径有 GET 而没有 HEAD 时，HEAD 请求由 GET 的那条路由回答——同样的 handler、中间件（包括蓝图的）与装饰器，`request.method` 是 `"HEAD"`，不送响应体；路径有路由而没有 OPTIONS 时，OPTIONS 请求得到 204 与 `Allow`，只经过应用级的中间件。它们不是另外的路由，不占名字。自己注册了 `@app.head()`、`@app.options()` 时用自己的；WebSocket 路由两者都没有。设置 `HTTP_AUTO_HEAD`、`HTTP_AUTO_OPTIONS`（默认 `True`）设为 `False` 就关掉。跨域的预检见[跨域（CORS）](cors.md)。
- 同一路径、同一方法注册两次时，在注册的那一行抛 `RouteExists`。
- handler 一个参数都没有时，注册时抛 `ValueError`。

### 请求体

`get()`、`head()`、`options()` 注册的路由默认不在 handler 之前读入请求体（`ignore_body=True`），`request.body` 是空的；其余方法在调用 handler 之前读完请求体。 这类路由确实需要请求体时，在 handler 里读：

```python
from oldman_server import OldmanServer, text

app = OldmanServer("search")

@app.get("/search")
async def search(request):
    await request.receive_body()
    return text(request.body.decode())
```

也可以注册时写 `ignore_body=False`，让它和其他方法一样在 handler 之前读入。一边到达一边处理的请求体（`stream=True`）见[请求](request.md)。

## 路径参数

路径里的 `<名字>` 匹配一段路径，匹配到的值按名字作为关键字参数传给 handler；`<名字:类型>` 同时限定能匹配的内容并转换类型。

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

- `GET /orders/7` 得到 `{"order_id": 7, "next": 8}`；`GET /orders/abc` 和 `GET /orders/1.5` 不匹配，回 404。
- 没有写类型的参数，如果 handler 的这个参数注解为 `str`、`int`、`float` 或 `UUID`，就按注解的类型匹配与转换（上例的 `user_id`）。注解必须是类型对象本身：模块开头写了 `from __future__ import annotations` 时注解是字符串，不会据此推断，这时在路径里写明 `<user_id:uuid>`。
- handler 里也可以从 `request.match_info` 取到全部参数（已转换类型的字典）。
- 参数名不能以 `__` 开头，应用启动时会报错。

可用的类型：

| 类型 | 匹配 | 传给 handler |
|---|---|---|
| `str`（默认） | 一段非空、不含 `/` 的内容 | `str` |
| `strorempty` | 同上，也可以为空 | `str` |
| `int` | `-?\d+`，如 `10`、`-10`；不匹配小数与十六进制 | `int` |
| `float` | `10`、`-10`、`1.5` | `float` |
| `alpha` | 只有字母 | `str` |
| `slug` | 小写字母、数字与连字符，如 `some-news-story` | `str` |
| `path` | 剩下的整段路径，可以含 `/`，如 `hello/world.txt` | `str` |
| `ymd` | `2021-03-28` 这样的日期 | `datetime.date` |
| `uuid` | UUID | `uuid.UUID` |
| `ext` | 带扩展名的文件名，见下文 | 文件名与扩展名两个参数 |
| 正则表达式 | 自己写的正则，见下文 | `str` |

`path` 会跨过 `/` 匹配，可能截走本该由其他路由处理的请求；用它拼文件路径时，要自己防止 `..` 之类的路径穿越。

### 文件名与扩展名

`ext` 类型把最后一段拆成文件名和扩展名，扩展名以名为 `ext` 的参数传入。`=` 之后可以限定扩展名，文件名部分也可以指定类型：

```python
from oldman_server import OldmanServer, json

app = OldmanServer("images")

@app.get("/images/<name=int:ext=jpg|png>")
async def image(request, name, ext):
    return json({"name": name, "ext": ext})
```

`GET /images/123.png` 得到 `{"name": 123, "ext": "png"}`，`GET /images/123.gif` 回 404。各种写法：

| 定义 | 请求 | 文件名 | 扩展名 |
|---|---|---|---|
| `<file:ext>` | `page.txt` | `"page"` | `"txt"` |
| `<file:ext=jpg>` | `cat.jpg` | `"cat"` | `"jpg"` |
| `<file:ext=jpg\|png\|gif\|svg>` | `cat.jpg` | `"cat"` | `"jpg"` |
| `<file=int:ext>` | `123.txt` | `123` | `"txt"` |
| `<file=int:ext=jpg\|png\|gif\|svg>` | `123.svg` | `123` | `"svg"` |
| `<file=float:ext=tar.gz>` | `3.14.tar.gz` | `3.14` | `"tar.gz"` |

文件名部分不能用 `path` 类型。

扩展名与文件名类型的限定是匹配的一部分：不满足的请求不算匹配到这个路由，路由器接着试同一位置的其他路由（例如同时有 `/docs/<file:ext=pdf>` 与 `/docs/<name>` 时，`/docs/a.txt` 由后者回答），都不匹配才回 404。只在限定上不同的 `ext` 路由可以同时注册（`<file:ext=pdf>` 与 `<file:ext=txt|md>`），同一个请求两者都能匹配时，有限定的先于没有限定的。

### 正则表达式

类型位置写正则表达式时，按它匹配这一段，值是字符串。只想取出其中一部分时，用与参数同名的命名分组：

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

`GET /codes/ABC` 得到 `ABC`，`GET /codes/abc` 回 404；`GET /photos/123.jpg` 得到 `123`。命名分组的名字必须与参数名相同。

### 自己的参数类型

`app.router.register_pattern(名字, 函数, 正则)` 注册一种参数类型：路径段先要符合正则，再交给函数，返回值就是参数的值；函数抛出 `ValueError` 表示不匹配，路由器接着试其他路由。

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

`GET /seats/4` 得到 `4`，`GET /seats/5` 回 404。

函数可能很贵（例如查询数据库），所以对用到这种类型的路由，原生主机留下最近 4096 个不同路径的匹配结果（设置 `NATIVE_ROUTE_CACHE_SIZE`；超过 1024 个字符的路径不留），再次请求同一路径时不再调用函数。函数的结果会随时间变化，或还取决于路径以外的东西（例如 `Host`）时，在路由上写 `cache_match=False`，每个请求就都会调用它。

### 百分号编码

参数值默认保持请求里的原样，不解码百分号编码：`/tags/Python%203` 得到的 `tag` 是 `"Python%203"`。注册时写 `unquote=True`，参数值就先解码：

```python
from oldman_server import OldmanServer, text

app = OldmanServer("unquote")

@app.get("/files/<name>", unquote=True)
async def file_name(request, name):
    return text(name)
```

`GET /files/Python%203` 得到 `Python 3`。`unquote` 只作用于写了它的这个路由，不影响其他路由；匹配在原始的（未解码的）路径段上进行，解码在选定路由之后，所以类型检查（如 `int`、`alpha`）看到的是原样的值，解码只作用于文本的参数值（包括 `ext` 的文件名与扩展名、正则参数）。

## 末尾的斜杠

默认不区分路径末尾有没有 `/`：`/health` 的路由也回答 `/health/`。`strict_slashes=True` 时只匹配写定的形式。它可以写在应用、蓝图组、蓝图与单个路由上，越具体的越优先（路由 > 蓝图 > 蓝图组 > 应用）。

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

这里 `GET /exact/` 回 404，`GET /loose/` 照常回答。多了斜杠的路径不论什么方法都是 404，不会因为路由只有 POST 而回 405。

## 按 Host 区分

`host` 让路由只回答请求头 `Host` 为指定值（或列表中任一值）的请求。同一路径可以按 host 分给不同的 handler，这时要给它们不同的名字：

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

`Host` 不是其中任何一个时回 404。

## 路由名与生成 URL

每个路由都有名字，默认是 `应用名.handler 的函数名`，蓝图里的是 `应用名.蓝图名.函数名`，可以用 `name=` 指定。 两个路由的名字相同时，应用启动时抛 `ServerError`（“Duplicate route names detected”）。

`app.url_for(名字, **参数)` 按名字生成路径，省略应用名前缀也可以；蓝图里的路由写 `蓝图名.函数名`：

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

- 不是路径参数的关键字参数成为查询字符串，值是列表时重复这个键。
- `_external=True` 生成带 scheme 与主机的完整 URL，主机取 `_server`，没有时取设置 `SERVER_NAME`；`_scheme` 只能与 `_external=True` 一起用，否则抛 `ValueError`。
- 缺少路径参数，或参数值不符合它的类型（如给 `int` 参数传 `"abc"`），抛 `URLBuildError`。
- 名字找不到时也抛 `URLBuildError`。
- handler 里的 `request.url_for(名字, **参数)` 生成完整 URL，scheme 与主机取自这个请求。

## 跨域

每个注册方法（`route()`、`get()` 等、`add_route()`、`static()`）都接受 `cors=`，为这个路由设跨域策略：不写继承蓝图或应用的，`False` 不做，`CORS(...)` 覆盖。见[跨域（CORS）](cors.md)。

## 路由上的上下文

注册路由时以 `ctx_` 开头的关键字参数放进这个路由的 `ctx`，中间件与 handler 从 `request.route.ctx` 读取。其他不认识的关键字参数会让注册抛 `TypeError`。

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

`GET /reports` 的响应带 `x-audited: 1`，`GET /ping` 不带。没有匹配到路由的请求（如 404）`request.route` 是 None。

## 版本

`version` 在路径前加上版本段，默认前缀是 `/v`，`version_prefix` 可以换掉它。版本可以是整数、小数或字符串（`1`、`1.1`、`"v1"`）。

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

得到的路径是 `/v1/text`、`/v2/text` 和 `/api/v1/status`；不带版本的 `/text` 回 404。 版本与前缀也可以写在蓝图和蓝图组上，最终的路径是“版本前缀 + 版本 + 蓝图前缀 + 路由路径”，见[蓝图、类视图与装饰器](blueprints-and-views.md#版本)。

## 静态文件

`app.static(路径, 文件或目录)` 注册一个回答 GET 与 HEAD 的路由，直接服务磁盘上的文件（HEAD 的响应头与 GET 相同，只是不带正文）：

```python
from pathlib import Path

from oldman_server import OldmanServer

BASE = Path(__file__).resolve().parent

app = OldmanServer("site")
app.static("/assets", BASE / "assets", name="assets")
app.static("/favicon.ico", BASE / "assets" / "favicon.ico", name="favicon")
app.static("/", BASE / "public", index="index.html", name="public")
```

- 第二个参数是目录时，`/assets/css/app.css` 回答目录里的 `css/app.css`；是文件时，这个路径只回答这一个文件。也可以用 `resource_type="file"` 或 `"dir"` 明确指定，与实际不符时注册时抛 `TypeError`。
- `index` 是请求目录本身时回答的文件名，可以是一个或按顺序尝试的多个（`index=["index.html", "index.htm"]`）。目录里没有这些文件、或者没有设 `index` 时，请求一个目录回 404：目录本身不是可以服务的资源。GET 与 HEAD 相同（HEAD 回索引文件的响应头）。
- 服务器没有权限读取的文件回 403，并在 `oldman_server.error` 记一条 WARNING（不记 traceback）：这是服务器上的配置问题，不当作目录或不存在的文件。
- 文件不存在回 404。请求路径里的 `..` 以及最终落到目录之外的路径都回 404；目录里指向目录之外的符号链接默认也回 404，要允许时分别设 `follow_external_symlink_files=True`（指向文件的链接）与 `follow_external_symlink_dirs=True`（指向目录的链接）。指向目录之内的符号链接总是可以。
- 响应带 `Last-Modified`，请求带的 `If-Modified-Since` 不早于它时回 304，`index` 文件也一样（`use_modified_since=False` 关掉）。`Content-Type` 按扩展名推断，文本类型补上 `charset=utf-8`；`content_type=` 可以指定。
- `name` 默认是 `"static"`。注册多个静态路由时要各起一个名字，否则名字重复，应用启动时报错。

生成静态文件的 URL 时，名字固定写 `"static"`，用 `name=` 指出是哪一个静态路由，`filename=` 给出目录里的文件：

```python
assert app.url_for("static", name="assets", filename="css/app.css") == "/assets/css/app.css"
assert app.url_for("static", name="favicon") == "/favicon.ico"
```

蓝图上的 `bp.static()` 用法相同，名字写 `蓝图名.静态名`，见[蓝图、类视图与装饰器](blueprints-and-views.md#静态文件)。

### 范围请求与大文件

```python
app.static("/downloads", BASE / "downloads", name="downloads", use_content_range=True, stream_large_files=True)
```

- `use_content_range=True` 时响应带 `Accept-Ranges: bytes`，`Range` 按 RFC 9110 求值：
  - 一个字节范围回 206 和 `Content-Range`：结束位置超出文件时截到末尾（`bytes=8-60` 对 10 字节的文件是 `bytes 8-9/10`），后缀长于文件时是整个文件（`bytes=-50`）。
  - 起点不小于文件长度、空的后缀（`bytes=-0`）、写得不合法（如结束位置在开始之前、不是数字）回 416，带 `Content-Range: bytes */长度`。
  - 不认识的单位、多段范围（`bytes=0-1,5-6`）、空文件：忽略 `Range`，回 200 和整个文件。
  - 带 `If-Range` 时，只有它的日期与文件的 `Last-Modified` 相同才按 `Range` 回答，否则回 200 和整个文件（本包不发 ETag，实体标签形式的 `If-Range` 总是不匹配）。
- `stream_large_files=True` 时 1 MiB 以上的文件改用流式响应（`file_stream()`）发送；写成整数则以它为门槛（字节）。

由原生主机服务时，文件的 stat 与读取由原生主机的文件线程完成，读盘时不阻塞 shard；128 KiB 以上的文件与流式发送的文件由文件线程读出、shard 直接写入连接，不经 Python。详见[原生主机](native-host.md#文件)。

### 自定义目录的回答

`directory_handler=` 接收一个 `DirectoryHandler`（`from oldman_server.handlers.directory import DirectoryHandler`）或它的子类实例，用来改变请求目录时的行为；这时 `index` 写在 `DirectoryHandler(uri, directory, index=...)` 里，与 `app.static()` 的 `index` 同时给出会抛 `ValueError`；`index` 文件经符号链接指到目录之外时默认不送，要允许就在这里也设 `follow_external_symlink_files=True`（`index` 文件自己是链接）或 `follow_external_symlink_dirs=True`（它所在的目录是链接，`app.static()` 也要设）；不要 `index` 文件回 304 时，也在这里设 `use_modified_since=False`。请求的路径是目录时，静态路由调用它的 `handle(request, path)`，返回的响应就是回答；要让目录得到别的回答（例如 403），覆写 `handle`。

## 固定的跳转

一组固定的跳转可以循环注册，每个路由要有自己的名字：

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

`GET /old-home` 回 302，`Location: /`。
