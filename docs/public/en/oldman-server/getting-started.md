# Getting started

oldman-server is a Python Web framework with a native HTTP/1.1 host. Routing, middleware, exception handling, the lifecycle and your business code run in Python, and each request runs in its own Task. On Linux, the native host does the network IO and parses and writes HTTP. This chapter goes from installation to running a service: a single process, multiple workers, development mode, and creating the application with `AppLoader`. For the application object and its configuration, see [Application and configuration](application.md).

## Installation

```sh
pip install oldman-server               # or uv add oldman-server
```

PyPI has compiled wheels for Linux x86_64 and aarch64 (manylinux_2_28, which means glibc 2.28 or later, such as Ubuntu 20.04, Debian 10, RHEL 8 and newer) with CPython 3.12–3.14. The wheels depend only on system libraries that manylinux allows, so you do not need to install any other libraries.

Other platforms (macOS, Windows, and Linux without a matching wheel, such as Alpine) get the compatibility build. It is a pure Python wheel of the same package, without the native host, and it is served by the asyncio server (with uvloop on macOS and the default selector event loop on Windows). It is meant for local development and for small services that do not need high performance. On a system that has a native wheel, pip always prefers the native one. Unix sockets are not available on Windows.

The setting `NATIVE_SERVER` decides which server serves the application. You can also set it with the environment variable `OLDMAN_SERVER_NATIVE_SERVER`:

| `NATIVE_SERVER` | Linux | macOS and Windows |
|---|---|---|
| Unset (default) | The native host serves if the native extension is present. If it is missing, a warning is logged and the asyncio server serves | The asyncio server |
| `True` | The native host. A missing native extension makes startup fail instead of silently falling back to the slower server | A warning is logged and the asyncio server serves as usual, so a development machine and a Linux production environment can share one configuration |
| `False` | The asyncio server | The asyncio server |

```python
app.config.NATIVE_SERVER = False        # or the environment variable OLDMAN_SERVER_NATIVE_SERVER=false
```

Application code is the same for both servers. The chapters point out the few differences in behavior, and [Native host](native-host.md) covers the native host's layout and tuning.

## A first application

Save the following code as `server.py`:

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("hello")

@app.get("/")
async def index(request: Request):
    return json({"hello": "world"})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000)
```

```sh
python server.py
curl http://127.0.0.1:8000/          # {"hello":"world"}
```

- `OldmanServer("hello")` creates the application. For the naming rules, see [Application and configuration](application.md#creating-an-application).
- `@app.get("/")` registers a route for GET requests. For other methods and for path parameters, see [Routing](routing.md).
- The first argument of a handler is always the request object (see [Requests](request.md)). A handler can be an `async def` or a plain `def`. A plain function runs directly in the event loop's thread, so do not do blocking IO in it.
- A handler must return a response object (`json()`, `text()`, `html()` and so on, see [Responses](response.md)). If it returns something else, such as a dictionary, the request gets a 500 with the error `Invalid response type ... (need HTTPResponse)`.

When serving starts, the main process logs one INFO line to `oldman_server.root`:

```
oldman-server 0.2.3: hello on http://127.0.0.1:8000 (production mode, 1 worker)
```

When you run it in a terminal without debug turned on, it also warns that it is running in production mode. To stop the service, press Ctrl+C or send SIGTERM to the main process. The server then stops accepting new connections, closes connections that have been idle for a second, waits up to `GRACEFUL_SHUTDOWN_TIMEOUT` (15 seconds by default) for in-flight requests to finish, and cancels the remaining ones.

## Arguments of run()

`app.run()` keeps running until it receives SIGINT or SIGTERM. While it runs, it handles these two signals, and when it returns, it restores the handlers that were in place before (including ones your program installed). It must be written inside `if __name__ == "__main__":`, for the reason explained in [Process model](#process-model) below.

| Argument | Default | Meaning |
|---|---|---|
| `host` | `"127.0.0.1"` | Address to listen on. `"0.0.0.0"` accepts all IPv4 addresses |
| `port` | `8000` | Port to listen on. With `0`, the system picks a free one, and the actual address is in `app.serve_location` |
| `unix` | `None` | Listen on the unix socket at this path instead. `UNIX_SOCKET_MODE` sets its permissions (see [Deployment](deployment.md)) |
| `sock` | `None` | Accept connections on a socket that is already bound and listening |
| `backlog` | `2048` | Length of the listening socket's pending connection queue, capped by the kernel at `net.core.somaxconn` |
| `workers` | `1` | Number of worker processes, see [Multiple workers](#multiple-workers) |
| `fast` | `False` | Choose the number of workers from the number of CPUs. Cannot be used together with `workers` |
| `dev` | `False` | Development mode, the same as `debug=True` plus `auto_reload=True`, see [Development mode](#development-mode) |
| `debug` | `False` | Debug mode: more detailed logs, the access log is on by default, and the fast path is off |
| `auto_reload` | `None` | Restart the workers when source files change |
| `reload_dir` | `None` | Extra directories to watch for automatic restarts (a path or a list of paths) |
| `access_log` | `None` | Whether to write an access log. When not given, the setting `ACCESS_LOG` applies (default `False`) |
| `noisy_exceptions` | `None` | Whether to log exceptions that are normally not logged. When not given, the setting `NOISY_EXCEPTIONS` applies |
| `single_process` | `False` | Serve in the current process without starting worker processes. Cannot be used together with multiple workers, `fast` or automatic restarts |
| `verbosity` | `0` | How detailed the logs are in debug mode, 0–2 |
| `register_sys_signals` | `True` | Whether the server handles SIGINT and SIGTERM. Only a single-process run can set it to `False`. The server then leaves both signals alone: if your program does not handle them, SIGINT runs the stop listeners and then raises `KeyboardInterrupt`, and SIGTERM ends the process at once, without the stop listeners |

Conflicting arguments raise `RuntimeError` at startup: giving both `fast=True` and `workers=N`, or giving `single_process=True` together with multiple workers, `fast` or `auto_reload`.

## Process model

The way you run the application decides how many processes there are:

- **Single process**. On Linux, when the native host serves, `workers=1`, and none of `fast`, `dev` and `auto_reload` is set (the default case of `app.run()`), the current process serves directly: one Python thread plus the native host's shard threads (see [Native host](native-host.md)). There is no worker manager, so there is no `app.m` and no `app.manager`. The main process listeners `main_process_start`, `main_process_ready` and `main_process_stop` run as usual. `single_process=True` also works this way, except that it does not run the main process listeners.
- **Worker processes**. With `workers > 1`, `fast`, `dev`, `auto_reload`, and in every run of the asyncio server (also with `workers=1`), the worker manager in the main process starts and manages the worker processes. The main process only binds the listening socket and runs the main process listeners, and the workers serve the requests. When the native host serves, each worker process runs its own native host and takes its own set of CPUs.

Worker processes are started with `spawn`: each worker imports the module that started it again and then gets the application object back by the application's name. Therefore:

- Create and register applications, routes, middleware and listeners at the top level of a module. Registrations written inside `if __name__ == "__main__":` run only in the main process, and the workers do not have them.
- `app.run()` itself must be written inside `if __name__ == "__main__":`. Otherwise each worker starts the service again when it imports the module.

When the application has to be created in the workers from arguments, use [AppLoader](#creating-the-application-with-apploader).

## Multiple workers

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("hello")

@app.get("/")
async def index(request: Request):
    return json({"worker": request.app.m.name, "pid": request.app.m.pid})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=2)
```

The workers accept connections on the same socket, which the main process binds. Worker names look like `Oldman-Server-0-0` and `Oldman-Server-1-0`.

`fast=True` chooses the number of workers from the number of CPUs. When the native host serves, there is one worker per CPU (same-thread mode), or the number of CPUs ÷ (1 + `NATIVE_SHARDS`) if `NATIVE_SHARDS` is set. When the asyncio server serves, there is one worker per CPU. The number of CPUs here means the CPUs available to the process (`os.sched_getaffinity`).

```python
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, fast=True)
```

For how workers are assigned CPUs and when same-thread mode is used, see [Native host](native-host.md#cpu-allocation).

### Worker startup acknowledgement

After running its `before_server_start` listeners, each worker tells the main process that it has started. The main process waits at most 30 seconds. If a worker does not acknowledge in that time, or fails before acknowledging, the whole service ends with exit code 1. If startup really needs longer (for example, a listener warms up a cache), raise the threshold at the top level of the module. The unit is 0.1 seconds:

```python
from oldman_server.worker.manager import WorkerManager

WorkerManager.THRESHOLD = 600   # 60 seconds
```

### Working with workers: app.m

In a worker process, `app.m` (that is, `app.multiplexer`) gives information about the current worker and lets you have the worker manager restart or stop processes:

| Usage | Effect |
|---|---|
| `app.m.name` and `app.m.pid` | Name and process ID of the current worker |
| `app.m.workers` | State of all processes (a dictionary from names to state dictionaries) |
| `app.m.restart()` | Restart the current worker. `restart("Oldman-Server-1-0")` restarts the named process, and `restart(all_workers=True)` restarts all workers |
| `app.m.restart(zero_downtime=True)` | Start the new process first, wait until it acknowledges startup, then stop the old one |
| `app.m.scale(4)` | Change the number of workers to 4. This is the way to have fewer: a worker that ends on its own is replaced, see [Deployment](deployment.md#when-a-worker-ends-unexpectedly) |
| `app.m.terminate()` | End the whole service |

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("hello")

@app.post("/restart")
async def restart(request: Request):
    request.app.m.restart()
    return json({"restarting": request.app.m.name})
```

A single-process run has no `app.m`, and accessing it raises `AttributeError`.

### Other processes managed by the worker manager

The worker manager can also start and manage your own background processes. Register them in a `main_process_ready` listener. The function and its arguments must be picklable, and a long-running process should exit when it receives SIGINT (`KeyboardInterrupt`) or SIGTERM:

```python
import time
from pathlib import Path

from oldman_server import OldmanServer

app = OldmanServer("hello")

def heartbeat(path: str) -> None:
    try:
        while True:
            Path(path).write_text(str(time.time()))
            time.sleep(1)
    except KeyboardInterrupt:
        pass

@app.main_process_ready
async def start_heartbeat(app: OldmanServer):
    app.manager.manage("Heartbeat", heartbeat, {"path": "heartbeat.txt"})
```

Common arguments of `manage()`: `transient=True` restarts the process along with the others on an automatic restart; `restartable=True` allows a manual restart with `app.m.restart()`; `tracked=False` does not keep its state after it has finished; `workers=2` starts two such processes. `app.manager` exists only in the main process of a run that has a worker manager. Accessing it in a single-process run raises `OldmanServerException`.

## Development mode

```python
if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, dev=True)
```

`dev=True` is the same as `debug=True` plus `auto_reload=True`:

- In debug mode, logs are more detailed, the access log is on by default, and the error page for an unhandled exception includes the traceback (see [Exceptions and error handling](errors-and-logging.md)). Debug mode turns off the native host's fast path. The startup log says `debug mode`, and `oldman_server.server` logs one more INFO record that explains why. Do not turn it on in production.
- A monitor process of the worker manager handles automatic restarts: when a Python file in the application directory changes, the workers start again with the new code. Give other directories to watch (such as a template directory) with `reload_dir`:

```python
if __name__ == "__main__":
    app.run(dev=True, reload_dir=["./templates", "./static"])
```

A directory that does not exist is logged as a warning and ignored. Automatic restarts need the worker manager, so they cannot be used with `single_process=True`.

## Creating the application with AppLoader

By default, a worker process gets back the application created at the top level of the module by its name. When a function has to create the application from arguments (for example, the name or the configuration comes from the command line), hand the function to `AppLoader`, and each worker uses it to create the application. In this case, use `prepare()` plus `OldmanServer.serve()` instead of `app.run()`, and pass the loader to `serve()`:

```python
import sys
from functools import partial

from oldman_server import OldmanServer, Request, json
from oldman_server.worker.loader import AppLoader

def create_app(name: str) -> OldmanServer:
    app = OldmanServer(name)

    @app.get("/")
    async def index(request: Request):
        return json({"app": request.app.name, "worker": request.app.m.name})

    return app

if __name__ == "__main__":
    loader = AppLoader(factory=partial(create_app, sys.argv[1]))
    app = loader.load()
    app.prepare(host="127.0.0.1", port=8000, workers=2)
    OldmanServer.serve(primary=app, app_loader=loader)
```

```sh
python server.py billing
```

- `prepare()` takes the same arguments as `run()` and only records how to run. `OldmanServer.serve()` starts the worker manager and runs until it is stopped. `serve()` always goes through the worker manager, so even with `workers=1` it starts a worker process.
- `factory` must be picklable: a function at the top level of a module, or such a function with arguments bound by `functools.partial`.
- `AppLoader("myapp.server:app")` imports the application at the top level of a module, written as "module:variable". When the variable is a function (such as `"myapp.server:create_app"`), it is called to create the application. The module is imported from the current directory at the time the `AppLoader` is created.

<!-- source: zh/oldman-server/getting-started.md @ 7060f6e8 -->
