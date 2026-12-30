# Web requests, templates, and permissions

This chapter covers services using `WebApplication`. Read [the application lifecycle](applications.md) for configuration/App loading and [Demo HTML/JSON tables and Modal forms](../users/tutorial-dashboard.md) for complete wiring. Business excerpts come from EPG services/web.py, apps/dashboard/views.py, and apps/examples/session.py. Account pages use framework `oldman/web/auth`, without another tasks App.

Agents: before writing code, read the guide for the task: the [services and endpoints guide](../agents/create-service.md) for endpoints and routes, the [dashboard CRUD guide](../agents/dashboard-crud.md) for dashboard pages.

## Routes and request objects

The server is [oldman-server](../oldman-server/README.md). Its chapter explains how to write routes, requests, and responses themselves: see [routing](../oldman-server/routing.md), [requests](../oldman-server/request.md), and [responses](../oldman-server/response.md). This page covers only what oldman adds on top. Common public imports:

```python
from oldman.web import api_response, render_template, replace_html_response, router
from oldman_server import OldmanServer, Request, html, json, redirect
from oldman_server.response import BaseHTTPResponse
```

`oldman.web` holds only what oldman adds on top of the server. Import the request, the application, the response functions, and the HTTP exceptions (`NotFound`, `Forbidden`, and so on) directly from `oldman_server`.

In the `views.py` of an installed App, write `from oldman.web import router` and then use decorators such as `@router.get()` and `@router.post()`. Registry loads these views after the Web runtime exists. Do not import views in `apps.py`, model modules, or settings modules, and do not create another `OldmanServer`.

Every path with a GET route also answers HEAD, and every path with a route answers OPTIONS. The server answers these itself without registering extra routes; see [registering routes](../oldman-server/routing.md#registering-routes).

Importing a view module does not fail merely because no Web server exists yet. If this process's Web service has already created its application, registrations take effect immediately. Otherwise, registrations are saved until the Web service creates its application, then applied once before views load. This covers Shell, scripts that only call `bootstrap_service()`, App commands, and modules imported before service construction. In a process without a Web service, those registrations never take effect. Errors such as duplicate route names therefore surface when the application is created, still during startup.

`request.args`, `request.form`, and `request.files` are query parameters, form data, and uploads respectively, not interchangeable inputs. `TailwindForm.from_request()` reads forms/files without converting arbitrary JSON into fields. JSON APIs may validate dedicated input models through `msgspec.json.decode(request.body, type=...)`.

## Client addresses and proxies

`request.ip` is the address of the TCP peer. `request.client_ip` is the client address resolved according to the proxy settings, and it equals `request.ip` when there are no trusted proxy headers. The server chapter explains both under [client and server addresses](../oldman-server/request.md#client-and-server-addresses). Oldman uses them in these places: [the IP allowlist](#ip-allowlist) requires both addresses to fall in the same entry, and the IP recorded at sign-in and the rate limits for sign-in and password reset use `request.client_ip`. Security decisions should use only these two properties.

All proxy settings come from `settings.web`, and WebApplication passes them to the server in `init()`:

| oldman setting | Server setting |
| --- | --- |
| `trusted_proxies` (default empty) | `TRUSTED_PROXIES` |
| `real_ip_header` (unset by default) | `REAL_IP_HEADER` |
| `proxies_count` (unset by default) | `PROXIES_COUNT` |
| `forwarded_secret` (unset by default) | `FORWARDED_SECRET` |

For how the server parses proxy headers and why you need to configure `trusted_proxies`, see [proxy headers and the client address](../oldman-server/deployment.md#proxy-headers-and-the-client-address). When the last three are all unset, oldman decides what to read:

- `trusted_proxies` is listed: for connections from these proxies, the server takes the rightmost value of `X-Forwarded-For`, which is the one the proxy appended itself. This is the same as `proxies_count: 1`.
- It is not listed, but the service listens on a unix socket (`listen_unix`, or `native.worker_listen` written as a path): connections arriving through the socket are trusted, and the server likewise takes the rightmost value. Only local processes can connect to the socket, and `unix_socket_mode` limits which accounts may connect.
- It is not listed and the service listens on TCP: the server reads no proxy headers, and `request.client_ip` is the address of the connection.

When the server obtains a client address from a proxy header, `request.scheme` and `request.host` also come from `X-Forwarded-Proto` and `X-Forwarded-Host`, if those headers are present. CSRF origin checks and absolute URLs built from these properties change accordingly. These headers have no "rightmost value" to take: whatever the proxy forwards is used. The proxy must therefore set or clear them itself; see [reverse proxies and long-lived connections](../users/deployment.md#reverse-proxies-and-long-lived-connections).

As soon as any of the last three settings is set, the server does exactly what you wrote. With two layers of proxies, set `proxies_count: 2`. If the proxy sends only `X-Real-IP`, set `real_ip_header`, and make the proxy overwrite any header of the same name that the client sent instead of passing it through. `proxies_count: 0` means that X-Forwarded-For is not read. If `real_ip_header` or `proxies_count` is set while `trusted_proxies` is empty, anyone who can connect directly to the service port can use this header to forge an address, and the service logs a WARNING at startup. The client controls the leftmost value of `X-Forwarded-For` and can forge it. None of these settings guesses by "filtering out private addresses and keeping public ones".

`oldman.utils.http.first_public_ip(request)` provides that heuristic: read `FORWARDED_CLIENT_IP_HEADERS` in order and return the first globally routable IPv4/IPv6 address (`ipaddress.is_global`), otherwise a public peer address, otherwise `None`. Use it for error-tolerant logging/statistics, not authentication or access control. It does not overwrite `request.client_ip`.

## Custom middleware

Middleware is the server's middleware; there is no separate registration interface. For signatures, responding early, execution order, and exceptions in middleware, see [middleware](../oldman-server/middleware-and-listeners.md#middleware) in the server chapter. Request middleware, `async def fn(request)`, skips the view when it returns a response. Response middleware, `async def fn(request, response)`, can modify or replace the response. This section covers only where to register middleware in an oldman service and how it is ordered relative to the framework's own middleware:

```python
from oldman_server import Request, json
from oldman_server.response import BaseHTTPResponse


async def block_legacy_api(request: Request) -> BaseHTTPResponse | None:
    """Returning a response short-circuits request handling and skips the view."""
    if request.path.startswith("/legacy/"):
        return json({"error": "gone"}, status=410)
    return None


async def add_no_store(request: Request, response: BaseHTTPResponse) -> None:
    """Response middleware also runs after a short-circuited request."""
    response.headers.setdefault("Cache-Control", "no-store")
```

Register middleware in the service class's `init()` override: call `super().init()` first, then get the server application (`OldmanServer`) through `self.runtime_app`. The demo's `init()` override that installs CSRF and notification routes, shown in [the application lifecycle](applications.md#wiring-templates-and-base-capabilities), is this location:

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

When `super().init()` returns, the base class has installed messages, Session, Storage, SSE, and i18n according to their switches and has loaded the views. Request middleware that you register afterwards runs after Session and can read the open Session, as well as `request.ctx.locale`, `request.ctx.translations`, and `request.ctx.user`. Do not register middleware while importing `apps.py`, models, or views: the server application may not exist yet at that point, and views should not depend on import order to produce side effects.

When several middleware functions are registered at the same location, they follow the server's [execution order](../oldman-server/middleware-and-listeners.md#execution-order): a higher `priority` is on the outer layer, and at equal priority request middleware runs in registration order and response middleware in reverse registration order. The Session middleware installed by the base class uses the default `priority=0`, so request middleware that you register in `init()` runs after it by default. Pass a higher `priority` explicitly when your middleware needs to run before the Session is opened. Such middleware does not know yet who is calling: when the request brings a session cookie, reading `request.ctx.session` or `request.ctx.user` there, or calling `authenticate_request()`, raises an error instead of taking a signed-in browser for a visitor. The same holds when a request is answered before it reaches the Session, for example because middleware ahead of it refused the request or Redis could not be read: error handlers and response middleware that run then must not ask who is calling.

The framework's own middleware demonstrates this mechanism. Session registers middleware to open and save sessions in `oldman/web/session/__init__.py`. Only a request with a session cookie makes it read Redis, and it returns 503 directly if that fails. Settings control its installation. Do not register it again in service classes.

These two are registered with conditions (`needs_cookie`, `needs_ctx`). When a request has no session cookie and nothing uses the session, the server does not call them at all, so such a visitor costs almost nothing for Session. The session cookie therefore has to arrive in the `Cookie` header of the request: when a custom request class overrides `get_cookies()` to take it from elsewhere, the session is not read, and pages that use the session or require sign-in answer 500. Your own middleware can be registered the same way when it concerns only part of the requests; see [Run only when needed](../oldman-server/middleware-and-listeners.md#run-only-when-needed).

### Worked out on the first reading: the values on request.ctx

The language of a request (`locale`, `translations`), its session, its user (`user`, `auth`), and its one-time messages are worked out when somebody first reads them, and then stay on that request. A request that nobody asks for them pays nothing. Code that reads them sees no difference: they are there in request middleware, views, templates, error pages, and response middleware. The language comes only from the path, query parameters, cookies, and Accept-Language, independently of sign-in; see [which language a request uses](assets.md#which-language-a-request-uses).

`gettext()`, and `_()` in templates, need no request: they speak the language of the request being answered, also in streaming responses and in background tasks that the request started. Outside a request they return the source text. For another language, such as the recipient's, bind it with `bind_translations()`, which takes precedence.

A background task may run after the response has been sent, when the request may already be gone. If the task needs a value from `request.ctx`, take it in the view and pass the value, not the `request`:

```python
user_id = request.ctx.user.id
asyncio.create_task(rebuild_report(user_id))
```

A project can register its own once-per-request values in the same way, instead of writing middleware that every request pays for. The function that works the value out is an ordinary function and cannot wait. For something that has to wait, such as a database query, write request middleware or fetch it in the view:

```python
from oldman.web.context import on_first_read

app = self.runtime_app  # in the service's init(), after super().init()
on_first_read(app, "tenant", lambda request: tenants_by_host.get(request.host))  # a dictionary the project maintains
```

`request.ctx.tenant` is then worked out once, when it is first read. Middleware or a view may also write `request.ctx.tenant = ...` itself; what is written takes precedence. Register it in a `before_server_start` listener at the latest: requests may not see a value that is first registered after the server has started.

The type of `request.ctx` is the framework's, and a project cannot replace it: the language, the session, and the user live on it. A request class of the project can add attributes and methods of its own (write `self.runtime_app.request_class = ...` in `init()`, after `super().init()`), but if it overrides `make_context()`, the service raises `TypeError` when it starts. To put data on a request, write `request.ctx.<name> = ...`, or register it as above.

## Template environment

Each app has exactly one Jinja environment. `WebApplication.init()` builds it before it installs messages and Session and loads the views, so you do not need to enable anything. The project template directory (`settings.web.template.dir`) comes first and the framework's shared templates follow. Rendering is asynchronous, html, htm, and xml templates are autoescaped, and `url_for` is the app's `url_for` (replaced by the version with a language prefix when `i18n.use_i18n_path` is enabled). A changed template shows only after a service restart, unless `web.template.auto_reload` is on: then every render checks on disk whether the templates it uses have changed. When it is unset, the check happens if `core.debug` is on or the service was started in the Vite development mode (`web dev`, that is `OLDMAN_DEV=1`), so you usually need not think about it in development, and production pays no cost for it. When `web.auto_reload` is enabled, changes in the template directory also reload the service.

Templates may call async functions directly, and pay nothing for being able to: only a value that really has to be awaited is awaited, and everything else runs faster than in synchronous Jinja. There are four differences from Jinja. A `{% for %}` over an async iterator reads it to its end before entering the loop, so do not loop over a source that never ends. And a function called from a template must not leak `StopIteration` (usually a `next()` without a default): Jinja silently takes it for an empty value, here it is a `RuntimeError`. And do not keep a macro defined inside a loop to call it after the loop: the loop variable and `loop` are gone by then, and where Jinja takes `loop.index` for an empty value, this may be an error. And change the language (`bind_translations()`) before rendering, not from a function the template calls: the fixed messages of the template, block or macro being rendered stay in the language it began with.

Fixed messages also cost next to nothing: `{{ _("Save") }}` and `{{ _("On") if user.is_active else _("Off") }}` are translated and escaped once for each language and written as they are from then on. Everything else is still asked every time: messages with variables, `{% trans %}`, `ngettext`, `pgettext`, a message used as an argument, passed through a filter or assigned to a variable first (`{{ field(label=_("Name")) }}`, `{{ _("Save") | upper }}`), templates that are not escaped (such as the `.txt` of a mail), and a `_` or a catalog of the project's own.

The service's `init()` calls `super().init()` first and then gets this environment with `app_template_environment(app)` (`from oldman.web.template import app_template_environment`) to register the project's own template globals. In `init()`, the demo's [WebService](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/services/web.py) installs CSRF, notifications, `install_dashboard_templates`, and the account pages, in that order. `install_dashboard_templates` gets the environment this way and then registers the globals used by translation, bundles, and menus. Do not instantiate a Jinja Environment yourself, and do not read `app.ctx.template_environment` directly.

`settings.web.template.dir` selects the project template directory. Ordinary projects use one directory, without automatically searching every installed App's `templates/`. The demo organizes business templates under templates/pages and templates/partials.

Lookup order is the explicitly passed project directories, the existing environment loaders, and then the framework's shared templates. You can call `install_template_loaders(environment, another_directory)` again on an environment that is already set up, such as `app_template_environment(app)`. The new directory then comes after the existing project directories and before the framework templates, the same directory is not added twice, and cached templates are discarded. Users can override a shared template by placing a file at the same relative path in the project directory, such as `templates/oldman/forms/default/message.html`. Component rendering also reuses the template environment associated with the request, rather than maintaining a separate theme.

To override only part of a page, inherit its framework original. Prefix `framework:` searches only framework directories: shared templates and registered framework App directories such as installed Admin. Project `templates/oldman/dashboard/account/login.html` can use `{% extends "framework:oldman/dashboard/account/login.html" %}` and override `auth_description`. Ordinary parent names in originals, such as `base.html`, still prefer project directories. Jinja caches by name; restart after adding overrides. For all templates, use `./run.sh <service> templates copy` (see [CLI reference](cli.md)). Framework Apps register directories through `oldman.web.template.add_framework_template_dir(environment, directory)`; `framework_template_dirs(environment)` returns the list.

#### Replace the brand mark

The mark in the sidebar, on the sign-in and password-reset pages, on site error pages, and on dashboard error pages comes from one template, `oldman/brand_mark.html`; the built-in Admin uses it too. Put a file with the same path in your project, `templates/oldman/brand_mark.html`, and restart the service: all of these places show your mark, with no frontend build. The file holds only the mark itself, an inline SVG, an `<img>`, or a `<picture>`:

```html
<img src="/static/brand/logo.svg" alt="">
```

The framework supplies the box around it, 1.5rem square, and scales the mark to fit. Leave `alt` empty, because the site name stands next to the mark. An inline SVG can follow the light and dark themes through shared variables such as `var(--om-brand-tile)`; an SVG inside an `<img>` cannot read the page's variables. A `<picture>` can hold one image for light and one for dark, but it chooses by the system's setting and does not follow the theme switch on the page. Error pages load no frontend build and know only the variables written in the page itself, so give each variable a fallback, for example `var(--om-brand-tile, #0f172b)`. The name beside the mark is `core.site_name`, or `site_title` in the Admin.

Do not confuse a full HTTP response with HTML content. `render_template(template_name, status=200, headers=None, content_type="text/html; charset=utf-8", app=None, environment=None, context=None, *, template_source="")` returns an HTTP response. Pass exactly one of `template_name` and `template_source`; passing both or neither raises `ValueError`. The current request is written as `request` into the `context` you pass in (`{% csrf_token %}` and the shell partials read it from there), and `environment` defaults to the app's environment. This home page entry point comes from the demo's [apps/dashboard/views.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/dashboard/views.py). The original module imports router, Request, `login_required`, and render_template, and `dashboard_page_context()` is in the same file:

```python
@router.get("/", name="dashboard")
@router.get("/dashboard", name="dashboard_alias")
@login_required()
async def dashboard(request: Request):
    """Render actual business statistics for all signed-in accounts, as in the scaffold; no personal data."""
    return await render_template("pages/dashboard.html", context=await dashboard_page_context(request, "dashboard_overview"))
```

In contrast, `oldman.web.template.render_component_template(owner, template_name, context)` is a public interface that returns `Markup` content; it uses `owner.request` to get the current environment. The Form and Table renderers use it, and business code can use it for its own component templates. It does not send an HTTP response by itself. To render a fragment in a view function, use `await render_fragment(request, template_name, **context)`: it renders with the template environment the application has installed and returns `Markup`, and `request` enters the context automatically. The demo's Modal renders its initial content this way and then assembles the title/html JSON; see [the Modal tutorial](../users/tutorial-dashboard.md#4-modal-only-loads-content) for the code. When you already have a Jinja template and only need a string, use `await render_to_string(template, context)`: it calls `render_async` if the environment is asynchronous and `render` if it is synchronous, and every place in the framework that renders a template goes through it. Views must not read `app.ctx.template_environment` directly; use `app_template_environment(app)` when you need the environment. All template environments have three shell globals: `current_language(request)` and `language_menu_items(request)` (`oldman.web.i18n`, used by the language menu and `<html lang>`), and `csrf_token_for(request)` (`oldman.web.security.csrf`, used by the `csrf-token` meta tag). `oldman/dashboard/partials/language_switcher.html` uses them when you pass no arguments, and renders nothing when there is only one language. In addition, `site_name()` returns the site name shown to people (`core.site_name`, or `core.app_name` when it is unset), and the branding of error pages, authentication pages, and the dashboard sidebar (when `dashboard_sidebar` receives no `brand_name`) uses it. The context you pass in must still provide the variables the template needs. In an asynchronous Jinja template you can call an asynchronous method with `{{ form.render() }}`; in Python you must write `await form.render()`.

## Session and authentication are not automatic sign-in systems

```yaml
web:
  session:
    enabled: true
    redis_alias: SESSION
```

Enabled Session automatically installs WebApplication read/write middleware. Connections come from service `settings.redis`; there is no production Memory Session. Session Redis reads/writes failing return 503 rather than pretending anonymous success.

Session middleware also lets subsystems use the Session Cookie policy: `Session.get_session_manager(request).send_cookie(request, name, value, max_age=...)` schedules a Cookie for response processing after session save, including unchanged sessions skipped for saving. Domain, Secure, and SameSite match Session, with HttpOnly enabled. `opened_session_id(request)` returns the request's recorded SID or None on handcrafted requests bypassing middleware. `send_cookie` requires a middleware-processed request. Anonymous CSRF Cookies use this mechanism, below.

Demo [apps/examples/session.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/session.py) imports SessionData/get_session_data from oldman.web.session and Request from oldman.web.request. Its original class/accessor follow. WebService.SESSION_MODEL selects this subclass:

```python
class DashboardSessionData(SessionData, kw_only=True):
    """Keep an application-specific Session type without duplicating base fields."""


def dashboard_session(request: Request) -> DashboardSessionData:
    """Return this application's concrete request Session model."""
    return get_session_data(request, DashboardSessionData)
```

`SessionData.user_id` is `int | None`. Session data also includes username, display name, sign-in IP and time, and snapshots of the active, staff, and superuser flags. Add custom fields through a subclass and select it with the service's `SESSION_MODEL`. Reading a Session does not query the user database every time. After changing user permissions, revoke the affected Sessions to invalidate their old authorization snapshots. Framework entry points accepting user IDs, including session storage, token issuance and revocation, and user services in `oldman.auth`, accept only `int` itself. Subclasses such as `bool` and `IntEnum` raise TypeError: user IDs are rendered as text in Redis keys and token claims, and a subclass's text may differ from the number it represents. `oldman.security.require_user_id()` enforces this rule centrally.

To check sign-in credentials, call `oldman.web.auth.authenticate_credentials(request, username=..., password=...)`. It tries the login backends in `web.auth.login_backends` order, and the first backend to recognize the credentials decides the result. By default, the only backend is the built-in `users`, which delegates to `oldman.auth.authenticate_user` to check that the user exists, is active, and has the correct password, without requiring staff status. Regardless of which backend recognizes the credentials, `authenticate_credentials` rejects inactive accounts. Every sign-in requires an active account, so `request.ctx.user` contains only active users. Sites can add their own conditions; the built-in Admin also requires staff status. A sign-in view of your own that needs to know who was refused passes `accept_inactive=True`: an inactive account with correct credentials is then returned too, and the view checks `user.is_active` itself. To configure a custom login backend, supply its class import path. The class must take no constructor arguments and provide `name` and `async authenticate(request, **credentials)`. It should read only keywords it recognizes, such as `token=` for device sign-in. It returns `None` if it does not recognize the credentials, or the User to sign in if it does.

The demo does not reimplement sign-in. Account pages use framework `LoginFlow` below without `accept_user`, like dashboard scaffolds. All active users may sign in and access pages; only permission examples add `staff_required` or role checks. Ordinary business sites need not inherit Admin's staff restriction.

Sign-in forms, user filters, and user creation and editing ModelForms come from `oldman.web.auth`: `LoginForm`, `UserFilterForm`, `user_create_form_class(User)`, and `user_edit_form_class(User)`. The user list comes from `oldman.web.auth.UserTable`, which lists emails and flags for all accounts and requires `auth.users.view` in its own `check_permission`; superusers hold that permission. Subclasses supply only `model`, the route name, and `object_url(row, action)`. The cell and row-menu helpers `user_cell_value` and `user_row_actions` can also be used separately. User-management self-protection rules, `set_user_active`, `validate_user_delete`, and `UserManagementError`, come from `oldman.auth`. Only superusers may manage staff and superuser accounts. `oldman.web.auth.can_manage_user(request, target=None, *, makes_privileged=False)` enforces this rule. Bound user forms check the operator through their request and reject non-superusers who create or edit privileged accounts or select either flag. Delete, activation, and password views that do not use these forms call `can_manage_user(request, user)` after fetching the user, as both the built-in Admin and `UserManagementFlow` do. After changing a password, active state, flags, or roles, or deleting an account, call `await finish_user_change(request, user_id, login_url=...)` to end that account's sign-ins. When the account belongs to the operator, it returns a response explaining that they must sign in again and redirecting to `login_url`; return that response directly. Otherwise it returns None. Use `user_change_text(change, username=..., request=request)` for consistent success messages. Row-menu status and deletion modals come from `oldman.web.auth.user_status_modal_response(request, user, action=...)` and `user_delete_modal_response(...)`. Views only fetch users by ID and provide the form's POST URLs. Pass `None` for a missing user to receive a 404 modal response. Projects and Admin share these helpers. Dashboard and Admin sign-in submissions use the same handler installed by `LoginFlow` below. The following is its original code from `register_routes()` in `oldman/web/auth/login.py`, with method indentation removed. form_value, remember_me_requested, login_error_url, login_user, and safe_next_url come from `oldman.web.auth`. safe_next_url accepts only same-site paths and rejects external URLs, `//host`, backslashes, and control characters. `authenticate_credentials` is described above. `self.limiter()` counts failed sign-ins against Auth's `login` limits. `redirect` comes from `oldman_server`, the CSRF decorators from the framework. This handles native sign-in submission, rather than JSON Form submission. `localized_path` (`oldman.web.i18n.paths`) adds the language prefix to an address when the language is part of the path; `is_authenticated` is the `register_routes()` parameter of the same name:

```python
# sign_in below checks the token.
@csrf_exempt
async def login_submit(request: Any):
    requested_next = form_value(request, "next", str(request.args.get("next", "") or ""))
    next_url = safe_next_url(requested_next, localized_path(request, self.home_path))
    # Another tab has signed in since this form was opened, so the form's token no longer fits.
    # Redirect at once, as GET does, ignoring the submitted account and password; this only redirects and changes no state, so CSRF need not be verified first.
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

With two sign-in pages open in the same browser, after signing in on one, submitting the form on the other redirects straight to `next`, the same as reopening the sign-in page, ignoring the account and password in the form. That form's token was issued before sign-in and no longer matches, so whether the browser is signed in is checked first and CSRF after; this step only redirects and changes no state.

`user` is the authenticated real User. `login_user()` uses `session_data_for_user()` with the request's Session type (DashboardSessionData in the demo), remember-me expiry, and proxy-aware IP. It creates the sign-in and writes a Cookie. By default the sign-in is exclusive: all of this person's other sign-ins end, including those in other services sharing the same set of Sessions. To let the same person stay signed in on several devices at once, pass `exclusive=False`; you can also decide per person, for example `exclusive=user.is_staff` restricts only staff. Both ways end the session this browser had before, so after switching to another account, the previous person's session does not remain on the server. `await logout_user(request, "/login")` calls `Session.logout_session` and schedules Cookie removal. Force sign-out with `await session_manager.force_logout_user(user_id)`. These are server operations; deleting a browser flag is not sign-out. Wrong passwords return to GET sign-in with an error and fresh CSRF. Expired CSRF follows the 403 flow below; do not bypass it as a password error.

## Ready-made account flows

Do not handwrite sign-in, sign-out, profile pages, user management, and role management for every site. `oldman.web.auth` provides three flows, and the roles App provides `RoleManagementFlow` (`oldman.apps.roles.management`). They all have the same shape as `PasswordResetFlow` under [password reset](security.md#password-reset-tokens): a dataclass accepts page paths and optional `auth_settings` and `db_manager`, defaulting to the installed Auth App's settings and the process database manager. `register_routes(app=None, *, render=None, template_prefix=None, name_prefix="")` installs routes. Supply either `render=`, an `async def render(request, page, /, **context)` function returning a response, or `template_prefix=`, which renders `<template_prefix>/<page>.html`. Supplying both or neither raises `ValueError`. Omitting `app` registers through `oldman.web.router`. All route names carry `name_prefix`.

| Flow | Routes | Pages and context | Access |
| --- | --- | --- | --- |
| `LoginFlow(login_path, logout_path, home_path, password_reset_path=None, accept_user=None, explain_refusal=None, rate_limit=None, exclusive=True, ...)` | GET/POST `login_path`, GET `logout_path`; names `login`, `login_submit`, `logout` | `login`: `login_form`, `login_url`, `next_url`, `login_error`, `password_reset_url` | Active accounts; optional `accept_user(user)` adds site restrictions, rejecting identically to wrong passwords; to give the reason, see [below](#explaining-why-an-account-cannot-sign-in). Signed-in browsers that open the sign-in page or submit the sign-in form go directly to `next` (checked by `register_routes(is_authenticated=...)`; by default, whether `request.ctx.user` is signed in, whichever method recognized them). Failed sign-ins count against Auth `login` `ip_limit`/`username_limit`; excess returns 429. `exclusive=False` lets one account stay signed in on several devices at once; to decide per person, write your own sign-in view that calls `login_user()` |
| `AccountFlow(profile_path, login_path, logout_path, language_path, notification_routes=None, user_events_path=None, ...)` | The profile page is at `profile_path`. Users change their own passwords through `<profile_path>/password-modal` and `<profile_path>/password` (to use other addresses, subclass the flow and override `password_modal_path` and `password_path`). POST `language_path` saves language preferences and is the sole writer of language Cookies. When `notification_routes` is supplied, the notification center is installed at its `center_url`. When `user_events_path` is supplied and `web.sse.enabled` is on, the flow installs user SSE and `register_routes` returns that path; otherwise it returns None. | `user_session` receives `session_profile`, `session_path`, `password_modal_path`, and `logout_path`. `user_notifications` receives `notification_center_content`. | `register_routes(allow=...)` determines access and requires sign-in by default. Denied signed-in requests receive 403; anonymous requests follow the sign-in protocol. Language preferences are open to all visitors, so language switching also works on sign-in pages. |
| `UserManagementFlow(base_path, login_path, user_model=None, ...)` | List `base_path`, data `<base_path>/table`, new `<base_path>/new`; accounts `<base_path>/<id>/edit`, `/password`, `/status`, `/delete`; content `/password-modal`, `/status-modal`, `/delete-modal`; data route name `users_table` | `users/index`: `table`, `filter_form`, `users_url`, `new_url`; `users/form`: `form`, `user` (None on creation), `action`, `users_url` | View/add/change (edit/password/active)/delete require `auth.users.view`, `.add`, `.change`, `.delete`; superusers hold all. `can_manage_user` additionally applies |
| `RoleManagementFlow(base_path, login_path, db_manager=None)` | The role list is at `base_path`, table data at `<base_path>/table`, and the creation page at `<base_path>/new`. Each role can be edited at `<base_path>/<id>/edit` and deleted through `/delete`; `/delete-modal` loads the deletion modal content. The table-data route is named `roles_table`. | `roles/index` receives `table`, `roles_url`, and `new_url`. `roles/form` receives `form`, `role` (None on creation), `action`, and `roles_url`. | Viewing, adding, changing, and deleting roles respectively require `roles.view`, `.add`, `.change`, and `.delete`; superusers hold all four permissions. The form uses `RoleForm`. Non-superusers must already hold any permission they newly add. Saving and deleting maintain role cache keys in the same order as Admin. If Redis is unavailable, the response is 503 with a permission-storage error; a failed deletion deletes nothing. Deleting a role does not end anyone's sign-in. If the supplied `app` has no roles App installed, `register_routes` raises an error. |

### Explaining why an account cannot sign in

When the password is right but the account may not sign in (it is inactive, or `accept_user` refuses it), the sign-in page says only "Invalid username or password." by default: giving the reason tells whoever is trying passwords that this one is right. When a site decides that its users should know the reason, for example because they have not confirmed their email address yet, it passes `explain_refusal`:

```python
async def explain_refusal(request, user) -> str | None:
    if not user.is_active:
        return gettext("This account is switched off. Write to us if you think that is a mistake.", request=request)
    return None


LoginFlow(..., explain_refusal=explain_refusal).register_routes(app, template_prefix=...)
```

The framework calls it only when the password is right, never for a wrong password or an unknown account. The text it returns is shown on the sign-in page with status 403; with None the page still says "Invalid username or password." It is an async function and may do other work along the way, such as sending the confirmation message again; limiting how often is then up to you. Such a sign-in counts as a failure, like a wrong password. `TokenFlow`, which issues tokens, has no such parameter and answers as before.

A login backend of your own that should have its inactive accounts explained too returns them when it receives `accept_inactive=True` and the credentials are right, as the built-in `users` does; the backends after it are then not asked.

To keep an operation log for user and role management, or to write to other tables along with a change, give either flow an `on_change`:

```python
async def log_change(request, session, change, target) -> None:
    session.add(OperationLog(operator_id=request.ctx.user.id, action=change, target=f"{type(target).__name__}:{target.id}"))


UserManagementFlow(base_path=users_url, login_path=login_url, on_change=log_change).register_routes(app, template_prefix=...)
RoleManagementFlow(base_path=roles_url, login_path=login_url, on_change=log_change).register_routes(app, template_prefix=...)
```

`OperationLog` is the project's own model. `change` is `created`, `saved`, or `deleted`, and for users also `password`, `enabled`, or `disabled`. `target` is the user or the role; a new one already has its id. The function runs in the change's own transaction, before the commit, with the same `session`. If the change is not committed, neither is what the function wrote, and an exception it raises undoes the change. It is not called when the form is refused or the operator lacks the permission. Its type is `oldman.web.auth.ChangeHook`. The built-in Admin's user and role pages do not use these flows and do not call it.

All sign-ins require active accounts. Built-in Admin adds staff through `accept_user`; dashboards admit all active users by default. Use `staff_required` for staff-only pages or `require_perm` for individual permissions (see [permission entry points](#permission-entry-points)).

Built-in Admin, dashboard scaffolds, and the EPG demo use these flows. Admin ([oldman/apps/admin/site.py](https://github.com/alexliyu7352/oldman/blob/main/oldman/apps/admin/site.py)) mounts beneath its own prefix and adds menu context through `render=`. Its original sign-in setup:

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

Dashboard paths come from [account-page addresses](configuration.md#account-page-addresses):

| Parameter | Setting |
| --- | --- |
| `LoginFlow` `login_path`, `logout_path`, `home_path`, `password_reset_path` | `web.account.login_url`, `logout_url`, `login_redirect_url`, `password_reset_url` |
| `AccountFlow` `profile_path`, `login_path`, `logout_path`, `language_path`, `user_events_path` | `web.account.profile_url`, `login_url`, `logout_url`, `i18n.preference_url`, `web.account.user_events_url` |
| `AccountFlow` `notification_routes` | Return from `oldman.web.messages.notifications.init_app(app)` when notifications are installed |
| `UserManagementFlow` `base_path`, `login_path` | `web.account.users_url`, `login_url` |
| `RoleManagementFlow` `base_path`, `login_path` | `web.account.roles_url`, `login_url` |
| `PasswordResetFlow` `base_path`, `login_path`, `home_path` (see [password reset](security.md#password-reset-tokens)) | `web.account.password_reset_url` (omit flow when unset), `login_url`, `login_redirect_url` |

For a dashboard, `startproject` generates `apps/accounts/routes.py` with four flows wired according to this table: sign-in, profile and notifications, user management, and role management. The service calls it in `init()`. To restrict sign-in to certain accounts, pass `accept_user` to `LoginFlow`; to support password recovery, install `PasswordResetFlow` alongside it. The EPG demo's [apps/accounts/routes.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/accounts/routes.py) is this same source with `PasswordResetFlow` added at the end. See [dashboard scaffold scope](assets.md#dashboard-scaffold-scope) for the rest of the scaffold.

Install flows in the service's `init()` after `super().init()`, at the same location as `install_admin`; `app` is `self.runtime_app`. Setting `template_prefix="oldman/dashboard/account"` uses the bundled dashboard account pages. Sign-in and password-reset pages (`PasswordResetFlow` uses `oldman/dashboard/account/password_reset`) inherit `oldman/dashboard/account/auth_base.html`, which wraps the shared standalone authentication page `oldman/auth/base.html`. They have no sidebar or top bar, use `data-om-page="login"`, and load the project's `app_main_bundle`. Profile, notification-center, user-management, and role-management pages inherit the project's own `base.html`. Override same-name templates in the project directory or inherit `framework:` originals to change part of a page; see [template environment](#template-environment). In the browser, `startDashboard` uses `AuthPage` to mount authentication pages; see [the frontend reference](frontend.md#framework-startup-entry-point).

Account links in project templates use the template global `account_urls(request)`, rather than hardcoded paths. It returns `home` (`web.account.login_redirect_url`, the destination after sign-in), `login`, `logout`, `profile`, `users` (`web.account.users_url`, user management), `roles` (`web.account.roles_url`, role management), `password_reset`, `user_events` (populated only when `web.sse.enabled` is on), and `notifications` (`{"center": ..., "topbar": ...}` when notifications are installed, otherwise None). The earlier sign-in submission handler is installed by `LoginFlow`: validation of `next`, error display, rate limits, and remember-me handling are all part of the flow, so sites do not rewrite them.

## Request authentication: request.ctx.user

When the service enables Session or lists methods in `web.auth.authenticators`, the answer to "who is making the request" occupies two fixed locations regardless of credentials:

- `request.ctx.user`: a signed-in user snapshot (`id`, `username`, `display_name`, `is_staff`, `is_superuser`, `role_ids`, and true `is_authenticated`), or an anonymous user with false `is_authenticated` and all permission flags false. It is a snapshot taken at authentication time, rather than a database row; reading it does not query the database. Fetch the full User by `id` when needed.
- `request.ctx.auth`: recognized authenticator (`method`, such as `"session"`), or `None` when anonymous.

```python
@router.get("/me", name="me")
@login_required(response_mode="json")
async def me(request: Request):
    return json({"id": request.ctx.user.id, "via": request.ctx.auth.method})
```

Authenticators are tried in `web.auth.authenticators` order. The first one recognizing credentials decides; if none does, the request is anonymous. Without an explicit setting, only `session` is used when Session is enabled, otherwise none; listing `session` without enabling Session fails startup.

**Identification happens only when asked.** Apart from `session`, authenticators do not run on every request first. They wait until an endpoint asks, and a request is identified only once. Every place in the framework that needs to know who is making the request asks by itself: the decorators under [permission entry points](#permission-entry-points), `HTTPMethodView`, `has_perm`, CSRF validation, the MCP route, the sign-in and account pages, and the built-in Admin. An endpoint with a permission check therefore needs nothing extra. A public endpoint without one pays nothing for authentication, but you must know whether `request.ctx.user` is there:

| Service | `request.ctx.user` in a public endpoint (no permission check) |
| --- | --- |
| Session enabled | Present on every request: the signed-in Session user, otherwise an anonymous user |
| Session not enabled | Absent. Reading it raises `AttributeError`; it is not silently treated as anonymous |

When a public endpoint also wants to know who is calling (for example, to show more to someone with a key), ask first. After that, `request.ctx.user` and `request.ctx.auth` always have a value: anonymous and `None` when nobody is recognized:

```python
from oldman.web.authentication import authenticate_request


@router.get("/channels", name="channels")
async def channels(request: Request):
    auth = await authenticate_request(request)
    return json({"caller": auth.caller if auth else None, "signed_in": request.ctx.user.is_authenticated})
```

The same applies when Session and other methods are enabled together: until a public endpoint asks, `request.ctx.user` reflects only the Session, and a user arriving with a Bearer token is still anonymous there.

A request middleware that acts on who is calling also asks first and then reads `request.ctx.user`. It may replace the answer too: the permission checks, class-based views and `has_perm` that follow go by the user written on `request.ctx.user`, and no authentication method is asked again.

```python
from oldman.web.authentication import authenticate_request, record_authentication

app = self.runtime_app  # in the service's init(), after super().init()


@app.on_request
async def turn_away_suspended(request: Request):
    await authenticate_request(request)
    if request.ctx.user.id in suspended_ids:  # a set the project maintains
        record_authentication(request, None)
```

`record_authentication` replaces the user (`request.ctx.user`) and how the request was authenticated (`request.ctx.auth`) together. Changing only one is not enough: `authenticated_by` and MCP endpoints look at `request.ctx.auth`, every other check at `request.ctx.user`. Always ask before replacing the answer; otherwise the result depends on which methods are enabled. Such a middleware has every request recognized first, including those to public endpoints.

A project may put an object of its own, such as the user's database row, on `request.ctx.user` for its views; permissions still go by whoever the methods recognized. To tell whether somebody is signed in, read `is_authenticated`.

Custom authenticators use class import paths. Each class takes no constructor arguments, provides `name` and `authenticate(request)` (a plain function or `async def`; write a plain function when nothing needs awaiting), and returns `oldman.web.authentication.Authentication` when it recognizes credentials, otherwise `None`. Do not respond to the request here; rejection belongs to the permission layer. `authenticated_by` admits by `name`, so when a subclass of a built-in method changes its `name`, use the new name there too.

```yaml
web:
  auth:
    authenticators: [session, apps.accounts.auth.DeviceTokenAuthentication]
```

After successful `login_user()`, the rest of the request sees the new user. `logout_user()` makes Session-authenticated requests anonymous. Browser-session pages (profile/self-password) accept only authenticated Sessions. `authenticated_session(request)` retrieves one; other authenticator types get 401.

## Bearer access tokens (JWT)

Separate frontends, mobile clients, and other services authenticate through the `Authorization: Bearer <token>` header. Add `jwt` to the authenticators and configure a signing secret:

```yaml
web:
  auth:
    authenticators: [session, jwt]
    jwt:
      secret: "a random string of at least 32 characters"
```

`oldman.web.authentication.issue_access_token(user, role_ids=...)` issues a token and returns an `AccessToken` containing the token, `expires_in`, and claims. The claims snapshot the user at issuance: `sub` holds the user ID, and the snapshot also includes the username, display name, staff and superuser flags, and the user's role IDs in `roles` (see [Permissions](permissions.md)). It also includes `iat`, `exp`, and `jti`. Tokens with missing or invalid `roles` claims are rejected. Reading a token does not query the user database. Authentication accepts only the `Bearer` prefix, regardless of case; it accepts neither the `Token` prefix nor query parameters.

- Missing, malformed, expired, or wrong-key tokens leave authentication anonymous, allowing permission layers to return 401 instead of rejecting during recognition. This avoids interfering with shared-key Bearer endpoints.
- Bearer-presenting requests always receive JSON 401/403, not sign-in redirects.
- Clients explicitly attach tokens; browsers do not send them automatically, so CSRF is skipped. A signed-in Session on the same request still requires CSRF.
- SSE supports Session only: browser EventSource cannot attach headers.
- Put `session` before `jwt`, so Session decides identity when both credentials appear.

**Refresh tokens.** Short-lived access tokens are renewed with refresh tokens without another sign-in. Refresh tokens are random strings stored in Redis only as SHA-256 digests. Each sign-in begins a family: `issue_refresh_token(user_id)` issues the first; `rotate_refresh_token(token)` replaces each used token with the next, invalidating the old one. New expiry starts at rotation using `web.auth.jwt.refresh_token_ttl`. Reuse indicates two parties sharing a family without a trustworthy owner, so the entire family is revoked and both must sign in again. Concurrent refreshes follow this rule: only one succeeds. Family revocation does not retract already issued access tokens; they expire naturally. `revoke_refresh_token(token)` ends one family's client sign-in. `refresh_token_user(token)` looks up ownership without consuming it: fetch/check users before rotation, so intermediate failures such as transient database outages leave tokens usable and retries are not treated as replay. Token routes follow this order. Inactive users returned by login backends get 401 during token issuance too.

**Obtain, refresh, and revoke endpoints.** The framework provides three endpoints; projects decide who may obtain tokens:

```python
from oldman.auth import has_staff_access
from oldman.web.auth import TokenFlow

TokenFlow(accept_user=has_staff_access).register_routes(
    obtain_path="/api/token",
    refresh_path="/api/token/refresh",
    revoke_path="/api/token/revoke",
)
```

- `accept_user` is required without a default. A staff-only site's token endpoint must not accidentally issue tokens to everyone. It runs at issuance and every refresh against the latest database user. Deactivated, deleted, or no-longer-eligible accounts receive no new token at next refresh and their family is revoked.
- Obtain: pass request-body JSON/form `username` and `password` to [the sign-in backend](#session-and-authentication-are-not-automatic-sign-in-systems). Change `credential_fields` for other credentials; extra client fields are not forwarded. Failures share sign-in-page limits; success updates last sign-in time.
- Refresh: body `refresh_token` returns a new pair and invalidates the old refresh token.
- Revoke: body `refresh_token` ends its family; any access token presented in the header is revoked with it (see "Revocation" below for when this takes effect). Already invalid refresh tokens still return success.
- None writes Cookies or requires CSRF (all are `csrf_exempt`). Other sites can submit browser requests but cannot read returned tokens. Every response has `Cache-Control: no-store`.
- When `app` is omitted, routes are registered through `oldman.web.router` with the names `<name_prefix>token_obtain`, `..._refresh`, and `..._revoke`. A service that issues tokens must configure `web.auth.jwt.secret`. Registration does not check for this setting because view modules call `register_routes` during import, and importing views must succeed even where no service is running. A missing secret therefore causes an error only on the first request. Services that accept tokens must list `jwt` among their authenticators; services that only issue tokens do not need to list it.

Responses use the shared JSON envelope:

```json
{"error_code": 0, "message": "", "data": {"access_token": "…", "token_type": "Bearer", "expires_in": 900, "refresh_token": "…", "refresh_expires_in": 604800}, "actions": []}
```

| Situation | HTTP status | `error_code` |
| --- | --- | --- |
| Missing or non-string fields | 400 | 1000 |
| Invalid credentials or `accept_user` rejection, answered identically without revealing password correctness | 401 | 1401 |
| Sign-in failure rate limit exceeded | 429 with `Retry-After` | 1429 |
| Token Redis unavailable | 503 | — |

**Revocation.** When a user changes their password, is deactivated or deleted, or has their active, staff, or superuser flag changed, framework entry points call `revoke_user_logins(request, user_id)` (see [security boundaries](security.md#credentials-sessions-and-trusted-html) for the complete list). This ends all of the user's Sessions and invalidates all previously issued access tokens and refresh tokens. The framework records a cutoff time in Redis, using the same security store as Session. Access tokens whose `iat` is at or before the cutoff and refresh tokens whose sign-in time is at or before it are rejected, including those from the same second. For access tokens, the worker that performs the revocation rejects them immediately; other workers and other services lag by at most `web.auth.jwt.revocation_check_interval` (1 second by default), because a worker that has confirmed a token is not revoked does not ask Redis again within that time. When the same token comes again within that time, the server may admit it directly, without running the framework's built-in `jwt` check; a project's own authentication methods, subclasses of `JWTAuthentication` included, are still asked every time their turn comes. For immediate effect everywhere, set `web.auth.jwt.revocation_check_interval` to 0, at the cost of every request with a token waiting on Redis once. JWT issuance times have only second precision, so the framework cannot distinguish issuance before or after revocation within that second. Tokens issued after revocation in the same second are therefore also rejected. The framework has no flow that immediately reissues tokens after revocation. Custom flows that need to do so must wait until the next second. The cutoff is retained for the longer of the two token lifetimes; any older tokens would have expired by then anyway. For a single client's sign-out, `revoke_access_token(claims)` uses `jti` to revoke the one access token presented, retaining the record until that token's original expiry. Callers without a request object, such as commands and background tasks, use `end_user_logins(user_id)`. Services without `web.auth.jwt.secret` neither issue nor accept tokens, but still write the cutoff. Deactivating an account or changing its password in an Admin-only service therefore also invalidates tokens issued by an API service. Services sharing users must share both lifetimes under `web.auth.jwt`, the same Redis, and the same `core.namespace`, because each service uses its own configured lifetimes to determine cutoff retention. A password change in any of those services then applies to all of them. Services with different namespaces cannot see each other's revocation records. When Redis has to be asked and is unavailable, the request receives 503 rather than being accepted as unrevoked.

## Service and internal-tool caller authentication

Endpoints for services, scripts, and internal machines ask which caller is connecting, rather than which user signed in. These authenticators identify **callers**,
not users: `request.ctx.user` remains anonymous and `request.ctx.auth.caller` is the configured name. Authorize through `authenticated_by`.

### API key

```yaml
web:
  auth:
    authenticators: [session, api_key]
    api_keys:
      monitor:
        secret: "a sufficiently long random string"
      legacy_bot:
        secret: "……"
        query_param: admin_secrets   # Also read this query parameter
        authorization: true          # Also accept Authorization: Bearer <key>
```

- Callers default to `X-API-Key` headers. Query parameters are read only for keys configuring `query_param`; they appear in access logs, browser history, and Referer,
  so reserve them for legacy callers unable to set headers. Keys accept `Authorization: Bearer <key>` only with `authorization: true`.
- Keys are compared in constant time. Each named key must be nonempty, and two names must not share the same key. Listing `api_key` without configuring any keys causes startup to fail.
- Clients explicitly attach keys, so CSRF is skipped. A signed-in Session on the same request still requires it.
- With `jwt` and API key authentication enabled, a non-JWT Bearer value passes through `jwt` and is then checked by `api_key`, so they do not conflict.

### HTTP Basic

```yaml
web:
  auth:
    authenticators: [session, http_basic]
    http_basic:
      realm: "Internal"
      accounts:
        ops: "a sufficiently long password"
```

- Fixed accounts serve HTTP-Basic-capable tools/machines such as monitoring, curl, and legacy systems. Usernames become `request.ctx.auth.caller`.
- Passwords are stored exactly as configured. Only the owner may read or write the settings file. Usernames must not contain a colon, and passwords must not be empty. Listing `http_basic` without configuring any accounts causes startup to fail.
- Both username and password use constant-time comparison, taking the same time regardless of which part is wrong.
- Browsers remember and automatically send Basic credentials, so CSRF still applies. Machine clients posting through Basic need endpoint `csrf_exempt`
  or should switch to API keys.
- Basic-only endpoints without `session` return 401 with `WWW-Authenticate: Basic realm="…"`, opening a browser sign-in prompt.
  With `session` listed too, the normal sign-in page flow applies instead.

### IP allowlist

```yaml
web:
  trusted_proxies: ["127.0.0.1", "::1"]   # The service is behind local nginx; without this line, the list below lets every visitor in
  auth:
    authenticators: [session, api_key, ip_allowlist]   # ip_allowlist must be last
    ip_allowlist:
      local: ["127.0.0.1/32", "::1/128"]
      office: ["10.0.0.0/8", "127.0.0.1", "::1"]   # List the proxy's own addresses too
```

- Callers are recognized by the network a request comes from, and the entry name becomes `request.ctx.auth.caller`. Each entry holds individual addresses or CIDR networks. A network with host bits set (such as `10.0.0.1/8`),
  a mistyped address, or an empty entry raises an error when the configuration is loaded, so nothing is silently loosened. Listing `ip_allowlist` without entries fails startup.
- Two addresses are checked, and both must fall in the **same entry**: the TCP peer address `request.ip` and `request.client_ip`, which is resolved according to the proxy settings.
  Any client can send proxy headers, and when `trusted_proxies` is unset the server does not check who sent `real_ip_header` (see [client addresses and proxies](#client-addresses-and-proxies)). Because the peer address must also be in the list,
  someone who connects directly to the service port cannot get in by forging proxy headers. When the service is behind a reverse proxy, an entry must list the proxy's own address together with the client networks you want to admit.
- Behind a reverse proxy, the peer address is always the proxy, so whether the list works depends on whether `request.client_ip` is the visitor's real address. When the visitor's address cannot be obtained, it falls back to the proxy's own address,
  and because the proxy is in the list, **everyone is let in**. This is a deployment prerequisite that the framework cannot check, and both the service and the proxy must be set up correctly:
  - On the service side, the trusted proxies and the number of layers must both match reality, or a correctly configured proxy does not help:
    - `trusted_proxies` must list every address the proxy connects from. Local nginx may connect from `127.0.0.1` or from `::1`. If an address is missing or wrong, or if the setting is absent
      and no other proxy header setting is configured, the headers the proxy writes do not count.
    - Set `proxies_count` to the number of proxy layers in front of the service; with only one layer you can leave it unset. If it is too small, the server takes the address of an outer proxy, and when that address falls in a network on the list, every visitor passing through it is let in.
      If it is too large or set to `0`, the server cannot obtain the visitor's address, or it takes a value that the visitor wrote.
  - On the proxy side: when only `trusted_proxies` is listed, or when `proxies_count` is set, the proxy must append the real address to `X-Forwarded-For`; in nginx, write
    `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. When `real_ip_header` is set, the proxy must overwrite that header with the real address.
    If the proxy does not write it, a header sent by the visitor is forwarded unchanged, and someone outside the list can get in by writing an address that is on it.
- `ip_allowlist` must be last in `web.auth.authenticators`, or startup fails. If it came earlier, a user on the internal network with a signed-in session would be treated as an anonymous allowlisted caller,
  and their sign-in state would be hidden.
- With dual-stack listening (the default `listen_host: "::"`), the address of an IPv4 caller is `::ffff:a.b.c.d`. It is converted back to IPv4 before matching, so write entries in IPv4 form.
  When the proxy gives an anonymous identifier (such as `_hidden`) instead of an IP address, the request is not recognized. `unknown`, however, is treated as if the proxy had written nothing: the client address falls back to the proxy's own address, and the request is let in.
- When the service listens on a unix socket (`listen_unix`, or `native.worker_listen` written as a path), requests arriving through the socket are never recognized: such a connection has no peer address,
  so `request.ip` is empty, and correct proxy headers make no difference. To use the IP allowlist, have the proxy connect to the service over a TCP port and list the proxy's address in `trusted_proxies`.
- Browsers always originate from their networks, so CSRF applies as with HTTP Basic.

### authenticated_by

```python
from oldman.web.auth import authenticated_by

@router.post("/internal/metrics", name="internal_metrics")
@authenticated_by("api_key", callers={"monitor"})
async def internal_metrics(request: Request):
    ...
```

- `authenticated_by(*methods, callers=None, login_url=None, response_mode=None)`: require recognition by one listed authenticator.
- `callers` restricts caller names (keys), not users: signed-in users still pass when `session` or `jwt` is included.
- If no authenticator recognizes the request, the response is 401. If another authenticator recognizes it, or the caller is not listed, the response is 403. When `session` is listed, responses follow the page's response mode, using the same protocol as `login_required`.
  Browser pages therefore redirect to sign-in. Without session authentication, responses are always JSON because the callers are programs. When `http_basic` is listed, 401 responses include a `WWW-Authenticate` challenge.
- A program's 401 is not translated: `error_code` is 1401 and `message` is the text of the setting `web.auth.unauthenticated_message` (default `Authentication required`). Clients go by the error code and decide themselves what to show a person. `api_login_required` does the same; `login_required` and endpoints that list `session` are still translated. Endpoints that a page's own scripts call use `login_required(response_mode="json")`: the framework's front-end components show `message` to the person.
- The JSON 401 of these checks is text prepared beforehand, an `HTTPResponse` and not a `JSONResponse`: a response middleware that rewrites it tests `response.status` and replaces the whole body; `update()` is not available.

## Permission entry points

Import from `oldman.web.auth`. They identify the caller first, then decide whether to allow or reject the request; once it is allowed, the view always has `request.ctx.user` and `request.ctx.auth`:

| Decorator | Check |
| --- | --- |
| `login_required(login_url=None, response_mode="auto")` | Signed-in user, regardless of authenticator |
| `staff_required(login_url=None, response_mode="auto")` | Authenticated staff |
| `superuser_required(login_url=None, response_mode="auto")` | Authenticated staff superuser |
| `api_login_required()` | Authenticated; for programs: the unauthenticated response is JSON with a fixed text, see [authenticated_by](#authenticated_by) |
| `authenticated_by(*methods, callers=None)` | One listed authenticator; `callers` restricts caller names; see [caller authentication](#service-and-internal-tool-caller-authentication) |

Without explicit `login_url`, anonymous browsers use `web.account.login_url` (default `/login`). Only hosts with independent sign-in paths, such as prefixed Admin, need explicit values.

Place beneath route decorators, for example `@router.post(...)`, `@staff_required()`, `@csrf_protect()`, then the function. Protect data, save, delete, and Modal content endpoints, not only pages.

Anonymous browser HTML navigation redirects 302 to sign-in. JSON or `X-Requested-With: XMLHttpRequest` gets HTTP 401 with `data.login_url` for the shared HTTP Client. Signed-in denials get 403. These are not HTTP 200 business validation failures.

Business queries still enforce object scope. Do not trust arbitrary URL IDs because users are signed in. The ExampleProject tutorial shares projects among signed-in users without implying user/tenant isolation. For private data, restrict list and save/delete lookups together, not only button visibility.

`HTTPMethodView`, imported from `oldman.web`, is a subclass of the server class of the same name (see [class-based views](../oldman-server/blueprints-and-views.md#class-based-views)) that adds the sign-in protocol and permission hooks in `before_dispatch`: it identifies the caller first, so methods and hooks always have `request.ctx.user`. When `require_authenticated` is true, anonymous requests follow the sign-in protocol (401 or a redirect to the sign-in page). Then the asynchronous `check_permission(request, *, method_name, route_kwargs)` returns `(allowed, message)`, and a denial returns 403. `require_authenticated` is off by default and `check_permission` allows access by default, in which case the behavior is the same as that of the server's original class. You can register the view with `as_view()`. `check_permission` runs before parameters are parsed and database sessions are opened, so put rules there that can be decided without querying data: check `request_user(request).is_staff` to require staff, or call `await has_perm(...)` to require a permission. The Table, Chart, and Select base classes require only sign-in by default, and each endpoint adds its own staff or permission requirement. For the other layers inside components, see [permission layers in data components](permissions.md#permission-layers-in-data-components). The tables of the built-in Admin put their admission and model permissions in `check_permission`. Calling an instance's `get()` directly skips the sign-in and `check_permission` checks in `dispatch_request()`, so applications should use `as_view()`, or call `dispatch_request()` as the built-in Admin does.

## CSRF

A secret does not automatically protect every POST. Business Web services construct one `StatelessCSRFManager(app)` in `init()`; Admin installation already does this.

```python
from oldman.web.security.csrf import (
    StatelessCSRFManager, add_csrf_token, csrf_protect,
)
```

- Form GETs use `@add_csrf_token()`, storing tokens in `request.ctx.csrf_token`.
- Writing POSTs use `@csrf_protect()`; when the POST rerenders the form (after a failed validation, for example), add `@add_csrf_token()` too. Otherwise that form carries no token, and submitting it again directly from the browser gets 403.
- Oldman Forms emit hidden token fields automatically. Handwritten native forms use `{% csrf_token %}`.
- Missing tokens, mismatched binding, and cross-site origins return 403. The exception raised is `oldman.web.exceptions.CSRFFailure`, a subclass of `Forbidden`, so existing handlers for `Forbidden` continue to work. The HTML error page explains that the page has expired or the request's same-site origin could not be confirmed and asks the user to refresh, instead of reporting a permission denial. The JSON response is unchanged.
- A token has no expiry of its own (as in Django). It ends with the session or the Cookie it is bound to, so a form can be submitted however long it has been open, as long as the sign-in lasts. Keys come from common Web security settings.
- For signed-in requests, CSRF tokens are bound to the SID recorded by session middleware. A token is invalid in another session for the same user or after the user signs out and back in. For anonymous visitors, tokens are bound to a Cookie containing only a random ID, as with Django's CSRF Cookie. Its name is configured by `web.security.csrf.cookie_name`, which defaults to `csrf_id`. Another visitor's token is invalid, and a signed-in user's token does not pass validation on an anonymous request.
- Signed-in token issuance also records that browser Cookie, which outlives Session as in Django. If a form stays open while Session expires, signs out elsewhere, or is forcibly ended, anonymous submission still matches the same browser Cookie and passes CSRF. View authentication then redirects to sign-in or returns 401 rather than a CSRF error. Signed-in requests compare SID only, so signing in again invalidates old tokens. Other browsers or Cookie-less requests fail. The tradeoff is that CSRF-protected anonymous endpoints still accept forms opened while signed in after that Session ends.
- Issue this Cookie only when generating a token (anonymous or signed-in) without a valid browser ID. Session response middleware writes it using Session Domain/Secure/SameSite, HttpOnly, Path `/`, and one-year expiry. Endpoints/static/SSE not generating tokens issue none. Servers store nothing, and anonymous visitors gain no persistent Session.
- Without Session middleware, nobody writes this Cookie. Anonymous tokens are unbound and rely only on Origin checks; these services have no ambient browser sign-in state to exploit.
- Signing in invalidates pre-sign-in forms in other tabs by switching to SID comparison; refresh them. `cache_response` skips token-generating pages because their tokens belong to one visitor/Session.
- CSRF checks only credentials that browsers send automatically. Authentication through a header token or key has false `ambient` and skips these checks because cross-site forms cannot forge such requests. Any signed-in session on the same request still triggers CSRF checks.

`csrf_exempt` matters only with `web.security.csrf.enforce`: global middleware checks every state-changing request and skips marked handlers. With enforcement off, protection is per-route (`@csrf_protect`); absent protection already means exemption and the decorator has no effect.

Do not add `csrf_exempt` to ordinary business forms. External webhooks need explicit alternative authentication and are not the tutorial default.

### Optional per-request timezone parsing

`oldman.web.middlewares.install_timezone(app)` registers middleware resolving timezone from `X-Timezone`, then
the `timezone` Cookie, and writes `request.ctx.timezone`. Missing both falls back to
`core.time_zone`. **Not registered by default**: most services do not use it and should not pay per-request header/timezone parsing costs.
Invalid timezone names fall back to configured defaults without exceptions.

## Cross-origin requests (CORS)

To let pages from another origin read this site's responses with scripts (for example, a frontend deployed separately at `https://app.example.com` that calls this site's token endpoints), list those origins in `web.cors.origins`. The feature is off when the list is empty, which is the default. The fields correspond one to one to the server's CORS settings (see [configuration](configuration.md#cross-origin-requests-webcors)), and WebApplication passes them to the server unchanged. Oldman registers no middleware for this: the policy is compiled at startup, and no request does extra work in Python. For the rules (how to write origins and wildcard subdomains, `Vary` on every response, these headers also appearing on error pages, preflight being answered before routing, and no header being sent as `*` for requests with credentials), see [cross-origin requests (CORS)](../oldman-server/cors.md) in the server chapter.

`allow_credentials` lets the listed origins read responses with the user's Cookies, which hands the data available after sign-in to those pages. It therefore cannot be combined with the origin `*` (an error is raised when the configuration is loaded); list only origins you trust. CSRF validation still applies, so cross-origin form submissions still need a token.

## Error pages and content negotiation

Primary keys in URLs come from browsers, and missing records are normal. Read objects inside your transaction with `await get_object_or_404(session, Model, object_id)` from `oldman.web.shortcuts`. If the record does not exist, it raises `NotFound` for the error handling below, so each view need not repeat a None check and raise. Pass `message=` for a custom message.

WebApplication installs `ErrorPageHandler` with default `settings.web.fallback_error_format: auto`. HTML exception templates are selected in this order:

1. `errors/<status>.html`, usually supplied by the project.
2. `oldman/errors/<status>.html`, supplied for 403, 404, and 500.
3. `errors/default.html`.
4. `oldman/errors/default.html`.

The status is taken only from the server's own exceptions: to return another status, raise `NotFound`, `Forbidden`, and so on from `oldman_server.exceptions`, or subclass `OldmanServerException` for your own. Every other exception is a 500, even if it carries `status_code`, such as an unreachable Redis or an upstream 404 reported by an HTTP client: that is not this site's status.

Bundled error pages contain only inline CSS and load no frontend build output, so both pure API services and websites can use them. Branding and titles use `site_name()`. Back links on site-level pages (`oldman/errors/*`) go to the site root `/`; dashboard error pages (`oldman/dashboard/errors/*`) use `account_urls(request).home`, the destination after sign-in. Colors and font fallbacks follow shared design tokens and the system's light or dark preference. To include the dashboard shell, provide project templates according to the lookup order above. Template context contains only the necessary `request`, `status_code`, and `description`; production pages receive no exception stacks or sensitive details. `description` is populated only when the exception provides `page_description`, currently only `CSRFFailure` with translated recovery advice. Other exception messages do not appear on the page. The framework's 403 template displays `description` when present, otherwise a permission-denied message. Custom 403 templates need the same conditional to show that advice. Projects can add `templates/errors/401.html` if needed. Dashboard scaffolds supply `errors/403.html`, `404.html`, `500.html`, and `default.html`, each independently inheriting a framework dashboard error template. Changing one does not require copying the entire handler.

A project's `errors/default.html` does not override a framework template that has already matched a 403, 404, or 500 error. To customize those pages, provide a dedicated template for each status. To override the framework's default styling throughout, you can also override the corresponding `oldman/errors/...` paths.

Exception handlers and shared permission-denial helpers use the same template flow. `await permission_denied_response(request, response_mode)` returns HTML 403 or standard JSON 403 according to the resolved mode; explicit modes are not reinterpreted through Accept. HTTPMethodView, staff/superuser decorators, and Admin already use it; callers must await asynchronous rendering.

A view's own `return text(..., status=403)` is still not globally rewritten into an error page. API errors keep JSON or their negotiated format, and a 500 error in debug mode keeps the server's debugging behavior. When the template environment is missing or the error template itself fails, the exception is logged and the server's own error page is used as a fallback, so you cannot claim that a custom template is displayed in every situation.

## HTML trust boundaries

Jinja escapes ordinary variables by default, and Tables escape ordinary strings. `Markup` indicates that business code has confirmed the HTML is safe. The `replace_html` response and Modal content also accept HTML. When using these interfaces, escape untrusted fields or sanitize permitted rich text on the server.

A Form's JSON `message` and field errors are displayed as text, as are the Feedback Action's `title/text` fields. Use templates and `ReplaceHtmlAction` for complex business HTML; do not put HTML into plain-text fields. Cookie flash messages, persistent notifications, and response Feedback are distinct capabilities. Their similar names do not imply a shared display contract.

<!-- source: zh/developers/web.md @ d28e30d8 -->
