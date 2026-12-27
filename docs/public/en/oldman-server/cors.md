# Cross-origin requests (CORS)

When a page in the browser sends a request to another origin (one that differs in scheme, host, or port), the server has to allow it in the response headers. oldman-server collects all CORS policies at startup: the application's settings are the default policy, and routes, static files, fixed responses, blueprints, and blueprint groups can set their own with `cors=`. Once the route table is final, all policies are combined into one table and handed to the server. The server adds the headers to every response it writes, according to the request's `Origin`, without going through middleware and without running Python on each request.

## Default policy: settings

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

- A request for `/items` with `Origin: https://app.example` gets a response with `Access-Control-Allow-Origin: https://app.example` and `Vary: Origin`. `https://*.example.org` allows any subdomain of example.org (not example.org itself).
- When the origin is not allowed, there is no `Access-Control-Allow-Origin`, and the browser does not let the page read the response.
- Error responses carry the headers too: in the example above, a cross-origin page can read the content of the 401 from `/me` and of the 404 for a path that does not exist. The same applies to fixed responses, native cache hits, and the 503 that the server itself returns under overload.
- A policy that echoes the origin adds `Vary: Origin` to every response (even when the request has no `Origin`), so shared caches store responses separately per origin. The native cache stores responses without CORS headers and adds them on a hit according to the `Origin` of that request, so it caches such responses as usual.

| Setting | Default | Meaning |
|---|---|---|
| `CORS_ORIGINS` | Not set (off) | `"*"`, or the allowed origins (a list or a comma-separated string) |
| `CORS_ALLOW_CREDENTIALS` | `False` | Sends `Access-Control-Allow-Credentials: true` and allows cross-origin requests with cookies |
| `CORS_ALLOW_METHODS` | `GET, HEAD, POST, PUT, PATCH, DELETE` | `Access-Control-Allow-Methods` in preflight answers |
| `CORS_ALLOW_HEADERS` | Not set | `Access-Control-Allow-Headers` in preflight answers. When not set, the request's `Access-Control-Request-Headers` is echoed |
| `CORS_EXPOSE_HEADERS` | Not set | `Access-Control-Expose-Headers`: the response headers that the page can read |
| `CORS_MAX_AGE` | `600` | `Access-Control-Max-Age` (in seconds) in preflight answers. The browser sends no further preflight during this time. `0` omits it |

Settings can be written as environment variables, such as `OLDMAN_SERVER_CORS_ORIGINS=https://app.example` (see [Application and configuration](application.md)). `"*"` sends `Access-Control-Allow-Origin: *` on every response and adds no `Vary`. These settings are read once at startup, and changing them while the service runs has no effect.

With CORS on, the server handles about 2–5% fewer requests per second (measured with very small JSON responses, where every request carries `Origin`). If a reverse proxy is in front, it can add these headers instead, and CORS can stay off here. Do not let both add them: the response then carries duplicate headers, and browsers reject it.

### Requests with credentials

When `CORS_ALLOW_CREDENTIALS = True`, no CORS header sends `*`: the browser's preflight never carries credentials, and a `*` in the preflight answer is taken literally by the following request with cookies, which is then blocked. Therefore:

- origins must be written out, and `CORS_ORIGINS = "*"` raises `ValueError` at application startup;
- writing `*` for `CORS_EXPOSE_HEADERS` or `CORS_ALLOW_METHODS` also raises an error at startup;
- when `CORS_ALLOW_HEADERS` is not set or is `*`, the preflight answer echoes the headers that the request is going to use: for example, `Access-Control-Request-Headers: x-csrf-token` gets `Access-Control-Allow-Headers: x-csrf-token`.

## Policy on a route: cors=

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

- Without `cors=`, the policy is inherited: route > the arguments used to register the blueprint (`app.blueprint(bp, cors=...)`) > blueprint > blueprint group (`Blueprint.group(..., cors=...)`) > the application's settings.
- `cors=False`: the route does no CORS, and its responses carry no CORS headers. Use it for routes that write CORS headers themselves.
- `cors=CORS(...)` (`from oldman_server import CORS`): fields that are not given take the values from the application's settings. In the example above, `/cart` keeps the origins of `CORS_ORIGINS` and additionally allows credentials, and `/partner/feed` allows only `https://partner.example`. The fields are `origins`, `credentials`, `methods`, `headers`, `expose`, and `max_age`.
- `app.static(..., cors=...)` and `app.add_fixed_response(..., cors=...)` accept it as well. WebSocket routes do not accept `cors=` (browsers apply no CORS to WebSocket; to restrict origins, check `Origin` in the handler).
- Any other value for `cors=` raises `TypeError`. When `CORS(...)` has no origins and the application does not set `CORS_ORIGINS` either, application startup raises `ValueError`.

## Preflight

For a request that is not simple (such as a `POST` with JSON, or a request with custom headers), the browser first sends a preflight: `OPTIONS` with `Origin` and `Access-Control-Request-Method`. A preflight from an allowed origin is answered with 204 before routing, without running middleware or a handler, and the answer carries `Access-Control-Allow-Methods`, `Access-Control-Allow-Headers`, and `Access-Control-Max-Age`.

- With only the default policy, any path is answered this way, written directly by the native host without entering Python.
- With route-level policies, the answer uses the policy of the route that `Access-Control-Request-Method` would reach. When no route is found, the request is handled as an ordinary request.
- When the origin is not allowed, or the route has `cors=False`, the preflight is handled as an ordinary `OPTIONS` request (middleware and routing as usual), and the automatic OPTIONS handling of a higher-level framework answers as before.

<!-- source: zh/oldman-server/cors.md @ a955d641 -->
