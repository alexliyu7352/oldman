# Web 请求、模板与权限

本章面向使用 `WebApplication` 的服务。配置和 App 加载先读[应用生命周期](applications.md)；完整接线见[Demo 项目管理教程](../users/tutorial-dashboard.md)。下文业务节选来自 EPG Demo 的 services/web.py、apps/dashboard/views.py 和 apps/examples/session.py，账户页面引用框架的 `oldman/web/auth`，不另外建立 tasks App。

Agent 写代码前先读对应的任务指南：接口与路由读[创建服务指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/create-service.md)（`docs/public/en/agents/create-service.md`），Dashboard 页面读[Dashboard CRUD 指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/dashboard-crud.md)（`docs/public/en/agents/dashboard-crud.md`）。

## 路由和请求对象

服务器是 [oldman-server](../oldman-server/README.md)：路由、请求与响应本身怎样写见那一章的[路由](../oldman-server/routing.md)、[请求](../oldman-server/request.md)、[响应](../oldman-server/response.md)，这里只写 oldman 加在上面的部分。常用公开入口：

```python
from oldman.web import api_response, render_template, replace_html_response, router
from oldman_server import OldmanServer, Request, html, json, redirect
from oldman_server.response import BaseHTTPResponse
```

`oldman.web` 只放 oldman 加在服务器之上的东西；请求、应用、响应函数和 HTTP 异常（`NotFound`、`Forbidden`……）都直接从 `oldman_server` 导入。

在已安装 App 的 `views.py` 中 `from oldman.web import router`，再使用 `@router.get()`、`@router.post()` 等装饰器。Registry 在 Web 运行时存在后加载这些视图；不要在 `apps.py`、模型或配置模块中导入视图，也不要另建一个 `OldmanServer`。

导入视图模块不会因为还没有 Web 服务器而失败。本进程的 Web 服务已经建好应用时，登记立即生效；还没有时——Shell、只调用了 `bootstrap_service()` 的脚本、App 命令，以及在服务构造之前就被导入的模块——登记先记下，Web 服务建好应用后、加载视图之前一次补上。没有 Web 服务的进程里，这些登记不会生效。路由名重复这类错误因此在建应用时报出，仍在启动阶段。

每个有 GET 的路径同时回答 HEAD，每个有路由的路径都回答 OPTIONS：由服务器自己回答，不另登记路由，见[注册路由](../oldman-server/routing.md#注册路由)。

`request.args` 是查询参数，`request.form` 是表单数据，`request.files` 是上传文件；它们不是同一种输入。`TailwindForm.from_request()` 读取表单及文件，不把任意 JSON 请求体自动转换成表单字段。JSON API 可用 `msgspec.json.decode(request.body, type=...)` 验证专用输入模型。

## 客户端地址与代理

`request.ip` 是 TCP 对端地址，`request.client_ip` 是按代理设置解析出的客户端地址，没有可信的代理头时等于 `request.ip`；两者的含义见服务器一章的[客户端与服务器地址](../oldman-server/request.md#客户端与服务器地址)。oldman 里用到它们的地方：[IP 白名单](#ip-白名单)要求这两个地址落在同一个条目里；登录记录的 IP、登录与找回密码的限流取 `request.client_ip`。安全相关判断只应使用这两个属性。

代理设置都来自 `settings.web`，由 WebApplication 在 `init()` 中交给服务器：

| oldman 设置 | 服务器设置 |
| --- | --- |
| `trusted_proxies`（默认空） | `TRUSTED_PROXIES` |
| `real_ip_header`（默认不设） | `REAL_IP_HEADER` |
| `proxies_count`（默认不设） | `PROXIES_COUNT` |
| `forwarded_secret`（默认不设） | `FORWARDED_SECRET` |

它们怎样解析代理头、为什么要配 `trusted_proxies`，见[代理头与客户端地址](../oldman-server/deployment.md#代理头与客户端地址)。后三项都没设时，oldman 替你定读什么：

- 列了 `trusted_proxies`：来自这些代理的连接取 `X-Forwarded-For` 最右一段，即代理自己追加的那一段（等于 `proxies_count: 1`）。
- 没列，但服务监听 unix socket（`listen_unix`，或 `native.worker_listen` 写成路径）：信任经 socket 来的连接，同样取最右一段。能连上 socket 的只有本机进程，由 `unix_socket_mode` 限制是哪些账号。
- 没列，监听 TCP：不读任何代理头，`request.client_ip` 就是连接的地址。

取到客户端地址时，`request.scheme`、`request.host` 也改取 `X-Forwarded-Proto`、`X-Forwarded-Host`（有这些头时）；CSRF 来源检查和用它们拼出的绝对地址随之变化。这些头没有“最右一段”可取，代理转发什么就是什么，所以代理要自己写上或清掉它们，见[反向代理与长连接](../users/deployment.md#反向代理与长连接)。

后三项设了任何一项，就完全按写的来：有两层代理时设 `proxies_count: 2`；代理只发 `X-Real-IP` 时设 `real_ip_header`，并让代理覆盖而不是透传客户端发来的同名头；`proxies_count: 0` 表示不读。设了 `real_ip_header` 或 `proxies_count` 而 `trusted_proxies` 为空时，能直接连上服务端口的人都能用这个头冒充地址，服务启动时记一条 WARNING。`X-Forwarded-For` 最左一段由客户端控制，可以伪造；这几项都不做"过滤内网、保留公网"的猜测。

`oldman.utils.http.first_public_ip(request)` 提供这种猜测：按 `FORWARDED_CLIENT_IP_HEADERS` 的顺序读取代理头，返回第一个全球可路由地址（`ipaddress.is_global`，同时支持 IPv4 和 IPv6），头里没有时返回公网的对端地址，否则 `None`。它适合日志、统计等接受误差的用途，不能用于鉴权或访问控制，也不会覆盖 `request.client_ip`。

## 自定义中间件

中间件就是服务器的中间件，没有另一套注册接口：签名、提前回应、执行顺序和中间件里的异常见服务器一章的[中间件](../oldman-server/middleware-and-listeners.md#中间件)。请求中间件 `async def fn(request)` 返回响应就跳过视图；响应中间件 `async def fn(request, response)` 可以修改或替换响应。这里只说在 oldman 服务里注册在哪里、与框架自己的中间件谁先谁后：

```python
from oldman_server import Request, json
from oldman_server.response import BaseHTTPResponse


async def block_legacy_api(request: Request) -> BaseHTTPResponse | None:
    """请求中间件：返回响应即短路，视图不再执行。"""
    if request.path.startswith("/legacy/"):
        return json({"error": "gone"}, status=410)
    return None


async def add_no_store(request: Request, response: BaseHTTPResponse) -> None:
    """响应中间件：请求被短路时也会执行。"""
    response.headers.setdefault("Cache-Control", "no-store")
```

注册位置是服务类覆盖的 `init()`：先调用 `super().init()`，再通过 `self.runtime_app` 取得服务器应用（`OldmanServer`）。[应用生命周期](applications.md#模板和基础能力接线)中 Demo 安装 CSRF 和通知路由的 `init()` 覆盖就是这个位置：

```python
from oldman.runtime import WebApplication


class WebService(WebApplication):
    def init(self) -> None:
        super().init()
        app = self.runtime_app
        if app is None:
            raise RuntimeError("Web app was not initialized")
        app.register_middleware(block_legacy_api, "request")
        app.register_middleware(add_no_store, "response")
```

`super().init()` 返回时，基类已按开关安装 messages、Session、Storage、SSE 和 i18n 并加载完 views。之后注册的请求中间件排在 Session 的后面，可以读取已打开的 Session，以及 `request.ctx.locale`、`request.ctx.translations`、`request.ctx.user`。不要在 `apps.py`、models 或 views 的导入阶段注册：那时服务器应用可能还不存在，views 也不该依赖导入顺序产生副作用。

同一位置有多个中间件时按服务器的[执行顺序](../oldman-server/middleware-and-listeners.md#执行顺序)：`priority` 大的在外层，priority 相同时请求中间件按注册顺序、响应中间件按注册的倒序。基类安装的 Session 中间件用默认 `priority=0`，所以你在 `init()` 里注册的请求中间件默认排在它之后；需要在 Session 打开之前运行时，显式传更高的 `priority`；这样的中间件还不知道来的是谁，请求带着 session cookie 时，在里面读 `request.ctx.session`、`request.ctx.user` 或调用 `authenticate_request()` 会报错，而不是把已登录的浏览器当成访客。请求没有走到 Session 就被回答时也一样，例如前面的中间件拒绝了它，或者 Redis 读不到：那时执行的错误处理函数和响应中间件不要问是谁。

框架自己的中间件是这套机制的实际样例：Session 在 `oldman/web/session/__init__.py` 注册打开/保存两个中间件，请求带着 session cookie 才去读 Redis，读失败时直接返回 503。它由配置开关控制安装，不需要也不应该在服务类里再注册一次。

这两个中间件登记时写了条件（`needs_cookie`、`needs_ctx`）：请求没带会话 cookie、又没人用到会话时，服务器根本不调用它们，所以这样的访客几乎不为 Session 付出开销。会话 cookie 因此要由请求的 `Cookie` 头带来：自定义请求类覆写 `get_cookies()`、从别处取得它时，会话没有被读取，用到会话或要求登录的页面返回 500。自己的中间件只与一部分请求有关时也可以这样登记，写法见[只在需要时执行](../oldman-server/middleware-and-listeners.md#只在需要时执行)。

### 读到才算：request.ctx 上的值

请求的语言（`locale`、`translations`）、session、用户（`user`、`auth`）和一次性消息，都在有人第一次读它时才算出来，之后留在这个请求上；没人读的请求不为它们付出任何开销。对读的代码没有差别：请求中间件、视图、模板、错误页和响应中间件里随时可读。语言只从路径、查询参数、cookie 和 Accept-Language 取，不依赖登录，取法见[请求用哪种语言](assets.md#请求用哪种语言)。

`gettext()` 和模板里的 `_()` 不必传请求，用的是正在回应的那个请求的语言，流式响应和请求里启动的后台任务也一样；请求之外用原文。要用另一种语言（例如收件人的）就用 `bind_translations()` 绑定，它优先。

后台任务在响应送出之后才运行，那时请求可能已经不在了。任务要用到 `request.ctx` 上的值，先在视图里取出来再传给它，不要把 `request` 传进去：

```python
user_id = request.ctx.user.id
asyncio.create_task(rebuild_report(user_id))
```

项目自己的、每个请求算一次的值也可以这样登记，不必写一个让所有请求都付代价的中间件。计算函数是普通函数，不能等待；要等待的（例如查库）仍写请求中间件，或在视图里取：

```python
from oldman.web.context import on_first_read

app = self.runtime_app  # 在服务的 init() 里，super().init() 之后
on_first_read(app, "tenant", lambda request: tenants_by_host.get(request.host))  # 项目自己维护的字典
```

之后 `request.ctx.tenant` 第一次被读时算一次。中间件或视图直接写 `request.ctx.tenant = ...` 也可以，写上去的优先。最晚在 `before_server_start` 监听器里登记：服务启动之后才第一次登记的值，请求可能读不到。

`request.ctx` 的类型是框架的，项目不能换：语言、session 和用户都在它上面。项目的请求类可以加自己的属性和方法（在 `init()` 里、`super().init()` 之后写 `self.runtime_app.request_class = ...`），但覆写 `make_context()` 时服务启动就抛出 `TypeError`。要在请求上放数据，直接写 `request.ctx.<名称> = ...`，或像上面那样登记。

## 模板环境

每个 app 有且只有一个 Jinja 环境，由 `WebApplication.init()` 在安装 messages、Session 和加载视图之前建好，不需要另外启用：项目模板目录（`settings.web.template.dir`）在前、框架共享模板在后，异步渲染，html、htm、xml 自动转义，`url_for` 是 app 的 `url_for`（开启 `i18n.use_i18n_path` 时换成带语言前缀的版本）。改了模板要重启服务才看得到，除非打开 `web.template.auto_reload`：那时每次渲染都到磁盘上看一遍用到的模板有没有变。它没设时，打开了 `core.debug` 或用 Vite 开发模式启动（`web dev`，即 `OLDMAN_DEV=1`）就检查，所以开发时通常不必理会，生产环境也不为它付出开销。开启 `web.auto_reload` 时，模板目录里的改动同样会让服务重载。

模板里可以直接调用异步函数，不必为此付出代价：只有值真的需要等待时才等待，其余比同步的 Jinja 还快。与 Jinja 的差别有四处。`{% for %}` 遍历异步迭代器时先读完再进入循环，所以不要用它遍历没有尽头的来源。模板调用的函数不要漏出 `StopIteration`（多半是 `next()` 没给默认值）：Jinja 会悄悄当成空值，这里报 `RuntimeError`。循环里定义的宏不要留到循环结束后才调用：那时循环变量和 `loop` 都已经没有了，Jinja 把 `loop.index` 当成空值，这里可能报错。换语言（`bind_translations()`）要在渲染之前做，不要由模板调用的函数中途换：正在渲染的那个模板、块或宏里，写死的译文仍是原来的语言。

写死的译文同样不必省着用：`{{ _("Save") }}` 和 `{{ _("On") if user.is_active else _("Off") }}` 在每种语言里只翻译、转义一次，之后直接写出。其余写法仍然每次现问：带变量的消息，`{% trans %}`、`ngettext`、`pgettext`，译文作为参数、经过过滤器或先赋给变量（`{{ field(label=_("Name")) }}`、`{{ _("Save") | upper }}`），不转义的模板（例如邮件的 `.txt`），以及项目自己定义的 `_` 或自己绑定的词典。

服务的 `init()` 先 `super().init()`，再用 `app_template_environment(app)`（`from oldman.web.template import app_template_environment`）取到这个环境，登记项目自己的模板全局。Demo 的 [WebService](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/services/web.py) 在 `init()` 里依次安装 CSRF、通知、`install_dashboard_templates` 和账户页面；`install_dashboard_templates` 就是这样取到环境，再登记翻译、bundle 和菜单用的全局。不要自己实例化 Jinja Environment，也不要直接读 `app.ctx.template_environment`。

模板路径由 `settings.web.template.dir` 配置。普通项目使用一个项目模板目录；不是自动搜索每个已安装 App 的 `templates/`。Demo 在 templates/pages 和 templates/partials 下按业务分类。

查找次序是显式传入的项目目录、已有环境 loader、框架共享模板。对已经装过的环境（例如 `app_template_environment(app)`）再调用 `install_template_loaders(environment, 另一个目录)`，这个目录排在已有的项目目录之后、框架模板之前，同一个目录不会重复加入，已缓存的模板随之失效。用户可以在项目目录放同相对路径的文件覆盖共享模板，例如 `templates/oldman/forms/default/message.html`。组件渲染也复用请求关联的模板环境，不另维护一套主题。

覆盖某个页面又只想改其中一块时，继承框架原版：名字前加 `framework:` 就只在框架自带的模板目录里查找（共享模板，以及框架 App 登记的目录，例如已安装的 Admin）。例如项目里的 `templates/oldman/dashboard/account/login.html` 写 `{% extends "framework:oldman/dashboard/account/login.html" %}`，再重写 `auth_description` 块。原版里按普通名字继承的模板（例如 `base.html`）仍先找项目目录。Jinja 按名字缓存模板，新增覆盖文件后要重启服务才生效。要一次拿到全部框架模板来改，用 `./run.sh <服务> templates copy`（见 [CLI](cli.md)）。框架 App 用 `oldman.web.template.add_framework_template_dir(environment, directory)` 登记自己的目录，`framework_template_dirs(environment)` 返回登记的清单。

#### 换掉品牌标

侧栏、登录与找回密码页、站点错误页和 dashboard 错误页上的标志都来自同一个模板 `oldman/brand_mark.html`，内置 Admin 用的也是它。在项目里放同名文件 `templates/oldman/brand_mark.html`，重启服务，这些地方就一起换成自己的标志，不需要构建前端。文件里只写标志本身，一段内联 SVG、一个 `<img>` 或一个 `<picture>`：

```html
<img src="/static/brand/logo.svg" alt="">
```

外面的方框由框架提供，1.5rem 见方，标志等比缩放到框内；`alt` 留空，因为旁边已经有站点名。内联 SVG 可以用 `var(--om-brand-tile)` 等共享变量跟随明暗；`<img>` 里的 SVG 读不到页面的变量。`<picture>` 可以给明暗各放一张图，但它按系统的明暗选图，不跟随页面上的主题开关。错误页不加载前端产物，只认内联写在那一页的变量，所以给变量写上备用值，例如 `var(--om-brand-tile, #0f172b)`。标志旁边的名字是 `core.site_name`，Admin 是 `site_title`。

完整 HTTP 响应与 HTML 内容不要混淆。`render_template(template_name, status=200, headers=None, content_type="text/html; charset=utf-8", app=None, environment=None, context=None, *, template_source="")` 返回一个 HTTP 响应：`template_name` 和 `template_source` 二选一，都给或都不给时抛 `ValueError`；当前请求以 `request` 写进传入的 `context`（`{% csrf_token %}` 和壳层 partial 都从这里读），`environment` 默认是 app 的环境。下面是 Demo [apps/dashboard/views.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/dashboard/views.py) 的首页入口；router、Request、`login_required` 和 render_template 由原模块导入，`dashboard_page_context()` 在同一文件：

```python
@router.get("/", name="dashboard")
@router.get("/dashboard", name="dashboard_alias")
@login_required()
async def dashboard(request: Request):
    """渲染真实业务统计首页:和骨架首页一样,所有登录的账户都能看(统计不含个人数据)。"""
    return await render_template("pages/dashboard.html", context=await dashboard_page_context(request, "dashboard_overview"))
```

与此不同，`oldman.web.template.render_component_template(owner, template_name, context)` 是返回 `Markup` 内容的公开接口；`owner.request` 用于取得当前环境。Form/Table renderer 使用它，业务也可用于自己的组件模板；不是一个自行发送 HTTP 的函数。在视图函数里渲染一个片段用 `await render_fragment(request, template_name, **context)`：它通过应用已安装的模板环境渲染并返回 `Markup`，`request` 自动进入上下文；Demo 的 Modal 初次加载就是用它渲染后组成 title/html JSON，具体代码见[Modal 教程](../users/tutorial-dashboard.md#4-modal-只负责装入内容)。已经取到一个 Jinja 模板、只要字符串时用 `await render_to_string(template, context)`：环境是异步的就 `render_async`，同步的就 `render`，框架里渲染模板的地方都经过它。视图不要直接读 `app.ctx.template_environment`，需要环境时用 `app_template_environment(app)`。所有模板环境都带三个壳层全局：`current_language(request)`、`language_menu_items(request)`（`oldman.web.i18n`，语言菜单和 `<html lang>` 用）和 `csrf_token_for(request)`（`oldman.web.security.csrf`，`csrf-token` meta 用）；`oldman/dashboard/partials/language_switcher.html` 不传参数时就用它们，只有一种语言时不渲染。另有 `site_name()` 返回给人看的站点名（`core.site_name`，未设置时 `core.app_name`），错误页、认证页和 dashboard 侧栏（`dashboard_sidebar` 不传 `brand_name` 时）的品牌都用它。传入的上下文仍需明确提供模板需要的变量。异步 Jinja 模板中调用异步方法可写 `{{ form.render() }}`；Python 中则必须 `await form.render()`。

## Session 和认证不是自动登录系统

```yaml
web:
  session:
    enabled: true
    redis_alias: SESSION
```

Session 启用后，WebApplication 自动安装读写中间件。Redis 连接从当前服务的 `settings.redis` 取得；没有生产 Memory Session。Session Redis 读取或写入失败会返回 503，不应假装匿名成功继续运行。

会话中间件还替别的子系统按会话 cookie 的同一套策略写 cookie：`Session.get_session_manager(request).send_cookie(request, name, value, max_age=...)` 登记一个 cookie，响应阶段在保存会话之后写出（会话没有变化、跳过保存时照样写），Domain、Secure、SameSite 与会话 cookie 相同，并且是 HttpOnly。`opened_session_id(request)` 返回会话中间件为这个请求记下的 SID，没经过会话中间件（手搭的请求）时是 None；`send_cookie` 只能用在经过会话中间件的请求上。CSRF 给匿名访客的 cookie 就是这样写出的，见下文 CSRF 一节。

Demo 的 [apps/examples/session.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/session.py) 在模块中从 oldman.web.session 导入 SessionData、get_session_data，从 oldman.web.request 导入 Request；其类与读取函数原文如下。WebService.SESSION_MODEL 指向这个子类：

```python
class DashboardSessionData(SessionData, kw_only=True):
    """Keep an application-specific Session type without duplicating base fields."""


def dashboard_session(request: Request) -> DashboardSessionData:
    """Return this application's concrete request Session model."""
    return get_session_data(request, DashboardSessionData)
```

`SessionData.user_id` 是 `int | None`，还包含用户名、显示名、登录 IP/时间、active/staff/superuser 快照。自定义字段通过子类及服务的 `SESSION_MODEL` 设置。读取 Session 不等于每次查用户数据库；修改用户权限后，业务应撤销相应 Session，使旧授权快照失效。框架接收用户 id 的入口（会话存储、令牌签发与撤销、`oldman.auth` 的用户服务）只收 `int` 本身，`bool` 和 `IntEnum` 这类 int 子类报 TypeError：用户 id 以文字写进 Redis 键和令牌声明，子类的写法可能和它代表的数字不同。这条规则由 `oldman.security.require_user_id()` 统一检查。

登录时核对凭据用 `oldman.web.auth.authenticate_credentials(request, username=..., password=...)`：它按 `web.auth.login_backends` 的顺序询问登录后端，第一个认出凭据的说了算。默认只有内置的 `users`，即 `oldman.auth.authenticate_user`，检查用户存在、active 和密码，不附加 staff 权限。不论哪个后端认出凭据，`authenticate_credentials` 都拒绝停用的账户：所有登录的底线是启用，`request.ctx.user` 因此只会是启用的用户；站点在这之上加自己的条件（内置 Admin 要求 staff）。自己写的登录视图想知道被拒绝的是谁，传 `accept_inactive=True`：凭据正确的停用账户也会返回，视图自己检查 `user.is_active`。项目自己的登录后端写类的导入路径：无参构造，提供 `name` 和 `async authenticate(request, **credentials)`，只取自己认得的关键字参数（例如设备令牌登录取 `token=`），认不出返回 `None`，认出时返回要登录的 User。

Demo 不另写登录：账户页面用框架的 `LoginFlow`（下节），和 dashboard 骨架一样不传 `accept_user`，所有启用的账户都能登录，登录后能用全部页面；只有演示权限的示例另加 `staff_required` 或角色权限。普通业务网站不必沿用 Admin 的 staff 限制。

登录表单、用户筛选表单和用户创建/编辑 ModelForm 都来自 `oldman.web.auth`（`LoginForm`、`UserFilterForm`、`user_create_form_class(User)`、`user_edit_form_class(User)`），用户列表表格来自 `oldman.web.auth.UserTable`（它列出全部账户的邮箱和标志，自己在 `check_permission` 里要求 `auth.users.view`，超级用户持有；子类只提供 `model`、路由名和 `object_url(row, action)`；单元格与行菜单也可单独用 `user_cell_value`、`user_row_actions`），用户管理的自保护规则（`set_user_active`、`validate_user_delete`、`UserManagementError`）来自 `oldman.auth`；staff 和超级用户账号只归超级用户管理，这条规则是 `oldman.web.auth.can_manage_user(request, target=None, *, makes_privileged=False)`：用户表单按它绑定的请求判断操作者，非超级用户新建、编辑这类账号或勾选这两个标志时报「没有权限」；不经过表单的删除、启停、改密由视图在取到用户后调用 `can_manage_user(request, user)`（内置 Admin 与 `UserManagementFlow` 都这样做）。改了密码、停用、删除，或改了标志、角色之后，视图调用 `await finish_user_change(request, user_id, login_url=...)` 结束该账户的登录：改的是操作者自己时它返回一个说明"请重新登录"并跳到 `login_url` 的应答，视图直接返回它，否则返回 None；成功提示用 `user_change_text(change, username=..., request=request)`，各处说同一句话；行菜单里的启停和删除弹窗来自 `oldman.web.auth.user_status_modal_response(request, user, action=...)` 和 `user_delete_modal_response(...)`，视图只负责按 id 取用户（取不到就传 `None`，助手会回 404 的 modal 文案）和给出表单要 POST 的地址；项目和内置 Admin 共用同一份，不各自定义。dashboard 与内置 Admin 的登录提交都是 `LoginFlow`（下节）装的同一个处理函数，原文如下（`oldman/web/auth/login.py` 的 `register_routes()` 内，去掉了方法体缩进）。form_value、remember_me_requested、login_error_url、login_user 和 safe_next_url 都来自 `oldman.web.auth`（safe_next_url 只放行站内路径，拒绝外站、`//host`、反斜杠和控制字符）；`authenticate_credentials` 见上文；`self.limiter()` 按 Auth 设置 `login` 的限额给失败的登录计数；`redirect` 来自 `oldman_server`，CSRF 装饰器来自框架。它是原生登录提交，不是 JSON Form。`localized_path`（`oldman.web.i18n.paths`）在语言写进路径时给地址加上语言前缀；`is_authenticated` 是 `register_routes()` 的同名参数：

```python
# sign_in below checks the token.
@csrf_exempt
async def login_submit(request: Any):
    requested_next = form_value(request, "next", str(request.args.get("next", "") or ""))
    next_url = safe_next_url(requested_next, localized_path(request, self.home_path))
    # Another tab has signed in since this form was opened, so the form's token no longer fits.
    # 与 GET 一样直接跳转，不看提交的账户和密码；只跳转、不改变任何状态，所以不需要先验证 CSRF。
    await authenticate_request(request)
    if is_authenticated(request):
        return redirect(next_url)
    return await sign_in(request, next_url=next_url)

@csrf_protect()
@add_csrf_token()
async def sign_in(request: Any, *, next_url: str) -> HTTPResponse:
    username = form_value(request, "username").strip()
    limiter = self.limiter()
    # Before the password is checked, so a spent budget costs no PBKDF2 round.
    retry_after = await limiter.retry_after(request, username)
    if retry_after is not None:
        response = await login_page(request, error=login_error_message(RATE_LIMITED), next_url=next_url)
        response.status = 429
        response.headers["Retry-After"] = str(retry_after)
        return response
    user = await authenticate_credentials(
        request,
        username=username,
        password=form_value(request, "password"),
        # Only for a site that explains: a disabled account that is found keeps the next backend from
        # being asked, and that much quicker an answer would say that the password was right.
        accept_inactive=self.explain_refusal is not None,
        auth_settings=self.auth_settings,
        db_manager=self.db_manager,
    )
    if user is None or not user.is_active or (self.accept_user is not None and not self.accept_user(user)):
        await limiter.record_failure(request, username)
        # Refused with the right password, an account gets the wrong-password answer too, unless
        # the site has decided to explain: telling them apart confirms the password was right.
        reason = await self.explain_refusal(request, user) if user is not None and self.explain_refusal is not None else None
        if reason:
            response = await login_page(request, error=reason, next_url=next_url)
            response.status = 403
            return response
        return redirect(login_error_url(localized_path(request, self.login_path), next_url, INVALID_CREDENTIALS), status=303)
    return await login_user(
        request,
        user,
        response=redirect(next_url),
        remember=remember_me_requested(request),
        exclusive=self.exclusive,
        auth_settings=self.auth_settings,
        db_manager=self.db_manager,
    )
```

同一个浏览器开着两个登录页时，在其中一个登录后，再提交另一个的表单会直接跳到 `next`，与重新打开登录页一样，不看表单里的账户和密码。这时那张表单的 token 是登录前签发的，已经对不上，所以要先看是否已登录，再验证 CSRF；这一步只跳转、不改变任何状态。

`user` 是刚通过认证的真实 User。`login_user()` 用 `session_data_for_user()` 按请求上挂的 Session 类型（Demo 里是 DashboardSessionData）创建会话数据，传入“记住我”决定的有效期和代理感知的登录 IP，创建登录并写 Cookie。默认是排他登录：这个人的其他登录全部结束，包括共用同一套会话的其他服务里的。要让同一个人能在多台设备上同时登录，传 `exclusive=False`；也可以按人决定，例如 `exclusive=user.is_staff` 只限制工作人员。两种方式都会结束这个浏览器原来的会话，所以换一个账户登录后，前一个人的会话不会留在服务器上。当前请求退出用 `await logout_user(request, "/login")`（内部是 `Session.logout_session`，同时安排清除 Cookie）；强制退出某用户用 `await session_manager.force_logout_user(user_id)`。这些是服务端操作，不是在浏览器中删除一个标志就算注销。错误密码回到带错误说明的 GET 登录页，重新生成 CSRF；过期 CSRF 是下面的 403 错误页流程，不能当作密码错误绕过。

## 账户页面的现成流程

登录、登出、个人页、用户管理和角色管理不必每个站点手写。`oldman.web.auth` 提供三个流程，roles App 另提供角色管理的 `RoleManagementFlow`（`oldman.apps.roles.management`），都与[找回密码](security.md#找回密码的-token)的 `PasswordResetFlow` 形状相同：dataclass 收各页面的路径，以及可选的 `auth_settings`、`db_manager`（默认取已安装的 Auth App 设置和进程的数据库管理器）；`register_routes(app=None, *, render=None, template_prefix=None, name_prefix="")` 装路由。页面要么用 `render=`（`async def render(request, page, /, **context)`，返回响应），要么用 `template_prefix=`（渲染 `<template_prefix>/<page>.html`），两个都给或都不给报 `ValueError`；省略 `app` 时经 `oldman.web.router` 注册；路由名都带 `name_prefix`。

| 流程 | 路由 | 页面与上下文 | 谁能用 |
| --- | --- | --- | --- |
| `LoginFlow(login_path, logout_path, home_path, password_reset_path=None, accept_user=None, explain_refusal=None, rate_limit=None, exclusive=True, ...)` | GET/POST `login_path`、GET `logout_path`；路由名 `login`、`login_submit`、`logout` | `login`：`login_form`、`login_url`、`next_url`、`login_error`、`password_reset_url` | 启用的账户（上节的底线）；`accept_user(user)` 再加站点自己的条件，被它拒绝和密码错误得到同样的回答，要说明原因见[下文](#说明账户为什么不能登录)。已登录的浏览器打开登录页或提交登录表单，都直接去 `next`（判断用 `register_routes(is_authenticated=...)`，默认是 `request.ctx.user` 已登录，不论用哪种方式识别出来的）。失败的登录按 Auth App 设置 `login` 的 `ip_limit`、`username_limit` 计数，超出返回 429。`exclusive=False` 让同一账户能在多台设备上同时登录；要按人决定时自己写登录视图，调用 `login_user()` |
| `AccountFlow(profile_path, login_path, logout_path, language_path, notification_routes=None, user_events_path=None, ...)` | 个人页 `profile_path`，改自己密码 `<profile_path>/password-modal` 与 `<profile_path>/password`（要换地址就继承它，覆写 `password_modal_path` 与 `password_path`），语言偏好 POST `language_path`，它是语言 cookie 唯一的写入方；传了 `notification_routes` 时通知中心页装在它的 `center_url`；传了 `user_events_path` 且 `web.sse.enabled` 时装用户事件流，`register_routes` 返回这个路径，否则返回 None | `user_session`：`session_profile`、`session_path`、`password_modal_path`、`logout_path`；`user_notifications`：`notification_center_content` | `register_routes(allow=...)` 决定，默认已登录即可，拒绝时已登录回 403、未登录走登录协议；语言偏好对所有访客开放，登录页也能切换语言 |
| `UserManagementFlow(base_path, login_path, user_model=None, ...)` | 列表 `base_path`、表格数据 `<base_path>/table`、新建 `<base_path>/new`，每个账户 `<base_path>/<id>/edit`、`/password`、`/status`、`/delete`，以及装入弹窗内容的 `/password-modal`、`/status-modal`、`/delete-modal`；表格数据接口的路由名是 `users_table` | `users/index`：`table`、`filter_form`、`users_url`、`new_url`；`users/form`：`form`、`user`（新建时 None）、`action`、`users_url` | 查看、新建、修改（编辑、改密、启停）、删除分别要求 `auth.users.view`、`.add`、`.change`、`.delete`（超级用户都有），之上再套 `can_manage_user` |
| `RoleManagementFlow(base_path, login_path, db_manager=None)` | 列表 `base_path`、表格数据 `<base_path>/table`、新建 `<base_path>/new`，每个角色 `<base_path>/<id>/edit`、`/delete`，以及装入删除弹窗内容的 `/delete-modal`；表格数据接口的路由名是 `roles_table` | `roles/index`：`table`、`roles_url`、`new_url`；`roles/form`：`form`、`role`（新建时 None）、`action`、`roles_url` | 查看、新建、修改、删除分别要求 `roles.view`、`.add`、`.change`、`.delete`（超级用户都有）；表单用 `RoleForm`，不是超级用户的人新加的权限必须自己持有。保存、删除按 Admin 的顺序维护角色的缓存键，Redis 不可用时回 503 和「权限存储暂时不可用」，删除时什么都不删。删除角色不结束任何人的登录。传入的 `app` 没装 roles App 时 `register_routes` 报错 |

### 说明账户为什么不能登录

密码正确、账户却不能登录（停用，或被 `accept_user` 拒绝）时，登录页默认只说“用户名或密码错误”：说出原因，就等于告诉正在试密码的人这个密码是对的。站点认为让用户知道原因更重要时（例如注册后还没确认邮箱），传 `explain_refusal`：

```python
async def explain_refusal(request, user) -> str | None:
    if not user.is_active:
        return gettext("This account is switched off. Write to us if you think that is a mistake.", request=request)
    return None


LoginFlow(..., explain_refusal=explain_refusal).register_routes(app, template_prefix=...)
```

框架只在密码正确时调用它，密码错误或没有这个账户时不会。返回的文字显示在登录页上，状态码 403；返回 None 时仍是“用户名或密码错误”。它是异步函数，可以顺便做别的事，例如重寄确认信，这时要自己限制次数。这种登录和密码错误一样计入失败次数。签发令牌的 `TokenFlow` 没有这个参数，回答不变。

项目自己的登录后端也要让停用的账户得到说明时，在收到 `accept_inactive=True` 时把凭据正确的停用账户一起返回（内置的 `users` 就是这样）；这时排在后面的后端不再询问。

要给用户管理和角色管理加操作日志，或在变更时顺便写别的表，两个流程都接受 `on_change`：

```python
async def log_change(request, session, change, target) -> None:
    session.add(OperationLog(operator_id=request.ctx.user.id, action=change, target=f"{type(target).__name__}:{target.id}"))


UserManagementFlow(base_path=users_url, login_path=login_url, on_change=log_change).register_routes(app, template_prefix=...)
RoleManagementFlow(base_path=roles_url, login_path=login_url, on_change=log_change).register_routes(app, template_prefix=...)
```

`OperationLog` 是项目自己的模型。`change` 是 `created`、`saved`、`deleted`，用户还有 `password`、`enabled`、`disabled`；`target` 是那个用户或角色，新建的已经有 id。它在变更自己的事务里、提交之前执行，用的是同一个 `session`：变更没有提交，它写的也不会留下；它抛出异常，变更就一起撤销。表单没通过或没有权限时不会调用。类型是 `oldman.web.auth.ChangeHook`。内置 Admin 的用户和角色页不走这两个流程，不会调用它。

谁能登录：所有登录的底线是启用的账户。内置 Admin 在此之上要求 staff（`accept_user` 传 staff 规则）；dashboard 默认让所有启用的用户登录，某个页面要 staff 就用 `staff_required`，要某个权限就用 `require_perm`（见[权限入口](#权限入口)）。

内置 Admin、dashboard 骨架和 EPG Demo 都用这几个流程。内置 Admin（[oldman/apps/admin/site.py](https://github.com/alexliyu7352/oldman/blob/main/oldman/apps/admin/site.py)）的路径都在自己的前缀下，并用 `render=` 带上 Admin 的菜单上下文。登录流程原文：

```python
        login_flow = LoginFlow(
            login_path=login_path,
            logout_path=f"{prefix}/sign-out",
            home_path=prefix,
            password_reset_path=f"{prefix}/password-reset",
            # Every login requires an active account; the Admin adds staff (or superuser) on top.
            accept_user=lambda user: has_staff_access(user, require_superuser=admin_settings.require_superuser),
            rate_limit=login_rate_limit,
            auth_settings=auth_settings,
            db_manager=manager,
        )
```

dashboard 的路径来自[账户页面地址](configuration.md#账户页面地址)这组设置，对应关系是：

| 参数 | 设置 |
| --- | --- |
| `LoginFlow` 的 `login_path`、`logout_path`、`home_path`、`password_reset_path` | `web.account.login_url`、`logout_url`、`login_redirect_url`、`password_reset_url` |
| `AccountFlow` 的 `profile_path`、`login_path`、`logout_path`、`language_path`、`user_events_path` | `web.account.profile_url`、`login_url`、`logout_url`，`i18n.preference_url`，`web.account.user_events_url` |
| `AccountFlow` 的 `notification_routes` | 装了通知时，`oldman.web.messages.notifications.init_app(app)` 的返回值 |
| `UserManagementFlow` 的 `base_path`、`login_path` | `web.account.users_url`、`login_url` |
| `RoleManagementFlow` 的 `base_path`、`login_path` | `web.account.roles_url`、`login_url` |
| `PasswordResetFlow` 的 `base_path`、`login_path`、`home_path`（见[找回密码](security.md#找回密码的-token)） | `web.account.password_reset_url`（未设置就不装）、`login_url`、`login_redirect_url` |

`startproject` 选 dashboard 生成的 `apps/accounts/routes.py` 就是按这张表装好的四个流程（登录、个人页与通知、用户管理、角色管理），服务在 `init()` 里调用它；只让部分账户登录就给 `LoginFlow` 传 `accept_user`，要找回密码就在旁边装 `PasswordResetFlow`。EPG Demo 的 [apps/accounts/routes.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/accounts/routes.py) 就是这份原文，只在末尾多装了 `PasswordResetFlow`。骨架的其余部分见[Dashboard 脚手架的范围](assets.md#dashboard-脚手架的范围)。

流程在服务 `init()` 里 `super().init()` 之后安装，与 `install_admin` 同一处；`app` 是 `self.runtime_app`。`template_prefix="oldman/dashboard/account"` 用框架自带的 dashboard 账户页：登录页和找回密码页（`PasswordResetFlow` 用 `oldman/dashboard/account/password_reset`）继承 `oldman/dashboard/account/auth_base.html`，它包装共享的独立认证页 `oldman/auth/base.html`（没有侧栏和顶栏，`data-om-page="login"`，加载项目的 `app_main_bundle`）；个人页、通知中心、用户管理和角色管理页继承项目自己的 `base.html`。改外观就在项目模板目录放同名文件覆盖，或用 `framework:` 继承原版只改一块（见[模板环境](#模板环境)）。浏览器端由 `startDashboard` 的 `AuthPage` 挂载认证页，见[前端](frontend.md#框架的启动入口)。

项目模板里的账户链接用模板全局 `account_urls(request)`，不写死地址。它返回 `home`（`web.account.login_redirect_url`，登录后的落地页）、`login`、`logout`、`profile`、`users`（`web.account.users_url`，用户管理）、`roles`（`web.account.roles_url`，角色管理）、`password_reset`，`user_events`（只在 `web.sse.enabled` 时有值）和 `notifications`（装了通知时是 `{"center": ..., "topbar": ...}`，否则 None）。上一节的登录提交就是 `LoginFlow` 装的：`next` 校验、错误回显、限流和"记住我"都在流程里，站点不再手写。

## 请求认证：request.ctx.user

服务开启了 Session，或在 `web.auth.authenticators` 里列了认证方式时，“谁在请求”的答案放在两个固定位置，不论请求凭什么认证：

- `request.ctx.user`：已登录用户的快照（`id`、`username`、`display_name`、`is_staff`、`is_superuser`、`role_ids`，`is_authenticated` 为真），或匿名用户（`is_authenticated` 为假，所有权限标志都为假）。它是认证那一刻的快照，不是数据库行，读它不查库；需要完整的 User 时按 `id` 自己查。
- `request.ctx.auth`：认出这个请求的方式（`method`，例如 `"session"`），匿名时为 `None`。

```python
@router.get("/me", name="me")
@login_required(response_mode="json")
async def me(request: Request):
    return json({"id": request.ctx.user.id, "via": request.ctx.auth.method})
```

认证方式按 `web.auth.authenticators` 的顺序逐个尝试，第一个认出凭据的说了算，都认不出就是匿名。不设置时，开启了 Session 就只用 `session`，否则什么都不用；列出 `session` 却没有开启 Session 会在启动时报错。

**有人问才去认。** 除了 `session`，其他方式不会在每个请求上先跑一遍，而是等接口来问，一个请求只认一次。框架里需要知道“谁在请求”的地方都会自己问：[权限入口](#权限入口)的装饰器、`HTTPMethodView`、`has_perm`、CSRF 校验、MCP 路由、登录和账户页、内置 Admin。所以加了权限检查的接口什么都不用写；没加的公开接口不为认证付出任何开销，但也要分清 `request.ctx.user` 有没有：

| 服务 | 公开接口（没有任何权限检查）里的 `request.ctx.user` |
| --- | --- |
| 开启了 Session | 每个请求都有：已登录的 session 用户，否则是匿名用户 |
| 没开 Session | 没有。读它会报 `AttributeError`，不会悄悄当成匿名 |

公开接口也想知道是谁来了（例如带了 key 的人看到更多内容），先问一句，之后 `request.ctx.user` 和 `request.ctx.auth` 一定有值，没人认得出就是匿名和 `None`：

```python
from oldman.web.authentication import authenticate_request


@router.get("/channels", name="channels")
async def channels(request: Request):
    auth = await authenticate_request(request)
    return json({"caller": auth.caller if auth else None, "signed_in": request.ctx.user.is_authenticated})
```

Session 和其他方式同时启用时也一样：公开接口没问之前，`request.ctx.user` 只反映 session，带 Bearer 令牌来的用户在那里还是匿名。

请求中间件要按“是谁”做事时同样先问，再读 `request.ctx.user`。它还可以改写答案：之后的权限检查、类视图和 `has_perm` 都照 `request.ctx.user` 上写着的人判断，不再问任何认证方式。

```python
from oldman.web.authentication import authenticate_request, record_authentication

app = self.runtime_app  # 在服务的 init() 里，super().init() 之后


@app.on_request
async def turn_away_suspended(request: Request):
    await authenticate_request(request)
    if request.ctx.user.id in suspended_ids:  # 项目自己维护的集合
        record_authentication(request, None)
```

`record_authentication` 把用户（`request.ctx.user`）和认证方式（`request.ctx.auth`）一起改掉。只改一项不够：`authenticated_by` 和 MCP 端点看的是 `request.ctx.auth`，其余检查看 `request.ctx.user`。改写之前一定先问，否则结果取决于启用了哪些认证方式。这样的中间件让每个请求都先认一遍人，公开接口也不例外。

项目自己的对象（例如用户的数据行）可以放在 `request.ctx.user` 上给视图用，权限仍按认证方式认出的人判断。判断有没有登录看 `is_authenticated`。

项目自己的认证方式写类的导入路径，这个类无参构造，提供 `name` 和 `authenticate(request)`（普通函数或 `async def` 都可以，不需要等待就写普通函数），认出凭据时返回 `oldman.web.authentication.Authentication`，认不出返回 `None`（不要在这里回应请求，拒绝与否是权限层的事）。`authenticated_by` 按 `name` 放行，内置方式的子类换了 `name`，那里也要写新的名字。

```yaml
web:
  auth:
    authenticators: [session, apps.accounts.auth.DeviceTokenAuthentication]
```

`login_user()` 成功后，本次请求剩下的部分就是刚登录的用户；`logout_user()` 之后，凭 session 认证的请求变为匿名。关于「这个浏览器会话」的页面（会话资料、改自己的密码）只对已登录的 session 开放：用 `authenticated_session(request)` 取会话，其他方式认证的调用方得到 401。

## Bearer 访问令牌（JWT）

前后端分离的前端、移动端和其他服务，用 `Authorization: Bearer <令牌>` 请求头认证。启用方式是在认证方式里加上 `jwt`，并配置签名密钥：

```yaml
web:
  auth:
    authenticators: [session, jwt]
    jwt:
      secret: "至少 32 个字符的随机串"
```

令牌由 `oldman.web.authentication.issue_access_token(user, role_ids=...)` 签发，返回的 `AccessToken` 带有令牌、`expires_in` 和声明。令牌里是签发那一刻的用户快照（`sub` 为用户 id，另有用户名、显示名、staff、superuser，以及 `roles`：用户持有的角色 id，见[权限](permissions.md)），加上 `iat`、`exp`、`jti`；没有合法 `roles` 声明的令牌一律拒绝。读令牌不查库。只认 `Bearer`，大小写不限；`Token` 前缀和查询参数一律不认。

- 令牌缺失、格式不对、过期或密钥不符时，不在认证这一步拒绝，请求保持匿名，由权限层回 401。这样共享密钥的 Bearer 接口不会被误伤。
- 出示了 Bearer 令牌的请求，401/403 一律是 JSON，不跳转登录页。
- 令牌由客户端主动附加，浏览器不会自动带上，所以不校验 CSRF；同一请求若还带着已登录的 session，照常校验。
- SSE 只支持 session：浏览器的 EventSource 不能附加请求头。
- `session` 应排在 `jwt` 前面：两种凭据同时出现时由 session 决定身份。

**刷新令牌。** 访问令牌寿命短，客户端用刷新令牌换新的，不必重新登录。刷新令牌是随机串，Redis 里只存它的 SHA-256。每次登录开始一串：`issue_refresh_token(user_id)` 发出第一个，`rotate_refresh_token(token)` 每用一次换成同一串的下一个，旧的随即失效，新的从这一刻起活 `web.auth.jwt.refresh_token_ttl`。已经换掉的刷新令牌再被出示，说明有两方拿着同一串，分不清谁是原主，整串作废、都得重新登录；两个请求同时拿同一个令牌来换也按这条处理，只有一个成功。作废一串时，它已经换出去的访问令牌不收回，在访问令牌寿命内自然过期。`revoke_refresh_token(token)` 结束令牌所在的那一串，用于单个客户端注销。`refresh_token_user(token)` 只查令牌属于哪个用户、不用掉它：先查用户、做完检查再轮换，中途失败（比如数据库短暂故障）时客户端手上的令牌仍然有效，重试不会被当成重放。令牌路由就是这个顺序；登录后端返回停用账号时，取令牌同样回 401。

**取令牌、刷新与注销的接口。** 框架提供现成的三个接口，项目只决定「谁能拿令牌」：

```python
from oldman.auth import has_staff_access
from oldman.web.auth import TokenFlow

TokenFlow(accept_user=has_staff_access).register_routes(
    obtain_path="/api/token",
    refresh_path="/api/token/refresh",
    revoke_path="/api/token/revoke",
)
```

- `accept_user` 必填，没有默认值：登录页只放 staff 的站点，不能因为令牌接口忘了问就给所有账号发令牌。取令牌时问一次，每次刷新时按数据库里的最新用户再问一次；账号被停用、删除或不再符合时，下次刷新拿不到新令牌，那一串随之作废。
- 取令牌：请求体（JSON 对象或表单）里的 `username`、`password` 交给[登录后端](#session-和认证不是自动登录系统)核对。要核对别的字段时改 `credential_fields`；客户端多传的字段不会交给登录后端。失败次数与登录页共用同一套限流；成功后更新最后登录时间。
- 刷新：请求体带 `refresh_token`，返回新的一对，旧的刷新令牌随即作废。
- 注销：请求体带 `refresh_token`，结束那一串；请求头里若带着访问令牌，它也随之作废（生效时间见下面的“撤销”）。刷新令牌已经无效时同样回答成功。
- 三个接口都不写 cookie，不需要 CSRF 令牌（已标记 `csrf_exempt`）：别的网站能让浏览器向它们提交，但读不到返回的令牌。响应一律带 `Cache-Control: no-store`。
- 省略 `app` 时经 `oldman.web.router` 注册，路由名为 `<name_prefix>token_obtain`、`..._refresh`、`..._revoke`。签发令牌的服务必须配置 `web.auth.jwt.secret`；注册时不检查它，因为视图模块在导入时就调用 `register_routes`，而在没有服务运行的地方导入视图模块不能报错，所以缺了密钥要到第一次请求才报错。接受令牌的服务在认证方式里列出 `jwt`，只签发不接受的服务可以不列。

响应沿用框架统一的 JSON 外壳：

```json
{"error_code": 0, "message": "", "data": {"access_token": "…", "token_type": "Bearer", "expires_in": 900, "refresh_token": "…", "refresh_expires_in": 604800}, "actions": []}
```

| 情况 | HTTP 状态 | `error_code` |
| --- | --- | --- |
| 缺字段，或字段不是字符串 | 400 | 1000 |
| 凭据不对，或账号不在 `accept_user` 之内（两者回答相同，不透露密码是否正确） | 401 | 1401 |
| 失败次数超过登录限流 | 429，带 `Retry-After` | 1429 |
| 令牌存储（Redis）不可用 | 503 | — |

**撤销。** 用户改密码，或被停用、删除、改变启用/staff/超级用户标志后，框架的入口调用 `revoke_user_logins(request, user_id)`（完整清单见[安全边界](security.md#凭据会话和可信-html)），同时结束该用户的全部 session，并作废此前签发的全部访问令牌和刷新令牌：在 Redis（与 session 同一个安全存储）里记下截止时间，`iat` 不晚于它的访问令牌、登录时间不晚于它的刷新令牌一律拒绝，同一秒的也不例外。对访问令牌，做出撤销的 worker 立即拒绝；其他 worker 和其他服务最多晚 `web.auth.jwt.revocation_check_interval`（默认 1 秒），因为一个 worker 确认过没被撤销的令牌，在这段时间内不再问 Redis。这段时间里同一个令牌再来，服务器可以直接放行，不执行框架内置 `jwt` 的检查；项目自己的认证方式，包括 `JWTAuthentication` 的子类，轮到它们时照旧每次都问。要处处立即生效，把 `web.auth.jwt.revocation_check_interval` 设成 0，代价是每个带令牌的请求都等一次 Redis。令牌的签发时间按 JWT 惯例只精确到秒，分不清同一秒里的先后，所以撤销之后同一秒内签发的令牌也会被拒绝。框架自己没有「撤销后马上签发」的流程；项目自己的流程要在撤销后立即签发时，等到下一秒。截止时间保留到两种令牌中较长的寿命，此后更早的令牌本来也已过期。单个客户端注销时，`revoke_access_token(claims)` 按 `jti` 作废它出示的那一个访问令牌，记录保留到这个令牌本来过期为止。没有请求对象的地方（命令行、后台任务）用 `end_user_logins(user_id)`。没有配置 `web.auth.jwt.secret` 的服务不签发也不接受令牌，但照样写截止时间：只做 Admin 的后台停用账号或改密码后，API 服务签发的令牌也要失效。几个服务共用用户时，它们共用 `web.auth.jwt` 的两个有效期（截止时间按本服务的有效期保留）、同一个 Redis 和同一个 `core.namespace`，在任何一个服务上改密码都对所有服务生效；命名空间不同的服务看不到彼此的撤销记录。要问 Redis 而它不可用时，请求得到 503，不按「未撤销」放行。

## 服务与内部工具：调用方认证

其他服务、脚本、内网机器调用的接口，要问的不是“谁登录了”，而是“是哪个调用方”。下面这些认证方式认出的都是**调用方**，
不是用户：`request.ctx.user` 仍是匿名，`request.ctx.auth.caller` 是配置里的名字；接口用 `authenticated_by` 放行。

### API key

```yaml
web:
  auth:
    authenticators: [session, api_key]
    api_keys:
      monitor:
        secret: "一个足够长的随机串"
      legacy_bot:
        secret: "……"
        query_param: admin_secrets   # 也从这个查询参数读
        authorization: true          # 也接受 Authorization: Bearer <key>
```

- 调用方默认在 `X-API-Key` 请求头里带 key。某个 key 配了 `query_param` 才从该查询参数读——它会出现在访问日志、浏览器历史和 Referer 里，
  只给改不了请求头的老调用方用；配了 `authorization: true` 才接受 `Authorization: Bearer <key>`。
- 比较用恒定时间。两个名字不能共用一个 key，key 不能为空，列了 `api_key` 却没有任何 key 会在启动时报错。
- key 由客户端主动附加，浏览器不会自动带上，所以这种请求不校验 CSRF；同一请求若还带着已登录的 session，照常校验。
- 与 `jwt` 同时启用时，一个不是合法令牌的 Bearer 值由 `jwt` 放过、再交给 `api_key` 核对，两者不冲突。

### HTTP Basic

```yaml
web:
  auth:
    authenticators: [session, http_basic]
    http_basic:
      realm: "Internal"
      accounts:
        ops: "一个足够长的密码"
```

- 固定账号，给会说 HTTP Basic 的工具和机器用（监控抓取、curl、老系统）；账号名即 `request.ctx.auth.caller`。
- 密码按写的原样存放（settings 文件仅属主可读写）。用户名不能含冒号，密码不能为空；列了 `http_basic` 却没有账号时启动报错。
- 每个账号的用户名和密码都用恒定时间比较，哪一部分错都花同样的时间。
- 浏览器会记住 Basic 凭据并自动带上，所以照常校验 CSRF：机器客户端用 Basic 调用 POST 等接口时，要么给接口加 `csrf_exempt`，
  要么改用 API key。
- 只接受 Basic（没有同时列 `session`）的接口，未通过时返回带 `WWW-Authenticate: Basic realm="…"` 的 401，浏览器会弹出登录框；
  同时列了 `session` 时按登录页流程走，不弹框。

### IP 白名单

```yaml
web:
  trusted_proxies: ["127.0.0.1", "::1"]   # 服务在本机 nginx 后面；漏了这一行，下面的名单会放行所有访客
  auth:
    authenticators: [session, api_key, ip_allowlist]   # ip_allowlist 必须排最后
    ip_allowlist:
      local: ["127.0.0.1/32", "::1/128"]
      office: ["10.0.0.0/8", "127.0.0.1", "::1"]   # 代理自己的地址也要列上
```

- 按请求来自哪个网段认出调用方，条目名即 `request.ctx.auth.caller`。每个条目写单个地址或 CIDR 网段；网段带主机位（如 `10.0.0.1/8`）、
  写错的地址或空条目在加载配置时报错，不会被悄悄放宽；列了 `ip_allowlist` 却没有条目时启动报错。
- 同时检查两个地址，两个都落在**同一个条目**里才算：TCP 对端地址 `request.ip`，和按代理配置解析出的 `request.client_ip`。
  代理头任何客户端都能发，没设 `trusted_proxies` 时服务器对 `real_ip_header` 又不看是谁发的（见[客户端地址与代理](#客户端地址与代理)）；要求对端地址也在名单里，
  能直连服务端口的人伪造代理头也进不来。服务在反向代理后面时，条目里要把代理自己的地址和放行的客户端网段写在一起。
- 在反向代理后面，对端地址总是代理，名单管不管用要看 `request.client_ip` 是不是访客的真实地址。取不到访客地址时它退回成代理自己的地址，
  而代理就在名单里，**所有人都会被放行**。这是部署前提，框架检查不了，服务和代理两边都要设对：
  - 服务这边，可信代理和层数都要与实际相符，否则代理写对了也没用：
    - `trusted_proxies` 要列上代理连过来的每个地址，本机 nginx 可能从 `127.0.0.1` 连过来，也可能从 `::1`。列漏、列错，或者没列、
      也没设别的代理头设置，代理写的头就不算数。
    - 前面有几层代理，`proxies_count` 就设几，只有一层时可以不设。设少了，取到的是外层代理的地址，它落在名单的网段里时，经过它的访客都会被放行；
      设多了或设成 `0`，取不到访客地址，或者取到访客自己写的内容。
  - 代理这边：只列了 `trusted_proxies`，或者设了 `proxies_count` 时，必须把真实地址追加到 `X-Forwarded-For` 后面，nginx 要写
    `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`；设了 `real_ip_header` 时，必须用真实地址覆盖那个头。
    代理没写时，访客自带的头会原样转发，名单外的人写上一个名单内的地址就能进来。
- 必须排在 `web.auth.authenticators` 的最后，否则启动报错：排在前面时，一个从内网访问、带着登录会话的用户会被当成匿名的白名单调用方，
  登录态被遮住。
- 双栈监听（默认 `listen_host: "::"`）时 IPv4 调用方的地址是 `::ffff:a.b.c.d`，比对前先还原成 IPv4，所以条目里写 IPv4 形式。
  代理给的是匿名标识（如 `_hidden`）而不是 IP 地址时，请求不会被认出；但 `unknown` 等于没写，客户端地址退回成代理自己的，会被放行。
- 服务监听 unix socket（`listen_unix`，或 `native.worker_listen` 写成路径）时，经 socket 来的请求一律不会被认出：这种连接没有对端地址，
  `request.ip` 是空的，代理头写得对也一样。要用 IP 白名单，就让代理走 TCP 端口连服务，并把代理的地址列进 `trusted_proxies`。
- 浏览器每个请求都来自它所在的网段，所以照常校验 CSRF，与 HTTP Basic 相同。

### authenticated_by

```python
from oldman.web.auth import authenticated_by

@router.post("/internal/metrics", name="internal_metrics")
@authenticated_by("api_key", callers={"monitor"})
async def internal_metrics(request: Request):
    ...
```

- `authenticated_by(*methods, callers=None, login_url=None, response_mode=None)`：请求须是被列出的某种方式认出的。
- `callers` 限定调用方的名字（哪个 key），不限定用户：同时列出 `session` 或 `jwt` 时，已登录用户照常通过。
- 什么方式都没认出 → 401；被别的方式认出、或是没列出的调用方 → 403。列了 `session` 时，回答按页面的响应模式，与 `login_required` 相同
  （浏览器页面跳登录页）；否则一律 JSON，因为调用方是程序，列了 `http_basic` 时 401 带 `WWW-Authenticate` 质询。
- 回给程序的 401 不随语言翻译：`error_code` 是 1401，`message` 是设置 `web.auth.unauthenticated_message` 的文字（默认 `Authentication required`），
  客户端按错误码判断，要给人看的提示由客户端自己决定。`api_login_required` 也一样；`login_required` 和列了 `session` 的端点照旧翻译。
  页面自己的脚本调用的接口用 `login_required(response_mode="json")`：框架的前端组件会把 `message` 显示给人看。
- 权限入口的 JSON 401 是预先备好的文本，类型是 `HTTPResponse` 而不是 `JSONResponse`：响应中间件要改写它时按 `response.status` 判断、整个换掉，不能用 `update()`。

## 权限入口

从 `oldman.web.auth` 导入。它们先认出请求者，再决定放行还是拒绝，放行后视图里一定有 `request.ctx.user` 和 `request.ctx.auth`：

| 装饰器 | 检查 |
| --- | --- |
| `login_required(login_url=None, response_mode="auto")` | 已登录用户，不论凭什么认证 |
| `staff_required(login_url=None, response_mode="auto")` | 已认证且 staff |
| `superuser_required(login_url=None, response_mode="auto")` | 已认证、staff 且 superuser |
| `api_login_required()` | 已认证；给程序用，未登录回 JSON，文字固定，见 [authenticated_by](#authenticated_by) |
| `authenticated_by(*methods, callers=None)` | 由列出的某种方式认证；`callers` 限定调用方名字，见[调用方认证](#服务与内部工具调用方认证) |

`login_url` 省略时，未登录的浏览器被送到站点设置 `web.account.login_url`（默认 `/login`）；只有登录页不归站点设置管的宿主（例如挂在自己前缀下的内置 Admin）才需要显式传。

写在路由装饰器下面，例如 `@router.post(...)`、`@staff_required()`、`@csrf_protect()`、视图函数。权限需要覆盖数据、保存、删除和 Modal 内容接口，不只是页面入口。

未登录的浏览器 HTML 导航会 302 跳到登录页。JSON 或携带 `X-Requested-With: XMLHttpRequest` 的请求返回 HTTP 401，`data.login_url` 供公共 HTTP Client 处理。已登录但无权限返回 403。这些不是 HTTP 200 的业务校验错误。

对象级权限仍由业务查询保证。不能因为用户已登录，就信任 URL 中任何记录 ID。ExampleProject 教程采用所有登录用户共用的项目数据，不暗示已实现个人或租户隔离；添加私有业务时，应在列表和保存/删除对象查询中同时限定访问范围，而不是只隐藏操作按钮。

`HTTPMethodView` 从 `oldman.web` 导入，是服务器同名类（见[类视图](../oldman-server/blueprints-and-views.md#类视图)）的子类，在 `before_dispatch` 里加了登录协议与权限钩子：先认出请求者，所以方法和钩子里一定有 `request.ctx.user`；`require_authenticated` 为真时未登录走登录协议（401 或跳登录页），之后异步 `check_permission(request, *, method_name, route_kwargs)` 返回 `(allowed, message)`，拒绝时 403；`require_authenticated` 默认关闭、`check_permission` 默认允许，此时行为与服务器的原类相同。可使用 `as_view()` 注册。`check_permission` 在解析参数、打开数据库会话之前执行，放不查数据就能判断的规则：要 staff 就看 `request_user(request).is_staff`，要权限就 `await has_perm(...)`。Table、Chart 与 Select 的基类默认只要求登录，staff 或权限由端点自己加，组件里还有哪几层见[数据组件的权限分层](permissions.md#数据组件的权限分层)；内置 Admin 的表格把它的准入与模型权限写在 `check_permission`。直接调用实例 `get()` 不经过 `dispatch_request()` 的登录与 `check_permission` 检查，因此应用应使用 `as_view()`，或像内置 Admin 那样调用 `dispatch_request()`。

## CSRF

配置密钥不会自动保护所有 POST。业务 Web 服务在 `init()` 中创建一次 `StatelessCSRFManager(app)`；Admin 安装函数已处理这一步。

```python
from oldman.web.security.csrf import (
    StatelessCSRFManager, add_csrf_token, csrf_protect,
)
```

- 显示表单的 GET 用 `@add_csrf_token()`，把令牌写入 `request.ctx.csrf_token`。
- 改数据的 POST 用 `@csrf_protect()`；它会重新渲染表单时（例如校验失败）再加 `@add_csrf_token()`，否则那张表单里没有令牌，由浏览器直接提交时再送一次就是 403。
- Oldman Form 自动输出令牌隐藏字段。手写原生表单用 `{% csrf_token %}`。
- 缺少令牌、绑定不符、来源不是本站均为 403。抛出的是 `oldman.web.exceptions.CSRFFailure`（`Forbidden` 的子类，原有按 `Forbidden` 处理的代码不变）；HTML 错误页显示"页面已过期，或无法确认请求来自本站，请刷新后重试"，而不是"没有权限"，JSON 响应不变。
- 令牌自己没有期限（和 Django 一样），随它绑定的会话或 cookie 一起失效：表单开着多久都能提交，只要登录还在。密钥来自统一 Web security 配置。
- 令牌绑定到谁：已登录的请求绑定会话中间件记下的 SID，同一用户的另一个会话、退出后再登录都拿不到可用的旧令牌；匿名访客绑定一个只装随机 id 的 cookie（名字是 `web.security.csrf.cookie_name`，默认 `csrf_id`，和 Django 的 CSRF cookie 同理），别的访客的令牌对他无效，已登录用户的令牌拿到匿名请求上也不通过。
- 已登录时签发的令牌还同时记下浏览器的这个 cookie（和 Django 一样，CSRF cookie 比会话活得久）。表单一直开着、期间会话结束了（过期、在别处退出、被强制下线），提交时请求已是匿名，按 cookie 比对仍能认出是同一个浏览器，于是通过 CSRF，交给视图的登录检查，页面跳到登录页（接口回 401），而不是 CSRF 错误。已登录的请求只比对 SID，所以同一浏览器重新登录后，旧令牌照样失效；别的浏览器（cookie 不同）或不带 cookie 的请求不通过。代价是：不要求登录、但加了 CSRF 保护的接口，在会话结束后仍接受同一浏览器登录时打开的表单。
- 这个 cookie 只在请求生成过令牌（匿名或已登录）、而浏览器还没有有效 id 时发一次，由会话中间件在响应阶段按会话 cookie 的同一套策略写出（Domain、Secure、SameSite 相同，HttpOnly，Path `/`，有效期一年）；不生成令牌的请求（接口、静态文件、SSE）不发。服务端不存任何东西，匿名访客也不会因此落地 session。
- 没开 Session 的服务没有会话中间件，也就没有人写这个 cookie：匿名令牌不绑定，只靠 Origin 同源检查（这类服务没有能被伪造请求借用的浏览器登录态）。
- 登录后，登录前在别的标签页打开的表单令牌失效（改按 SID 比对），刷新即可。生成过令牌的页面 `cache_response` 不缓存：页面里的令牌只属于一个访客或一个会话。
- 校验只针对浏览器会自动带上的凭据：凭请求头里的令牌或 key 认证的请求（认证结果的 `ambient` 为假）不校验，跨站表单伪造不出这种请求；但只要同一个请求还带着已登录的 session，就照常校验。

`csrf_exempt` 只在 `web.security.csrf.enforce` 打开时有意义:那个开关会注册一个全局中间件,对每个状态改变请求校验 token,而被标注的 handler 跳过。开关关闭时保护是逐路由声明的(`@csrf_protect`),不加保护即等于豁免,这个装饰器不产生任何效果。

不要给普通业务表单加 `csrf_exempt`。外部 Webhook 等特殊接口需要明确的另一种请求认证，不属于教程默认路径。

### 可选:按请求解析时区

`oldman.web.middlewares.install_timezone(app)` 注册一个请求中间件,按 `X-Timezone` 头、
`timezone` cookie 的顺序解析调用方时区,写进 `request.ctx.timezone`;两者都没有时用
`core.time_zone`。**默认不注册**——多数服务不读这个值,不该为它在每个请求上花一次头查找和时区解析。
非法时区名回落到配置的默认值,不会抛异常。

## 跨域（CORS）

别的来源的页面要用脚本读本站的响应（例如前端单独部署在 `https://app.example.com`、调本站的令牌接口），在 `web.cors.origins` 列出那些来源；列表为空时（默认）关闭。字段与服务器的 CORS 设置一一对应（见[配置](configuration.md#跨域webcors)），由 WebApplication 原样交给服务器；oldman 不注册任何中间件，策略在启动时编好，每个请求不在 Python 里多做事。规则——来源的写法与子域名通配、每个响应的 `Vary`、错误页也带这些头、预检在路由之前回答、带凭据时任何头都不发 `*`——见服务器一章的[跨域（CORS）](../oldman-server/cors.md)。

`allow_credentials` 让列出的来源带着用户的 Cookie 读响应，等于把登录后的数据交给那些页面，所以不能和来源 `*` 一起用（加载配置时报错），只列自己信任的来源。CSRF 校验照常进行，跨域的表单提交仍要带令牌。

## 错误页面和内容协商

URL 里的主键来自浏览器，查不到是正常情况：在自己的事务里用 `await get_object_or_404(session, Model, object_id)`（来自 `oldman.web.shortcuts`）读对象，它读不到就抛 `NotFound`，交给下面的错误处理，不用每个视图写一遍“is None 就 raise”。需要自定义提示时传 `message=`。

WebApplication 已安装 `ErrorPageHandler`，默认 `settings.web.fallback_error_format: auto`。HTML 异常页面按下面顺序选择：

1. `errors/<status>.html`，通常是项目提供的模板。
2. `oldman/errors/<status>.html`，框架提供 403、404、500。
3. `errors/default.html`。
4. `oldman/errors/default.html`。

状态码只取自服务器自己的异常：要回别的状态，就抛 `oldman_server.exceptions` 里的 `NotFound`、`Forbidden` 等，或继承 `OldmanServerException` 写自己的。其他异常一律是 500，即使它带着 `status_code`，例如连不上的 Redis，或 HTTP 客户端报出的上游 404：那不是本站的状态。

框架自带的错误页只有一段内联 CSS，不加载任何前端产物，纯 API 服务和网站项目同样可用；品牌与标题用站点名 `site_name()`，“返回”链接：站点级错误页（`oldman/errors/*`）指站点根 `/`，dashboard 错误页（`oldman/dashboard/errors/*`）指 `account_urls(request).home`，即登录后的落地页；取色和字体回退与共享设计 token 一致，并跟随系统明暗。要让错误页带 Dashboard 外壳，按上面的顺序放项目自己的模板。模板上下文只有必要的 `request`、`status_code` 和 `description`，不把异常堆栈或敏感详情交给生产页面：`description` 只在异常自己带了 `page_description`（目前只有 `CSRFFailure`，内容是已翻译的处理建议）时有值，其他异常的消息不会出现在页面上。框架的 403 模板有 `description` 时显示它，否则显示"没有权限"；项目自己的 403 模板要用同样的写法才会显示这句建议。项目可自行加 `templates/errors/401.html`。Dashboard 脚手架提供 `errors/403.html`、`404.html`、`500.html`、`default.html`，它们独立继承框架 Dashboard 错误模板，修改一个不会要求复制整套处理器。

项目 `errors/default.html` 不会覆盖已经匹配到的框架专用 403/404/500；要定制它们需各放一个专用模板。若要统一覆盖所有框架默认样式，也可覆盖对应的 `oldman/errors/...` 路径。

异常处理器与公共权限拒绝辅助函数共用上述模板流程。`await permission_denied_response(request, response_mode)` 按已解析的模式返回 HTML 403 页面或标准 JSON 403；明确指定的模式不会再次被 Accept 覆盖。HTTPMethodView、staff/superuser 装饰器与 Admin 已接入，调用方需等待异步模板渲染。

视图自己 `return text(..., status=403)` 仍不会被全局改写成错误页面。API 错误保持 JSON/其内容协商格式；debug 模式的 500 保留服务器的调试行为。模板环境缺失或错误模板自身失败时会记录异常并退回服务器自己的错误页，不能据此声称任何情况下都必定显示自定义模板。

## HTML 的信任边界

Jinja 普通变量默认转义。Table 普通字符串转义，`Markup` 表示业务已经确认安全的 HTML。响应 `replace_html`、Modal 内容也是 HTML 接口，必须在服务器端转义不可信字段或清理允许的富文本。

Form 的 JSON `message` 和字段错误按文本显示；Feedback Action 的 `title/text` 也是文本。需要复杂业务 HTML，用模板和 `ReplaceHtmlAction`，不要把 HTML 塞入纯文本字段。Cookie flash、持久通知和响应 Feedback 是不同能力，不因名字像“消息”就共用一种显示约定。
