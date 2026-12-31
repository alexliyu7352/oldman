# Deployment

oldman-server serves only plain HTTP/1.1. Leave TLS, HTTP/2, and the caching of static assets to a front proxy (such as nginx or OpenResty), and have the application listen on a local unix socket or an internal network address. Processes are managed by systemd or by the service commands of a higher-level framework.

## Processes and workers

Production usually runs several workers: `app.run(..., workers=N)`, or `fast=True` (one worker per CPU). Worker processes are started with spawn and import the application's module again, so:

- put `app.run()` under `if __name__ == "__main__":`;
- write settings (`app.config.X = ...`), routes, and listeners at the top level of the module, so that workers can see them.

Each worker has only one thread that runs Python code, and the business logic, the ORM, and the templates all run on that thread, so the number of workers determines how much CPU can be used. Network IO and HTTP parsing are only a small part of the work, and you do not need to reserve cores for them:

| Situation | Setting |
|---|---|
| The service has a machine to itself | `fast=True`, or `workers` equal to the number of physical cores |
| A database, a task queue, or other programs run on the same machine | `workers` equal to the number of cores left to this service |
| The container limits CPU with a quota such as `--cpus` | `workers` equal to the number of cores in the quota; `fast=True` starts workers according to the number of CPUs it can see and ignores the quota |
| Several containers without a CPU quota run on the same machine | Set `NATIVE_CPU_AFFINITY = False` in every container: they cannot see which cores the others use |
| Only one process is possible (for example, state is kept in memory) | `workers=1`; network IO automatically uses other cores |

Memory use and the number of database connections grow with the number of workers: each worker has its own connection pool, so the total number of connections is the pool size times the number of workers. For how CPUs are divided among workers and when same-thread mode is enabled, see [Native host](native-host.md#cpu-allocation).

When the main process receives SIGTERM or SIGINT, it lets every worker shut down gracefully and exits after they have exited. Another signal during the shutdown kills the workers immediately. The same applies to workers that are restarting when the signal arrives (`app.m.restart()`, auto reload, or scaling): the main process finishes the step it is on and then stops all processes, including new processes that have just started, and it starts no new process once stopping has begun. A worker that receives SIGTERM or SIGINT also shuts down gracefully. If the signal arrives during startup, the worker cancels the startup listener that is running (at its next await), runs no further startup steps, runs the stop listeners that pair with the parts already executed as usual (such as `after_server_stop`), logs the INFO record "Startup interrupted by a stop signal", and exits normally. The main process does not treat this as a startup failure. So when startup is stuck waiting (for example, on a hanging database connection), stopping does not have to wait until the process is forcibly killed. Startup code that does not await cannot be cancelled; the worker stops after it returns. When the main process exits unexpectedly (including being killed with SIGKILL), the workers receive SIGTERM and stop, so they do not become unmanaged processes that still hold the port (Linux).

## Behind nginx

### One address per worker

When several workers run behind nginx (or OpenResty), have each worker listen on an address of its own as well, and let nginx balance the requests:

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.NATIVE_SERVER = True
app.config.NATIVE_WORKER_LISTEN = "/run/app/{n}.sock"   # worker 0 is /run/app/0.sock, and so on
app.config.TRUSTED_PROXIES = "unix"                     # trust only forwarding headers that arrive over a unix socket
app.config.UNIX_SOCKET_MODE = 0o660                     # only the service's user and its group (nginx) can connect
app.config.PROXIES_COUNT = 1

@app.get("/")
async def index(request):
    return json({"client": request.client_ip, "scheme": request.scheme})

if __name__ == "__main__":
    app.run(unix="/run/app/app.sock", workers=2)        # the run's own address keeps serving (health checks, direct access)
```

```nginx
upstream app {
    least_conn;
    server unix:/run/app/0.sock;
    server unix:/run/app/1.sock;
    keepalive 32;
}
server {
    location / {
        proxy_pass http://app;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host "";   # empty value: do not forward what the visitor sent
        proxy_set_header X-Forwarded-Port "";
        proxy_set_header X-Forwarded-Path "";
    }
}
```

Do not leave out the last three lines. Once the server trusts nginx, it reads these headers, and nginx passes on unchanged whatever the visitor sent in any header that nginx does not write. A visitor could then decide `request.host` and the URLs built from it.

Why each worker needs an address of its own: by default nginx speaks HTTP/1.1 to upstreams, reuses connections, and prefers the most recently released idle connection. When the load is not high, a few "hot" connections carry most of the requests, so if you give nginx only one address, requests concentrate on the workers that hold these connections. In a measurement with OpenResty 1.31 at about 40% load (20,000 requests per second, with a capacity of about 50,000 per second for two workers together), the ratio of requests between the less busy and the busier worker was as low as 0.10 with a TCP address and 0.72 with a unix socket, and the Python thread of the busier worker reached 0.9 cores. With one address per worker and `least_conn`, the ratio was 0.97–1.0, with about 0.65 cores on each side. The server can only decide which process a connection lands in, not how nginx spreads requests over existing connections, so nginx has to see each worker separately.

`NATIVE_WORKER_LISTEN` is a template in which `{n}` is replaced with the worker number:

- A single process is number 0, and n workers are numbered 0 to n−1. A new worker created by scaling up after scaling down takes the freed number, so the addresses stay the same, and so do the CPU groups set with `NATIVE_WORKER_CPUS`.
- The value is a unix socket path (`"/run/app/{n}.sock"`, optionally with the `unix:` prefix, with a path of at most 63 bytes) or `host:port` (`"127.0.0.1:81{n:02d}"` gives 8100, 8101, and so on). On a single host, use unix sockets to save the overhead of loopback TCP.
- The template must contain `{n}` and no other field. A format error raises `ValueError` when the main process starts.
- The run's own address (`/run/app/app.sock` in the example above) keeps serving and can be used for health checks and direct access.

Other points:

- A worker removes its socket file when it exits, and a restarted worker binds the same address. While it restarts, nginx temporarily marks the address it cannot connect to as failed (`max_fails` and `fail_timeout`, by default 1 attempt and 10 seconds) and sends the requests to other workers.
- When the number of workers changes, update nginx's `upstream` at the same time.
- The listen backlog of the socket is 2048 by default, so when nginx opens hundreds of upstream connections at once, a unix socket does not cause nginx to answer 502 because its queue is full. To change it, use `app.run(backlog=...)`. The kernel caps it at `net.core.somaxconn`.
- Response headers are limited to 128 fields and about 8 KiB in total. The default `proxy_buffer_size` of nginx also holds only 4 or 8 KiB of upstream response headers.

### Unix socket permissions

The permission bits of the unix sockets that the server binds (`unix=` and `NATIVE_WORKER_LISTEN`) are set by `UNIX_SOCKET_MODE`, `0o666` by default, which means any account on the machine can connect. You can write `0o660` or an octal string (in an environment variable, write `OLDMAN_SERVER_UNIX_SOCKET_MODE=0o660`). A value outside 0–0o777 raises `ValueError` at bind time.

`TRUSTED_PROXIES = "unix"` trusts every process that can connect to these sockets. So also set `UNIX_SOCKET_MODE = 0o660`, and either put nginx's user in the group of the service process or place the sockets in a directory that only the two can enter. Otherwise any account on the machine can connect and forge `X-Forwarded-For`. On Debian and Ubuntu, nginx runs as `www-data`:

```sh
sudo usermod -aG app www-data   # add nginx to app, the group of the service process, then restart nginx
```

### Proxying WebSocket through nginx

The configuration above sets `Connection` to empty so that upstream connections are reused, which means WebSocket upgrade requests do not reach the application. To proxy WebSocket, decide `Connection` from the request's `Upgrade`:

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      '';
}
server {
    location / {
        proxy_pass http://app;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host "";   # empty value: do not forward what the visitor sent
        proxy_set_header X-Forwarded-Port "";
        proxy_set_header X-Forwarded-Path "";
    }
}
```

For ordinary requests, `Upgrade` is empty, so `Connection` stays empty and upstream connections are still reused.

## Proxy headers and the client address

Behind a proxy, the TCP peer is the proxy, not the client. The addresses on the request object are:

| Attribute | Meaning |
|---|---|
| `request.ip` | The address of the TCP peer (empty for a unix socket connection) |
| `request.remote_addr` | The client address taken from forwarding headers. It is an empty string when there is no trusted forwarding header |
| `request.client_ip` | `remote_addr`, or `ip` when that is empty. Use it when you check the client address |
| `request.scheme`, `request.host` | The scheme and host from a trusted forwarding header when there is one, otherwise those of the actual connection and the `Host` request header |
| `request.forwarded` | The parsed forwarding information (`for`, `proto`, `host`, `port`, `path`, and so on) |

Forwarding headers are parsed according to the settings below. When none of them is set, no forwarding header is read:

| Setting | Effect |
|---|---|
| `FORWARDED_SECRET` | Reads the RFC 7239 `Forwarded` header and takes only the element whose `secret=` or `by=` equals this value. When not set, `Forwarded` is not read. When such an element is found, no other forwarding header is looked at |
| `REAL_IP_HEADER` | Takes the value of this request header as the client address (such as `"X-Real-IP"`), with priority over `X-Forwarded-For` |
| `PROXIES_COUNT` | Takes the Nth address from the right of `X-Forwarded-For` (or of the header named by `FORWARDED_FOR_HEADER`), where N is the number of trusted proxy layers in front. When not set, that header is not read |
| `FORWARDED_FOR_HEADER` | The header that `PROXIES_COUNT` reads, `"X-Forwarded-For"` by default |
| `TRUSTED_PROXIES` | Trusts forwarding headers only on connections from these sources, see below |

`X-Forwarded-Proto` (or `X-Scheme`), `X-Forwarded-Host`, `X-Forwarded-Port`, and `X-Forwarded-Path` are read only after a client address has been obtained from `REAL_IP_HEADER` or `X-Forwarded-For`.

### Trusting only the proxy's forwarding headers

`TRUSTED_PROXIES` holds addresses or networks (a list, or a comma-separated string such as `"127.0.0.1, 10.0.0.0/8"`), and `"unix"` stands for unix socket connections. Once it is set, only the forwarding headers of connections from these sources take effect as in the table above. For other connections, `remote_addr` is empty, and `client_ip`, `scheme`, and `host` come from the actual connection. IPv4-mapped addresses (`::ffff:a.b.c.d`) received by a dual-stack listener are compared against IPv4 networks. A format error raises `ValueError` when the server starts.

When `TRUSTED_PROXIES` is not set, forwarding headers take effect as in the table above for all connections, so anyone who can connect directly to the application's port can forge the client address. Either set `TRUSTED_PROXIES`, or make sure that only the proxy can connect to the application.

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.TRUSTED_PROXIES = "127.0.0.1, 10.0.0.0/8"   # the addresses or networks of the front proxies
app.config.PROXIES_COUNT = 1                            # take the 1st address from the right of X-Forwarded-For

@app.get("/whoami")
async def whoami(request):
    return json({
        "client_ip": request.client_ip,
        "remote_addr": request.remote_addr,
        "scheme": request.scheme,
        "host": request.host,
    })
```

When a request from 127.0.0.1 carries `X-Forwarded-For: 198.51.100.9, 203.0.113.7`, `X-Forwarded-Proto: https`, and `X-Forwarded-Host: example.com`, then `client_ip` and `remote_addr` are `203.0.113.7`, `scheme` is `https`, and `host` is `example.com`. When the same request comes from an address that is not in `TRUSTED_PROXIES`, `remote_addr` is empty, `client_ip` is the TCP peer, `scheme` is `http`, and `host` comes from the `Host` request header.

## Graceful shutdown

When it receives SIGTERM or SIGINT (or `app.stop()` is called), the server process does the following in order:

1. Runs the `before_server_stop` listeners.
2. Stops accepting new connections and closes connections that have been idle for a second. A connection used within the last second stays open until it has been idle for a second, and requests that arrive on it are still answered.
3. Keeps serving busy connections (including pipelined requests that have already arrived) and waits, for up to `GRACEFUL_SHUTDOWN_TIMEOUT` (15 seconds by default), until in-flight requests finish and their responses are written. A busy connection is closed after its last response, which carries `Connection: close`.
4. Cancels the handlers that are still running after the deadline: a request that has no response yet gets no answer at all, and its connection is simply closed. For a stream that has started, what the handler sends in its `finally` still reaches the client. Behind nginx, nginx resends idempotent requests to other workers (the default `error` of `proxy_next_upstream`). After cancelling, it waits at most 1 more second. A handler that ignores the cancellation and keeps running is left behind (a warning is logged), and the server stops as usual.
5. Finishes the background tasks: the tasks of `app.tasks.add()` and `app.add_task()` are cancelled (the named ones of `add_task()` have already been cancelled before step 1); the tasks of `app.tasks.spawn()` and the signal handlers that `app.dispatch()` runs in the background may run to completion, for at most `GRACEFUL_SHUTDOWN_TIMEOUT` counted from step 2. Cancelled tasks have at most one more `GRACEFUL_SHUTDOWN_TIMEOUT` to clean up (see [background tasks](middleware-and-listeners.md#when-the-server-stops)).
6. Runs the `after_server_stop` listeners and exits.

SIGTERM and SIGINT received during the shutdown are ignored.

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.GRACEFUL_SHUTDOWN_TIMEOUT = 30.0   # when stopping, wait up to 30 seconds for in-flight requests (default 15)
```

Requests that are cut off by the shutdown are not logged separately.

## When a worker ends unexpectedly

When a worker ends without having been asked to stop, the main process starts a new process in its place. This covers a worker that is killed (for example, by the system when memory runs out), crashes, calls `os._exit()` in its code, or receives a stop signal of its own. The replacement keeps the name and the number, so its CPUs and its `NATIVE_WORKER_LISTEN` address stay the same. A WARNING on `oldman_server.root` names the worker, its process ID, the signal or exit code, and how long until the replacement starts:

```text
Oldman-Server-0-0 [4711] ended unexpectedly (SIGKILL): its replacement starts in 0s
```

- The first replacement starts at once. If it ends too, or fails as it starts (for example, `before_server_start` cannot connect to the database), the next one waits 1 second, then 2 seconds, 4 seconds, and so on up to 30 seconds. The count starts over once a replacement has served for a minute. Meanwhile the other workers keep serving, and the main process does not exit.
- A replacement that has not started within 30 seconds (for example, a connection in `before_server_start` that never answers) is killed and counts as one that failed as it started; the next tries get up to 30 seconds more. A process that is killed does not run its stop listeners. When starting really takes longer, raise this limit: in an oldman project with `web.worker_startup_timeout` (seconds); when you use the server directly, with `WorkerManager.THRESHOLD = 600` (from `oldman_server.worker.manager`, in units of 0.1 seconds) before `app.run()`. The same limit applies when the service starts.
- A worker that fails while the service starts is not replaced: the whole service ends, see [When a listener fails](middleware-and-listeners.md#when-a-listener-fails). Workers that fail in `app.m.restart()` or auto reload, and processes started with `app.manager.manage()`, are not replaced either.
- `app.m.restart(zero_downtime=True)` stops the old worker only when the new one has started, however long that takes. When the new worker cannot start, the old one keeps serving, but it is not replaced if it ends unexpectedly later. Once the error is solved, call `app.m.restart()` again; the whole service does not have to be restarted.
- When a worker started by `app.m.restart()` or `app.m.scale()` has not started within the same limit, `oldman_server.error` logs an ERROR. It is neither killed nor tried again: it may only be slow. If it does hang, restart once more.
- `app.stop(terminate=False)` stops only the worker that calls it, and that worker is replaced as well. To have fewer workers, use `app.m.scale()`.
- A single-process run has no main process to replace it. There, systemd restarts the service (`Restart=on-failure` below).

## Worker health monitoring

When the event loop of a worker is blocked by code that does not yield (synchronous IO, an endless loop, or a long computation), the worker no longer answers any request, but its process is still there. Set `WORKER_HEALTH_TIMEOUT` (in seconds, at least 1), and the worker manager detects and restarts such a worker:

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.WORKER_HEALTH_TIMEOUT = 10   # restart a worker whose event loop sends no heartbeat for 10 seconds
```

- Every `WORKER_HEALTH_TIMEOUT` ÷ 4 seconds (at least 0.5 seconds), each worker writes the monotonic clock from its own event loop into shared memory allocated by the main process. When the event loop is blocked, the heartbeat stops with it.
- When the worker manager finds that a worker whose startup was confirmed has sent no heartbeat for longer than the limit, it logs a WARNING record to `oldman_server.root` (the worker name and how long there has been no heartbeat). It first has the worker write the call stacks of its threads to its own stderr (faulthandler, signal SIGUSR2; a separate note is then logged), ends it with SIGKILL about 0.2 seconds later, and then replaces it like [a worker that ended unexpectedly](#when-a-worker-ends-unexpectedly). No graceful shutdown is attempted: the event loop has already been blocked past the limit and its requests are all stalled, while a worker with shard threads of its own would still keep accepting connections but never answer them.
- Workers that are scaled up or restarted are monitored automatically once their startup is confirmed. Workers that are starting or restarting are not checked, and no process is restarted once the service has started stopping.
- Only the service workers managed by the worker manager are monitored. A single-process run has no worker manager and is not monitored, and processes started with `app.manager.manage()` are not included either. When the setting is absent or `0`, nothing is monitored and there is no overhead. A value that is not a number of at least 1 raises `ValueError` at startup.

The limit must be longer than the longest time the event loop is occupied in normal operation (synchronous calls and long computations). If the limit is too short, workers that are healthy but slow are restarted as well.

## Running under systemd

The unit below runs `/srv/app/app.py` as the user `app`. `RuntimeDirectory=app` makes systemd create `/run/app` at startup (owned by the user and group `app`), which is where the unix sockets above go. `RuntimeDirectoryMode=0750` lets nginx, as a member of the same group, enter it. Save it as `/etc/systemd/system/app.service`:

```ini
[Unit]
Description=app (oldman-server)
After=network.target

[Service]
User=app
Group=app
WorkingDirectory=/srv/app
ExecStart=/srv/app/.venv/bin/python app.py
KillMode=mixed
RuntimeDirectory=app
RuntimeDirectoryMode=0750
Environment=OLDMAN_SERVER_GRACEFUL_SHUTDOWN_TIMEOUT=30
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now app
```

- Settings can be written in `Environment=` with the prefix `OLDMAN_SERVER_`.
- `KillMode=mixed` makes `systemctl stop` send SIGTERM to the main process only. The main process stops the workers and the processes started with `app.manager.manage()` in order, waits for them to finish, and exits. After the main process has exited (or when `TimeoutStopSec` expires), systemd ends the remaining processes with SIGKILL. Without this line the mode is `control-group`, where every process receives SIGTERM at the same time: each worker still stops only once and finishes as usual, but the other processes also stop on their own at the same time, no longer in the main process's order.
- After the main process starts stopping, it waits at most 2 × `GRACEFUL_SHUTDOWN_TIMEOUT` + 5 seconds (65 seconds in the example above) and then forcibly ends the processes that are still running (for example, a worker stuck in code that does not await in `before_server_start`). `TimeoutStopSec` (90 seconds by default) must be longer than this limit, so raise `TimeoutStopSec` when you raise `GRACEFUL_SHUTDOWN_TIMEOUT`.
- When `PRELOAD` is set (see [Native host](native-host.md#memory-allocator)), the program executes itself once more, which works under systemd as well. You can also write `Environment=LD_PRELOAD=...` directly in the unit.

<!-- source: zh/oldman-server/deployment.md @ 7060f6e8 -->
