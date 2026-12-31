# 部署

oldman-server 只服务明文 HTTP/1.1。TLS、HTTP/2 与静态资源的缓存交给前端代理（如 nginx、OpenResty），应用监听本机的 unix socket 或内网地址；进程由 systemd 或上层框架的服务命令管理。

## 进程与 worker

生产环境一般启动多个 worker：`app.run(..., workers=N)`，或 `fast=True`（每个 CPU 一个 worker）。worker 进程以 spawn 方式启动、重新导入应用所在的模块，所以：

- `app.run()` 要放在 `if __name__ == "__main__":` 之下；
- 设置（`app.config.X = ...`）、路由、监听器都写在模块的顶层，worker 才看得到。

每个 worker 只有一个线程执行 Python 代码，业务逻辑、ORM、模板都在这个线程上，所以能用上多少 CPU 由 worker 数决定。网络收发和 HTTP 解析只占很小一部分，不需要为它预留核：

| 情况 | 设置 |
|---|---|
| 服务独占一台机器 | `fast=True`，或 `workers` 等于物理核数 |
| 同一台机器上还有数据库、任务队列等程序 | `workers` 等于留给本服务的核数 |
| 容器用 `--cpus` 等配额限制 CPU | `workers` 等于配额的核数；`fast=True` 按能看到的 CPU 数启动，不看配额 |
| 同一台机器上有多个没有 CPU 配额的容器 | 每个容器都设 `NATIVE_CPU_AFFINITY = False`：它们互相看不到对方用了哪些核 |
| 只能有一个进程（例如状态保存在内存里） | `workers=1`，网络收发自动使用另外的核 |

内存占用和数据库连接数随 worker 数增加：每个 worker 有自己的连接池，总连接数是连接池大小乘以 worker 数。CPU 怎样分给各 worker、同线程模式何时启用，见[原生主机](native-host.md#cpu-分配)。

主进程收到 SIGTERM 或 SIGINT 时让各 worker 优雅停止，等它们退出后自己退出；停止期间再收到一次信号，就直接杀掉 worker。信号到达时正在重启的 worker（`app.m.restart()`、自动重载、扩缩）也一样：主进程处理完手上这一步，再停止全部进程，包括刚启动的新进程，停止开始之后不再启动新进程。 worker 收到 SIGTERM 或 SIGINT 同样优雅停止；在启动期间收到的，取消正在执行的启动监听器（在它的下一个 await 处），之后的启动步骤不再执行，与已执行部分配对的停止监听器照常执行（如 `after_server_stop`），记一条 INFO “Startup interrupted by a stop signal” 后正常退出，主进程不把它当作启动失败。所以启动卡在等待上（例如数据库连接挂起）时，停止不用等到被强制结束。不 await 的启动代码无法取消，它返回之后再停止。 主进程意外退出（包括被 SIGKILL）时，worker 收到 SIGTERM 而停止，不会成为无人管理、仍占着端口的进程（Linux）。

## 放在 nginx 之后

### 每个 worker 一个地址

多个 worker 放在 nginx（或 OpenResty）之后时，让每个 worker 另外监听自己的地址，由 nginx 按请求均衡：

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.NATIVE_SERVER = True
app.config.NATIVE_WORKER_LISTEN = "/run/app/{n}.sock"   # worker 0 是 /run/app/0.sock，依次类推
app.config.TRUSTED_PROXIES = "unix"                     # 只信任经 unix socket 来的转发头
app.config.UNIX_SOCKET_MODE = 0o660                     # 只有服务的用户与同组（nginx）能连上
app.config.PROXIES_COUNT = 1

@app.get("/")
async def index(request):
    return json({"client": request.client_ip, "scheme": request.scheme})

if __name__ == "__main__":
    app.run(unix="/run/app/app.sock", workers=2)        # 运行本身的地址照常服务（健康检查、直接访问）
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
        proxy_set_header X-Forwarded-Host "";   # 空值：不转发访客自带的
        proxy_set_header X-Forwarded-Port "";
        proxy_set_header X-Forwarded-Path "";
    }
}
```

最后三行不能省：服务器信任 nginx 之后会读这几个头，nginx 没写的头会把访客自带的原样转发，访客就能决定 `request.host` 和用它拼出的网址。

为什么要每个 worker 一个地址：nginx 默认对上游用 HTTP/1.1 并复用连接，且优先取最近释放的空闲连接。负载不高时少数几条“热”连接承担大部分请求，所以只给 nginx 一个地址时，请求集中在这几条连接所在的 worker。以 OpenResty 1.31 实测，约四成负载（2 万请求/秒，两个 worker 共约 5 万/秒的能力）时，较闲与较忙 worker 的请求比，TCP 地址最低 0.10，unix socket 最低 0.72，较忙 worker 的 Python 线程到 0.9 核；每个 worker 一个地址并用 `least_conn` 时为 0.97–1.0，两边各约 0.65 核。服务器只能决定连接落在哪个进程，决定不了 nginx 在已有连接上怎么分请求，所以要让 nginx 分别看待各 worker。

`NATIVE_WORKER_LISTEN` 是一个模板，`{n}` 换成 worker 编号：

- 单进程为 0；n 个 worker 的编号是 0 到 n−1。缩减后再扩容的新 worker 取空出的编号，所以各地址不变，用 `NATIVE_WORKER_CPUS` 指定的 CPU 组也不变。
- unix socket 路径（`"/run/app/{n}.sock"`，也可加 `unix:` 前缀，路径最长 63 字节），或 `host:port`（`"127.0.0.1:81{n:02d}"` 即 8100、8101……）。同机部署用 unix socket，省掉 loopback TCP 的开销。
- 模板里必须有 `{n}`，不能有别的字段；格式错误在主进程启动时报 `ValueError`。
- 运行本身的地址（上例的 `/run/app/app.sock`）照常服务，可用于健康检查与直接访问。

其他要点：

- worker 退出时删除自己的 socket 文件，重启的 worker 绑定同一地址。重启期间连接不上的地址被 nginx 暂时标记为失败（`max_fails`、`fail_timeout`，默认 1 次、10 秒），请求改走其他 worker。
- worker 数改变时，nginx 的 `upstream` 要同时增减。
- 监听 socket 的 backlog 默认 2048：nginx 同时打开上百条上游连接时，unix socket 不会因队列满而让 nginx 回 502。要改用 `app.run(backlog=...)`，内核以 `net.core.somaxconn` 为上限。
- 响应头最多 128 个字段、合计约 8 KiB；nginx 默认的 `proxy_buffer_size` 也只容纳 4 或 8 KiB 的上游响应头。

### unix socket 的权限

服务器绑定的 unix socket（`unix=`、`NATIVE_WORKER_LISTEN`）的权限位由 `UNIX_SOCKET_MODE` 决定，默认 `0o666`，即本机任何账号都能连上。可写 `0o660` 或八进制字符串（环境变量写 `OLDMAN_SERVER_UNIX_SOCKET_MODE=0o660`），不是 0–0o777 的值在绑定时报 `ValueError`。

`TRUSTED_PROXIES = "unix"` 信任所有能连上这些 socket 的进程，所以同时设 `UNIX_SOCKET_MODE = 0o660`，并让 nginx 的用户属于服务进程的组（或把 socket 放在只有两者能进入的目录里），否则本机任何账号都能连上并伪造 `X-Forwarded-For`。在 Debian / Ubuntu 上，nginx 的用户是 `www-data`：

```sh
sudo usermod -aG app www-data   # 让 nginx 进入服务进程的组 app，之后重启 nginx
```

### 经 nginx 转发 WebSocket

上面的配置为了复用上游连接把 `Connection` 设为空，WebSocket 的升级请求因此到不了应用。要转发 WebSocket，按请求的 `Upgrade` 决定 `Connection`：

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
        proxy_set_header X-Forwarded-Host "";   # 空值：不转发访客自带的
        proxy_set_header X-Forwarded-Port "";
        proxy_set_header X-Forwarded-Path "";
    }
}
```

普通请求的 `Upgrade` 为空，`Connection` 仍为空，上游连接照样复用。

## 代理头与客户端地址

放在代理之后时，TCP 对端是代理，不是客户端。请求对象上的地址：

| 属性 | 含义 |
|---|---|
| `request.ip` | TCP 对端的地址（unix socket 连接时为空） |
| `request.remote_addr` | 由转发头得到的客户端地址；没有可信的转发头时为空字符串 |
| `request.client_ip` | `remote_addr`，为空时取 `ip`。判断客户端地址时用它 |
| `request.scheme`、`request.host` | 有可信的转发头时取其中的协议与主机，否则取实际连接与 `Host` 请求头 |
| `request.forwarded` | 解析出的转发信息（`for`、`proto`、`host`、`port`、`path` 等） |

转发头按下面的设置解析，什么都不设时不读任何转发头：

| 设置 | 作用 |
|---|---|
| `FORWARDED_SECRET` | 读 RFC 7239 的 `Forwarded` 头，只取 `secret=` 或 `by=` 与它相同的那一项；不设则不读 `Forwarded`。找到这一项时，其他转发头都不再看 |
| `REAL_IP_HEADER` | 直接取这个请求头的值作为客户端地址（如 `"X-Real-IP"`），先于 `X-Forwarded-For` |
| `PROXIES_COUNT` | 取 `X-Forwarded-For`（或 `FORWARDED_FOR_HEADER` 指定的头）从右数第 N 个地址，N 即前面可信代理的层数；不设则不读它 |
| `FORWARDED_FOR_HEADER` | `PROXIES_COUNT` 读的头，默认 `"X-Forwarded-For"` |
| `TRUSTED_PROXIES` | 只信任来自这些来源的连接的转发头，见下文 |

由 `REAL_IP_HEADER` 或 `X-Forwarded-For` 得到客户端地址之后，才接着读 `X-Forwarded-Proto`（或 `X-Scheme`）、`X-Forwarded-Host`、`X-Forwarded-Port`、`X-Forwarded-Path`。

### 只信任代理发来的转发头

`TRUSTED_PROXIES` 是地址或网段（列表，或逗号分隔的字符串，如 `"127.0.0.1, 10.0.0.0/8"`），`"unix"` 表示 unix socket 连接。设置之后，只有来自这些来源的连接的转发头才按上表生效；其他连接的 `remote_addr` 为空，`client_ip`、`scheme`、`host` 取实际连接。双栈监听收到的 IPv4 映射地址（`::ffff:a.b.c.d`）按 IPv4 网段比较。格式错误在服务器启动时报 `ValueError`。

不设 `TRUSTED_PROXIES` 时，转发头对所有连接都按上表生效：能直接连上应用端口的人都能伪造客户端地址。所以要么设 `TRUSTED_PROXIES`，要么保证只有代理能连上应用。

```python
from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.TRUSTED_PROXIES = "127.0.0.1, 10.0.0.0/8"   # 前端代理所在的地址或网段
app.config.PROXIES_COUNT = 1                            # 取 X-Forwarded-For 从右数第 1 个

@app.get("/whoami")
async def whoami(request):
    return json({
        "client_ip": request.client_ip,
        "remote_addr": request.remote_addr,
        "scheme": request.scheme,
        "host": request.host,
    })
```

来自 127.0.0.1 的请求带 `X-Forwarded-For: 198.51.100.9, 203.0.113.7`、`X-Forwarded-Proto: https`、`X-Forwarded-Host: example.com` 时，`client_ip` 与 `remote_addr` 是 `203.0.113.7`，`scheme` 是 `https`，`host` 是 `example.com`；同样的请求来自不在 `TRUSTED_PROXIES` 里的地址时，`remote_addr` 为空，`client_ip` 是 TCP 对端，`scheme` 是 `http`，`host` 取 `Host` 请求头。

## 优雅停止

收到 SIGTERM 或 SIGINT（或调用 `app.stop()`）时，服务进程依次：

1. 执行 `before_server_stop` 监听器；
2. 停止接受新连接，关闭空闲满一秒的连接；最近一秒内用过的，等它空闲满一秒再关，这段时间里来的请求照常回应；
3. 忙的连接照常服务（已经送达的 pipelined 请求也服务），在 `GRACEFUL_SHUTDOWN_TIMEOUT`（默认 15 秒）内等在途请求结束、响应写完；忙的连接在最后一个响应之后关闭，响应带 `Connection: close`；
4. 期限过后取消仍在运行的 handler：还没开始回应的请求不再得到任何回答，连接直接关闭；已经开始的流，handler 在 `finally` 里送出的结尾仍会送到。放在 nginx 之后时，nginx 对幂等请求会改发给别的 worker（`proxy_next_upstream` 默认的 `error`）。取消之后最多再等 1 秒，不理会取消、继续运行的 handler 被留下（记一条警告），服务器照常停止；
5. 结束后台任务：`app.tasks.add()` 与 `app.add_task()` 的任务被取消（`add_task()` 有名称的任务在第 1 步之前就已经取消）；`app.tasks.spawn()` 的任务与 `app.dispatch()` 在后台运行的信号处理函数可以做完，从第 2 步算起最多 `GRACEFUL_SHUTDOWN_TIMEOUT`。被取消的任务最多再有一个 `GRACEFUL_SHUTDOWN_TIMEOUT` 用来收尾（见[后台任务](middleware-and-listeners.md#服务器停止时)）；
6. 执行 `after_server_stop` 监听器，退出。

停止期间再收到的 SIGTERM、SIGINT 被忽略。

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.GRACEFUL_SHUTDOWN_TIMEOUT = 30.0   # 停止时最多等在途请求 30 秒（默认 15）
```

关机时被截断的请求不另记日志。

## worker 意外结束时

worker 没有被要求停止就结束时，主进程启动一个新的进程补上：被杀掉（例如内存不足时被系统杀掉）、崩溃、代码里调用了 `os._exit()`、单独收到停止信号。补上的进程沿用原来的名字与编号，因此 CPU 和 `NATIVE_WORKER_LISTEN` 的地址不变。`oldman_server.root` 记一条 WARNING，写明哪个 worker、进程号、信号或退出码，以及多久之后补：

```text
Oldman-Server-0-0 [4711] ended unexpectedly (SIGKILL): its replacement starts in 0s
```

- 第一次立即补。补上的进程又结束，或者启动时出错（例如 `before_server_start` 连不上数据库），下一次隔 1 秒，再下一次 2 秒、4 秒，最长 30 秒；补上的进程服务满一分钟后重新算起。其间其他 worker 照常服务，主进程不退出。
- 补上的进程 30 秒内没有启动完成（例如 `before_server_start` 里的连接一直没有回应），就被杀掉，按启动时出错处理；之后几次最多再多等 30 秒。被杀掉的进程不执行停止监听器。启动确实更久时放宽这个时限：oldman 项目设 `web.worker_startup_timeout`（秒）；直接使用服务器时，在 `app.run()` 之前设 `WorkerManager.THRESHOLD = 600`（来自 `oldman_server.worker.manager`，单位 0.1 秒）。服务启动时用的也是这个时限。
- 服务启动时就失败的 worker 不补：整个服务结束，见[监听器失败时](middleware-and-listeners.md#监听器失败时)。`app.m.restart()`、自动重载时失败的，以及 `app.manager.manage()` 启动的进程也不补。
- `app.m.restart(zero_downtime=True)` 在新 worker 启动完成后才停止旧 worker，不论要多久。新 worker 没能启动时，旧 worker 继续服务，但它之后意外结束就不会补上：排除错误后再调用一次 `app.m.restart()`，不必重启整个服务。
- `app.m.restart()` 或 `app.m.scale()` 启动的 worker 超过同一个时限还没有启动完成时，`oldman_server.error` 记一条 ERROR，不杀掉也不再试：它可能只是慢。确定卡住了，就再重启一次。
- `app.stop(terminate=False)` 只停止调用它的那个 worker，它同样会被补上；要减少 worker 用 `app.m.scale()`。
- 单进程运行没有主进程来补，由 systemd 重启（下文的 `Restart=on-failure`）。

## worker 存活监视

worker 的事件循环被不让出的代码（同步的 IO、死循环、长时间的计算）阻塞时，它不再应答任何请求，进程却还在。设 `WORKER_HEALTH_TIMEOUT`（秒，至少 1），worker manager 就会发现并重启这样的 worker：

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.WORKER_HEALTH_TIMEOUT = 10   # 事件循环 10 秒没有心跳，就重启这个 worker
```

- 每个 worker 在自己的事件循环上每 `WORKER_HEALTH_TIMEOUT` ÷ 4 秒（至少 0.5 秒）把单调时钟写进主进程分配的共享内存，事件循环被阻塞时心跳随之停止。
- worker manager 发现某个已确认启动的 worker 超过期限没有心跳时，在 `oldman_server.root` 记一条 WARNING（worker 名与多久没有心跳），先让它把各线程的调用栈写到它自己的 stderr（faulthandler，信号 SIGUSR2；日志里随即另记一条说明），约 0.2 秒后以 SIGKILL 结束它，再照[意外结束的 worker](#worker-意外结束时) 补上。不做优雅停止：它的事件循环已经阻塞超过期限，上面的请求都已停住，而有自己 shard 线程的 worker 还会继续接受连接却不再回答。
- 扩容、重启后的 worker 确认启动之后自动受监视；启动中、重启中的 worker 不检查；服务开始停止之后不再重启任何进程。
- 只监视 worker manager 管理的服务 worker：单进程运行没有 worker manager，不监视；`app.manager.manage()` 启动的进程也不在其内。不设或设为 `0` 时不监视，没有任何开销；不是至少 1 的数在启动时报 `ValueError`。

期限要比正常情况下事件循环最长的一次占用（同步调用、长计算）长：期限太短，正常但较慢的 worker 也会被重启。

## 用 systemd 管理

下面的 unit 以用户 `app` 运行 `/srv/app/app.py`。`RuntimeDirectory=app` 让 systemd 在启动时建好 `/run/app`（属于 `app` 用户与组），上文的 unix socket 就放在这里；`RuntimeDirectoryMode=0750` 让同组的 nginx 能进入。保存为 `/etc/systemd/system/app.service`：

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

- 设置可以写在 `Environment=` 里，前缀是 `OLDMAN_SERVER_`。
- `KillMode=mixed` 让 `systemctl stop` 只向主进程发 SIGTERM：主进程按顺序停止各 worker 与 `app.manager.manage()` 启动的进程，等它们收尾后退出；主进程退出之后（或 `TimeoutStopSec` 到期时），systemd 再以 SIGKILL 结束剩下的进程。不写时是 `control-group`，每个进程同时收到 SIGTERM：worker 照样只停止一次、照常收尾，但其他进程也同时各自停止，不再按主进程的顺序。
- 主进程开始停止之后，最多等 2 × `GRACEFUL_SHUTDOWN_TIMEOUT` + 5 秒（上例为 65 秒），之后强制结束仍在运行的进程（例如卡在 `before_server_start` 里不 await 的代码上的 worker）。`TimeoutStopSec`（默认 90 秒）要大于这个期限；调大 `GRACEFUL_SHUTDOWN_TIMEOUT` 时跟着调大 `TimeoutStopSec`。
- 设了 `PRELOAD`（见[原生主机](native-host.md#内存分配器)）时程序会重新执行一次，这在 systemd 下同样可行；也可以直接在 unit 里写 `Environment=LD_PRELOAD=...`。
