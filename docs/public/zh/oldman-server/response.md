# 响应

handler 返回一个响应对象（`HTTPResponse` 或它的子类），oldman-server 据此写出状态行、响应头与响应体；要边生成边发送时，用 `request.respond()` 拿到响应后直接发送，见下文[流式响应](#流式响应)。请求中间件返回响应时，handler 不再运行；响应中间件可以修改或替换 handler 的响应，见[中间件与监听器](middleware-and-listeners.md)。请求对象见[请求](request.md)。

## 辅助函数

常用的响应都有辅助函数，可以从 `oldman_server` 导入（`file_stream` 只在 `oldman_server.response` 里）：

| 函数 | 默认状态 | 默认 Content-Type | 用途 |
|---|---|---|---|
| `text(body)` | 200 | `text/plain; charset=utf-8` | 纯文本，`body` 必须是 str，否则抛 `TypeError` |
| `html(body)` | 200 | `text/html; charset=utf-8` | HTML，`body` 是 str、bytes，或有 `__html__()` / `_repr_html_()` 的对象 |
| `json(body)` | 200 | `application/json` | 用 orjson 编码的 JSON，见下文 |
| `raw(body)` | 200 | `application/octet-stream` | 原样发送的 bytes |
| `redirect(to)` | 302 | `text/html; charset=utf-8` | 重定向，`Location` 是 `to`（相对路径或完整 URL，不能写在 URL 里的字符转义成 `%xx`，空格是 `%20`） |
| `empty()` | 204 | 无 | 空响应 |
| `await file(path)` | 200 | 按扩展名猜测 | 文件，见下文 |
| `await file_stream(path)` | 200 | 按扩展名猜测 | 分块发送的文件，见下文 |

`text`、`json`、`raw`、`redirect` 用 `content_type=` 换掉默认的 Content-Type，`file`、`file_stream` 用 `mime_type=`；都接受 `status=` 与 `headers=`。`headers=` 可以是任何 Mapping（字典、只读的 `MappingProxyType`、multidict，多值保留），响应复制一份，之后改响应头不影响传入的对象，同一个字典可以给多个响应重复使用。

```python
from oldman_server import OldmanServer, Request, empty, html, json, raw, redirect, text

app = OldmanServer("example")

@app.get("/hello")
async def hello(request: Request):
    return text("你好")

@app.get("/page")
async def page(request: Request):
    return html("<h1>你好</h1>")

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

也可以直接构造 `HTTPResponse(body, status, headers, content_type)`（`from oldman_server import HTTPResponse`），`body` 是 str 或 bytes。

## 状态码与响应头

`status=` 给出状态码，`headers=` 给出额外的响应头；构造之后可以改 `response.status` 与 `response.headers`（与请求头一样不分大小写）。`Content-Length`、`Content-Type`、`Connection` 与 `Transfer-Encoding` 由 oldman-server 按响应自动写出，一般不必自己设置。`content_type=None` 的响应不发送 `Content-Type`。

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

在原生主机上，一个响应最多 128 个响应头字段、合计约 8 KiB（不算 `Content-Length`），超出时交给错误处理器（500），送出它的响应。放在 nginx 之后时，nginx 默认的 `proxy_buffer_size` 也只容纳 4 或 8 KiB 的上游响应头。

## JSON

`json()` 默认用 orjson 编码：

- 输出为紧凑的 UTF-8，非 ASCII 字符原样输出（不转成 `\uXXXX`）。
- `datetime`、`UUID`、dataclass、enum 可以直接编码；不是 str 的字典键转成字符串。
- 超过 64 位的整数会抛 `TypeError`；`NaN`、`Infinity` 输出为 `null`。
- `Decimal`（数据库驱动的 DECIMAL 列）编码成 JSON 数字（经 `float`，精度与 double 相同）；要保留精确的十进制值，用 `default=str` 编码成字符串。
- 不认识的对象不会调用它的 `__json__()` 或 `toDict()`；它们与含孤立代理项的字符串会抛 `TypeError`。handler 里抛出的这些异常由错误处理器回 500。

`json()` 多出的关键字参数交给 orjson：`default=` 是编码器不认识对象时调用的函数（如 `default=str`；给了 `default=` 就不再按上面的规则处理 `Decimal`），`option=` 是 orjson 的选项（如 `orjson.OPT_SORT_KEYS`）。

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

`/order` 得到 `{"id":"00000000-0000-0000-0000-000000000001","created":"2026-01-01T00:00:00+00:00"}`，`/price` 得到 `{"currency":"CNY","total":"9.90"}`。

要换编码器，给 `json()` 传 `dumps=`（其余关键字参数交给它），或者创建应用时传 `OldmanServer(..., dumps=...)`。后者设在响应类上，对同一进程里的所有应用生效。`oldman_server.response.json_dumps` 是默认的编码函数，返回 bytes。

```python
import json as stdlib_json

from oldman_server import OldmanServer, Request, json

app = OldmanServer("example")

@app.get("/pretty")
async def pretty(request: Request):
    return json({"a": 1}, dumps=stdlib_json.dumps, indent=2)
```

`json()` 返回 `JSONResponse`。它记着编码前的对象（`raw_body`），在中间件里可以用 `set_body(obj)`（其余关键字参数传给编码函数，如 orjson 的 `option=`）或给 `raw_body` 赋值换掉它，或按根对象的类型用 `update()`（对象）、`append()`、`extend()`（数组）与 `pop()` 修改，响应体随之重新编码。不要直接修改 `raw_body` 里的对象：那样响应体不会更新。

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

`/status` 得到 `{"status":"ok","version":"1.0"}`。

## 文件

`await file(path)` 回应一个文件：

- Content-Type 按扩展名猜测（文本类型加 `charset=utf-8`，猜不出时为 `text/plain; charset=utf-8`），也可以用 `mime_type=` 指定。
- 默认带 `Last-Modified`（文件的修改时间）与 `Cache-Control: no-cache`；`max_age=` 改为 `public, max-age=…` 并加 `Expires`，`no_store=True` 改为 `no-store`。
- `filename=` 加上 `Content-Disposition: attachment`，浏览器按下载处理。
- 传 `request_headers=request.headers` 时，请求的 `If-Modified-Since` 不早于文件的修改时间就回 304、不发送内容。
- 文件打不开（不存在、没有权限）时在 handler 里抛出 `FileNotFoundError` 等 `OSError`，不处理就由错误处理器回 500。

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
        return json({"error": "报表还没有生成"}, status=404)
```

在原生主机上，文件的 stat 与读取由原生主机的文件线程完成（在 shard 可用的 CPU 上，读盘时不阻塞 shard）。128 KiB 以上的文件，内容不读进 Python：handler 里只打开文件（打不开时照样在 handler 里抛出），送出响应时由原生主机从文件读出、直接写入连接。这时响应中间件看到的 `response.body` 是 `None`；中间件设了别的 body，就送出那个 body。`Content-Length` 是打开时的文件大小，之后文件变短的话，连接在已送出的数据之后关闭。这种响应不受 `NATIVE_MAX_RESPONSE_SIZE` 限制。更小的文件读进 `response.body`，这样更省。

`await file_stream(path)`（`from oldman_server.response import file_stream`）分块发送文件，不带 `Content-Length`、用 chunked 编码，适合大文件或要给客户端尽早开始接收的场合；`chunk_size=` 是每块的字节数（默认 4096），`mime_type=`、`filename=`、`headers=` 同 `file()`，Content-Type 的规则也同 `file()`。在原生主机上文件由文件线程读出、shard 直接写入连接，分块大小不变。它返回的是 `ResponseStream`（`from oldman_server.response import ResponseStream`）：响应中间件可以改它的状态与响应头；它的 `body` 是 None（内容在送出时才从文件读出），`processed_headers` 是它将要送出的响应头。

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

`file()` 与 `file_stream()` 不处理请求的 `Range` 头；目录里的静态文件用 `app.static()`，它处理 Range、`If-Modified-Since` 与索引文件，见[路由](routing.md)。

## 流式响应

`response = await request.respond(status=200, headers=None, content_type=None)` 立即建立响应，之后每次 `await response.send(data)`（str 或 bytes）发出一块，`await response.eof()` 结束响应；不调用 `eof()` 时，handler 返回后响应自动结束。这样的 handler 不返回响应（返回 `None`）。也可以写成 `async with await request.respond(...) as send:`，离开 `async with` 时结束响应。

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

几点规则：

- 每个请求只能 `respond()` 一次，第二次抛 `ServerError`。
- 响应中间件在 `respond()` 时运行，它们可以修改状态与响应头，之后才发出第一块；中间件抛出的异常在 `respond()` 处抛出，handler 不拦截时交给错误处理器。拦截之后 handler 可以改回别的响应（它不再经过响应中间件）。
- 响应体用 chunked 编码；在 `headers=` 里给出 `Content-Length` 时按这个长度发送，不再分块。
- `RESPONSE_TIMEOUT` 只管到响应开始（第一次发送）为止，流式响应开始之后不再受它约束；请求方不接收时，一次写出等待超过 `KEEP_ALIVE_TIMEOUT` + `GRACEFUL_TCP_CLOSE_TIMEOUT` 就断开连接，handler 被取消。两种服务器相同。
- `eof()` 之后再 `send()` 数据会抛 `ServerError`。

### 中止响应

已经发出一部分数据、后面的内容却生成不了时（例如上游断了），调用 `response.abort()`：连接在已发出的数据之后关闭、响应不完成（没有结束块，或少于 Content-Length），客户端因此知道内容不完整。之后再 `send()` 会抛出，handler 在下一次 await 被取消（与客户端断开时相同）。还没发出任何数据时 `abort()` 抛 `ServerError`，这时应抛异常或返回错误响应；响应已结束时它什么都不做。

```python
from oldman_server import OldmanServer, Request

app = OldmanServer("example")

async def upstream_chunks():
    yield b"part 1\n"
    raise ConnectionError("上游断开")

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

客户端收到 `part 1` 之后连接被关闭，chunked 响应没有结束块，HTTP 客户端会报告响应不完整。

## Cookie

`response.add_cookie(key, value, ...)` 加一个 `Set-Cookie`，参数都是关键字参数：

| 参数 | 默认 | 含义 |
|---|---|---|
| `path` | `"/"` | 适用的路径 |
| `domain` | `None` | 适用的域名 |
| `secure` | `True` | 只经 HTTPS 发送（浏览器对 `localhost` 的 HTTP 也照常发送） |
| `httponly` | `False` | 不让页面脚本读取 |
| `samesite` | `"Lax"` | `"Lax"`、`"Strict"` 或 `"None"`，`None` 表示不写这一项 |
| `max_age` / `expires` | `None` | 存活秒数 / 过期时间（`datetime`，带时区的换算成 UTC，不带时区的当作 UTC），都不给时是会话 Cookie |
| `partitioned` | `False` | 分区 Cookie，要同时设 `host_prefix=True` |
| `host_prefix` / `secure_prefix` | `False` | 给名字加上 `__Host-` / `__Secure-` 前缀；`__Host-` 要求 `path="/"`、不给 `domain`、`secure=True` |
| `comment` | `None` | 注释 |

`response.delete_cookie(key, path="/", domain=None, secure=True, samesite=None, host_prefix=False, secure_prefix=False)` 写一个 `Max-Age=0` 的同名 Cookie 让浏览器删除它；这些参数要与设置时相同，否则可能删不掉：页面走 HTTP（`localhost` 除外）时，浏览器不接受带 `Secure` 的删除；跨站请求（页面跳转除外）的响应里，不接受没带 `SameSite=None` 的删除。带 `Partitioned` 的 Cookie 用 `add_cookie()` 删除，加上 `max_age=0`、`partitioned=True`。前缀的要求不满足时，`add_cookie` 抛 `ServerError`。读 Cookie 见[请求](request.md#cookie)。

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

`/login` 的响应头是 `Set-Cookie: session=abc123; Path=/; Max-Age=3600; SameSite=Lax; Secure; HttpOnly`，`/logout` 的是 `Set-Cookie: session=""; Path=/; Max-Age=0; Secure`。
