# oldman-server

oldman-server 是 oldman 的 HTTP 服务器与请求路径上的核心框架：路由、请求与响应、中间件、监听器、信号、蓝图、异常处理、WebSocket 和测试客户端都在这里，网络 IO、HTTP/1.1 解析与写出由 C++ 原生主机完成。oldman 的 Web 服务建立在它之上；不用 oldman 时，它也可以单独运行一个应用。

包名 `oldman-server`，import 名 `oldman_server`。Linux x86_64 与 aarch64（glibc 2.28 及以上）、CPython 3.12–3.14 有带原生主机的 wheel；其他平台安装的是没有原生主机的兼容版，由 asyncio 服务器服务，适合本机开发。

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

## 页面

| 页面 | 内容 |
|---|---|
| [入门](getting-started.md) | 安装、第一个应用、运行方式、多 worker、按名字加载应用 |
| [应用与配置](application.md) | 应用对象、`app.ctx`、配置的来源与常用设置 |
| [路由](routing.md) | 路由、路径参数、方法、静态文件、`url_for`、版本与 host |
| [请求](request.md) | 查询参数、请求体、表单与文件、JSON、请求头、Cookie、客户端地址 |
| [响应](response.md) | 响应辅助函数、JSON、文件、流式响应、`abort()`、Cookie |
| [中间件与监听器](middleware-and-listeners.md) | 中间件、路径改写、监听器、信号、后台任务 |
| [蓝图与类视图](blueprints-and-views.md) | 蓝图、蓝图组、类视图与 `before_dispatch`、装饰器 |
| [异常与日志](errors-and-logging.md) | 异常、错误处理器、错误页格式、日志 |
| [WebSocket](websockets.md) | WebSocket 路由与连接对象 |
| [跨域（CORS）](cors.md) | 默认策略、路由上的 `cors=`、带凭据的请求、预检 |
| [原生主机](native-host.md) | shard、同线程模式、多 worker、快速路径、固定响应、原生微缓存、io_uring |
| [部署](deployment.md) | nginx、可信代理、unix socket 权限、systemd |
| [测试](testing.md) | 测试客户端 |

性能数字见 oldman-server 仓库的[性能对照](https://github.com/alexliyu7352/oldman-server/blob/main/docs/zh/benchmarks.md)。

oldman-server 是 Sanic 25.12.1 的分叉，路由器源自 sanic-routing 23.12.0，测试客户端源自 sanic-testing 24.6.0，均为 MIT 许可（许可文件随包发布）。
