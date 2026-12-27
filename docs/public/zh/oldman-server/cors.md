# 跨域（CORS）

浏览器里的页面向另一个来源（协议、主机、端口任一不同）发请求时，要服务器在响应头里允许它。oldman-server 在启动时汇总所有 CORS 策略：应用的设置是默认策略，路由、静态文件、固定响应、蓝图、蓝图组可以用 `cors=` 设自己的。路由表定下之后，所有策略合成一张表交给服务器，服务器写出每个响应时按请求的 `Origin` 附加头，不经过中间件，也不在每个请求上运行 Python。

## 默认策略：设置

```python
from oldman_server import OldmanServer
from oldman_server.exceptions import Unauthorized
from oldman_server.response import json

app = OldmanServer("api")
app.config.CORS_ORIGINS = "https://app.example, https://*.example.org"

@app.get("/items")
async def items(request):
    return json([1, 2])

@app.get("/me")
async def me(request):
    raise Unauthorized("Sign in first.")
```

- 带 `Origin: https://app.example` 请求 `/items`，响应带 `Access-Control-Allow-Origin: https://app.example` 与 `Vary: Origin`；`https://*.example.org` 允许 example.org 的任意子域（不含 example.org 本身）。
- 来源不在允许之列时没有 `Access-Control-Allow-Origin`，浏览器拒绝页面读取响应。
- 错误响应同样带：上例 `/me` 的 401、不存在的路径的 404，跨域的页面都读得到错误内容。固定响应、原生缓存命中、过载时服务器自己回的 503 也一样。
- 按来源回显的策略在每个响应上都加 `Vary: Origin`（请求没带 `Origin` 也加），共享缓存因此按来源分开保存；原生缓存存的是不带 CORS 头的响应，命中时才按这次请求的 `Origin` 附加，所以它照常缓存。

| 设置 | 默认 | 含义 |
|---|---|---|
| `CORS_ORIGINS` | 不设（关闭） | `"*"`，或允许的来源（列表，或逗号分隔的字符串） |
| `CORS_ALLOW_CREDENTIALS` | `False` | 发 `Access-Control-Allow-Credentials: true`，允许带 Cookie 的跨域请求 |
| `CORS_ALLOW_METHODS` | `GET, HEAD, POST, PUT, PATCH, DELETE` | 预检回答的 `Access-Control-Allow-Methods` |
| `CORS_ALLOW_HEADERS` | 不设 | 预检回答的 `Access-Control-Allow-Headers`；不设时回显请求的 `Access-Control-Request-Headers` |
| `CORS_EXPOSE_HEADERS` | 不设 | `Access-Control-Expose-Headers`：页面能读到的响应头 |
| `CORS_MAX_AGE` | `600` | 预检回答的 `Access-Control-Max-Age`（秒），浏览器在这段时间内不再预检；`0` 不发 |

设置可以写成环境变量，如 `OLDMAN_SERVER_CORS_ORIGINS=https://app.example`（见[应用与配置](application.md)）。`"*"` 在每个响应上都发 `Access-Control-Allow-Origin: *`，不加 `Vary`。这些设置在启动时读一次，服务运行之后再改不起作用。

开启之后每秒能处理的请求约少 2–5%（测的是很小的 JSON，每个请求都带 `Origin`）。前面有反向代理时，也可以由它附加这些头，这里就不必开启；两边都附加会让响应带上重复的头，浏览器会拒绝。

### 带凭据的请求

`CORS_ALLOW_CREDENTIALS = True` 时，任何 CORS 头都不发 `*`：浏览器的预检从不带凭据，预检回答里的 `*` 会被随后带 Cookie 的请求当成字面值，请求就被挡下。所以：

- 来源要写出来，`CORS_ORIGINS = "*"` 在应用启动时报 `ValueError`；
- `CORS_EXPOSE_HEADERS`、`CORS_ALLOW_METHODS` 写成 `*` 同样在启动时报错；
- `CORS_ALLOW_HEADERS` 不设或写成 `*` 时，预检回答回显请求要用的头，如 `Access-Control-Request-Headers: x-csrf-token` 得到 `Access-Control-Allow-Headers: x-csrf-token`。

## 路由上的策略：cors=

```python
from oldman_server import CORS, Blueprint, OldmanServer
from oldman_server.response import json, text

app = OldmanServer("shop")
app.config.CORS_ORIGINS = "https://shop.example"

@app.get("/products")
async def products(request):
    return json(["pen"])

@app.post("/cart", cors=CORS(credentials=True))
async def cart(request):
    return json({"added": True})

@app.get("/internal", cors=False)
async def internal(request):
    return text("not for other origins")

partner = Blueprint("partner", url_prefix="/partner", cors=CORS("https://partner.example"))

@partner.get("/feed")
async def feed(request):
    return json([])

app.blueprint(partner)
```

- 不写 `cors=` 就继承：路由 > 注册蓝图时的参数（`app.blueprint(bp, cors=...)`）> 蓝图 > 蓝图组（`Blueprint.group(..., cors=...)`）> 应用的设置。
- `cors=False`：这个路由不做 CORS，响应不带任何 CORS 头。自己写 CORS 头的路由用它。
- `cors=CORS(...)`（`from oldman_server import CORS`）：没给的字段取应用设置的值。上例 `/cart` 沿用 `CORS_ORIGINS` 的来源、另外允许凭据；`/partner/feed` 只允许 `https://partner.example`。字段是 `origins`、`credentials`、`methods`、`headers`、`expose`、`max_age`。
- `app.static(..., cors=...)` 与 `app.add_fixed_response(..., cors=...)` 同样接受。WebSocket 路由不接受 `cors=`（浏览器对 WebSocket 不做 CORS；要限制来源，在 handler 里检查 `Origin`）。
- `cors=` 写成别的值抛 `TypeError`；`CORS(...)` 没有来源、应用也没设 `CORS_ORIGINS` 时，应用启动时报 `ValueError`。

## 预检

浏览器对非简单请求（如带 JSON 的 `POST`、带自定义头的请求）先发一个预检：`OPTIONS`，带 `Origin` 与 `Access-Control-Request-Method`。来自允许来源的预检在路由之前回答 204，不运行中间件与 handler，回答带 `Access-Control-Allow-Methods`、`Access-Control-Allow-Headers` 与 `Access-Control-Max-Age`。

- 只有默认策略时，对任何路径都这样回答，由原生主机直接写出，不进 Python。
- 有路由级策略时，按 `Access-Control-Request-Method` 会到达的路由取策略回答；找不到路由时按普通请求处理。
- 来源不允许，或路由设了 `cors=False` 时，预检按普通的 `OPTIONS` 请求处理（中间件、路由照常），上层框架的自动 OPTIONS 照旧回答。

