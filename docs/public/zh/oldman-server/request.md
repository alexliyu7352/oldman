# 请求

路由 handler 的第一个参数是 `Request`（`from oldman_server import Request`），参数名习惯写作 `request`，叫别的名字也可以。每个请求在自己的 asyncio Task 里运行，请求对象只属于这个 Task。路径参数、方法与路由的写法见[路由](routing.md)，返回什么见[响应](response.md)。

## 查询参数

`request.args` 是按名字分组的查询参数：`get(name, default=None)` 取第一个值，`getlist(name)` 取全部值（没有时为空列表），按名字取下标（`request.args["tag"]`）得到的也是全部值的列表。`request.query_args` 是按原顺序的 `(名字, 值)` 列表，`request.query_string` 是问号之后的原始字符串（没有时为空字符串）。

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/search")
async def search(request: Request):
    query = request.args.get("q")
    if not query:
        return json({"error": "缺少参数 q"}, status=400)
    return json({
        "q": query,
        "tags": request.args.getlist("tag"),
        "pairs": request.query_args,
        "raw": request.query_string,
    })
```

请求 `/search?q=python&tag=a&tag=b` 得到 `{"q": "python", "tags": ["a", "b"], "pairs": [["q", "python"], ["tag", "a"], ["tag", "b"]], "raw": "q=python&tag=a&tag=b"}`。

值为空的参数（`?a=&b=1` 里的 `a`）默认被丢掉；要保留它们，调用 `request.get_args(keep_blank_values=True)`，`request.get_query_args(...)` 同理。两者还接受 `strict_parsing`、`encoding`、`errors`，含义与标准库 `urllib.parse.parse_qs` 相同，每组参数的结果在请求内缓存。

```python
@app.get("/filters")
async def filters(request: Request):
    return json({
        "default": request.args,
        "with_blank": request.get_args(keep_blank_values=True),
    })
```

请求 `/filters?a=&b=1` 得到 `{"default": {"b": ["1"]}, "with_blank": {"a": [""], "b": ["1"]}}`。

## 请求行与路由信息

| 属性 | 内容 |
|---|---|
| `request.method` | 方法，大写，如 `"GET"` |
| `request.path` | 路径（已解码的 str，不含查询字符串） |
| `request.url` | 完整 URL，scheme 与 host 的来源见下文[客户端与服务器地址](#客户端与服务器地址) |
| `request.raw_url` | 请求行里的目标原样（bytes） |
| `request.version` | HTTP 版本，如 `"1.1"` |
| `request.route` / `request.name` | 匹配到的路由对象与路由名（`应用名.handler 名`，蓝图下为 `应用名.蓝图名.handler 名`） |
| `request.uri_template` | 路由定义的路径模板，如 `/items/<item_id:int>` |
| `request.match_info` | 路径参数的字典，与传给 handler 的关键字参数相同 |

用 `@app.rewrite_path` 改写过路径的请求，`path` 与路由用的是改写后的路径，`raw_url` 仍是客户端发来的，见[中间件与监听器](middleware-and-listeners.md)。

## 请求体

非流式路由在 handler 运行之前已经收齐请求体，`request.body` 是它的 bytes（没有请求体时为 `b""`）。下面几种解析在第一次访问时进行，结果在请求内缓存。

请求体大小受 `REQUEST_MAX_SIZE`（默认 100 MB）限制，超出时回 413。还在到达的请求体按 `REQUEST_BUFFER_SIZE` 流控：交给 Python 而 handler 还没读走的部分不超过它，handler 读得慢，连接就收得慢。设置见[应用与配置](application.md)。

请求带 `Expect: 100-continue` 而请求体还没到时，原生主机在请求交给 Python 之前就回 `100 Continue`；请求体已随请求头到齐时不回。

### JSON

`request.json` 用 orjson 解析请求体：

- 请求体为空时是 `None`；不是合法 JSON 时抛 `BadRequest`，由错误处理器回 400。
- 超出 64 位的整数变成 `float`（失去精度），`NaN`、`Infinity` 不被接受（400）。
- 要精确的大整数，在这个请求里调用 `request.load_json(loads=json.loads)`（标准库），或者创建应用时传 `OldmanServer(..., loads=json.loads)`。后者设在 `Request` 类上，对同一进程里的所有应用生效。

```python
import json as stdlib_json

from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/items")
async def create_item(request: Request):
    data = request.json
    if not isinstance(data, dict) or "name" not in data:
        return json({"error": "需要含 name 的 JSON 对象"}, status=400)
    return json({"name": data["name"]}, status=201)

@app.post("/orders")
async def create_order(request: Request):
    data = request.load_json(loads=stdlib_json.loads)
    return json({"id": str(data["id"])}, status=201)
```

向 `/orders` 发送 `{"id": 123456789012345678901234567890}` 得到的 `id` 是精确的 `"123456789012345678901234567890"`；同样的请求体用 `request.json` 读，得到的是 `1.2345678901234568e+29`。

### 表单与上传文件

`request.form` 解析 `application/x-www-form-urlencoded` 与 `multipart/form-data` 的请求体，`request.files` 是 multipart 里带文件的部分。两者都与 `request.args` 一样按名字分组（`get`、`getlist`）。每个文件是 `File`（`from oldman_server.request import File`），有 `name`（文件名）、`type`（段头里的 Content-Type）与 `body`（bytes）三个字段。其他类型的请求体得到空的 `form` 与 `files`。

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.post("/upload")
async def upload(request: Request):
    attachment = request.files.get("attachment")
    if attachment is None:
        return json({"error": "缺少文件 attachment"}, status=400)
    return json({
        "title": request.form.get("title"),
        "filename": attachment.name,
        "type": attachment.type,
        "size": len(attachment.body),
    })
```

multipart 表单在原生主机上由 C++ 解析；遇到需要 Python 编解码或 Unicode 处理的表单（非 ASCII 的段头、非 UTF-8 字段、`filename*`、没有 name 的段、格式错误）则由 Python 的解析器处理，结果相同。

解析失败时记一条错误日志（`oldman_server.error`），`form` 与 `files` 为空，不抛异常。留空的字段也在 `form` 里，值是 `""`，两种表单相同，所以分得清“清空了”和“没有这一栏”。字段可能留空时，转换之前要先检查：`int(request.form.get("age", 0))` 遇到 `""` 会出错。urlencoded 表单要丢掉留空的字段，就设 `FORM_KEEP_BLANK_VALUES = False`，或者只对这个请求调用 `request.get_form(keep_blank_values=False)`。在 oldman 项目里，这个设置也作用于表单类：编辑一笔数据时清空的栏位会留着旧值，见[表单](../developers/forms.md#绑定与清洗)。

读 `form` 之前先看内容类型，不要靠 `form` 是否为空来判断：用 urlencoded 的内容类型发送的 JSON（`curl -d '{"a": 1}'` 就是这样）会得到有一个空字段的 `form`。

### 流式读取请求体

大的上传可以边收边处理：路由加上 `stream=True`（`app.post`、`app.put`、`app.patch`、`app.route` 与 `app.add_route` 都有这个参数），handler 开始运行时请求体还没有读，`request.body` 为空。`await request.stream.read()` 每次返回一段 bytes，读完时返回 `None`；也可以 `async for chunk in request.stream`。只要整个请求体时，调用 `await request.receive_body()`，之后 `request.body` 就是全部内容。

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

`stream=True` 的 handler 不受 `REQUEST_MAX_SIZE` 约束，大小要自己检查；在原生主机上，请求体超过 `REQUEST_MAX_SIZE` 时，这个请求的响应之后连接关闭。类视图上的写法（`@stream`）见[蓝图与类视图](blueprints-and-views.md)。

## 请求头

`request.headers` 不分大小写：`request.headers["x-tag"]`（不存在时抛 `KeyError`）、`get(name, default=None)` 与 `getone(name)` 取第一个值，`getall(name)` 取全部值（不存在又没给默认值时抛 `KeyError`），`name in request.headers` 判断是否存在。属性访问把下划线换成连字符，返回所有值用逗号连起来的字符串，不存在时为空字符串：`request.headers.user_agent`。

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

请求带两个 `X-Tag`（`a`、`b`）时，`first` 是 `"a"`，`all` 是 `["a", "b"]`。`request.content_type` 是请求的 Content-Type，没有时为 `application/octet-stream`。

请求头的值去掉了两端的空白；迭代 `request.headers`（或 `items()`）得到的名字都是小写。

在原生主机上，`request.headers` 是 `NativeHeaders`：上面这些查找直接查原生请求；迭代、`items()`、`len()`、`==`、`copy()` 与修改在第一次用到时建一个 `Header`（`multidict.CIMultiDict` 的子类），之后都在它上面进行，结果与 `Header` 相同。它是 `multidict.MultiMapping`（也是 `Mapping`），但不是 `CIMultiDict`：`isinstance(request.headers, CIMultiDict)` 为 False，类型检查请用 `Mapping`。

`request.head`、`request.raw_headers` 与 `request.request_line` 是请求行与请求头的 bytes。在原生主机上它们由解析出的请求行与字段重建（冒号后一个空格、值已去掉两端空白、名字保留客户端的大小写），不是客户端发来的原始字节。

### 内容协商

`request.accept` 是按客户端偏好排好的 Accept 列表（没有 Accept 头时为 `*/*`）。`request.accept.match(*mimes)` 在给出的类型里找客户端最想要的，返回的对象当作字符串就是匹配到的类型，没有匹配时为空字符串（假值）。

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

带 `Accept: text/html,application/json;q=0.9` 的请求得到 HTML，带 `Accept: application/json` 或不带 Accept 的得到 JSON。

### 认证头

`request.token` 读 `Authorization` 头里 `Bearer` 或 `Token` 方案的凭据：方案取头部第一个词、不分大小写比较；其他方案（如 `Basic`）得到 `None`；只有方案名、没有凭据（`Authorization: Bearer`）时也是 `None`；不带方案的单个令牌按令牌处理。方案与凭据之间的任意空白（如 Tab）都算分隔。

`request.credentials` 认 `Basic`、`Bearer`、`Token` 三种方案，返回 `Credentials`：`auth_type` 是方案名（不带方案的单个令牌为 `None`），`token` 是凭据；`Basic` 时另有 `username`、`password`，密码可以含冒号。没有可用的凭据、Basic 的 base64 不合法或解开后没有冒号时为 `None`。

只接受某一种方案时，用 `oldman_server.headers.parse_credentials(header, ("Bearer",))`。它返回 `(方案, 凭据)`：方案在给出的列表里时是 `("Bearer", 凭据)`（只有方案名时凭据为 `None`）；不带方案的单个令牌得到 `(None, 令牌)`；其他方案得到 `(None, None)`。所以除了检查凭据，还要检查返回的方案。

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/whoami")
async def whoami(request: Request):
    credentials = request.credentials
    if credentials is None:
        return json({"error": "未认证"}, status=401)
    if credentials.auth_type == "Basic":
        return json({"scheme": "Basic", "user": credentials.username})
    return json({"scheme": credentials.auth_type, "token": request.token})
```

`Authorization: Bearer abc` 得到 `{"scheme": "Bearer", "token": "abc"}`；`Basic` 加上 `alice:p:w` 的 base64 得到 `{"scheme": "Basic", "user": "alice"}`（密码是 `p:w`）。

### 请求 ID

`request.id` 取自请求头 `X-Request-ID`（名字由设置 `REQUEST_ID_HEADER` 决定），能转成 UUID 或整数时转换；请求没有带时调用 `Request.generate_id()` 生成，默认是 `uuid.uuid4()`。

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

带 `X-Request-ID: 42` 的请求，`request.id` 是整数 `42`；不带时每个请求得到一个新的 UUID，并由响应中间件写回响应头。中间件见[中间件与监听器](middleware-and-listeners.md)。

## Cookie

`request.cookies` 与 `request.args` 一样按名字分组：`get(name, default=None)` 取第一个值，`getlist(name)` 取全部值，按名字取下标得到全部值的列表。取名为 `name` 的 Cookie 时（`get`、`getlist`、下标与属性访问都一样），先找 `__Host-name`，再找 `__Secure-name`，最后才是 `name` 本身：带前缀的 Cookie 受浏览器的约束（只能由同一主机、经 HTTPS 设置），更可信。写 Cookie 见[响应](response.md#cookie)。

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

请求带 `Cookie: theme=dark; __Host-session=abc` 时得到 `{"theme": "dark", "session": "abc"}`；带 `Cookie: session=plain; __Host-session=abc` 时 `session` 也是 `"abc"`，带前缀的那个优先。

## 客户端与服务器地址

| 属性 | 内容 |
|---|---|
| `request.ip` / `request.port` | 这条连接对端的地址与端口（经代理时是代理的） |
| `request.remote_addr` | 由代理转发头得出的客户端地址，没有可信的转发头时为空字符串 |
| `request.client_ip` | `remote_addr`，为空时取 `ip`：判断客户端地址时用它 |
| `request.scheme` | `http`、`https`、`ws` 或 `wss`：设置 `SERVER_NAME` 是完整 URL 时取其中的 scheme，否则取转发头里的协议，再否则按连接本身 |
| `request.host` | 生效的 host（可带端口）：`SERVER_NAME`，否则转发头里的 host，否则请求的 `Host` 头 |
| `request.server_name` / `request.server_port` | 从 `host` 拆出的主机名与端口，没有端口时按 scheme 取 80 或 443 |
| `request.forwarded` | 解析出的转发信息（`for`、`proto`、`host`、`port`、`path` 等） |

转发头默认不生效：要设置 `PROXIES_COUNT`（取 `X-Forwarded-For` 从右数第几个）、`REAL_IP_HEADER`（直接取某个头）或 `FORWARDED_SECRET`（只认带这个 secret 的 `Forwarded` 头）。设置了 `TRUSTED_PROXIES` 时，只有来自这些地址的连接，转发头才生效；其他连接的 `remote_addr` 为空。部署在代理之后的完整配置见[部署](deployment.md)。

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

本机直接请求时 `peer` 与 `client` 都是 `127.0.0.1`；带上 `X-Forwarded-For: 203.0.113.9` 与 `X-Forwarded-Proto: https` 时，`client` 是 `203.0.113.9`，`scheme` 是 `https`，`url` 也以 `https://` 开头，`peer` 仍是 `127.0.0.1`。

`request.url_for(name, **kwargs)` 用请求的 scheme 与 host 生成另一个路由的完整 URL，见[路由](routing.md)。客户端可以伪造 `Host` 头，不信任它时用 `app.url_for` 并设置 `SERVER_NAME`。

## 请求上下文

`request.ctx` 是这个请求自己的 `types.SimpleNamespace`，在中间件与 handler 之间传数据（如认证后的用户）；oldman-server 不在上面放任何东西。所有请求共享的对象放在 `app.ctx`，见[应用与配置](application.md)。

在 handler 之外（工具函数、日志）要拿当前请求，用 `Request.get_current()`。它只在处理这个请求的 Task 里（以及从中派生、复制了 contextvars 的 Task 里）有效，其他地方调用抛 `ServerError("No current request")`。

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

同一条 keep-alive 连接上的请求共享 `request.conn_info.ctx`（也是 `SimpleNamespace`），连接关闭时随之丢弃。代理会把多个用户的请求放到同一条上游连接上，所以不要在这里放属于某个用户的数据。

```python
from oldman_server import OldmanServer, Request, text

app = OldmanServer("example")

@app.get("/count")
async def count(request: Request):
    ctx = request.conn_info.ctx
    ctx.requests = getattr(ctx, "requests", 0) + 1
    return text(str(ctx.requests))
```

同一条连接上连续请求三次，依次得到 `1`、`2`、`3`。

### 自定义请求类

创建应用时可以传 `request_class=` 换成 `Request` 的子类，例如覆写静态方法 `make_context()`，让 `request.ctx` 是带类型标注的对象。只覆写 `make_context()`、`generate_id()`，或只加 `Request` 没有的名字时，原生主机仍走快速路径；覆写别的就会离开它（启动时在 `oldman_server.server` 记一条 INFO 说明原因），每个请求多花数微秒。Oldman 项目的 `request.ctx` 由框架提供，不能覆写 `make_context()`，见[读到才算](../developers/web.md#读到才算requestctx-上的值)。只是要在请求上放数据时，用 `request.ctx` 加请求中间件；要改写路径时用 `@app.rewrite_path`，两者都保留快速路径。快速路径见[原生主机](native-host.md)。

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
