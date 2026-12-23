# oldman-server

oldman-server is oldman's HTTP server and the core framework on the request path. Routing, requests and responses, middleware, listeners, signals, blueprints, exception handling, WebSocket and the test client all live here, while a native host written in C++ does the network IO and parses and writes HTTP/1.1. oldman's Web services are built on it. Without oldman, it can also run an application on its own.

The package is named `oldman-server` and is imported as `oldman_server`. Linux x86_64 and aarch64 (glibc 2.28 or later) with CPython 3.12–3.14 get wheels that include the native host. Other platforms install the compatibility build (without the native host), which the asyncio server serves and which suits local development.

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("hello")

@app.get("/")
async def index(request):
    return json({"hello": "world"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
```

## Pages

| Page | Contents |
|---|---|
| [Getting started](getting-started.md) | Installation, a first application, ways of running, multiple workers, loading an application by name |
| [Application and configuration](application.md) | The application object, `app.ctx`, where configuration comes from and common settings |
| [Routing](routing.md) | Routes, path parameters, methods, static files, `url_for`, versions and hosts |
| [Requests](request.md) | Query parameters, the request body, forms and files, JSON, request headers, cookies, client addresses |
| [Responses](response.md) | Response helper functions, JSON, files, streaming responses, `abort()`, cookies |
| [Middleware and listeners](middleware-and-listeners.md) | Middleware, path rewriting, listeners, signals, background tasks |
| [Blueprints and class-based views](blueprints-and-views.md) | Blueprints, blueprint groups, class-based views and `before_dispatch`, decorators |
| [Exceptions and logging](errors-and-logging.md) | Exceptions, error handlers, error page formats, logging |
| [WebSocket](websockets.md) | WebSocket routes and the connection object |
| [Cross-origin requests (CORS)](cors.md) | The default policy, `cors=` on a route, requests with credentials, preflight |
| [Native host](native-host.md) | Shards, same-thread mode, multiple workers, the fast path, fixed responses, the native micro-cache, io_uring |
| [Deployment](deployment.md) | nginx, trusted proxies, unix socket permissions, systemd |
| [Testing](testing.md) | The test client |

For performance numbers, see the [benchmarks](https://github.com/alexliyu7352/oldman-server/blob/main/docs/en/benchmarks.md) in the oldman-server repository.

oldman-server is a fork of Sanic 25.12.1. Its router is derived from sanic-routing 23.12.0 and its test client from sanic-testing 24.6.0. All three are MIT-licensed, and the license files ship with the package.

<!-- source: zh/oldman-server/README.md @ f0f566aa -->
