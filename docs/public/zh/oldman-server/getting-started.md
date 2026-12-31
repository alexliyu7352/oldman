# 入门

oldman-server 是带原生 HTTP/1.1 主机的 Python Web 框架。路由、中间件、异常处理、生命周期和业务代码在 Python 中执行，每个请求在自己的 Task 里运行；在 Linux 上，网络 IO、HTTP 解析与写出由原生主机承担。本章从安装讲到运行一个服务：单进程、多个 worker、开发模式，以及用 `AppLoader` 创建应用。应用对象与配置见[应用与配置](application.md)。

## 安装

```sh
pip install oldman-server               # 或 uv add oldman-server
```

PyPI 上是编译好的 wheel：Linux x86_64 与 aarch64（manylinux_2_28，即 glibc 2.28 及以上，如 Ubuntu 20.04、Debian 10、RHEL 8 及以后），CPython 3.12–3.14。wheel 只依赖 manylinux 允许的系统库，不需要另装别的库。

其他平台（macOS、Windows，以及没有对应 wheel 的 Linux，如 Alpine）装的是兼容版：同一个包的纯 Python wheel，没有原生主机，由 asyncio 服务器服务（macOS 上用 uvloop，Windows 上用默认的 selector 事件循环），供本机开发和不追求性能的小服务使用。pip 在有原生 wheel 的系统上总是优先选原生的。unix socket 在 Windows 上不可用。

由哪种服务器服务，由设置 `NATIVE_SERVER` 决定（也可用环境变量 `OLDMAN_SERVER_NATIVE_SERVER`）：

| `NATIVE_SERVER` | Linux | macOS、Windows |
|---|---|---|
| 不设（默认） | 有原生扩展就由原生主机服务，缺少时记一条警告、由 asyncio 服务器服务 | asyncio 服务器 |
| `True` | 原生主机；缺少原生扩展则启动报错，不会悄悄退回较慢的服务器 | 记一条警告后照常由 asyncio 服务器服务，开发机与 Linux 生产环境因此可以用同一份配置 |
| `False` | asyncio 服务器 | asyncio 服务器 |

```python
app.config.NATIVE_SERVER = False        # 或环境变量 OLDMAN_SERVER_NATIVE_SERVER=false
```

两种服务器的应用代码相同，行为上的少数差别在各章注明；原生主机的布局与调优见[原生主机](native-host.md)。

## 第一个应用

把下面的代码存为 `server.py`：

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

- `OldmanServer("hello")` 创建应用，名字的规则见[应用与配置](application.md#创建应用)。
- `@app.get("/")` 为 GET 请求登记一个路由，其他方法与路径参数见[路由](routing.md)。
- handler 的第一个参数总是请求对象（见[请求](request.md)）。handler 可以是 `async def`，也可以是普通的 `def`；普通函数在事件循环的线程里直接执行，里面不要做阻塞的 IO。
- handler 必须返回响应对象（`json()`、`text()`、`html()` 等，见[响应](response.md)）。返回别的东西（如一个字典）时，请求得到 500，错误为 `Invalid response type ... (need HTTPResponse)`。

开始服务时，主进程在 `oldman_server.root` 记一行 INFO：

```
oldman-server 0.2.3: hello on http://127.0.0.1:8000 (production mode, 1 worker)
```

在终端里运行、又没有打开 debug 时，还会警告正以生产模式运行。 按 Ctrl+C 或向主进程发 SIGTERM 停止服务：不再接受新连接、关闭空闲满一秒的连接，等在途请求在 `GRACEFUL_SHUTDOWN_TIMEOUT`（默认 15 秒）内结束，之后取消剩下的。

## run() 的参数

`app.run()` 一直运行到收到 SIGINT 或 SIGTERM；运行期间这两个信号由它处理，返回时恢复成运行之前的处理（包括程序自己装的）。 它必须写在 `if __name__ == "__main__":` 里，原因见下文[进程模型](#进程模型)。

| 参数 | 默认 | 含义 |
|---|---|---|
| `host` | `"127.0.0.1"` | 监听的地址，`"0.0.0.0"` 接受所有 IPv4 地址 |
| `port` | `8000` | 监听的端口；`0` 由系统挑一个空闲的，实际地址在 `app.serve_location` |
| `unix` | `None` | 改为监听这个路径的 unix socket，权限由 `UNIX_SOCKET_MODE` 决定（见[部署](deployment.md)） |
| `sock` | `None` | 在一个已经绑定、监听的 socket 上接受连接 |
| `backlog` | `2048` | 监听 socket 的等待队列长度，内核以 `net.core.somaxconn` 为上限 |
| `workers` | `1` | worker 进程数，见[多个 worker](#多个-worker) |
| `fast` | `False` | 按 CPU 数决定 worker 数，不能与 `workers` 同时使用 |
| `dev` | `False` | 开发模式，等于 `debug=True` 加 `auto_reload=True`，见[开发模式](#开发模式) |
| `debug` | `False` | debug 模式：日志更详细，访问日志默认打开，关闭快速路径 |
| `auto_reload` | `None` | 源文件改动时重启 worker |
| `reload_dir` | `None` | 自动重启时另外监视的目录（一个路径或路径列表） |
| `access_log` | `None` | 是否记访问日志，不传时取设置 `ACCESS_LOG`（默认 `False`） |
| `noisy_exceptions` | `None` | 是否记录通常不记的异常，不传时取设置 `NOISY_EXCEPTIONS` |
| `single_process` | `False` | 不启动 worker 进程，在当前进程里服务；不能与多个 worker、`fast` 或自动重启同时使用 |
| `verbosity` | `0` | debug 模式下日志的详细程度，0–2 |
| `register_sys_signals` | `True` | 是否由服务器处理 SIGINT、SIGTERM；只有单进程运行可以设为 `False`，这时服务器不碰这两个信号：程序自己不处理的话，SIGINT 先执行停止的监听器再抛出 `KeyboardInterrupt`，SIGTERM 直接结束进程、不执行停止的监听器 |

参数冲突在启动时抛出 `RuntimeError`：`fast=True` 与 `workers=N` 同时给出，或 `single_process=True` 与多个 worker、`fast`、`auto_reload` 同时给出。

## 进程模型

运行方式决定进程的数量：

- **单进程**。Linux 上由原生主机服务、`workers=1` 且没有 `fast`、`dev`、`auto_reload` 时（`app.run()` 的默认情况），由当前进程直接服务：一个 Python 线程，加上原生主机的 shard 线程（见[原生主机](native-host.md)）。没有 worker manager，所以没有 `app.m` 与 `app.manager`；`main_process_start`、`main_process_ready`、`main_process_stop` 这些主进程的监听器照常执行。`single_process=True` 也是这种方式，但不执行主进程的监听器。
- **worker 进程**。`workers > 1`、`fast`、`dev`、`auto_reload`，以及 asyncio 服务器的运行（`workers=1` 时也是），由主进程里的 worker manager 启动并管理 worker 进程。主进程只绑定监听 socket、执行主进程的监听器，请求由各个 worker 服务；由原生主机服务时，每个 worker 进程各自运行原生主机，占自己的一组 CPU。

worker 进程用 `spawn` 方式启动：每个 worker 重新导入启动它的模块，再按应用名取回应用对象。因此：

- 应用、路由、中间件、监听器都要在模块顶层创建和登记；写在 `if __name__ == "__main__":` 里的登记只在主进程里执行，worker 里没有。
- `app.run()` 本身必须写在 `if __name__ == "__main__":` 里，否则每个 worker 导入模块时又会启动一次服务。

需要在 worker 里用参数创建应用时，用 [AppLoader](#用-apploader-创建应用)。

## 多个 worker

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("hello")

@app.get("/")
async def index(request: Request):
    return json({"worker": request.app.m.name, "pid": request.app.m.pid})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, workers=2)
```

各个 worker 在主进程绑定的同一个 socket 上接受连接，worker 的名字是 `Oldman-Server-0-0`、`Oldman-Server-1-0` 这样的形式。

`fast=True` 按 CPU 数决定 worker 数：由原生主机服务时，每个 CPU 一个 worker（同线程模式）；设了 `NATIVE_SHARDS` 时为 CPU 数 ÷ (1 + `NATIVE_SHARDS`)；由 asyncio 服务器服务时，每个 CPU 一个 worker。这里的 CPU 数是进程可用的 CPU（`os.sched_getaffinity`）。

```python
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, fast=True)
```

worker 怎样分配 CPU、什么时候用同线程模式，见[原生主机](native-host.md#cpu-分配)。

### worker 的启动确认

每个 worker 执行完 `before_server_start` 监听器后向主进程确认启动。主进程最多等 30 秒，有 worker 没有确认、或在确认之前失败时，结束整个服务，退出码为 1。启动确实需要更久时（如监听器里要预热缓存），在模块顶层调高门槛，单位是 0.1 秒：

```python
from oldman_server.worker.manager import WorkerManager

WorkerManager.THRESHOLD = 600   # 60 秒
```

### 与 worker 交互：app.m

在 worker 进程里，`app.m`（即 `app.multiplexer`）提供当前 worker 的信息，并能让 worker manager 重启或停止进程：

| 用法 | 作用 |
|---|---|
| `app.m.name`、`app.m.pid` | 当前 worker 的名字与进程号 |
| `app.m.workers` | 所有进程的状态（名字到状态字典） |
| `app.m.restart()` | 重启当前 worker；`restart("Oldman-Server-1-0")` 重启指定的进程，`restart(all_workers=True)` 重启全部 worker |
| `app.m.restart(zero_downtime=True)` | 先启动新进程、等它确认启动，再停止旧进程 |
| `app.m.scale(4)` | 把 worker 数调整为 4。要减少 worker 就用它：自己结束的 worker 会被补上，见[部署](deployment.md#worker-意外结束时) |
| `app.m.terminate()` | 结束整个服务 |

```python
from oldman_server import OldmanServer, Request, json

app = OldmanServer("hello")

@app.post("/restart")
async def restart(request: Request):
    request.app.m.restart()
    return json({"restarting": request.app.m.name})
```

单进程运行时没有 `app.m`，访问会抛出 `AttributeError`。

### 由 worker manager 管理的其他进程

worker manager 也可以启动和管理你自己的后台进程。在 `main_process_ready` 监听器里登记，函数与参数要能被 pickle，长期运行的进程应在收到 SIGINT（`KeyboardInterrupt`）或 SIGTERM 时退出：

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

`manage()` 的常用参数：`transient=True` 表示自动重启时连它一起重启；`restartable=True` 表示允许用 `app.m.restart()` 手动重启；`tracked=False` 表示运行结束后不再保留它的状态；`workers=2` 启动两个这样的进程。`app.manager` 只在主进程、有 worker manager 的运行里存在，单进程运行时访问会抛出 `OldmanServerException`。

## 开发模式

```python
if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, dev=True)
```

`dev=True` 等于 `debug=True` 加 `auto_reload=True`：

- debug 模式下日志更详细，访问日志默认打开，未处理异常的错误页带调用栈（见[异常与错误处理](errors-and-logging.md)）。debug 模式会关闭原生主机的快速路径，启动日志写明 `debug mode`，`oldman_server.server` 另记一条 INFO 说明原因。不要在生产环境打开。
- 自动重启由 worker manager 的一个监视进程完成：应用目录下的 Python 文件改动后，worker 用新代码重新启动。另外要监视的目录（如模板目录）用 `reload_dir` 给出：

```python
if __name__ == "__main__":
    app.run(dev=True, reload_dir=["./templates", "./static"])
```

不存在的目录记一条警告并被忽略。 自动重启需要 worker manager，不能与 `single_process=True` 一起用。

## 用 AppLoader 创建应用

worker 进程默认按名字取回模块顶层创建的应用。应用要由函数按参数创建（例如名字或配置来自命令行）时，把函数交给 `AppLoader`，每个 worker 都用它创建应用；这时用 `prepare()` 加 `OldmanServer.serve()` 代替 `app.run()`，把 loader 传给 `serve()`：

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

- `prepare()` 接受与 `run()` 相同的参数，只记下运行方式；`OldmanServer.serve()` 启动 worker manager 并一直运行到停止。`serve()` 总是经过 worker manager，`workers=1` 时也启动一个 worker 进程。
- `factory` 要能被 pickle：模块顶层的函数，或用 `functools.partial` 绑定参数的模块顶层函数。
- `AppLoader("myapp.server:app")` 按“模块:变量”导入模块顶层的应用；变量是函数时（如 `"myapp.server:create_app"`）调用它来创建应用。模块从创建 `AppLoader` 时的当前目录导入。
