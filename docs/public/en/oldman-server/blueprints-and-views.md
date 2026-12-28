# Blueprints, class-based views, and decorators

As an application grows, you group its routes by feature into blueprints, write the several methods of one path as a class-based view, and write checks shared by many places as decorators. How routes themselves are written (path parameters, names, `url_for`, static files) is described in [routing and static files](routing.md).

## Blueprints

A blueprint (`Blueprint`) has the same route decorators as the application. Its routes are added to the application only when the blueprint is registered on it.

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

`GET /orders/7` returns `{"id": 7, "url": "/orders/7"}`.

- `Blueprint(name, url_prefix=None, host=None, version=None, strict_slashes=None, version_prefix="/v")`: `url_prefix` is put in front of the path of all its routes. `host`, `version`, and `strict_slashes` are the defaults for all its routes, and what is written on a route itself takes precedence.
- A blueprint has the method decorators such as `route()` and `get()`, `add_route()`, `websocket()` and `add_websocket_route()`, `static()`, `on_request()` / `on_response()` / `middleware()`, `exception()`, listener decorators such as `before_server_start()` and `listener()`, and `signal()`.
- The name of a route in a blueprint is `<app>.<blueprint>.<function>`, and in `url_for()` you write `<blueprint>.<function>`.
- Blueprint names must be unique within one application: registering another blueprint with the same name raises `OldmanServerException` (registering the same blueprint object again is not an error).
- `app.blueprint(bp, url_prefix=..., version=..., strict_slashes=..., version_prefix=..., name_prefix=...)` overrides these values of the blueprint at registration.
- Routes, middleware, exception handlers, listeners, and signals added after registration behave like those defined before it: they are added to the application with the arguments of each registration, and the middleware and exception handlers of the blueprint (and of its group) apply to them too. Once the application has started serving, adding anything to a registered blueprint raises `OldmanServerException`.

## Blueprint middleware, exception handlers, and listeners

Middleware registered on a blueprint applies only to the routes of that blueprint, and its exception handlers handle only exceptions raised in the routes of that blueprint. Its listeners run together with the listeners of the application.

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

- `GET /admin/users/1` without `x-admin-token` gets 403 `forbidden`, and the handler does not run. With the header it returns `user 1`, and the response carries `cache-control: no-store`. `GET /` does not go through these two middleware functions.
- For `GET /admin/users/2`, the handler raises `NotFound`, which goes to the handler of the blueprint and returns `no such admin object`. `GET /admin/nothing` matches no route, so it does not belong to this blueprint, and the error handler of the application answers with the default 404.
- A listener receives only one argument, the application. For the full description of middleware, exception handling, and listeners, see [middleware, listeners, signals, and background tasks](middleware-and-listeners.md) and [exceptions, error handling, and logging](errors-and-logging.md).

These methods accept anything that can be called: a function, a method of an object (`admin.on_request(limits.check)`), a `functools.partial`, or an object with `__call__`. Decorators can be stacked: those for routes, listeners, and exception handlers return the function itself; `middleware`, `on_request`, and `on_response` return a `Middleware` object, which can be stacked and called as usual, but has no function name, so registering it as a route as well needs `name=`. A listener that is registered twice runs twice.

## Blueprint groups

`Blueprint.group()` puts several blueprints (or other groups) together. The `url_prefix` of the group goes in front of the prefix of each blueprint in the group, and groups can be nested. Middleware and exception handlers on a group apply to the routes of all blueprints in the group.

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

This gives the three paths `/api/content/authors/`, `/api/content/articles/`, and `/api/info/`, and all three go through `mark_api`. The route names still have the form `cms.authors.list_authors`; a group does not change names.

The `version`, `strict_slashes`, and `version_prefix` of `Blueprint.group(*blueprints, url_prefix=None, version=None, strict_slashes=None, version_prefix="/v", name_prefix="")` are the defaults for the blueprints in the group, and what is written on a blueprint or a route itself takes precedence.

### One blueprint in several groups

One blueprint can be put in several groups and registered once in each. Its route names would then collide, so give each group a `name_prefix`. The route name becomes `<app>.<prefix>_<blueprint>.<function>`:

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

`GET /public/health` returns `ops.public_health.check`, and `GET /staff/health` returns `ops.staff_health.check`. `app.url_for("public_health.check")` is `/public/health`.

## Versions

A version can be written on a route, a blueprint, or a blueprint group, and the more specific one takes precedence (route > blueprint > blueprint group). The same applies to `version_prefix`. The final path is "version prefix + version + the prefixes of the group and the blueprint + the path of the route".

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

The resulting paths are as follows. `users_v1` uses its own version and is `/rest/v1/api/users/me`. `users_v2` uses the version of the group and is `/rest/v2/api/users/me`. `legacy` uses the version on the route and is `/rest/v1/api/users/legacy`.

## Copying a blueprint

`bp.copy(name, ...)` produces a new blueprint with all the routes, middleware, and listeners, and it can change `url_prefix`, `version`, `version_prefix`, and `strict_slashes` at the same time:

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

`GET /v1/items` returns `copies.v1.items`, and `GET /v2/items` returns `copies.v2.items`.

- When the original blueprint is already registered on applications, the copy is automatically registered on them too (with `with_registration=False` it is not). If the original blueprint has static routes in this situation, copying raises `OldmanServerException`.
- The `ctx` of the new blueprint is empty. The original one is copied only with `with_ctx=True`.

When a handler, middleware, or listener is a method of an object, the object is copied too. The copy of the blueprint uses its own object, so later changes to the original object do not affect it. An object that cannot be copied, for example because it holds a lock, raises `TypeError`. To share one object, write an ordinary function that refers to it.

## Static files

`bp.static()` on a blueprint takes the same parameters as `app.static()`, and the path gets the prefix of the blueprint. To build a URL, write the name as `<blueprint>.<static>`:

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

## Class-based views

Several methods of one path can be written as a subclass of `HTTPMethodView`, with one method of the same name (in lowercase) for each HTTP method:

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

- `add_route()` registers only the methods that the class defines, here GET and PUT. Other methods get 405. A HEAD request is answered by `get()` (without sending the response body), and an OPTIONS request gets 204 with `Allow`; see [routing](routing.md#registering-routes). When the class defines `head()`, it is used.
- Path parameters are passed to the method by name, as with function handlers.
- The route name is the class name by default: `app.url_for("ItemView", item_id=3)` is `/items/3`.
- A new view instance is created for each request.
- When a method should process the request body while it arrives, decorate it with `@stream` (`from oldman_server.views import stream`). It works like `stream=True` on a route (see [Requests](request.md)) and concerns only the decorated method; the other methods still receive the whole body first.

### before_dispatch

When you override `before_dispatch(request, *args, **kwargs)`, it runs before the method with the same arguments. It is a good place for checks shared by all methods of the view (sign-in, permissions):

- If it returns a response, that response answers the request and the method does not run. The method is entered only when it returns None. In the example above, a request without `x-token` gets 401 `sign in first`.
- An exception it raises goes to the error handler: `GET /items/0` gets 403.
- It can be an ordinary function or an `async def`.
- When you do not override it, it adds no overhead.

### Constructor arguments and attach

The arguments of `as_view()` are passed unchanged to the `__init__` of the class. One class can be registered on several paths, in which case you must give the routes different names. Writing `attach=` and `uri=` in the class definition registers the view on an application or blueprint right away (the same as calling `Greeting.attach(app, uri)` afterwards):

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

`GET /hello/Ann` returns `Hello, Ann`, `GET /hi/Ann` returns `Hi, Ann`, and `GET /status` returns `ok`. The arguments of `attach` and of the class definition can also include `methods`, `host`, `strict_slashes`, `version`, `name`, `stream`, and `version_prefix`.

## Decorators

A check shared by several routes can be written as a decorator and placed below the route decorator:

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

- The route decorator must be at the top: it registers the function it receives, so only the decorators written below it take effect.
- Use `functools.wraps`: the default name of a route comes from the function name. Without it, both routes are named `wrapper`, and the application reports a duplicate name at startup.
- Check with `isawaitable`, so that the decorator can wrap both coroutines and ordinary functions.

On a class-based view, the decorators in the `decorators` list wrap the whole view (they run before `before_dispatch`). Those earlier in the list are applied first, so the last one is the outermost. When you decorate only one method, its first parameter is `self`, so a decorator written for `(request, ...)`, like the one above, must be combined with `@staticmethod`:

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

`GET /audit` and `GET /report-view` both get 403 without `x-role: auditor`. `POST /report-view` is not checked and gets 201.

<!-- source: zh/oldman-server/blueprints-and-views.md @ 7060f6e8 -->
