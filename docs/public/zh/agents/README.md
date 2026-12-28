# Agent 应用开发入口

本目录帮助 Agent 在没有历史对话的情况下，使用当前 Oldman 开发应用。它不是另一份框架 API 定义，也不要求先通读整个源码仓库。

## 先看这三处

1. [框架已经有什么](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/features.md)：按“遇到什么需要”列出现有的功能、名字和说明页。设计或动手之前先查，看起来再小的需要也一样；有合适的就用它，页面写明不适用时才自己写，并把原因告诉使用者。
2. 对应任务的指南，写代码前完整读完：
   - [创建服务指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/create-service.md)：新建项目、服务、App 和 API 接口。
   - [Dashboard 增删改指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/dashboard-crud.md)：带表格与新增、编辑、删除的页面。
   - [数据与文件指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/data-and-files.md)：改模型、示例数据、文件上传。
   - [缓存与网络指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/cache-and-network.md)：缓存、Redis、锁、请求别的 HTTP 服务、服务间消息。
   - [后台任务指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/background-work.md)：响应之后继续的工作、外部程序。
   - [Taskiq 指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/distributed-tasks.md)：持久队列、任务结果、定时执行。
   - [实时页面指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/realtime.md)：自己更新的页面、通知。
   - [Admin 指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/admin.md)：内置 Admin。
   - [MCP 指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/mcp.md)：提供给 AI agent 的工具、resource 与 prompt。
3. [API 索引](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/api/README.md)：每个 `oldman` import 用之前先查，不猜模块路径、类名和属性。

部署看[部署指南](../users/deployment.md)与[安全边界](../developers/security.md)；维护框架本身看[源码维护](../developers/maintenance.md)，不混进业务开发任务。

## 文档就在安装包里

英文文档随 Python 包安装，永远与已安装的版本一致，不需要另外下载。`oldman agents docs`（项目里是 `./run.sh agents docs` 或 `uv run oldman agents docs`）显示它的目录，通常是 `.venv/lib/python3.*/site-packages/oldman/docs`。

## 让 agent 每次都看到

agent 每次开始工作都会读项目根目录的 `AGENTS.md` 或 `CLAUDE.md`，没写在里面的入口多半不会去找。所以上面那两张表要直接放进这个文件：

- `oldman startproject` 新建的项目已经有了。
- 已有的项目由使用者自己运行一次：

  ```sh
  ./run.sh agents sync        # 没有 run.sh 时用 uv run oldman agents sync
  ```

命令只写 `<!-- >>> oldman -->` 与 `<!-- <<< oldman -->` 两行之间的内容，其余部分是项目自己的，一个字节都不动；第一次运行时加在文件末尾，之后可以把整段移到别处。`AGENTS.md` 与 `CLAUDE.md` 都在、内容又各自独立时两个都写；`CLAUDE.md` 是指向 `AGENTS.md` 的链接，或用 `@AGENTS.md` 引入它时只写 `AGENTS.md`；两个都没有时新建。某个文件的标记行被改坏时，命令报错并且不动那个文件；已经写好的文件会先列出来。

框架升级后再运行一次，这一段就换成新版本的。`startapp` 与 `db makemigrations` 发现这一段缺少或来自别的版本时会提示一行，框架不会自己去写。

## 开始前只确定必要信息

确认工作对象是应用仓库还是框架仓库，并查看 Git 状态、项目 `pyproject.toml`、`services/` 和本服务 YAML。不要把业务代码写进安装的 `oldman` 包。

已有应用优先使用现有服务、App、数据表和公共组件；新建内容以前先查它是否已经存在。实现用户请求的那个能力，不顺手改其他模块。

需要示例时先查 [Demo 页面与源码索引](../users/demo-examples.md)。引用真实类名、路由和 DOM 标记，说明节选依赖；不再另造一套教学业务。Demo 尚无可运行场景时先报告缺口，不能只用参考接口拼出代码就声称已在 Demo 验证。

需要用户作出的实际选择包括：服务用途、是否公开访问、数据库、哪些 App 要安装、接口的数据范围。密码和连接信息由用户在运行配置中填写，不写进示例提交。

## 不依赖历史上下文的固定事实

- Python 包是 `oldman`，浏览器包是 `oldman-web`。普通 API 或后台服务不需要为此编译前端。
- 服务名由 `services/<name>.py` 决定，配置默认是 `data/<name>_settings.yaml`。
- 每个服务进程只有一个根 Settings 实例；项目只定义一种根 Settings 类型。
- `settings.apps` 是显式包路径列表。每个包的 `apps.py` 导出唯一的 `app` 对象。
- App Settings 从 `app.settings` 读取；不会动态成为全局 Settings 的属性。
- `bootstrap_service()` 负责配置与模型的统一初始化。不要添加第二套 setup 或让模块 import 自动启动服务。
- 模型在 Registry 的模型阶段声明；业务 views、命令可以导入已经加载的模型，但不能在自己的模块中另行声明表。
- 数据库结构通过项目级 `oldman db ...` 管理，服务启动不自动迁移。
- 模板、表单和 Table 的服务端实现属于 `oldman.web`，浏览器交互属于 `oldman-web`。Admin 与 Dashboard 不维护两套公共实现。

## 最小交付检查

1. 列出新增或修改的应用文件，代码中的 helper 要么在示例中定义，要么使用真实公开导入。
2. 说明怎样注册 App、补全配置和准备必要数据。只创建子类而没有加载入口不算完成。
3. 运行当前任务需要的命令或请求，检查真实结果和一条有代表性的失败路径；不为一个小功能跑全项目门禁。
4. 说明写入何时提交、异常由谁处理、连接或后台任务由谁关闭。
5. 涉及前端交互时用真实浏览器操作，不把源码字符串断言当作视觉验收。
6. 保留用户修改；不提交密钥、数据库、虚拟环境、依赖目录或本次临时文件。

这些规则不授权删除用户数据、重置工作区或启动子 Agent。框架仓库的修改还须遵守该仓库自己的贡献约定。
