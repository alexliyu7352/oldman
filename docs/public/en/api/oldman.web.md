# `oldman.web`

Generated from the source by `scripts/api_index.py`; do not edit by hand. [All packages](README.md)

What oldman adds to the server for applications: class views, route registration, the action protocol, templates.

Import with `from oldman.web import <name>`.

## `api_response`

function · defined in `oldman.web.response`

```python
def api_response(payload: DefaultApiResponse, *, status: int=200) -> BaseHTTPResponse
```

Return a native JSON response for an Oldman API payload.

## `autodiscover`

function · defined in `oldman.web.routing`

```python
def autodiscover(app: OldmanServer, *module_names: str | ModuleType, recursive: bool=False) -> None
```

Discover and register blueprints from one or more modules.

## `get_arg`

function · defined in `oldman.web.request`

```python
def get_arg(args: object, key: str, default: object=None) -> object
```

Read a single value from request args or a plain mapping.

## `HTTPMethodView`

class · defined in `oldman.web.http`

```python
class HTTPMethodView(ServerHTTPMethodView)
```

The server's HTTPMethodView with Oldman sign-in protocols and permission hooks.

Members:

- `response_mode: ResponseMode = 'auto'`
- `async def before_dispatch(request: Any, *args: object, **kwargs: object) -> Any` — Check sign-in, then permissions, before the method handler; a response returned here answers instead of it.
- `def is_authenticated(request: Any) -> bool` — Check whether a user is signed in, regardless of authentication method.
- `async def check_permission(request: Any, *, method_name: str, route_kwargs: dict[str, object]) -> tuple[bool, str | None]` — Check endpoint permissions, allowing by default and returning an allowed flag and denial message.
- `async def resolve_hook_response(response: Any) -> Any` — Support synchronous and asynchronous permission-response hooks.
- `def on_authentication_required(request: Any, response_mode: Literal['html', 'json'], *, method_name: str) -> Any` — Return an unauthenticated response directly or as an awaitable, both supported by dispatch.
- `async def on_permission_denied(request: Any, response_mode: Literal['html', 'json'], *, message: str, method_name: str)` — Return a permission-denied response.

## `import_app_modules`

function · defined in `oldman.web.routing`

```python
def import_app_modules(package_name: str, suffixes: tuple[str, ...]=('models', 'views')) -> None
```

Import conventional modules from an application package.

## `render_template`

function · defined in `oldman.web.template`

```python
async def render_template(template_name: str='', status: int=200, headers: dict[str, str] | None=None, content_type: str='text/html; charset=utf-8', app: Any=None, environment: Environment | None=None, context: dict[str, Any] | None=None, *, template_source: str='') -> HTTPResponse
```

Render a template, or `template_source`, into an HTML response for the current request.

## `replace_html_response`

function · defined in `oldman.web.response`

```python
def replace_html_response(html: str | Markup, *, target: str | None=None, swap: HtmlSwap | None=None, status: int=200) -> BaseHTTPResponse
```

Return one JSON replace-html action for a successful request.

## `request_accepts_json`

function · defined in `oldman.web.request`

```python
def request_accepts_json(request: Request) -> bool
```

Return whether the request Accept header includes JSON.

## `Router`

class · defined in `oldman.web.routing`

```python
class Router
```

Route-registration entry point used in views.py without accessing the underlying server instance.

Members:

- `def add_route(handler: _Handler, uri: str, *, name: str | None=None, **kwargs: object) -> _Handler` — Register a handler, usually the result of a class view's as_view().
- `def route(uri: str, methods: Iterable[str], *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a set of methods, preferring same-named shortcuts for single methods.
- `def websocket(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a WebSocket route.
- `def get(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a GET route.
- `def post(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a POST route.
- `def put(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a PUT route.
- `def patch(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a PATCH route.
- `def delete(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a DELETE route.
- `def head(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register a HEAD route.
- `def options(uri: str, *, name: str | None=None, **kwargs: object) -> Callable[[_Handler], _Handler]` — Register an OPTIONS route.

## `router`

value · defined in `oldman.web.routing`

```python
router = Router()
```

Process-wide route registration through ``from oldman.web import router``.

## Module `oldman.web.context`

``request.ctx`` whose framework values - language, session, user, messages - are worked out when somebody first reads them.

Import with `from oldman.web.context import <name>`.

### `on_first_read`

function · defined in `oldman.web.context`

```python
def on_first_read(app: OldmanServer, name: str, work_out: Callable[[Any], Any], *, keep: bool=True) -> None
```

``request.ctx.<name>`` is ``work_out(request)``, asked for when it is first read and then kept on the context.

### `Request`

class · defined in `oldman.web.context`

```python
class Request(ServerRequest)
```

The server's request with a context of ours; overriding anything but ``make_context()`` and ``generate_id()`` would leave its fast path.

Members:

- `def make_context() -> RequestContext`

### `RequestContext`

class · defined in `oldman.web.context`

```python
class RequestContext(SimpleNamespace)
```

What handlers and middleware put on a request, and behind it what the application works out on the first reading.

Constructor:

```python
RequestContext(request: ServerRequest) -> None
```

Members:

- `detected_lang: str | None = None`
- `clean_path: str | None = None`
- `original_path: str | None = None`

## Module `oldman.web.errors`

HTML fallback pages for Oldman Web applications.

Import with `from oldman.web.errors import <name>`.

### `ErrorPageHandler`

class · defined in `oldman.web.errors`

```python
class ErrorPageHandler(ErrorHandler)
```

Render project-overridable HTML pages without changing API errors.

Members:

- `async def default(request: Any, exception: Exception)` — Use project-overridable templates for production HTML errors.

### `render_html_error_response`

function · defined in `oldman.web.errors`

```python
async def render_html_error_response(request: Any, exception: Exception)
```

Render an explicitly selected HTML error, including project overrides.

## Module `oldman.web.exceptions`

The web exception oldman adds; the HTTP exceptions themselves are the server's (oldman_server.exceptions).

Import with `from oldman.web.exceptions import <name>`.

### `CSRFFailure`

class · defined in `oldman.web.exceptions`

```python
class CSRFFailure(Forbidden)
```

A state-changing request whose CSRF token or origin did not check out.

Constructor:

```python
CSRFFailure(message: str, *, page_description: str) -> None
```

## Module `oldman.web.http`

Base HTTP view for Oldman backend components.

Import with `from oldman.web.http import <name>`.

### `access_denied_response`

function · defined in `oldman.web.http`

```python
async def access_denied_response(request: Any, *, login_url: str | None=None, response_mode: ResponseMode='auto')
```

Turn away a request a page's own check refused: 403 when signed in, the login protocol otherwise.

### `authentication_required_response`

function · defined in `oldman.web.http`

```python
def authentication_required_response(request: Any, response_mode: Literal['html', 'json'], *, login_url: str | None=None, message: str | None=None)
```

Return an unauthenticated response, defaulting login_url to site web.account.login_url.

### `build_login_url`

function · defined in `oldman.web.http`

```python
def build_login_url(request: Any, login_url: str | None=None) -> str
```

Build a sign-in redirect preserving path/query, defaulting login_url to site web.account.login_url.

### `permission_denied_response`

function · defined in `oldman.web.http`

```python
async def permission_denied_response(request: Any, response_mode: Literal['html', 'json'], *, message: str | None=None)
```

Return JSON 403 or project-overridable HTML 403, defaulting to translated Permission denied.

### `resolve_response_mode`

function · defined in `oldman.web.http`

```python
def resolve_response_mode(request: Any, default: ResponseMode='auto') -> Literal['html', 'json']
```

Resolve response mode from response_mode first, falling back to Accept.

## Module `oldman.web.package_data`

Package data helpers.

Import with `from oldman.web.package_data import <name>`.

### `package_root`

function · defined in `oldman.web.package_data`

```python
def package_root() -> Path
```

Return oldman.web package root on the local filesystem.

### `package_template_dir`

function · defined in `oldman.web.package_data`

```python
def package_template_dir() -> Path
```

Return bundled template directory.

## Module `oldman.web.request`

Request helpers oldman adds: single values from query arguments, the authorization header, content negotiation.

Import with `from oldman.web.request import <name>`.

### `basic_credentials`

function · defined in `oldman.web.request`

```python
def basic_credentials(request: Any) -> tuple[str, str] | None
```

The username and password of an ``Authorization: Basic`` header, or None.

### `bearer_credential`

function · defined in `oldman.web.request`

```python
def bearer_credential(request: Any) -> str | None
```

The token of the request's ``Authorization: Bearer`` header, or None.

### `bearer_token`

function · defined in `oldman.web.request`

```python
def bearer_token(authorization: str) -> str | None
```

The token of one ``Authorization`` header value, or None when its scheme is not Bearer.

### `first_arg_value`

function · defined in `oldman.web.request`

```python
def first_arg_value(value: object, default: object=None) -> object
```

Reduce a multi-value request parameter to its first value.

### `iter_args`

function · defined in `oldman.web.request`

```python
def iter_args(args: object) -> list[tuple[str, object]]
```

Walk request args as single-valued pairs.

### `request_header`

function · defined in `oldman.web.request`

```python
def request_header(request: Any, name: str) -> str | None
```

One header of a request, or None; also for a request built by hand that has no headers.

### `request_sends_json`

function · defined in `oldman.web.request`

```python
def request_sends_json(request: Any) -> bool
```

Whether the request body is JSON, by its Content-Type: ``application/json`` or a ``+json`` type.

### `request_sent_by_script`

function · defined in `oldman.web.request`

```python
def request_sent_by_script(request: Any) -> bool
```

Whether a script on the page sent it, as the frontend package does, and not the browser itself (a link, a plain form).

## Module `oldman.web.shortcuts`

Shortcut for fetching an object or returning 404.

Import with `from oldman.web.shortcuts import <name>`.

### `get_object_or_404`

function · defined in `oldman.web.shortcuts`

```python
async def get_object_or_404(session: Any, model: type[TModel], object_id: Any, *, message: str | None=None) -> TModel
```

Read an object by primary key in the caller's transaction, raising NotFound when absent.
