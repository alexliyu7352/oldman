# 蓝图、类视图与装饰器

应用变大以后，路由按功能分组放进蓝图，同一路径的多个方法写成类视图，各处共用的检查写成装饰器。路由本身的写法（路径参数、名字、`url_for`、静态文件）见[路由与静态文件](routing.md)。

## 蓝图

蓝图（`Blueprint`）有和应用一样的路由装饰器，注册到应用时才把它的路由加进应用。

```python
from oldman_server import Blueprint, OldmanServer, json

orders = Blueprint("orders", url_prefix="/orders")

@orders.get("/")
async def list_orders(request):
    return json({"orders": []})

@orders.get("/<order_id:int>")
async def show(request, order_id):
    return json({"id": order_id, "url": request.app.url_for("orders.show", order_id=order_id)})

app = OldmanServer("shop")
app.blueprint(orders)
```

`GET /orders/7` 得到 `{"id": 7, "url": "/orders/7"}`。

- `Blueprint(name, url_prefix=None, host=None, version=None, strict_slashes=None, version_prefix="/v")`：`url_prefix` 加在它所有路由的路径前，`host`、`version`、`strict_slashes` 是它所有路由的默认值，路由上自己写的优先。
- 蓝图上有 `route()`、`get()` 等方法装饰器、`add_route()`、`websocket()` 与 `add_websocket_route()`、`static()`、`on_request()` / `on_response()` / `middleware()`、`exception()`、`before_server_start()` 等监听器装饰器与 `listener()`、`signal()`。
- 蓝图里的路由名是 `应用名.蓝图名.函数名`，`url_for()` 写 `蓝图名.函数名`。
- 同一个应用里蓝图名不能重复：再注册另一个同名的蓝图时抛 `OldmanServerException`（同一个蓝图对象重复注册不报错）。
- `app.blueprint(bp, url_prefix=..., version=..., strict_slashes=..., version_prefix=..., name_prefix=...)` 在注册时覆盖蓝图上的这些值。
- 注册之后再加入的路由、中间件、异常处理器、监听器与信号，与注册之前定义的一样：按每一次注册的参数加入应用，蓝图（及其所在组）的中间件与异常处理器同样作用于它们。应用开始服务之后再往已注册的蓝图里加入任何东西，抛 `OldmanServerException`。

## 蓝图的中间件、异常处理与监听器

蓝图上注册的中间件只作用于这个蓝图的路由，异常处理器只处理这个蓝图的路由里抛出的异常，监听器与应用的监听器一起执行。

```python
from oldman_server import Blueprint, NotFound, OldmanServer, text

admin = Blueprint("admin", url_prefix="/admin")

@admin.on_request
async def require_token(request):
    if request.headers.get("x-admin-token") != "secret":
        return text("forbidden", status=403)

@admin.on_response
async def no_store(request, response):
    response.headers["cache-control"] = "no-store"

@admin.exception(NotFound)
async def admin_not_found(request, exception):
    return text("no such admin object", status=404)

@admin.get("/users/<user_id:int>")
async def user(request, user_id):
    if user_id != 1:
        raise NotFound("unknown user")
    return text("user 1")

@admin.before_server_start
async def prepare(app):
    app.ctx.admin_ready = True

app = OldmanServer("backoffice")
app.blueprint(admin)

@app.get("/")
async def home(request):
    return text("home")
```

- `GET /admin/users/1` 不带 `x-admin-token` 时得到 403 `forbidden`，handler 不执行；带上之后得到 `user 1`，响应带 `cache-control: no-store`。`GET /` 不经过这两个中间件。
- `GET /admin/users/2` 由 handler 抛出 `NotFound`，交给蓝图的处理器，得到 `no such admin object`。`GET /admin/nothing` 没有匹配到任何路由，不属于这个蓝图，由应用的错误处理器回默认的 404。
- 监听器只接收应用一个参数。中间件、异常处理与监听器的完整说明见[中间件、监听器、信号与后台任务](middleware-and-listeners.md)与[异常、错误处理与日志](errors-and-logging.md)。

这些方法接受任何可以调用的东西：函数、对象的方法（`admin.on_request(limits.check)`）、`functools.partial`、有 `__call__` 的对象。装饰器可以叠加使用：路由、监听器、异常处理的装饰器返回函数本身；`middleware`、`on_request`、`on_response` 返回的是 `Middleware` 对象，可以再叠加、也可以照常调用，但它没有函数名，再拿去登记路由时要写 `name=`。同一个监听器注册两次就执行两次。

## 蓝图组

`Blueprint.group()` 把几个蓝图（或别的组）放在一起，组的 `url_prefix` 加在组内各蓝图的前缀之前，组可以嵌套。组上的中间件与异常处理器作用于组内所有蓝图的路由。

```python
from oldman_server import Blueprint, OldmanServer, text

authors = Blueprint("authors", url_prefix="/authors")
articles = Blueprint("articles", url_prefix="/articles")
info = Blueprint("info", url_prefix="/info")

@authors.get("/")
async def list_authors(request):
    return text(f"authors api={request.ctx.api}")

@articles.get("/")
async def list_articles(request):
    return text(f"articles api={request.ctx.api}")

@info.get("/")
async def show_info(request):
    return text(f"info api={request.ctx.api}")

content = Blueprint.group(authors, articles, url_prefix="/content")
api = Blueprint.group(content, info, url_prefix="/api")

@api.on_request
async def mark_api(request):
    request.ctx.api = True

app = OldmanServer("cms")
app.blueprint(api)
```

得到 `/api/content/authors/`、`/api/content/articles/` 与 `/api/info/` 三个路径，三者都经过 `mark_api`。路由名仍是 `cms.authors.list_authors` 这样的形式，组不改变名字。

`Blueprint.group(*blueprints, url_prefix=None, version=None, strict_slashes=None, version_prefix="/v", name_prefix="")` 的 `version`、`strict_slashes`、`version_prefix` 是组内蓝图的默认值，蓝图或路由上自己写的优先。

### 同一个蓝图放进多个组

同一个蓝图可以放进几个组，各注册一次。这时它的路由会重名，要给每个组一个 `name_prefix`，路由名变成 `应用名.前缀_蓝图名.函数名`：

```python
from oldman_server import Blueprint, OldmanServer, text

health = Blueprint("health", url_prefix="/health")

@health.get("/", name="check")
async def check(request):
    return text(request.route.name)

public = Blueprint.group(health, url_prefix="/public", name_prefix="public")
staff = Blueprint.group(health, url_prefix="/staff", name_prefix="staff")

app = OldmanServer("ops")
app.blueprint(public)
app.blueprint(staff)
```

`GET /public/health` 得到 `ops.public_health.check`，`GET /staff/health` 得到 `ops.staff_health.check`；`app.url_for("public_health.check")` 是 `/public/health`。

## 版本

版本可以写在路由、蓝图、蓝图组上，越具体的越优先（路由 > 蓝图 > 蓝图组）；`version_prefix` 同样如此。最终的路径是“版本前缀 + 版本 + 组与蓝图的前缀 + 路由路径”。

```python
from oldman_server import Blueprint, OldmanServer, json

users_v1 = Blueprint("users_v1", url_prefix="/users", version=1)
users_v2 = Blueprint("users_v2", url_prefix="/users")

@users_v1.get("/me")
async def me_v1(request):
    return json({"version": 1})

@users_v2.get("/me")
async def me_v2(request):
    return json({"version": 2})

@users_v2.get("/legacy", version=1)
async def legacy(request):
    return json({"version": "1 (route)"})

api = Blueprint.group(users_v1, users_v2, url_prefix="/api", version=2, version_prefix="/rest/v")

app = OldmanServer("versioned")
app.blueprint(api)
```

得到的路径：`users_v1` 用自己的版本，是 `/rest/v1/api/users/me`；`users_v2` 用组的版本，是 `/rest/v2/api/users/me`；`legacy` 用路由上的版本，是 `/rest/v1/api/users/legacy`。

## 复制蓝图

`bp.copy(name, ...)` 得到一个带着全部路由、中间件与监听器的新蓝图，可以同时改掉 `url_prefix`、`version`、`version_prefix`、`strict_slashes`：

```python
from oldman_server import Blueprint, OldmanServer, text

v1 = Blueprint("v1", url_prefix="/items", version=1)

@v1.get("/")
async def items(request):
    return text(request.route.name)

v2 = v1.copy("v2", version=2)

app = OldmanServer("copies")
app.blueprint(v1)
app.blueprint(v2)
```

`GET /v1/items` 得到 `copies.v1.items`，`GET /v2/items` 得到 `copies.v2.items`。

- 原蓝图已经注册到应用时，复制出的蓝图也自动注册到这些应用（`with_registration=False` 不注册）；这时原蓝图如果有静态路由，复制会抛 `OldmanServerException`。
- 新蓝图的 `ctx` 是空的，`with_ctx=True` 才复制原来的。

处理函数、中间件或监听器是某个对象的方法时，这个对象会一起复制，副本用的是自己的那一份，之后修改原来的对象不影响副本。对象不能复制时（例如持有锁）抛出 `TypeError`。需要共用同一个对象时，写成引用它的普通函数。

## 静态文件

蓝图上的 `bp.static()` 与 `app.static()` 参数相同，路径加上蓝图的前缀；生成 URL 时名字写 `蓝图名.静态名`：

```python
from pathlib import Path

from oldman_server import Blueprint, OldmanServer

BASE = Path(__file__).resolve().parent

docs = Blueprint("docs", url_prefix="/docs")
docs.static("/files", BASE / "manuals", name="manuals")

app = OldmanServer("library")
app.blueprint(docs)
```

```python
assert app.url_for("static", name="docs.manuals", filename="guide.pdf") == "/docs/files/guide.pdf"
```

## 类视图

同一路径的几个方法可以写成 `HTTPMethodView` 的子类，每个方法一个同名（小写）的方法：

```python
from oldman_server import Forbidden, OldmanServer, json, text
from oldman_server.views import HTTPMethodView

class ItemView(HTTPMethodView):
    def before_dispatch(self, request, item_id):
        if request.headers.get("x-token") != "secret":
            return text("sign in first", status=401)
        if item_id == 0:
            raise Forbidden("item 0 is locked")
        return None

    async def get(self, request, item_id):
        return json({"id": item_id})

    async def put(self, request, item_id):
        return json({"updated": item_id})

app = OldmanServer("inventory")
app.add_route(ItemView.as_view(), "/items/<item_id:int>")
```

- `add_route()` 只注册类里定义了的方法，这里是 GET 与 PUT；其他方法回 405。HEAD 请求由 `get()` 回答（不送响应体），OPTIONS 请求得到 204 与 `Allow`，见[路由](routing.md#注册路由)；类里定义了 `head()` 时用它。
- 路径参数按名字传给方法，与函数 handler 相同。
- 路由名默认是类名：`app.url_for("ItemView", item_id=3)` 是 `/items/3`。
- 每个请求新建一个视图实例。
- 方法要边收边处理请求体时，给它加上 `@stream`（`from oldman_server.views import stream`），用法同路由的 `stream=True`（见[请求](request.md)）；只对加了它的方法有效，其他方法照常先收完请求体。

### before_dispatch

覆写 `before_dispatch(request, *args, **kwargs)` 后，它在方法之前以同样的参数执行，适合放这个视图所有方法共用的检查（登录、权限）：

- 返回一个响应，就直接用它回答，方法不执行；返回 None 才进入方法。上例中不带 `x-token` 的请求得到 401 `sign in first`。
- 抛出的异常交给错误处理器：`GET /items/0` 得到 403。
- 可以是普通函数，也可以是 `async def`。
- 不覆写时没有额外开销。

### 构造参数与 attach

`as_view()` 的参数原样传给类的 `__init__`。同一个类可以注册在几个路径上，这时要给各个路由不同的名字。类定义时写 `attach=` 与 `uri=` 就直接注册到应用或蓝图（等同于之后调用 `Greeting.attach(app, uri)`）：

```python
from oldman_server import OldmanServer, text
from oldman_server.views import HTTPMethodView

app = OldmanServer("greetings")

class Greeting(HTTPMethodView):
    def __init__(self, greeting):
        self.greeting = greeting

    async def get(self, request, name):
        return text(f"{self.greeting}, {name}")

app.add_route(Greeting.as_view("Hello"), "/hello/<name>", name="hello")
app.add_route(Greeting.as_view("Hi"), "/hi/<name>", name="hi")

class Status(HTTPMethodView, attach=app, uri="/status"):
    async def get(self, request):
        return text("ok")
```

`GET /hello/Ann` 得到 `Hello, Ann`，`GET /hi/Ann` 得到 `Hi, Ann`，`GET /status` 得到 `ok`。`attach` 与类定义时的参数还可以写 `methods`、`host`、`strict_slashes`、`version`、`name`、`stream`、`version_prefix`。

## 装饰器

各个路由共用的检查可以写成装饰器，加在路由装饰器之下：

```python
from functools import wraps
from inspect import isawaitable

from oldman_server import OldmanServer, json

def require_role(role):
    def decorator(handler):
        @wraps(handler)
        async def wrapper(request, *args, **kwargs):
            if request.headers.get("x-role") != role:
                return json({"error": "forbidden"}, status=403)
            response = handler(request, *args, **kwargs)
            if isawaitable(response):
                response = await response
            return response

        return wrapper

    return decorator

app = OldmanServer("roles")

@app.get("/reports")
@require_role("auditor")
async def reports(request):
    return json({"reports": []})

@app.get("/audits/<audit_id:int>")
@require_role("auditor")
async def audit(request, audit_id):
    return json({"audit": audit_id})
```

- 路由装饰器要写在最上面：它注册的是它拿到的那个函数，写在下面的装饰器才会生效。
- 用 `functools.wraps`：路由的默认名字取自函数名，不用它时两个路由的名字都是 `wrapper`，应用启动时报名字重复。
- 用 `isawaitable` 判断，装饰器就既能包协程也能包普通函数。

类视图上，`decorators` 列表里的装饰器包住整个视图（在 `before_dispatch` 之前执行），列表里靠前的先包上，所以最后一个在最外层。只给某个方法加装饰器时，方法的第一个参数是 `self`，上面这种按 `(request, ...)` 写的装饰器要配合 `@staticmethod`：

```python
from oldman_server.views import HTTPMethodView

class AuditView(HTTPMethodView):
    decorators = [require_role("auditor")]

    async def get(self, request):
        return json({"audit": "ok"})

class ReportView(HTTPMethodView):
    @staticmethod
    @require_role("auditor")
    async def get(request):
        return json({"reports": []})

    async def post(self, request):
        return json({"created": True}, status=201)

app.add_route(AuditView.as_view(), "/audit")
app.add_route(ReportView.as_view(), "/report-view")
```

`GET /audit` 与 `GET /report-view` 不带 `x-role: auditor` 时都得到 403，`POST /report-view` 不检查，得到 201。
