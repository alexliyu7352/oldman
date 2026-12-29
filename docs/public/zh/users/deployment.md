# 部署与运行

本章部署的是使用 Oldman 的应用，不是把框架源码仓库当业务工程启动。先完成对应教程，准备自己的权限和数据规则。Linux 是当前运行目标；具体驱动、软件版本和依赖锁以项目取得的发行版本为准。

## 部署前明确四件事

1. **运行哪个服务**：EPG Demo的 `services/web.py` 对应 `./run.sh web start`；一个命令只运行指定服务。下文沿用这个真实入口，应用使用其他文件名时对应替换。不同服务使用不同 YAML，不在一个进程里切换配置。
2. **谁管理数据库结构**：同一数据库由一个项目负责迁移；其他项目不能各自修改同一套迁移状态。部署只执行已审阅的迁移文件，不在服务器临时 makemigrations。
3. **数据放哪里**：服务配置、数据库、上传文件及日志目录要持久、可写且有备份。发布代码或容器替换不能顺便清空这些目录。
4. **哪些外部连接必需**：纯 API 不一定需要 Redis；Session 和分布式 SSE 需要；Taskiq 需要开启 JetStream 的 NATS 及 Redis 6.2 或更新（taskiq-redis 用 `GETDEL` 读结果和计划）；外部 HTTP、远程 Storage 按业务启用。settings check 只校验配置，不证明连接可达。

## 准备运行环境和配置

应用使用自己的 Python 环境和锁文件，安装与所用文档相符的 Oldman。开发时可用 editable 源码；正式部署建议使用已验收且版本固定的产物，不把开发目录软链接当部署方案。

EPG Demo的安装入口是 `python3 scripts/bootstrap.py`，其本地源码与已发布包两条路径见[入门教程](getting-started.md)。当前Demo没有提交uv.lock或前端pnpm-lock.yaml，不能直接执行frozen安装并声称已锁定部署依赖。正式部署须在应用自己的发布流程中固定并验收依赖，不在生产主机临时升级来绕过失败。

下面两条是**应用已准备并提交对应锁文件后的安装接口**，不是当前Demo已具备的教程步骤：

```sh
uv sync --frozen
pnpm -C frontend install --frozen-lockfile
```

纯API或后台应用不需要前端安装。源码关联的开发项目没有锁定发行来源时，先完成该项目的依赖发布准备，不要直接运行上述命令切换依赖来源。

新环境没有实际 YAML 时，先从已审阅的同名 `.example.yaml` 初始化，再编辑真实连接和密钥，检查后再启动。已有 YAML 需要补新字段时用 sync；先备份再核对差异，不能用 init 覆盖。

```sh
./run.sh web settings init
# 编辑 data/web_settings.yaml 后再检查
./run.sh web settings check
```

Web 安全根密钥在 init/sync 时生成并写入，不在 worker 启动时随机变化。所有 worker 必须读同一份服务配置。不要把真实 YAML、密码、Session Cookie 或通知私有内容提交到公共仓库。

HTTPS 部署至少核对以下已有字段：

```yaml
core:
  debug: false
web:
  auto_reload: false
  listen_host: 127.0.0.1
  listen_port: 18080
  trusted_proxies: ["127.0.0.1"]   # 本机代理连过来的地址
  domain: https://dashboard.example.com
  fallback_error_format: auto
  session:
    cookie_secure: true
    cookie_httponly: true
    cookie_samesite: Lax
```

这是合并到已有配置的片段，域名必须替换；不能因此删除 session.enabled、Redis 等其他字段。片段里 TLS 由同一台机器上的代理（如 nginx）终止；漏写 `trusted_proxies` 时，所有访客都算成代理的地址，共用一份登录限流。代理要写上哪些头，见[反向代理与长连接](#反向代理与长连接)。开发机 HTTP 下不要开启 Secure Cookie 后又误判登录无效。

## 数据库和静态资源

数据库迁移前做可恢复备份，并核对当前连接。首次使用或内部状态恢复可能要求交互，不把首次初始化伪装成完全无人值守部署。

```sh
./run.sh db status
./run.sh db migrate
./run.sh db status
```

部署进程必须携带全部已注册 App 的迁移文件，不能只复制 models.py。禁止在每个 Web worker 启动时各自迁移；部署到多台机器时，只在其中一台执行 migrate，不要几台同时执行，原因见[降级、退出管理与状态恢复](../developers/migrations.md#降级退出管理与状态恢复)。fixture 仅用于预设数据，不是数据库备份；业务数据恢复不能依赖 dumpdata 替代完整备份。

业务 Dashboard 在应用前端工程执行自己的安装与构建，再从应用根收集资源。例如使用教程脚本时：

```sh
pnpm -C frontend build
./run.sh web static collect
```

纯内置 Admin 只需要发行包中现成的 Admin 产物与 static collect；纯 API 无浏览器资产时不需要这一步。生产页面不能指向 Vite 开发服务器。

收集目录由 `web.static.root` 指定；公开 URL 由 `web.static.url` 指定，两者不是一回事。代理提供静态文件时必须映射同一个收集目录。升级后检查 HTML 引用的带 hash 文件是否实际存在，避免先删旧资源却仍有旧页面引用。

## 启动、停止与进程托管

```sh
./run.sh web start
```

这是前台进程。`run.sh` 只是选择项目环境并原样传参数，不自动拉起其他服务、Redis、数据库或前端构建。

普通终端可 Ctrl+C（由脚本启动时，服务只在标准输入是终端时接管终端前台，Ctrl-C 才送到它：脚本直接运行它、没有重定向输入就是这样。脚本用 `&` 放到后台，或把输入重定向（`< /dev/null`、管道、`nohup`）时，服务不接管，终端仍归脚本，要停它用 `stop`）；另一个终端的 `./run.sh web stop` 先核实 `pids/web.pid` 旁的身份记录 `pids/web.identity.json`，给主进程发终止信号，等整个进程组（包括 Web worker，以及服务在停止过程中新启动的进程）退出后才返回，并打印主进程 pid；超过 `process.stop_timeout`（默认 60 秒）还没退出，就对整组 SIGKILL。`restart` 先这样停，再启动。

服务是否在运行看 pid 文件的锁：进程无论怎样结束（包括 `kill -9`、断电），锁都会释放，留下的 pid 文件不会挡住下一次启动，文件里的号被别的进程复用也不会被误停。身份记录整份替换写入；万一读不出来（例如被手工改坏，或磁盘出错），没有实例持锁时 `stop` 把它当作残留删掉、按没在运行处理，服务在运行时 `stop` 不发信号并报错，给出主进程 pid，由你手动结束。fork 出的子进程会关掉继承来的锁（框架自己的子进程本来就以 spawn 方式启动），所以主进程退出后锁一定释放。主进程被强杀、它启动的进程还活着时，`start` 和 `stop` 都会列出这些进程并拒绝处理，要先用 `kill -TERM -<进程组号>` 结束它们。业务代码用 `setsid`、`setpgid` 让子进程另起进程组时，这些子进程不在服务的进程组里，`stop` 不会等它们，也不会结束它们，要由服务自己在退出时处理。不要删除真实运行进程的 PID 文件来“强制修好”：删了之后 `start` 会报服务仍在运行并拒绝启动，停止它照常用 `stop`（按身份记录找到它）。

在容器里以服务为入口进程（PID 1）运行时，停止和重启交给容器（`docker stop`、`docker restart` 给它发 SIGTERM，服务照常退出）；在容器内执行 `stop`/`restart` 会被拒绝、不发任何信号，因为对进程组 1 发信号会波及容器里所有进程。

生产可用系统进程管理器托管同一个前台命令，明确配置：工作目录为应用根、运行用户有数据目录权限、启动命令为项目 `.venv/bin/oldman web start`、退出信号及合理的停止超时（systemd 单元的写法见服务器一章的[用 systemd 管理](../oldman-server/deployment.md#用-systemd-管理)）。托管器负责重启服务主进程；不要再套另一套主进程守护。Taskiq内部监督它自己的执行子进程是另一层职责，不因此删除它的保活机制。

`prepare_server()` 决定如何把 workers 等设置交给服务器。增加 worker 前检查数据库池、每 worker 的后台任务、内存缓存和 SSE 订阅数；不要以为进程内对象自动共享。

## 分布式任务服务

Taskiq Worker/Scheduler 另见[任务部署与停止](distributed-tasks.md#7-停止排错与范围)：分别以前台命令运行，单 namespace 一个 Scheduler，多个 Worker 服务可以消费相同或不同队列。JetStream 文件目录和动态计划 Redis 需要持久化策略；结果默认 24 小时自动清理。Taskiq 的 stop 与普通服务一样，会等待并在总期限（`taskiq.stop_timeout`）后强停核验过的整个进程组；无需第二个 kill 命令。systemd 是可选的外层托管，停止时通过托管器操作，避免 Restart 策略重新拉起。

## 反向代理与长连接

- 只允许可信代理访问内部监听端口，并把代理的地址写进 `web.trusted_proxies`。服务这边通常只要这一项：访客地址取代理追加在 `X-Forwarded-For` 最后的那一段，协议取 `X-Forwarded-Proto`，主机和端口取 `X-Forwarded-Host`、`X-Forwarded-Port`（没有时取 `Host`）。
- 受信任的代理发来的这些头都照单全收，而 nginx 会把访客自带的同名头原样转发，所以每一个都要由 nginx 写上或清掉，否则访客能让 `request.host` 和用它拼出的网址变成别的域名：

  ```nginx
  proxy_set_header Host $host;
  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
  proxy_set_header X-Forwarded-Proto $scheme;
  proxy_set_header X-Forwarded-Host "";   # 空值：不转发访客自带的
  proxy_set_header X-Forwarded-Port "";
  proxy_set_header X-Forwarded-Path "";
  ```

- 服务监听 unix socket（`web.listen_unix`，或 `web.native.worker_listen` 写成路径）时，经 socket 来的连接默认就受信任，`web.trusted_proxies` 可以不写；自己写的话要包含 `"unix"`，只写 `127.0.0.1` 时 socket 连接不受信任，访客地址是空的，按 IP 的限流不起作用。socket 默认本机任何账号都能连上，也就都能自报访客地址；把 `web.unix_socket_mode` 设成 `"0o660"`，只让 nginx 所在的组连接。[IP 白名单](../developers/web.md#ip-白名单)认不出经 socket 来的请求，要用它就监听 TCP 端口，并把代理的地址写进 `web.trusted_proxies`。
- 监听 TCP 端口而没写 `web.trusted_proxies` 时，所有访客都算成代理的地址：登录与找回密码按 IP 的限流会变成全站共用一份，协议、主机取内部连接的，CSRF 来源检查也可能把正常的提交拒掉；IP 白名单里列了代理的地址时，会放行所有访客。
- 访客前面有两层代理（例如 CDN 再到 nginx）时设 `web.proxies_count: 2`，从右数第二段才是访客。层数不能写得比实际多，否则取到的是访客自己写的内容。同样的原因，nginx 要只接受 CDN 的连接（用防火墙，或 `allow` CDN 的网段再 `deny all`）：绕过 CDN 直接连上 nginx 的访客少经过一层，他自己写的那一段正好排在右数第二，可以冒充任何地址，按 IP 的限流和 IP 白名单都拦不住。代理不发 `X-Forwarded-For`、只发 `X-Real-IP` 之类的头时设 `web.real_ip_header`，并让代理用真实地址覆盖它，不能转发客户端自带的。
- nginx 的配置、每个 worker 一个地址（`web.native.worker_listen`）、unix socket 的权限（`web.listen_unix`、`web.unix_socket_mode`）见服务器一章的[放在 nginx 之后](../oldman-server/deployment.md#放在-nginx-之后)。
- TLS、可信转发头和公开域名须一致，否则安全 Cookie、重定向和 CSRF 来源检查可能出错。
- SSE 路径需要持续转发、不缓冲事件，并给连接留出足够空闲超时；心跳不能穿过一个一直缓存响应的代理。
- 一条长连接占一个文件描述符，一个 worker 能开着的连接数约为进程软上限（`ulimit -n`）的九成，满了之后新连接要排队，日志里有警告。systemd 服务的软上限默认是 1024，长连接多时在单元里用 `LimitNOFILE=` 调高；`/etc/security/limits.conf` 只对登录后启动的程序有效，对 systemd 系统服务无效。见[文件描述符](../oldman-server/native-host.md#文件描述符)。
- WebSocket 路径还要正确转发 Upgrade。SSE 与 WebSocket 不是同一种代理协议。
- 静态目录可以公开；附件目录不能一概公开。框架默认 media 路由不替你验证下载权限，私有附件应使用受保护视图。
- 上传的文件默认照服务的 umask 决定权限，由 nginx 直接发送媒体目录时，nginx 的账号要读得到文件、进得了每一层目录；不想让本机其他账号读的附件，给它的存储写 `file_mode: 0o600`。见[文件的权限](../developers/storage.md#文件的权限)。

框架不会根据一份代理示例自动验证你的公网边界。上线前从实际外网路径验证登录、Cookie、上传、SSE/WS，而不只在服务器 curl 回环地址。

## 关闭责任和故障观察

资源由持有它的服务负责收尾。进程共享的缓存、Redis 和数据库引擎由框架在服务停止时关闭；Demo 的 WebService 在 `after_server_stop()` 关闭它的 HTTP 示例客户端。收尾都在可 await 的服务生命周期中，不在每个请求结束时销毁进程级连接池。SimpleApplication 使用自己的 before_stop/after_stop；HTTP/NATS 连接、定时任务和订阅也不能依靠框架猜测后自动关闭。实际方法见 [HTTP 客户端](../developers/http-client.md#创建初始化关闭)，完整关系见[生命周期](../developers/applications.md)及[后台参考](../developers/background.md)。

框架不自带健康检查的网址。负载均衡或监控要探测时，在项目里写一条普通路由（`api` 骨架的 `/` 就是）：它答得出来，说明接到探测的那个 worker 的事件循环还在转。不要用服务器的[固定响应](../oldman-server/native-host.md#固定响应)，它不经过 Python，worker 卡住时仍可能回答正常。要让卡住的 worker 自动重启，设 `web.worker_health_timeout`，见[生命周期](../developers/applications.md)。

探测成功或“端口已打开”都不能证明数据库、Redis 和第三方接口可用。部署检查按应用实际需要做一次只读数据库请求、一次登录/退出及一条代表性业务操作；不要为探活不断写业务数据。

| 故障 | 先检查 |
| --- | --- |
| 启动后首个数据库请求才失败 | 数据库延迟连接，核对 URL、驱动、权限与迁移状态 |
| 登录后仍匿名 | Cookie Secure/domain/path、代理协议、Session Redis；不要替换成内存会话 |
| 页面有样式但新组件没有 | 应用构建与图标扫描是否包含对应源码，是否 collect 了本次产物 |
| CSRF 403 | 请求令牌、打开表单之后是否重新登录过、密钥是否被重新生成、来源是否一致 |
| SSE 在线但收不到 | 发布和订阅的 Redis alias 与 `core.namespace`、用户绑定、代理缓冲、浏览器控制台 |
| 停止过程报错 | 先看第一个资源关闭异常，区分业务任务、连接池与服务器最终退出 |

文档示例通过不等于业务已达到生产条件。备份恢复演练、容量评估、监控告警、权限审核和应用自己的失败路径仍须由部署者完成。
