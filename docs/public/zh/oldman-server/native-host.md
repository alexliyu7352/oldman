# 原生主机

原生主机是 oldman-server 在 Linux 上默认使用的 HTTP 服务器：一个用 C++ 写成、基于 Asio 的 HTTP/1.1 服务器，运行在应用的进程里。网络 IO、HTTP 解析与写出由原生的 shard 承担，请求的路由也在 C++ 里查找；中间件、异常处理、生命周期和 handler 仍在 Python 中执行，每个请求照旧在自己的 Task 里运行，contextvars、取消与超时都照常可用。

它服务明文 HTTP/1.1，监听 TCP 或 unix socket，支持 keep-alive、pipelining、chunked 请求体、流式请求与流式响应、背压、`100-continue` 和 WebSocket。不提供 TLS、HTTP/2 与 HTTP/3：TLS 由前端代理（如 nginx）终止，见[部署](deployment.md)。

本页说明原生主机何时服务、如何使用 CPU、哪些请求不经 Python，以及相关设置。设置的写法（`app.config.X = ...` 或环境变量 `OLDMAN_SERVER_X`）见[应用与配置](application.md)。

## 何时由原生主机服务

由设置 `NATIVE_SERVER` 决定：

| `NATIVE_SERVER` | Linux | macOS、Windows |
|---|---|---|
| 不设（默认） | 装有原生扩展时由原生主机服务；缺少时记一条警告，由 asyncio 服务器服务 | asyncio 服务器 |
| `True` | 原生主机；缺少原生扩展时启动报错，不会悄悄换用较慢的服务器 | 记一条警告，由 asyncio 服务器服务，所以开发机与 Linux 生产环境可以用同一份配置 |
| `False` | asyncio 服务器 | asyncio 服务器 |

只想在某个环境里用 asyncio 服务器时，设 `False`：

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_SERVER = False        # 或环境变量 OLDMAN_SERVER_NATIVE_SERVER=false
```

`app.run()`、`app.create_server()` 和测试客户端 `app.test_client` 都经原生主机服务。`main_process_*` 监听器只在 `app.run()` 时触发，另外两种没有主进程，登记过就记一条警告。`app.create_server()` 创建后立即开始服务，它的 `asyncio_server_kwargs`（如 `start_serving=False`）只对 asyncio 服务器有效。

以下情况由 asyncio 服务器服务，并记一条警告，两者都照常服务：

- 同一个进程里的第二个服务器（应用的另一个地址，或另一个应用的服务器）：每个进程同时只有一个原生服务器。前一个停止，或它的事件循环关闭之后，下一个才能使用原生主机。
- 父进程已经运行过原生主机、再用 `fork` 方式启动的子进程：fork 出的子进程有原生运行时的状态，却没有它的线程。默认的 `spawn` 方式不受影响。

## 线程、进程与 CPU

### 单进程

`app.run()` 不带 `workers`、`fast`、`dev`、`auto_reload` 时，原生主机就在当前进程里服务，不经 worker manager，所以没有 `app.m`。 进程里有一个 Python 线程（一个普通 GIL 解释器、一个 uvloop 事件循环）和若干 shard 线程：

- `NATIVE_SHARDS`：shard 线程的数量，默认按物理核数决定，1 到 3 个（见 [CPU 分配](#cpu-分配)）。
- `NATIVE_SHARD_CPUS`：直接指定 shard 线程用的 CPU（如 `"6,7"`），只用于单进程。

响应很小时，一个 Python 线程最多让约 3 个 shard 保持忙碌，所以单进程的吞吐取决于 Python 线程：它总是接近满一核。

### 同线程模式

同线程模式（`NATIVE_SAME_THREAD`）不另开 shard 线程：进程唯一的 shard 在 Python 线程上运行，省掉两个线程之间交接请求与响应。

- 不设（默认）：物理核不够每个进程再配一个 shard 时自动启用（包括 `fast=True`，即每个 CPU 一个 worker），除非设了 `NATIVE_SHARDS`。
- `True` / `False`：总是 / 从不。

同样的核上，同线程模式让跑 Python 的进程多了一倍。同时到达的请求一起解析，handler 依次执行，响应再一起写出。执行约 64 个，或者累计执行满 1 ms，就轮到事件循环，所以请求不断到来时，定时器和正在等待（例如等数据库）的请求也能继续。单个 handler 计算得更久，就会占用线程这么久，期间到达的请求等它做完才读取。

### 多个 worker

带 `workers > 1`、`fast`、`auto_reload` 或 `dev` 的运行由 worker manager 管理（重启、扩缩、`app.m`），每个 worker 进程各自运行原生主机。主进程为每个 worker 分配 CPU（见 [CPU 分配](#cpu-分配)）：

- `NATIVE_WORKER_CPUS` 指定每组的 CPU：`"0,1,2;3,4,5"`（每组第一个给 Python，其余各给一个 shard），或每组一个 CPU（`"0;1;2;3"`，同线程模式）。两种写法不能混用。
- 分配按 worker 编号（编号见[部署](deployment.md#每个-worker-一个地址)），重启的 worker 接着用原来的。设了 `NATIVE_WORKER_CPUS` 而 worker 多于组数时，多出的 worker 与前面的共用，并记一条警告。
- `fast=True` 启动的 worker 数：每个 CPU 一个（同线程模式）；设了 `NATIVE_SHARDS` 时为 CPU 数 ÷ (1 + `NATIVE_SHARDS`)。

下面两个 worker 各占一个 CPU（同线程模式）。设置要写在模块的顶层：worker 进程重新导入这个模块，`if __name__ == "__main__":` 里的代码不会在 worker 里执行。

```python
import os

from oldman_server import OldmanServer
from oldman_server.response import json

app = OldmanServer("app")
app.config.NATIVE_WORKER_CPUS = "0;1"   # 两个 worker，各占一个 CPU（同线程模式）

@app.get("/cpus")
async def cpus(request):
    return json({"pid": os.getpid(), "cpus": sorted(os.sched_getaffinity(0))})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=2)
```

### CPU 分配

请求在 Python 线程与 shard 线程之间传递。两者各有自己的物理核、又共用同一组末级缓存（通常是 L3）时最快，所以默认按物理核分配：

1. 每个 worker 在一组末级缓存之内分到几个物理核，最多 4 个。Python 线程用其中一个，shard 线程共用其余的，每个 shard 平均有一个物理核。相邻编号的 worker 尽量分在不同的缓存组。
2. shard 数是分到的物理核数减一。handler 自己的计算越多，需要的 shard 越少。
3. 分不到两个物理核时用同线程模式，不限制 CPU。

一台 8 个物理核、分成两组 L3 的机器：

| `workers` | 每个 worker |
|---|---|
| 1、2 | 1 个 Python 线程 + 3 个 shard |
| 3、4 | 1 个 Python 线程 + 1 个 shard |
| 5 个以上，或 `fast=True` | 同线程模式，不限制 CPU |

- 固定在 Python 那个核上的只有 worker 里运行事件循环的线程。应用创建的线程（`asyncio.to_thread`、线程池、`threading.Thread`）与启动的子进程（`subprocess`、`multiprocessing`、`os.fork` 等）可以使用所有 CPU。C 扩展自行创建的线程与进程沿用创建者的 CPU：通过 `asyncio.to_thread` 调用这类扩展（例如使用 OpenMP 的），它们也可以使用所有 CPU。这类扩展要在应用模块的开头导入，第一次调用也要经过 `asyncio.to_thread`，否则 OpenMP 可能只算到事件循环线程可用的那一个 CPU。
- 同一台机器上的几个服务各自占用不同的核，停止后释放。剩下的核不够时，后启动的服务不限制 CPU。不同容器里的服务互相看不到：同一台机器上没有 CPU 配额的多个容器会占用相同的核，其他核空闲。在每个容器里设 `NATIVE_CPU_AFFINITY = False`（环境变量 `OLDMAN_SERVER_NATIVE_CPU_AFFINITY=false`），或用 `--cpuset-cpus`、`NATIVE_WORKER_CPUS` 分开。
- 分配给进程的 CPU 用不了时（容器的 CPU 集合变了，或系统不允许进程选择 CPU），这个进程不限制 CPU，并记一条警告。用 `NATIVE_WORKER_CPUS` 或 `NATIVE_SHARD_CPUS` 指定的 CPU 必须可用，否则启动失败。systemd 单元里只写了 `SystemCallFilter=~@resources`、没有写 `SystemCallErrorNumber=EPERM` 时，系统会直接终止选择 CPU 的进程，要设 `NATIVE_CPU_AFFINITY = False`。
- 有 CPU 配额（cgroup，如容器的 `--cpus`）时按配额计算线程数，不限制 CPU。系统没有提供缓存与物理核的信息时（部分虚拟机）也不限制。
- 扩容超出启动时 `workers` 数的 worker 不限制 CPU。
- 没有 worker 进程的运行（默认的 `workers=1`、`single_process=True`、`app.create_server()`）只限制 shard 线程，Python 线程属于应用自己的程序，不受限制。
- `NATIVE_SHARDS` 指定的数量分不到各自的物理核时，照指定的数量启动，不限制 CPU。

### 多个 worker 共用监听 socket

监听 socket 由主进程绑定并监听一次，各 worker 都在这一个 socket 上接受连接；unix socket 也是如此，退出时由主进程删除。主进程从启动到退出一直在监听：

- 还没有 worker 在接受时（启动时、所有 worker 一起重启时），新连接在队列里等，而不是被拒绝；别的程序这时也绑定不了这个地址。
- 一个 worker 停止（重启、缩减）不会关闭其他 worker 仍在用的 socket，已在队列里的连接由其他 worker 接走。

各 worker 经主进程分配的共享内存公布自己的连接数，轮流接受：连接数不是最少的 worker 暂不接受，50 µs 后再看，之后间隔加倍、最长 1 ms；连接等了 1 ms 仍没有人接时照接。退出的 worker 立即让出，崩溃或卡住的 worker 200 ms 后不再被等待，重启的 worker 接替原来的位置。用户传入的共用 socket 同样如此。

放在 nginx 之后时，再让每个 worker 另外监听自己的地址，见[部署](deployment.md#放在-nginx-之后)。

## 路由查找

原生主机启动时用应用的路由建一张表，在 C++ 里为每个请求查找路由，结果与 asyncio 服务器使用的 Python 路由器相同。以下情况由 Python 处理：

- 路径没有所请求的方法（405）与自动回答的 OPTIONS，由 Python 路由器列出方法；
- 含 `\b`、`\B`、后行断言、反向引用等的正则，由 Python 的 `re` 匹配；
- 自己注册的参数类型（`app.router.register_pattern()`），调用它的函数，见[路由](routing.md#自己的参数类型)；
- 有超过 32 段的路由时，这个应用的所有路由都由 Python 路由器查找；不走[快速路径](#快速路径)的应用也是如此。

## 快速路径

普通应用的请求走快速路径：原生主机一次建好请求对象，普通响应的收尾与记账也在原生代码里完成，每请求比完整路径少几微秒。下列情况走完整路径，行为相同，只是慢一些；启动时在日志 `oldman_server.server` 记一条 INFO，写出第一条原因：

- debug 模式（它关闭 TOUCHUP）；
- 换了 router，或者换上改变了 `Request` 行为的 `request_class`（见下文）；
- 应用类覆写了 `handle_request`、`handle_exception`、`dispatch`、`_run_request_middleware` 或 `_run_response_middleware`；
- 注册了带参数的 `http.*` 信号。

日志形如：

```text
The native host serves app without its fast path: its request class <class 'myapp.I18nRequest'> replaces __init__
```

`Request` 的子类只要没有改变 `Request` 原有的东西，就保留快速路径：可以加新的属性、方法、property 和 `__slots__`，可以覆写 `make_context()` 与 `generate_id()`。覆写 `Request` 的其他成员、定义 `__init__` 或 `__getattr__` 这类特殊方法、使用元类（`abc.ABC` 就有一个），都会离开快速路径，日志写出其中的第一个。请求类在启动时检查一次，之后再改不支持。

要在路由之前改写请求路径，用 `@app.rewrite_path`（见[中间件、监听器与信号](middleware-and-listeners.md)），不要为此覆写请求类：那会让所有请求离开快速路径。

## 不经 Python 的回答

两种方式都要明确设置。它们不运行中间件（包括认证），只适合不需要认证的内容。

### 固定响应

`app.add_fixed_response(path, body)` 让这个路径的 GET 与 HEAD 请求在一切之前得到回答：不改写路径、不路由、不跑中间件、不触发信号、没有 Request 对象、不记访问日志，查询字符串也不看（`/health?probe=1` 就是 `/health`）。带请求体的请求和其他方法照常路由，同一路径的路由收不到 GET 与 HEAD。原生主机直接写出，不进 Python；asyncio 服务器按同样的规则回答。

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.add_fixed_response("/health", "ok")
app.add_fixed_response("/gone", b"", status=410, headers={"Cache-Control": "no-store"})
```

可选参数：`status`（200–599）、`content_type`（默认 `text/plain; charset=utf-8`）、`headers`。要在服务器启动之前设置，启动之后再调用会抛 `OldmanServerException`；路径必须以 `/` 开头、不带查询字符串，否则抛 `ValueError`。

路径相同就回答，不看 `Host`。

固定响应只说明进程还在、端口连得上：shard 用自己的线程时，worker 的事件循环卡住了，它照样回答。要知道 worker 能不能处理请求，就探测一条普通路由。

### 原生微缓存

`@native_cache(seconds)` 加在 handler 上、路由装饰器之下。这个 handler 对 GET 的完整 200 响应满足下面的条件时，原生主机保存 `seconds` 秒，期间同一 `Host`（按原样比较）、同一请求目标（路径加查询字符串）的 GET 直接由它回答，不进 Python：

- 响应没有 `Set-Cookie`、`Vary`；
- `Cache-Control` 允许共享缓存保存（没有 `private`、`no-store`、`no-cache`）。

```python
from oldman_server import OldmanServer
from oldman_server.native import native_cache
from oldman_server.response import json

app = OldmanServer("app")

@app.get("/news")
@native_cache(1.0)
async def news(request):
    return json({"items": ["今日新闻"]}, headers={"Cache-Control": "public, max-age=1"})
```

- 从缓存回答时，中间件（包括认证）、信号、handler 都不运行，除 `Host` 之外的请求头也不看。带 `Cookie` 或 `Authorization` 的请求既不从缓存回答，响应也不保存。只用于公开内容。
- 每个 shard 各有一份缓存（同线程模式即每个 worker 进程一份），最多 1024 条，每条最多 1 MiB。
- `seconds` 取 0.001 到 3600，超出时抛 `ValueError`。
- asyncio 服务器忽略它，每个请求照常运行 handler。

## 文件

`file()`、`file_stream()` 与 `app.static()` 的 stat 和读取由原生主机的文件线程完成：文件线程在 shard 可用的 CPU 上，读盘时不阻塞 shard。

- `file_stream()` 与 128 KiB 以上的 `file()`：文件内容由文件线程读出、shard 直接写入连接，不经 Python。
- 更小的文件由 `file()` 读进 `response.body`，这样更省。
- 响应头、304 与 206、错误类型都照常。

```python
from oldman_server import OldmanServer
from oldman_server.response import file

app = OldmanServer("app")

@app.get("/report")
async def report(request):
    return await file("/srv/app/report.pdf")
```

由原生主机直接写出的 `file()` 响应：

- handler 里只打开文件，打不开时在 handler 里抛出；送出响应时才从文件读出。
- 响应中间件看到的 `response.body` 是 `None`；中间件设了别的 body，就送出那个 body。
- `Content-Length` 是打开时的文件大小；之后文件变短的话，连接在已送出的数据之后关闭。
- 不受 `NATIVE_MAX_RESPONSE_SIZE` 限制。

## 请求与连接

- **请求头**：`request.headers` 是 `NativeHeaders`。`[]`、`get`、`getone`、`getall`、`in` 和属性访问（`headers.content_type`）直接查原生请求；迭代、`items()`、`len()`、`==`、`copy()` 与修改在第一次用到时建一个 `Header`，之后都在它上面进行。它是 `multidict.MultiMapping`（也是 `Mapping`），但不是 `CIMultiDict`。迭代得到的名字都是小写，值已去掉两端的空白。
- **原始请求头**：`request.head`、`raw_headers`、`request_line` 由解析出的请求行与字段重建（冒号后一个空格，值已去掉两端空白，名字保留请求方的大小写），不是请求方发来的原始字节。
- **连接对象**：`request.protocol` 是原生连接的替身，提供 `state`、`version`、`conn_info`。
- **multipart 表单**：`request.form` / `request.files` 由 C++ 解析；需要 Python 编解码或 Unicode 处理的表单（非 ASCII 的段头、非 UTF-8 字段、`filename*`、没有 name 的段、格式错误）由 Python 的解析器处理，结果相同。
- **`Expect: 100-continue`**：请求体还没到时，原生主机在请求交给 Python 之前就回 `100 Continue`；请求体已随请求头到齐时不回。
- **请求行之前的空行**：跳过，但计入请求头的上限（`REQUEST_MAX_HEADER_SIZE`），超出时回 413。
- **协议错误**：非法请求行、请求头过大、坏的 chunked 编码、请求体超限等，交给应用的错误处理器，用相应的状态码回答。
- **请求体超过 `REQUEST_MAX_SIZE`**：这个请求的响应之后连接关闭（`stream=True` 的 handler 照常读完请求体）。
- **WebSocket**：同样由 `WebsocketImplProtocol` 处理，`WEBSOCKET_*` 设置照样生效。
- **监听 socket 不可继承**：应用经 exec 启动的程序（`os.system` 等）不会继承 TCP 监听 socket，服务器退出后不会还占着端口；worker 进程经 multiprocessing 收到它，不受影响。

### 超时

| 设置 | 原生主机的行为 |
|---|---|
| `KEEP_ALIVE_TIMEOUT` | 两个请求之间的空闲期限 |
| `REQUEST_TIMEOUT` | 请求头到达的期限，从请求的第一个字节起计；到期由错误处理器回 408 |
| `RESPONSE_TIMEOUT` | handler 运行期间（包括请求体还在到达时，每收到数据重新计时）；到期取消 handler，由错误处理器回 503 “Response Timeout”。流式响应开始之后不再计时 |
| `KEEP_ALIVE_TIMEOUT` + `GRACEFUL_TCP_CLOSE_TIMEOUT` | 写出的期限：请求方这么久不接收响应（大响应按每 1 MiB 计）就断开连接 |
| `GRACEFUL_SHUTDOWN_TIMEOUT` | 停止时等在途请求的期限，见[部署](deployment.md#优雅停止) |

小于 0.1 s（包括 0）的期限按 0.1 s，超过 24 h 按 24 h，无穷大表示不限。只有 `RESPONSE_TIMEOUT` 的 `0`（或 `None`）表示不限；不限时原生主机按 24 h。

## 限额

| 设置或限额 | 含义 |
|---|---|
| `NATIVE_MAX_REQUESTS` | 同时在处理的请求上限，由各 shard 平分；开着的流式响应与 WebSocket 也算在内。默认不设（`None`，与 `0` 相同），即不限制。设置后，超出的请求由原生主机直接回 503，不经错误处理器，并在日志里记一条警告（每分钟最多一条） |
| `NATIVE_MAX_RESPONSE_SIZE` | 单个完整响应或流片段的上限，默认 128 MiB；从文件直接写出的 `file()` 不受它限制。完整响应或流式响应的开头超出时交给错误处理器（500）；流式响应开始之后的片段超出时，连接在已送出的数据之后关闭 |
| `NATIVE_MAX_MEMORY` | 在途请求随请求头一起到达的请求体可占用的内存；默认为 1 GiB 与“shard 数 × (2 × min(`REQUEST_MAX_SIZE`, 128 MiB) + 1 MiB)”中较大的一个，由各 shard 平分。每个请求按请求体大小的两倍加 8 KiB 计算，没有请求体时 1 GiB 可容纳约 13 万个在途请求。超出时同样回 503 并记警告。之后到达的部分按 `REQUEST_BUFFER_SIZE` 流控 |
| `REQUEST_BUFFER_SIZE` | 还在到达的请求体：交给 Python 而 handler 还没读走的部分不超过它，handler 读得慢，连接就收得慢 |
| 响应头 | 最多 128 个字段、合计约 8 KiB，超出时交给错误处理器（500）。放在 nginx 之后时，nginx 默认的 `proxy_buffer_size` 也只容纳 4 或 8 KiB 的上游响应头 |

### 文件描述符

每个连接占用一个文件描述符，同时能开多少连接由进程的软上限（`RLIMIT_NOFILE`，即 `ulimit -n`）决定。原生主机把它的十分之一留给应用，用于打开文件和建立数据库等连接；用量达到其余九成时停止接受新连接，并在日志里记一条警告（每分钟最多一条）。新连接在内核的监听队列里等待，其他连接关闭后继续接受。有新连接在等待时，原生主机会关闭空闲超过 1 秒的 keep-alive 连接，空闲最久的先关；处理中的请求、流式响应与 WebSocket 不受影响。队列长度由 `run(backlog=...)` 指定，默认 2048，以 `net.core.somaxconn` 为上限。

上限按进程计算。多 worker 时，描述符快用完的 worker 暂时不参与接受连接，新连接由其他 worker 接受。连接较多的服务应调高上限，改哪里取决于服务怎样启动：

- 登录后在 shell 里启动（SSH、终端、tmux）：`/etc/security/limits.conf`，重新登录后生效；`ulimit -n` 只改当前 shell，不能超过硬上限。
- systemd 系统服务：单元里的 `LimitNOFILE=`，或 `/etc/systemd/system.conf` 的 `DefaultLimitNOFILE=`。`limits.conf` 由登录时的 PAM 套用，对它们无效，单元里写了 `User=` 也一样。
- Docker：`docker run --ulimit nofile=65535:65535`。

实际生效的值看 `/proc/<PID>/limits` 的 `Max open files`。

## I/O 后端：epoll 与 io_uring

shard 的 I/O 默认用 epoll。设 `NATIVE_REACTOR_BACKEND = "io_uring"` 改用 io_uring：

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_REACTOR_BACKEND = "io_uring"
```

- io_uring 用 wheel 里另一份按 io_uring 构建的运行时（`liboldman_native_uring.so`），用到时才载入。
- 系统不允许 io_uring 时（容器默认的 seccomp 配置、`kernel.io_uring_disabled`、Linux 5.10 以前、内核分不出 ring 的内存），改用 epoll，并记一条警告 `io_uring is unavailable (...): the native host uses epoll`。
- 同线程模式两种后端都能用。
- 其他取值在启动时报 `ValueError`。空字符串等同 `epoll`。

两种后端在不同的负载下互有高低，默认是 epoll。

## 垃圾回收

原生主机开始服务时，把 Python 垃圾回收的第一个阈值（年轻代）设为 `NATIVE_GC_THRESHOLD`（默认 10000），只在进程仍是 Python 自己的默认值时（3.12 为 700，3.13 起为 2000）。

在途请求多时，默认阈值让年轻代每几毫秒回收一次，把在途请求的对象提升到老年代，很快引发扫描整个程序对象的全量回收：每次数毫秒，在途请求一起等，却什么也回收不到。调高之后，单进程里 512 个请求同时等待 1 ms 计时器的业务，主线程每请求少约 8%，p99 延迟也更低。代价是循环引用的垃圾晚一些回收，最多多占约一万个对象。

设 `None` 或 `0`（环境变量写 `0`）则不调整：

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.NATIVE_GC_THRESHOLD = None   # 不调整垃圾回收
```

## 内存分配器

Python 与原生主机的内存分配大多经过 glibc 的 malloc。换成 tcmalloc 后，在性能对照用的机器上，服务端每请求的 CPU 少约 7–11%（jemalloc、mimalloc 介于两者之间）。用 `LD_PRELOAD` 载入，worker 进程随之继承：

```sh
sudo apt install libtcmalloc-minimal4   # Debian / Ubuntu
LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libtcmalloc_minimal.so.4 python app.py
```

也可以在应用里设 `PRELOAD`（库路径，多个用空格或冒号分隔；只在 Linux 上生效）：

```python
from oldman_server import OldmanServer

app = OldmanServer("app")
app.config.PRELOAD = "/usr/lib/x86_64-linux-gnu/libtcmalloc_minimal.so.4"
```

`app.run()`（及 `app.prepare()`）发现 `LD_PRELOAD` 里缺少这些库时，带上它们把程序重新执行一次：同样的解释器、选项与参数，之前的输出与副作用会再发生一次；worker 进程随之继承。

- 路径不存在时启动报错。
- 交互环境或从标准输入读入的程序无法重新执行，也报错；这时请在环境里设 `LD_PRELOAD`。

## 性能

与其他 Python 框架的对照、各场景的吞吐与每请求 CPU，见 oldman-server 仓库的[性能对照](https://github.com/alexliyu7352/oldman-server/blob/main/docs/zh/benchmarks.md)。
