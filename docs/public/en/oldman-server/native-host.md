# Native host

The native host is the HTTP server that oldman-server uses by default on Linux: an HTTP/1.1 server written in C++ on top of Asio that runs inside the application's process. Native shards handle the network IO and the HTTP parsing and writing, and the route of a request is also looked up in C++. Middleware, exception handling, the lifecycle, and handlers still run in Python. Each request runs in its own Task as before, so contextvars, cancellation, and timeouts all work as usual.

It serves plain HTTP/1.1, listens on TCP or a unix socket, and supports keep-alive, pipelining, chunked request bodies, streaming requests and streaming responses, backpressure, `100-continue`, and WebSocket. It does not provide TLS, HTTP/2, or HTTP/3: a front proxy such as nginx terminates TLS (see [Deployment](deployment.md)).

This page explains when the native host serves, how it uses CPUs, which requests do not go through Python, and the related settings. For how to write settings (`app.config.X = ...` or the environment variable `OLDMAN_SERVER_X`), see [Application and configuration](application.md).

## When the native host serves

The `NATIVE_SERVER` setting decides:

| `NATIVE_SERVER` | Linux | macOS and Windows |
|---|---|---|
| Not set (default) | The native host serves when the native extension is installed. When it is missing, a warning is logged and the asyncio server serves | asyncio server |
| `True` | Native host. When the native extension is missing, startup fails instead of silently switching to the slower server | A warning is logged and the asyncio server serves, so development machines and Linux production can use the same configuration |
| `False` | asyncio server | asyncio server |

If you want the asyncio server in only one environment, set `False`:

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_SERVER = False        # or the environment variable OLDMAN_SERVER_NATIVE_SERVER=false
```

`app.run()`, `app.create_server()`, and the test client `app.test_client` all serve through the native host. The `main_process_*` listeners fire only with `app.run()`; the other two have no main process, and a warning is logged if such listeners are registered. `app.create_server()` starts serving as soon as it creates the server, and its `asyncio_server_kwargs` (such as `start_serving=False`) apply only to the asyncio server.

In the following cases the asyncio server serves and a warning is logged. Requests are served normally in both cases:

- A second server in the same process (another address of the application, or the server of another application): each process has only one native server at a time. The next one can use the native host after the previous one has stopped or its event loop has closed.
- A child process started with `fork` after its parent has already run the native host: the forked child has the state of the native runtime but not its threads. The default `spawn` method is not affected.

## Threads, processes, and CPUs

### Single process

When `app.run()` is called without `workers`, `fast`, `dev`, or `auto_reload`, the native host serves in the current process without going through the worker manager, so there is no `app.m`. The process has one Python thread (an ordinary interpreter with a GIL and one uvloop event loop) and a few shard threads:

- `NATIVE_SHARDS`: the number of shard threads. By default it is chosen from the number of physical cores, between 1 and 3 (see [CPU allocation](#cpu-allocation)).
- `NATIVE_SHARD_CPUS`: names the CPUs for the shard threads directly (such as `"6,7"`). It applies to a single process only.

With very small responses, one Python thread can keep at most about 3 shards busy, so the throughput of a single process depends on the Python thread, which always uses close to one full core.

### Same-thread mode

Same-thread mode (`NATIVE_SAME_THREAD`) starts no separate shard thread: the only shard of the process runs on the Python thread, which saves handing requests and responses between two threads.

- Not set (default): enabled automatically when there are not enough physical cores to give each process one more for a shard (including `fast=True`, that is, one worker per CPU), unless `NATIVE_SHARDS` is set.
- `True` or `False`: always or never.

On the same cores, same-thread mode doubles the number of processes that run Python. Requests that arrive together are parsed together, their handlers run one after another, and the responses are then written together. The event loop gets its turn after about 64 of them, or after 1 ms of accumulated execution, so timers and requests that are waiting (for the database, for example) can go on while requests keep arriving. A single handler that computes for longer holds the thread for that long, and requests that arrive in the meantime are not read until it finishes.

### Multiple workers

Runs with `workers > 1`, `fast`, `auto_reload`, or `dev` are managed by the worker manager (restarts, scaling, and `app.m`), and each worker process runs its own native host. The main process assigns CPUs to every worker (see [CPU allocation](#cpu-allocation)):

- `NATIVE_WORKER_CPUS` names the CPUs of each group: `"0,1,2;3,4,5"` (the first CPU of each group goes to Python and each of the others to one shard), or one CPU per group (`"0;1;2;3"`, same-thread mode). The two forms cannot be mixed.
- Assignment follows the worker number (for the numbering, see [Deployment](deployment.md#one-address-per-worker)), and a restarted worker keeps its previous CPUs. When `NATIVE_WORKER_CPUS` is set and there are more workers than groups, the extra workers share the groups of the earlier ones, and a warning is logged.
- The number of workers that `fast=True` starts is one per CPU (same-thread mode). When `NATIVE_SHARDS` is set, it is the number of CPUs ÷ (1 + `NATIVE_SHARDS`).

The two workers below each occupy one CPU (same-thread mode). Put the settings at the top level of the module: worker processes import the module again, and the code under `if __name__ == "__main__":` does not run in a worker.

```python
import os

from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.NATIVE_WORKER_CPUS = "0;1"   # two workers, one CPU each (same-thread mode)

@app.get("/cpus")
async def cpus(request):
    return json({"pid": os.getpid(), "cpus": sorted(os.sched_getaffinity(0))})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=2)
```

### CPU allocation

Requests pass between the Python thread and the shard threads. This is fastest when each has a physical core of its own and they share a last-level cache (usually the L3), so by default CPUs are allocated by physical core:

1. Each worker gets a few physical cores within one last-level cache, at most 4. The Python thread uses one of them and the shard threads share the rest, with one physical core per shard on average. Workers with neighboring numbers are placed in different cache groups where possible.
2. The number of shards is the number of physical cores the worker got minus one. The more computation the handler does itself, the fewer shards are needed.
3. A worker that cannot get two physical cores uses same-thread mode, and its CPUs are not restricted.

On a machine with 8 physical cores split into two L3 groups:

| `workers` | Each worker |
|---|---|
| 1 or 2 | 1 Python thread + 3 shards |
| 3 or 4 | 1 Python thread + 1 shard |
| 5 or more, or `fast=True` | Same-thread mode, CPUs not restricted |

- Only the thread that runs the event loop in a worker is pinned to Python's core. The threads that the application creates (`asyncio.to_thread`, thread pools, `threading.Thread`) and the child processes it starts (`subprocess`, `multiprocessing`, `os.fork`, and so on) can use all CPUs. Threads and processes that a C extension creates itself keep the CPUs of their creator: when such an extension (one that uses OpenMP, for example) is called through `asyncio.to_thread`, they can also use all CPUs. Import such an extension at the top of the application's module, and make the first call through `asyncio.to_thread` too, otherwise OpenMP may count only the one CPU available to the event loop thread.
- Several services on the same machine each occupy different cores and release them when they stop. When not enough cores remain, the CPUs of a service started later are not restricted. Services in different containers cannot see each other: several containers without a CPU quota on one machine occupy the same cores while the other cores sit idle. Set `NATIVE_CPU_AFFINITY = False` in every container (environment variable `OLDMAN_SERVER_NATIVE_CPU_AFFINITY=false`), or separate them with `--cpuset-cpus` or `NATIVE_WORKER_CPUS`.
- When the CPUs assigned to a process cannot be used (the CPU set of the container changed, or the system does not allow the process to choose CPUs), the CPUs of that process are not restricted, and a warning is logged. CPUs named with `NATIVE_WORKER_CPUS` or `NATIVE_SHARD_CPUS` must be usable, otherwise startup fails. When a systemd unit has only `SystemCallFilter=~@resources` without `SystemCallErrorNumber=EPERM`, the system kills a process that chooses CPUs outright, so set `NATIVE_CPU_AFFINITY = False`.
- Under a CPU quota (cgroups, such as a container's `--cpus`), the number of threads is computed from the quota and the CPUs are not restricted. They are not restricted either when the system provides no information about caches and physical cores (some virtual machines).
- The CPUs of workers added by scaling beyond the `workers` count at startup are not restricted.
- Runs without worker processes (the default `workers=1`, `single_process=True`, and `app.create_server()`) restrict only the shard threads. The Python thread belongs to the application's own program and is not restricted.
- When the number of shards set with `NATIVE_SHARDS` cannot each get a physical core, that many shards are started anyway and the CPUs are not restricted.

### Workers sharing one listening socket

The main process binds and listens on the listening socket once, and every worker accepts connections on that one socket. The same applies to unix sockets, which the main process removes on exit. The main process listens from startup until it exits:

- While no worker is accepting yet (at startup, or when all workers restart together), new connections wait in the queue instead of being refused, and no other program can bind the address in the meantime.
- Stopping one worker (restart or scale-down) does not close the socket that other workers still use, and the other workers pick up the connections already in the queue.

The workers publish their connection counts through shared memory allocated by the main process and take turns accepting. A worker that does not have the fewest connections holds off accepting and checks again 50 µs later, then at doubling intervals of up to 1 ms. When a connection has waited 1 ms and no one has taken it, the worker accepts it anyway. A worker that exits yields immediately, a worker that has crashed or hung is no longer waited for after 200 ms, and a restarted worker takes over the old one's place. A shared socket passed in by the user behaves the same way.

When running behind nginx, let each worker also listen on an address of its own (see [Deployment](deployment.md#behind-nginx)).

## Route lookup

At startup, the native host builds a table from the application's routes and looks up the route of every request in C++, with the same results as the Python router that the asyncio server uses. Python handles the following cases:

- the path does not have the requested method (405), and automatically answered OPTIONS: the Python router lists the methods;
- regular expressions containing `\b`, `\B`, lookbehind assertions, backreferences, and the like are matched by Python's `re`;
- parameter types you register yourself (`app.router.register_pattern()`) have their functions called; see [Routing](routing.md#custom-parameter-types);
- when a route has more than 32 segments, all routes of this application are looked up by the Python router, and the same applies to applications that do not take the [fast path](#fast-path).

## Fast path

Requests of an ordinary application take the fast path: the native host builds the request object in one step, native code also does the completion and bookkeeping of an ordinary response, and each request takes a few microseconds less than on the full path. The following cases take the full path, which behaves the same and is only slower. At startup, an INFO record is logged to `oldman_server.server` with the first reason:

- debug mode (it turns TOUCHUP off);
- a replaced router, or a `request_class` that changes what `Request` does (see below);
- an application class that overrides `handle_request`, `handle_exception`, `dispatch`, `_run_request_middleware`, or `_run_response_middleware`;
- a registered `http.*` signal with parameters.

The log record looks like this:

```text
The native host serves app without its fast path: its request class <class 'myapp.I18nRequest'> replaces __init__
```

A subclass of `Request` keeps the fast path as long as it leaves what `Request` has unchanged: it can add new attributes, methods, properties, and `__slots__`, and it can override `make_context()` and `generate_id()`. Overriding any other member of `Request`, defining special methods such as `__init__` or `__getattr__`, or using a metaclass (`abc.ABC` has one) leaves the fast path, and the log record names the first of them. The request class is examined once at startup; changing it later is not supported.

To rewrite the request path before routing, use `@app.rewrite_path` (see [Middleware, listeners, and signals](middleware-and-listeners.md)) instead of overriding the request class, which would take every request off the fast path.

## Answers without Python

You have to set up both of the following explicitly. They run no middleware (including authentication), so they are suitable only for content that needs no authentication.

### Fixed responses

`app.add_fixed_response(path, body)` makes GET and HEAD requests for the path get an answer before anything else happens: no path rewriting, no routing, no middleware, no signals, no Request object, and no access log. The query string is not looked at either (`/health?probe=1` is `/health`). Requests with a body and other methods are routed as usual, and a route on the same path never receives GET or HEAD. The native host writes the response directly without entering Python, and the asyncio server answers by the same rules.

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.add_fixed_response("/health", "ok")
app.add_fixed_response("/gone", b"", status=410, headers={"Cache-Control": "no-store"})
```

The optional parameters are `status` (200–599), `content_type` (`text/plain; charset=utf-8` by default), and `headers`. Call it before the server starts: calling it after startup raises `OldmanServerException`. The path must start with `/` and have no query string, otherwise a `ValueError` is raised.

It answers whenever the path is the same; `Host` is not looked at.

A fixed response shows only that the process exists and its port accepts connections: when the shards have threads of their own, it still answers while the worker's event loop is stuck. To find out whether a worker can process requests, probe an ordinary route.

### Native micro-cache

Put `@native_cache(seconds)` on a handler, below the route decorator. When the handler's complete 200 response to a GET meets the conditions below, the native host keeps it for `seconds` seconds. During that time, it answers GET requests with the same `Host` (compared as is) and the same request target (path plus query string) directly, without entering Python:

- the response has no `Set-Cookie` and no `Vary`;
- `Cache-Control` allows a shared cache to store it (no `private`, `no-store`, or `no-cache`).

```python
from oldman_server import OldmanServer
from oldman_server.native import native_cache
from oldman_server.response import json

app = OldmanServer("app")

@app.get("/news")
@native_cache(1.0)
async def news(request):
    return json({"items": ["today's news"]}, headers={"Cache-Control": "public, max-age=1"})
```

- When answering from the cache, no middleware (including authentication), signals, or handler runs, and no request header other than `Host` is looked at. A request with `Cookie` or `Authorization` is not answered from the cache, and its response is not stored either. Use the cache only for public content.
- Each shard has its own cache (in same-thread mode, that means one per worker process), with at most 1024 entries of at most 1 MiB each.
- `seconds` ranges from 0.001 to 3600, and a value outside that range raises `ValueError`.
- The asyncio server ignores it and runs the handler for every request.

## Files

The native host's file threads do the stat and the reading for `file()`, `file_stream()`, and `app.static()`. The file threads run on the CPUs available to the shards, and reading from disk does not block a shard.

- `file_stream()`, and `file()` for files of 128 KiB or more: the file threads read the file contents and the shard writes them straight to the connection, without going through Python.
- `file()` reads smaller files into `response.body`, which is cheaper.
- Response headers, 304 and 206, and error types behave as usual.

```python
from oldman_server import OldmanServer
from oldman_server.response import file

app = OldmanServer("app")

@app.get("/report")
async def report(request):
    return await file("/srv/app/report.pdf")
```

For a `file()` response that the native host writes directly:

- The handler only opens the file, and a failure to open it is raised inside the handler. The file is read when the response is sent.
- Response middleware sees `response.body` as `None`. If middleware sets another body, that body is sent.
- `Content-Length` is the size of the file when it was opened. If the file becomes shorter afterwards, the connection is closed after the data already sent.
- It is not limited by `NATIVE_MAX_RESPONSE_SIZE`.

## Requests and connections

- **Request headers**: `request.headers` is a `NativeHeaders`. `[]`, `get`, `getone`, `getall`, `in`, and attribute access (`headers.content_type`) look up the native request directly. Iteration, `items()`, `len()`, `==`, `copy()`, and modification build a `Header` the first time one of them is used, and everything afterwards works on that `Header`. It is a `multidict.MultiMapping` (and also a `Mapping`), but not a `CIMultiDict`. All names obtained by iteration are lowercase, and the values have leading and trailing whitespace removed.
- **Raw request headers**: `request.head`, `raw_headers`, and `request_line` are rebuilt from the parsed request line and fields (one space after the colon, values with leading and trailing whitespace removed, names in the letter case the client used). They are not the original bytes the client sent.
- **Connection object**: `request.protocol` is a stand-in for the native connection and provides `state`, `version`, and `conn_info`.
- **Multipart forms**: C++ parses `request.form` and `request.files`. Forms that need Python's codecs or Unicode handling (non-ASCII part headers, non-UTF-8 fields, `filename*`, parts without a name, and format errors) are handled by the Python parser, with the same results.
- **`Expect: 100-continue`**: when the request body has not arrived yet, the native host sends `100 Continue` before handing the request to Python. It does not send it when the whole body has already arrived together with the request headers.
- **Empty lines before the request line**: they are skipped but count toward the request header limit (`REQUEST_MAX_HEADER_SIZE`), and exceeding it gets a 413.
- **Protocol errors**: errors such as an invalid request line, oversized request headers, bad chunked encoding, or a request body over the limit are passed to the application's error handler and answered with the corresponding status code.
- **Request body over `REQUEST_MAX_SIZE`**: the connection is closed after the response to this request (a `stream=True` handler reads the request body to the end as usual).
- **WebSocket**: it is also handled by `WebsocketImplProtocol`, and the `WEBSOCKET_*` settings apply as usual.
- **Listening socket not inheritable**: programs that the application starts through exec (`os.system` and so on) do not inherit the TCP listening socket, so they do not keep holding the port after the server exits. Worker processes receive it through multiprocessing and are not affected.

### Timeouts

| Setting | Behavior of the native host |
|---|---|
| `KEEP_ALIVE_TIMEOUT` | The idle limit between two requests |
| `REQUEST_TIMEOUT` | The deadline for the request headers to arrive, counted from the first byte of the request. When it expires, the error handler answers with 408 |
| `RESPONSE_TIMEOUT` | Applies while the handler runs (including while the request body is still arriving, when the timer restarts each time data is received). When it expires, the handler is cancelled and the error handler answers with 503 "Response Timeout". The timer stops once a streaming response has started |
| `KEEP_ALIVE_TIMEOUT` + `GRACEFUL_TCP_CLOSE_TIMEOUT` | The write deadline: when the client does not receive the response for this long (a large response is timed 1 MiB at a time), the connection is closed |
| `GRACEFUL_SHUTDOWN_TIMEOUT` | How long stopping waits for in-flight requests (see [Deployment](deployment.md#graceful-shutdown)) |

A deadline below 0.1 s (including 0) counts as 0.1 s, one above 24 h counts as 24 h, and infinity means no limit. Only for `RESPONSE_TIMEOUT` does `0` (or `None`) mean no limit; without a limit, the native host counts 24 h.

## Limits

| Setting or limit | Meaning |
|---|---|
| `NATIVE_MAX_REQUESTS` | The maximum number of requests being processed at the same time, split evenly among the shards. Open streaming responses and WebSockets count too. Not set by default (`None`, the same as `0`), which means no limit. When set, the native host answers requests over the limit with 503 directly, without going through the error handler, and logs a warning (at most one per minute) |
| `NATIVE_MAX_RESPONSE_SIZE` | The maximum size of a single complete response or stream chunk, 128 MiB by default. A `file()` written directly from a file is not limited by it. When a complete response or the start of a streaming response exceeds it, the error handler takes over (500). When a chunk exceeds it after a streaming response has started, the connection is closed after the data already sent |
| `NATIVE_MAX_MEMORY` | The memory available for the parts of in-flight request bodies that arrive together with the request headers. The default is the larger of 1 GiB and "number of shards × (2 × min(`REQUEST_MAX_SIZE`, 128 MiB) + 1 MiB)", split evenly among the shards. Each request counts as twice its body size plus 8 KiB, so with no request bodies 1 GiB holds about 130,000 in-flight requests. Exceeding it also gets a 503 and a logged warning. Parts that arrive later are flow-controlled by `REQUEST_BUFFER_SIZE` |
| `REQUEST_BUFFER_SIZE` | For a request body that is still arriving: the part handed to Python that the handler has not read yet does not exceed this size, so when the handler reads slowly, the connection receives slowly |
| Response headers | At most 128 fields and about 8 KiB in total. Exceeding this goes to the error handler (500). Behind nginx, the default `proxy_buffer_size` of nginx also holds only 4 or 8 KiB of upstream response headers |

### File descriptors

Each connection uses one file descriptor, and the soft limit of the process (`RLIMIT_NOFILE`, that is, `ulimit -n`) determines how many connections can be open at the same time. The native host leaves one tenth of it to the application for opening files, making database connections, and so on. When usage reaches nine tenths of the limit, it stops accepting new connections and logs a warning (at most one per minute). New connections wait in the kernel's listen queue, and accepting resumes once other connections close. While new connections are waiting, the native host closes keep-alive connections that have been idle for more than 1 second, the longest idle first. Requests being processed, streaming responses, and WebSockets are not affected. The queue length is set by `run(backlog=...)`, 2048 by default, and is capped by `net.core.somaxconn`.

The limit is counted per process. With multiple workers, a worker that is about to run out of descriptors temporarily stops taking part in accepting connections, and the other workers accept the new ones. Raise the limit for services with many connections. Where you change it depends on how the service is started:

- Started from a shell after logging in (SSH, a terminal, or tmux): `/etc/security/limits.conf`, which takes effect after you log in again. `ulimit -n` changes only the current shell and cannot exceed the hard limit.
- A systemd system service: `LimitNOFILE=` in the unit, or `DefaultLimitNOFILE=` in `/etc/systemd/system.conf`. PAM applies `limits.conf` at login, so it has no effect on these services, even when the unit sets `User=`.
- Docker: `docker run --ulimit nofile=65535:65535`.

To see the value actually in effect, check `Max open files` in `/proc/<PID>/limits`.

## I/O backends: epoll and io_uring

The I/O of the shards uses epoll by default. Set `NATIVE_REACTOR_BACKEND = "io_uring"` to use io_uring instead:

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_REACTOR_BACKEND = "io_uring"
```

- io_uring uses a separate build of the runtime for io_uring that ships in the wheel (`liboldman_native_uring.so`), loaded only when it is used.
- When the system does not allow io_uring (the default seccomp profile of containers, `kernel.io_uring_disabled`, Linux before 5.10, or a kernel that cannot allocate the memory for the ring), epoll is used instead and the warning `io_uring is unavailable (...): the native host uses epoll` is logged.
- Same-thread mode works with both backends.
- Any other value raises `ValueError` at startup. An empty string is the same as `epoll`.

Each backend does better than the other under some loads, and the default is epoll.

## Garbage collection

When the native host starts serving, it sets the first threshold of Python's garbage collector (the young generation) to `NATIVE_GC_THRESHOLD` (10000 by default), but only while the process still has Python's own default (700 on 3.12, 2000 from 3.13 on).

With many requests in flight, the default threshold collects the young generation every few milliseconds and promotes the objects of in-flight requests to the old generation, which soon triggers full collections that scan every object in the program. Each takes several milliseconds, all in-flight requests wait through it, and nothing gets reclaimed. After raising the threshold, a single-process workload with 512 requests waiting on a 1 ms timer at the same time used about 8% less main-thread time per request and had a lower p99 latency. The price is that garbage with reference cycles is collected a little later, occupying at most about ten thousand more objects.

Set it to `None` or `0` (write `0` in an environment variable) to leave the threshold unchanged:

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_GC_THRESHOLD = None   # do not adjust garbage collection
```

## Memory allocator

Most memory allocations of Python and of the native host go through glibc's malloc. After switching to tcmalloc, the server used about 7–11% less CPU per request on the machine used for the performance comparison (jemalloc and mimalloc fall between the two). Load it with `LD_PRELOAD`, and worker processes inherit it:

```sh
sudo apt install libtcmalloc-minimal4   # Debian / Ubuntu
LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libtcmalloc_minimal.so.4 python app.py
```

You can also set `PRELOAD` in the application (library paths, separated by spaces or colons; it takes effect only on Linux):

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.PRELOAD = "/usr/lib/x86_64-linux-gnu/libtcmalloc_minimal.so.4"
```

When `app.run()` (and `app.prepare()`) finds that `LD_PRELOAD` lacks these libraries, it executes the program once more with them: the same interpreter, options, and arguments, so output and side effects from before happen again. Worker processes inherit the libraries.

- A path that does not exist makes startup fail.
- An interactive session, or a program read from standard input, cannot be executed again and also fails. In that case, set `LD_PRELOAD` in the environment.

## Performance

For comparisons with other Python frameworks, and the throughput and CPU per request in each scenario, see the [performance comparison](https://github.com/alexliyu7352/oldman-server/blob/main/docs/en/benchmarks.md) in the oldman-server repository.

<!-- source: zh/oldman-server/native-host.md @ 7060f6e8 -->
