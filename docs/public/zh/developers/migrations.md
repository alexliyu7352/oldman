# 项目数据库迁移

Oldman 统一读取项目配置、加载模型、管理各 App 的迁移目录，再调用 Alembic。生成物仍是可阅读的 Python revision。框架不要求用户手写 alembic.ini、env.py、异步 engine 接线或 version_locations；也不在服务启动时自动修改数据库。

Agent 写代码前先读[数据与文件指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/data-and-files.md)（`docs/public/en/agents/data-and-files.md`），它按任务给出该用的接口、接线步骤和完成标准。

## 命令与范围

在含 pyproject.toml、services/、data/ 的应用项目根运行：

```sh
./run.sh db makemigrations
./run.sh db migrate
./run.sh db status
./run.sh db history
```

| 命令 | 作用 |
| --- | --- |
| `makemigrations` | 对比当前模型与实际数据库，交互选择 App/改名/删除意图，生成一个候选 revision |
| `migrate` | 显示待执行分支，选择全部或某个 App，连同依赖执行 |
| `status` | 只读数据库 owner、内部表状态、每个 App 当前版本/head/待执行项 |
| `history` | 查看迁移源码历史，不连接数据库，但仍需有效项目配置和可加载模型 |
| `downgrade` | 交互选择 App 和目标 revision/base，确认后执行反向操作，可能删除数据 |
| `retire` | 交互移除一个 App 的迁移管理记录，保留实际表，不等于卸载业务代码 |

这些是项目命令，不是 `web db`。目标 App 和危险意图通过真实终端交互选择，不提供 --app、--empty、--rename-table、--yes 或独立 merge 命令。需要问题回答时，管道或非 TTY 会报错；不能把关闭交互安全检查当作部署参数。没有待执行项时正常报告，不强制产生文件或 DDL。

数据库已经初始化、没有恢复或接管等特殊决策时，非交互 migrate 默认执行全部待迁移分支，可用于部署；交互终端则提供范围选择。这不意味着首次使用或状态恢复也能无人确认地执行。

## 项目由哪些服务组成

迁移入口读取 `services/*.py` 中识别出的真实服务及对应 `data/<文件名>_settings.yaml`，不导入或启动这些服务。每个真实服务的默认 YAML 必须存在；测试用其他文件不加入这个集合。

只读取与结构相关的 apps、database.url、app_settings.auth.user_model，不绑定完整运行时 Settings，不初始化 Session、SSE、Redis 或 Web。模型/App 元数据自身的导入仍须遵守加载合同，不能靠 import 启动外部资源。

所有非空 database.url 必须**字符串完全相同**。没有数据库的服务不提供 URL，但其注册 App 仍属于项目 App 并集。这里不解析两个 URL 是否最终指向同一个数据库，也不支持一个项目迁移多个数据库。

`[tool.oldman].migration_apps` 可补充迁移仍需读取、但暂不被服务启用的 App 包；它不是替代真实 Auth 配置的入口。平常只维护服务 apps 即可，不为每个 App 再建立第二份清单。

App 顺序不代表数据库依赖顺序。生成器使用真实表外键分析结构依赖；执行器先看 down_revision 和 depends_on，彼此没有依赖的按文件里 `Create Date` 的先后，不按 YAML 先后猜测执行次序。

## 唯一的数据库维护项目

脚手架在 pyproject.toml 中生成稳定的 `[tool.oldman].project_id` UUID，须随源码提交。一个数据库只有一个迁移维护项目：首次执行迁移时写入 owner，其他 project_id 的项目不能接管其迁移。

API 与 Web 拆成两个代码工程、共用同一数据库时，应选择一个工程完整维护表结构；另一个工程正常访问数据库，但不能独立运行迁移来管理“自己的那几张表”。不要复制 owner UUID 绕过限制，也不要仅修改项目名试图转移所有权。

内部记录使用三张表：

| 表 | 保存内容 |
| --- | --- |
| oldman_migration_owner | 负责维护结构的项目 UUID 和名称 |
| oldman_alembic_version | 标准 Alembic 当前 revision 状态 |
| oldman_schema_registry | 表归属、是否受管及归属变化所在 revision |

这些名称由框架保留，不声明为业务模型，也不要通过 fixture 管理。

## 生成、检查、执行是分开的

1. 修改已注册 App 的模型。
2. 确保数据库已执行现有源码中的全部 migration heads，再运行 makemigrations。全新项目且无任何 revision 时可生成第一份；源码已有迁移而数据库尚未初始化时先 migrate。
3. 多个 App 有变化时交互选择一个；一次只写入该 App 的迁移。按依赖逐项生成和执行，再处理后续 App。
4. 阅读生成文件，检查 upgrade 和 downgrade、约束、默认值及现存数据影响。
5. 单独执行 migrate；在生产部署只执行已提交的迁移，不现场重新生成模型差异。

App 的默认目录是 `<package>/migrations/`，可通过 AppConfig.migrations_module 使用其他相对模块；revision 直接放在该包中，没有每 App 一份 env.py 或额外 versions 层。每 App 有独立分支，初始 revision 的 branch_labels 使用 App label，后续 down_revision 指向本分支前驱。

以下迁移会自动写上 `depends_on`，等其他 App 当前的 head：

- 新增指向别的 App 的外键：等对方。指向自定义 User 扩展列时，还要等加那一列的 App。
- 给 `oldman_user` 加扩展列：等 Auth。

依赖它的 App 还在时，对方不能 `retire`，也不能退到那份 head 之前；先退掉或 `retire` 依赖它的 App。

`migrate` 按文件开头 `Create Date` 的先后执行还没执行的迁移，`down_revision` 与 `depends_on` 指到的总是先执行。生成迁移时数据库必须已经执行完全部现有迁移，所以自己项目里的迁移按日期排，就是数据库一路改过来的顺序，空数据库照着走也能走通。因此：

- 不要改动或删掉 `Create Date` 那一行，例外见下一条。手写的文件没有这一行时，紧接着它依赖的迁移执行。
- 第三方 App 的迁移日期是它的作者生成的时间，可能早于你把它装进项目的时间。如果它在新版本里改名或删除了你的旧迁移还要用的表，已有数据库照常升级，空数据库却会先执行它那一份，然后报错说表不存在（SQLite 上，如果是改名，migrate 不报错，你的外键会指向一张不存在的表，下一次 makemigrations 才报错）。这时把自己那几份旧迁移的 `Create Date` 改到它那一份之前，几份之间的先后不变。
- 空数据库选 `all`。只选其中一个 App 时，只执行它和它依赖的迁移，它可能先删掉别的 App 的旧迁移还要用的表。
- 几个 App 之间有过外键时，降级按相反的顺序，后改的先退。否则加回外键时，被指向的表可能已经不在了，数据库会报错。

目标 App 尚无迁移、未执行到 head 或出现多个 head 时先处理目标 App，不能把缺少依赖当作调整 apps 顺序即可解决。

同一 App 因开发分支产生多个 head，makemigrations 会先询问是否生成标准 merge revision；它只写文件。migrate 不替用户生成 merge，安装第三方包时应选择作者已合并 heads 的版本。

以下改动 `makemigrations` 看不到，只有这类改动时会当成没有变化，和别的改动一起时也不会写进生成的文件：

- 给已有的表新增、修改或删除 CHECK 约束，包括 `sa.Enum(..., native_enum=False, create_constraint=True)` 增减取值后跟着变的那一条。新建的表不受影响，模型里的 CHECK 会一起建。
- 修改列的 collation，例如 `sa.String(20, collation="NOCASE")`。

改了这些就要自己写进迁移，否则已有数据库还是旧的约束，而用模型新建的表是新的。没有别的改动时先生成一份空 revision（见下一段），再写操作；SQLite 不能直接改约束，要用 `batch_alter_table`，它在其他数据库上也能用：

```python
def upgrade() -> None:
    with op.batch_alter_table("shop_item") as batch:
        batch.create_check_constraint("ck_shop_item_amount", "amount > 0")


def downgrade() -> None:
    with op.batch_alter_table("shop_item") as batch:
        batch.drop_constraint("ck_shop_item_amount", type_="check")
```

没有结构变化时可交互选择生成空 revision，用于自己编写操作。不要求额外 --empty。框架不自动生成数据转换逻辑，手写数据操作需自行审阅及验证回滚；不要在 migration 中依赖不断变化的业务 ORM 类定义。

迁移写入只允许当前工程源码范围内且可写的 App。安装在 site-packages 或工程外的包只能读取、执行随包迁移；维护第三方 App 时进入其源码工程，不强制写依赖包目录。

## 改名、删除和外部表

整表改名：先只改表名、保持结构，makemigrations 对照旧受管表与新表后询问改名意图；确认后生成 RenameTable 操作并更新归属记录，**不是 DROP 后重建**。其他表指向它的外键由数据库自动跟着改，迁移里不会出现。互相有外键的几张表可以一起改名，会逐张询问；只确认其中一张、它指向的表却没有确认改名时，会拒绝生成。改名与复杂结构变化分开处理，无法辨认时不要用“确认删除”蒙混通过。

字段改名：先修改模型字段声明，再运行同一个 makemigrations。一个新增/删除对会询问是否改名；多个候选则让用户选择对应关系。确认改名生成 ALTER/rename，而不是丢弃旧列数据。类型、默认值和约束变化仍须检查生成结果，尤其是现有值不能转换的情况。

真正删除受管表或字段时，需要输入完整表名或 `表名.字段名` 确认；退出、空输入或不匹配不会生成已确认的删除。仅生成文件不删除数据，执行 migrate 才改变数据库。不要把这一步当成可恢复业务数据的回收站。

数据库可以包含其他系统的表：

- 没有当前模型，也没有框架受管记录的表：当作外部表忽略，不自动删除。
- 需要 ORM 访问但不由 Oldman 管结构：模型设置 `Meta.managed = False`；访问权限仍由业务与数据库账号决定。
- 曾由 Oldman 管理，模型改为 managed=False：生成并执行归属释放迁移，保留实体表；不能直接删除模型并假定历史记录一起消失。
- 当前受管模型对应的表已经存在、但未登记：询问 keep external/adopt/cancel。保留外部时先改模型 Meta；选择接管会生成专用 adoption revision。

adoption revision 在空数据库可创建表，在表已存在且与当前模型一致时，经确认跳过 CREATE，只登记归属。表结构不匹配会拒绝，不能假称已同步。其生成的 upgrade/downgrade 带一致性校验，**不要直接编辑这份接管文件的函数体**；额外操作另建普通 revision。

接管别处建的表时，模型里没写名字的唯一约束和外键，接管文件会照抄数据库里的真实名字，空数据库重放也得到同一个。模型里写了名字的唯一约束要与数据库里的一致，否则当成结构不匹配而拒绝接管。外键的名字不同时仍可接管，但数据库保留原来的名字，空数据库重放得到的是模型里的名字，以后修改或删掉这个外键的迁移只能在其中一边执行；所以要写就写数据库里的那个。SQLite 允许约束没有名字：这样的表可以接管，但以后改到那个约束的迁移可能报 `Constraint must have a name`，要手动重建那张表。

当前受管表不支持显式 SQL schema（Table.schema 必须为 None）；不要把 schema 名与数据库连接 URL、App label 或 Python 包名混为一谈。

## 外键的先后顺序

生成的迁移总是先拿掉要删的外键，再删表、改表名、建新表，然后改已有表的列和索引，最后才加上新的外键；降级按相反的顺序。所以可以在同一次迁移里删掉一张表和指向它的外键，可以让新表指向这次才加或才改名的列，也可以新建互相指向的两张表（`use_alter=True` 可写可不写）。把一列拆到新表时，搬数据的语句写在建新表和删旧列之间。

有些改动会被没有变的外键挡住，迁移会先拿掉它，改完再原样加回。加回时数据库要检查全表数据，大表会比较久：

- 换掉外键指向的唯一约束或唯一索引（MySQL、PostgreSQL）。
- 修改外键任意一端的列类型，两端要一起改。MySQL 上任何类型改动都算，例如主键从 `Integer` 换成 `BigInteger`；PostgreSQL 上只有换成另一种类型时才需要，例如数字换成文字。
- 删掉或换掉外键自己那一列的索引（MySQL）。

只有外键所在的表由同一个 App 管理时才会这样做，App 给自定义 User 加的外键也算。`managed = False` 的外部表不归迁移管，它的外键要自己处理。

PostgreSQL 不会自动把文字转回数字：把列从数字改成文字的迁移能执行，但降级会报 `cannot be cast automatically`；反过来改时，升级就会报。要在文件的 `alter_column` 里手写 `postgresql_using="列名::integer"`。

外键在别的 App 的表上时，执行迁移会报数据库的错误，要分三步。SQLite 上改列名可能执行成功，之后再生成迁移才报 `NoReferencedColumnError`，一样要分三步。例如 `stock` 的表指向 `shop` 的表，现在要改 `shop` 那一端：

1. 模型还没有改时，给 `stock` 生成一份空 revision，手写拿掉外键（降级里加回），执行。
2. 修改两边的模型，生成 `shop` 的迁移，执行。
3. 生成 `stock` 的迁移，外键会自动加回来，执行。

## User 扩展的迁移

所有启用 Auth 的服务从 app_settings.auth.user_model 选择同一个具体类；未填写使用默认 User。仅在 migration_apps 中出现 Auth、没有任何真实服务启用 Auth 的配置不成立。

`oldman_user` 的表及核心结构归 Auth；选中的自定义 User 所在 App 管理扩展列、索引和约束。自定义类继承 AbstractUser，不能覆盖框架核心结构。基础迁移和扩展迁移各自随所属 App 保存，扩展外键仍使用 `oldman_user.id`。

新项目先在默认 User 配置下执行 Auth 基础迁移，再注册自定义 User App、切换 user_model，并为扩展部分生成迁移。已有项目在修改模型前先执行现有 heads。

有受管 App 还没有初始 revision 时（新加了带模型的 App，或自定义 User 有扩展却还没生成迁移），migrate 不会悄悄跳过它，做法取决于数据库：

- 数据库已在当前 heads、没有别的待执行迁移：拒绝，提示先 `makemigrations` 并选中这个 App。
- 其他 App 还有待执行的迁移（从未迁移过的新库，或升级框架后带来了新迁移）：`makemigrations` 要求数据库在 heads，此时还生成不了，所以 migrate 在终端里先问是否只执行其他 App 的迁移；确认后执行，并提示下一步先 `makemigrations`、再 `migrate`。没有终端时拒绝，并说明要在终端里执行。
- 第三方 App 缺迁移：始终拒绝，应安装带迁移的版本。

不要为此建第二张用户表、自动切换数据库表名或复制默认 User 的迁移到业务 App。

## 降级、退出管理与状态恢复

downgrade 展示目标和影响，检查其他已应用 App 是否依赖将被撤销的 revision，再要求确认。等待回答时如果别的迁移命令改过数据库，migrate、downgrade、retire 与状态恢复都会停下，不做任何改动，重新执行即可。它执行 revision 的 downgrade，不保证恢复已被删除的历史数据。降级后的模型若仍是新版本，下次生成可能重新提出升级；按提示切回相应模型版本，这是项目维护者的责任。

retire 保留表，只移除选定 App 的迁移状态/归属；有已应用依赖时可能被阻止。完成后按输出提示，从相关服务配置或 migration_apps 移除该 App。不能先删迁移文件再执行 retire，否则执行器可能无法解析当前数据库版本。

内部状态表全无时，migrate 会显示数据库表数和源码 revision 数，再询问首次使用还是状态丢失；只有部分内部表缺失时进入恢复流程。恢复不是重建业务数据库：

1. 需要当前受管表存在，且当前模型结构与实际表匹配。
2. 展示将恢复的表归属、源码 heads 及保留外部表；未受管模型会询问历史上始终外部还是曾经释放。
3. 用户输入项目名称及 `recover migration state` 明确确认。
4. 只重建框架内部状态并 stamp 到源码 heads，不执行业务 migration DDL。

恢复无法证明手写的数据操作或空 migration 曾经执行。结构不匹配时先由维护者对齐结构或使用可靠备份，再重试；不要选择“首次使用”掩盖误删状态，也不要伪造版本行。

一次 migrate 或 downgrade 在同一个事务里执行。SQLite 与 PostgreSQL 上，中途失败时这一次的改动全部撤回，改好迁移文件后重跑即可，第一次 migrate 也一样。MySQL 每执行一条 DDL 就提交一次，所以失败的那份迁移里，出错之前的建表、改表已经生效，最后一条 DDL 之后的数据改动则会撤回；如果出错的是它的第一条语句，再前一份迁移的表可能已经改好，版本却没有记下。错误信息会附上提醒，要先对照数据库里的表和数据，手工改回去再重跑。正式变更前备份、审阅并在对应数据库验证，不能用一次 SQLite 示例代替 MySQL/PostgreSQL 的部署验收。

同一个数据库不要同时执行两个 migrate，部署到多台机器时只在其中一台执行。同时执行时，后到的那个会报错；SQLite 与 PostgreSQL 上它不会留下改动，MySQL 上它在出错之前的数据改动可能已经生效：迁移先改数据再建表时，数据会被改两次。

## 各数据库的差别

框架的测试在 SQLite 和 MySQL 8.0 上执行生成、迁移、改名、接管、恢复和降级。PostgreSQL 不在日常测试里；MariaDB 没有测过。

迁移文件是对着生成它的那个数据库写的：列类型会用到该数据库自己的写法（例如 `mysql.VARCHAR(...)`、`postgresql.JSONB(...)`，文件里会带上对应的 import）。开发和部署用同一种数据库，不要在 SQLite 上生成、拿到 MySQL 上执行。

SQLite 上，migrate、downgrade 执行期间占用数据库文件的写入：别的连接要写就得等，等得太久会报 database is locked；反过来，服务正在写时，迁移也会等，默认最多 5 秒。整次执行在一个事务里，所以迁移里执行 `VACUUM` 或 `BEGIN` 会报错；切换 `PRAGMA journal_mode` 会报错，或者不报错也不生效，要在迁移之外执行；也不要写 `COMMIT`，它之前的改动在后面出错时撤不回来。迁移期间外键检查总是关闭的，项目自己给连接打开了也一样：`ON DELETE CASCADE` 不会执行，删除父表的行时要自己删掉子表的行。

PostgreSQL 会改写它存下的 CHECK（例如 `kind != 'a'` 读回来是 `kind::text <> 'a'::text`），框架在那里只按文字比较：接管已有表会被拒绝，整表改名会认不出来而改问是否删除旧表。遇到时把模型里的 CHECK 改成数据库回报的写法。

MySQL 要另外注意：

- 每条 DDL 立即提交，整份 revision 不能回滚。中途失败时，前面的语句已经生效，版本号却还没更新；先用 `SHOW CREATE TABLE` 看清做到哪一步，手动撤销或补完，再重新执行。
- 外键正在使用的索引不能单独删除（错误 1553）。生成的迁移会先拿掉外键，换好索引再加回来；加回外键时 MySQL 要检查全表数据，大表会比较久。手写操作要照同样的顺序，或者先建新索引再删旧的。
- MySQL 会改写它存下的定义：`true` 读回来是 `1`，小数列的 `0` 读回来是 `0.00`，CHECK 里的 `NOT (a > 3)` 读回来是 `a <= 3`。生成迁移、判断改名、接管已有表时，框架按模型建一张临时表（`CREATE TEMPORARY TABLE`，只有当前连接看得到，用完就删）再读回来比较，所以这些改写不会产生多余的迁移。执行 `makemigrations` 和 `migrate` 的账号要有 `CREATE TEMPORARY TABLES` 权限。
