# 安全边界与限流接口

本章说明已有安全机制的职责，不把“配置了一个密钥”描述为整站已安全。登录、Session、CSRF 和错误协商见 [Web 参考](web.md)；部署检查见[运行指南](../users/deployment.md)。

## 凭据、会话和可信 HTML

- 密码使用配置选定 User 的密码方法及 Auth 服务，不把原始密码写入数据库普通字段或日志。
- 认证是身份检查，staff/superuser 是框架提供的粗粒度权限；对象归属和租户范围仍由业务查询验证。用户管理里，staff 和超级用户账号只归超级用户管理：非超级用户不能新建、编辑、删除、启停这类账号或改它们的密码，也不能给任何账号勾上 staff/超级用户。
- Session 与访问令牌都是登录时的快照，带着当时的密码有效性和启用、staff、超级用户三个标志。经框架入口修改密码（自助改密、管理员改密、找回密码、命令行 `changepassword` 与 `createsuperuser --update`），或在 Admin 里停用、删除用户、改变这三个标志时，该用户的全部 Session 与访问令牌随之作废（有请求时 `revoke_user_logins`，命令行等没有请求时 `end_user_logins`）。项目自己的用户管理视图要在同样的操作后调用它；编辑后是否改了标志，用 `oldman.auth.user_access_flags(user)` 保存前后各取一次比较。
- CSRF 保护浏览器基于 Cookie 的写请求，不替代登录和对象权限，也不是对所有 API 的自动认证。
- 可信 HTML 可以用于有明确协议的 Table、消息或通知正文；应用负责选择可信模板，并转义插入其中的不可信用户值。纯文本字段不要先手工 HTML 转义再交给 textContent。
- 附件路径是 Storage 逻辑名，不把客户端提供的本地路径直接交给文件系统。上传扩展名不是文件内容的真实性或安全证明。

## 统一安全密钥

```python
from oldman.web.security import (
    WebSecurityPurpose,
    configured_web_security_key,
    derive_web_security_key,
)
```

`configured_web_security_key(purpose)` 读取全局 `settings.web.security.secret_key`，按用途派生 URL-safe 密钥。空根密钥明确报错，要求先 settings sync；不会临时生成不同值。

`derive_web_security_key(root_secret, purpose)` 不读取配置。根字符串至少 32 字符；purpose 必须是 WebSecurityPurpose，当前包括 CSRF、SELECT_BINDING、FLASH、PROXY_URL。不同用途不共用同一个签名值。不要为业务新协议借用不相关用途，更不要把根密钥发给浏览器。

轮换根密钥会使依赖它的既有令牌/签名不再有效，应协调服务配置和客户端重新获取令牌。各 worker 使用相同持久配置，不能按 worker 随机生成。

## 找回密码的 token

`oldman.auth.password_reset.PasswordResetTokenGenerator` 照 Django 的 `PasswordResetTokenGenerator` 实现：用 `web.security.secret_key` 派生的密钥对"用户 id、当前密码哈希、上次登录时间、邮箱、签发时间"做 HMAC-SHA256，token 形如 `<base36 时间戳>-<32 位摘要>`。它不落库，因此改了密码、登录过、过期（`auth.password_reset.expiry`，默认 24 小时）或篡改任何一项都会让校验失败。链接里的用户标识由 `encode_user_id()` 生成，`decode_user_id()` 对非法输入返回 None。

Web 层的 `oldman.web.auth.PasswordResetFlow` 把申请、发信、校验、改密和结束其他会话串起来，Admin 的 `/password-reset` 就是它的一个接线。流程只收一个基础地址 `base_path`：申请页在它本身，"请查收邮件"页在 `<base_path>/sent`，邮件里的设置新密码链接是 `<base_path>/<uidb64>/<token>`，完成页在 `<base_path>/done`，它们可以从 `request_path`、`sent_path`、`done_path`、`confirm_path(uidb64, token)` 读到。dashboard 传设置 `web.account.password_reset_url`，登录页的"忘记密码"链接指向的也是它（见[账户页面的现成流程](web.md#账户页面的现成流程)）；没设置它就不装找回密码。

```python
account = settings.web.account
flow = PasswordResetFlow(
    base_path=account.password_reset_url,
    login_path=account.login_url,
    home_path=account.login_redirect_url,
)
flow.register_routes(template_prefix="pages/password_reset")
```

`settings` 是项目的 `config.settings`；这段在 `account.password_reset_url` 不为 None 时执行。邮件里称呼站点用 `core.site_name`（未设置时 `core.app_name`），要另起一个名字就传 `site_name=`，内置 Admin 传的是它的 `site_title`。

要用别的子路径（例如网站的地址都以斜线结尾），继承 `PasswordResetFlow` 覆写 `sent_path`、`done_path`、`confirm_path()`：路由、跳转和邮件里的链接都从这几处读取。申请页的地址就是 `base_path`，不用覆写。

```python
class SlashedResetFlow(PasswordResetFlow):
    """Reset pages whose addresses end in a slash; base_path is "/account/reset/"."""

    @property
    def sent_path(self) -> str:
        return f"{self.base_path}sent/"

    @property
    def done_path(self) -> str:
        return f"{self.base_path}done/"

    def confirm_path(self, uidb64: str, token: str) -> str:
        return f"{self.base_path}{uidb64}/{token}/"
```

`confirm_path()` 只拼接字符串，不解析也不编码参数：登记路由时传进来的是占位符 `<uidb64:str>` 和 `<token:str>`。两个都必须出现，各占地址里完整的一段。

`register_routes()` 装好六个视图：申请页与提交、"请查收邮件"页、设置新密码页与提交、完成页，CSRF 装饰器、`no-store`/`Referrer-Policy: same-origin`(带令牌的地址不会作为 Referer 发给别的站,本站表单提交仍带真实 Origin)、429 的 `Retry-After`、已登录跳 `home_path` 都在里面，不需要各自再写一遍。`template_prefix` 下要有 `request/sent/confirm/invalid/done.html` 五个模板，模板拿到 `csrf_token`、`login_url`、`request_url`、`expiry_hours`，申请页和设置页另有 `form`、`action`，设置页有 `username`，被限流的申请页有 `rate_limited`。需要自己的渲染上下文（例如 Admin 要带菜单）就传 `render=` 换掉默认渲染，签名是 `async def render(request, page, /, **context)`；两个参数只能给一个。路由名前缀由 `name_prefix=` 决定。省略第一个参数时路由经 `oldman.web` 的 `router` 注册;显式传入仍然支持(Admin 传它安装时拿到的实例)。申请接口用下面的固定窗口限流，IP 超限返回 429，邮箱超限静默不发，这样限流本身不能用来探测账号。IP 取的是 `request.client_ip`，反向代理后面要把代理列进 `web.trusted_proxies`（见 [客户端地址与代理](web.md#客户端地址与代理)），否则所有访客共用代理的一个计数桶。发信交给进程内后台任务（`request.app.ctx.tasks.spawn()`），页面不等 SMTP 往返，发信失败也只写日志、不改变页面的回答，所以响应时间和状态码都不暴露账号是否存在。

## 新密码的规则

Auth App 的设置 `password_validators` 列出新密码要通过的检查，做法照 Django 的 `AUTH_PASSWORD_VALIDATORS`。框架里每个有人输入新密码的地方都用这一份：找回密码、改自己的密码、`UserManagementFlow` 和内置 Admin 的新建用户与改别人的密码，以及 `createsuperuser`、`changepassword` 两个命令。不设置时等于：

```yaml
app_settings:
  auth:
    password_validators:
      - validator: oldman.auth.password_validation.LengthValidator
      - validator: oldman.auth.password_validation.LettersAndNumbersValidator
```

`validator` 是类的导入路径，`options` 是构造它的关键字参数，可以省略。写了这个列表就整份取代默认值，要保留默认规则就把它们一起写上；空列表表示只要求不为空。框架自带四个类，都在 `oldman.auth.password_validation`：

| 类 | 检查 | `options` |
| --- | --- | --- |
| `LengthValidator` | 字符数 | `min_length`（默认 8）、`max_length`（默认 128，`null` 为不限） |
| `LettersAndNumbersValidator` | 至少有一个英文字母和一个数字 | 无 |
| `CommonPasswordValidator` | 不在常见密码的名单里，不分大小写；默认用 Django 附带的两万个 | `password_list_path`：换成自己的名单，UTF-8 文本，一行一个，全部小写，文件名以 `.gz` 结尾时先解压 |
| `UserAttributeSimilarityValidator` | 与账户资料不太相似，资料里的每个词也分开比较 | `user_attributes`（默认 `username`、`email`、`display_name`）、`max_similarity`（默认 0.7，越小越严） |

下面要求 10 位以上，挡住常见密码和与账户资料相近的密码，再加一条项目自己的规则：

```yaml
app_settings:
  auth:
    password_validators:
      - validator: oldman.auth.password_validation.LengthValidator
        options:
          min_length: 10
      - validator: oldman.auth.password_validation.CommonPasswordValidator
      - validator: oldman.auth.password_validation.UserAttributeSimilarityValidator
      - validator: apps.accounts.passwords.BannedWordsValidator
        options:
          words: [acme, dashboard]
```

```python
"""Password rules of this project (apps/accounts/passwords.py)."""

from typing import Any

from oldman.auth import PasswordValidationError
from oldman.i18n import gettext


class BannedWordsValidator:
    """The password contains none of the given words."""

    def __init__(self, words: list[str]) -> None:
        self.words = [word.lower() for word in words]

    async def validate(self, password: str, user: Any | None) -> None:
        if any(word in password.lower() for word in self.words):
            raise PasswordValidationError(gettext("Password must not contain the name of this service"))
```

`validate` 必须是 `async def`，不合规则就抛 `PasswordValidationError`，至少带一条原因；合格什么也不用返回；里面可以查数据库。`user` 是这个密码所属的账户，新建账户时它还没有存进数据库，只有表单里填的字段；表单还有其他错误时是 `None`。每条规则都会执行，全部原因都记在表单的 `errors` 里；页面和 JSON 响应里，每个字段只显示第一条。Web 服务启动时就构造全部规则，路径或参数写错会在启动时报错，不会等到有人改密码。

- **命令行只提醒，不阻挡**：密码不合规则时，`createsuperuser`、`changepassword` 列出原因，再问要不要照用。`--noinput` 和用环境变量预置的密码没有人可以回答，只列出原因。
- **已有的密码不受影响**：规则只在设置新密码时检查，登录时不检查。
- **几个服务共用用户时，每个服务都要写同一份**：设置属于各个服务，少写的那一个仍用默认规则，不合规则的密码就能从那里设进来。

`set_password()`、`set_user_password()`、`change_user_password()` 和 `ensure_superuser()` 不检查：调用它们的是开发者写的代码。项目自己的页面让人输入新密码时，写入之前先调用 `validate_password(password, user)`。例如注册表单：

```python
async def clean(self) -> None:
    """Hold a new account's password to the configured rules."""
    await super().clean()
    password = self.cleaned_data.get("password")
    if password is None:
        return
    account = User(username=self.cleaned_data.get("username"), email=self.cleaned_data.get("email"))
    try:
        await validate_password(password, account)
    except PasswordValidationError as error:
        for message in error.messages:
            self.add_error("password", message)
```

`validate_password` 和 `PasswordValidationError` 来自 `oldman.auth`，`User` 是项目的用户模型，这里只用来比较，不存库。给已有账户改密码的页面可以直接用 `oldman.web.auth.UserPasswordForm`，它已经做了这些检查；构造时必须传 `user=`（要改密码的账户），省略会报错。

## 请求限流

下面是公开接口用法，不是 Demo 已经安装的全站限流。namespace、subject 和 path 由应用按自己的接口填写；仅有配置或创建 limiter 不会自动拦截请求。

```python
from oldman.providers.redis import redis_client
from oldman.web.security.rate_limiter import RedisFixedWindowRateLimiter

limiter = RedisFixedWindowRateLimiter(
    redis_client.using("DEFAULT"),
    namespace="taskboard:production:http-limit",
)
```

这段放在 bootstrap 后加载的业务模块；构造时不主动连接 Redis。应用将已确定的用户 ID 或可信 IP 作为 subject：

```python
limited = await limiter.is_rate_limited(
    subject=user_id,
    path="/reports/export",
    limit=10,
    period=60,
)
```

这里的 user_id 来自已验证身份；片段放在异步视图中。返回 true 表示本窗口次数已超过限制。每次调用都会计数，前十次允许，第十一次拒绝；period 必须大于零，limit 不得为负。窗口按服务器时间划分，不是滑动窗口，临界处可能突发。

它不自动注册中间件或返回 HTTP 响应。视图据结果返回 429；Redis 异常向上传递，由业务选择是否拒绝或降级，不能默默假设允许。namespace 用于隔离项目和环境；服务端时钟也应保持合理同步。

### 控制自己请求别人的频率

对方接口限制每分钟的次数时，用 `TokenBucketRateLimiter` 排队，不要自己计时：

```python
from oldman.security.rate_limiter import TokenBucketRateLimiter

inventory_limit = TokenBucketRateLimiter(30, time_unit=60)  # 每 60 秒 30 次


async def fetch_stock(client, sku: str):
    await inventory_limit.acquire()
    return await client.get(f"https://inventory.example.com/stock/{sku}")
```

- `acquire()` 在名额用完时**等待**，不拒绝，也不抛异常；要限制等多久，用 `asyncio.timeout()` 包住它。限制访客的次数用上面的 `RedisFixedWindowRateLimiter`。
- 开始时名额是满的，可以连续用完 30 次，之后每 2 秒补一次。
- 只管当前进程：四个 worker 各有一份，合起来是四倍。对方按总数限制时，把限额除以进程数，或者把请求集中到一个后台服务。

## 指纹与 IP 联合策略

不要求登录的接口容易被脚本大量调用时，用 `fingerprint_required` 要求浏览器带上加密的访客标识，并按标识和 IP 限流：

```python
from oldman_server import Request, json

from oldman.web import router
from oldman.web.security import fingerprint_required


@router.post("/quotes", name="quotes.create")
@fingerprint_required("quotes")
async def create_quote(request: Request):
    return json({"visitor": request.ctx.visitor_id})
```

- 先设 `web.security.fingerprint.enabled: true`；没有打开就使用装饰器会抛 `RuntimeError`，不会静默放行。参数选择 `web.security.fingerprint.rate_limits` 里的规则，没有同名规则时用 `default`；`@fingerprint_required` 不带参数也用 `default`。
- 缺少标识或解不开时返回 403，超过次数返回 429 并带 `Retry-After`。通过后标识在 `request.ctx.visitor_id`。它需要 Redis。
- 浏览器端用 `oldman-web/core` 的 `createFingerprintSender({ key })`，把 `await sender.headers()` 加进请求。`key` 是 `web.security.fingerprint.aes_secret_key` 解码后的 32 字节，在项目构建前端时注入，不要写进页面或由接口下发。
- 密钥在浏览器里，看得懂脚本的人拿得到，所以这只提高滥用的成本，不能用来判断是谁。

下面是装饰器使用的部件，自己组合时才需要。

`FingerprintIPRateLimiter(client, *, fail_open=True)` 通过 Redis Lua 一次判断指纹/IP 计数、关联关系和黑名单。使用 `await limiter.check(fingerprint, ip, endpoint, config)`；config 为 `settings.web.security.fingerprint`，endpoint 命中 rate_limits 配置，否则使用 default。

返回 `FingerprintRateLimitDecision`：allowed、reason、fingerprint_count、ip_count、anomalies。默认 fail_open 意味着 Redis 故障时允许；需要拒绝时显式设置 false，并处理可见错误。它的键（计数、指纹与 IP 的关联、黑名单、日志）都在 `<core.namespace>:fingerprint:` 之下：共用一个 Redis 的服务设不同的 `core.namespace` 就各用各的，namespace 相同的服务共享同一份黑名单。

`get_fingerprint_from_front(encrypted_b64, aes_secret_key, max_diff)` 使用 `AESGcmDecrypt.decrypt()` 解析浏览器 AES-GCM 数据，成功返回 `(visitor_id, "success")`，失败返回空 ID 与原因。传输格式是 Base64 编码的 12 字节 IV、密文和 16 字节 tag；解密后的业务字段为 vid 和毫秒 ts。调用者仍需控制请求大小和失败处理；该工具不是完整请求 schema 校验器。`validate_payload` 自身会校验 `vid` 与 `ts` 的类型,伪造的类型返回 `invalid_timestamp` 这样的原因,而不是抛异常。

### 密码学原语与业务的分界

AES-GCM 的实现在 `oldman.utils.crypto`,`AESGcmDecrypt` 只负责浏览器那一层线格式:

- `aes_gcm_encrypt(plaintext: bytes, key: bytes) -> bytes` 返回 `IV || 密文 || tag`,每次随机 IV。
- `aes_gcm_decrypt(payload: bytes, key: bytes) -> (ok, reason, plaintext)`。**失败会说明原因**:
  `data_too_short`、`authentication_failed:…`、`decryption_error:…`。
  调用方需要能区分"不是用我们的密钥加的"和"传过来时被截断了",两者对发送方的判断不同。
- `AESGcmDecrypt.decrypt(encrypted_b64, aes_secret_key)` 在上面加一层 Base64 信封和 JSON 解析,
  额外的原因是 `invalid_encoding:…` 和 `invalid_json`。

把一个值放进网址、又不想让人看懂或改动时，用 `UrlSealer`：

```python
from oldman.utils.crypto import UrlSealer

sealer = UrlSealer(key)  # 至少 16 字节，自己保存，例如放在 App 设置里
token = sealer.seal(b"order:42")
data = sealer.unseal(token)  # b"order:42"；被改过、伪造或格式不对时是 None
```

同样的内容总是得到同样的结果，网址可以缓存；它不带有效期，也不能只用一次，需要时把时间写进内容自己检查。

`oldman.security` 的 `jwt_encode(payload, secret_key, *, algorithm="HS256", expires_delta=None)` 与 `jwt_decode(token, secret_key)` 只负责签名、验证和 `exp`、`nbf`，给要与别的系统交换 JWT 的代码用；签名不对抛 `InvalidTokenError`，过期抛 `ExpiredTokenError`（前者的子类）。没有 `exp` 的 token 永不过期，发的时候传 `expires_delta`。给自己的用户发访问令牌用 [`TokenFlow`](web.md#bearer-访问令牌jwt)，它还处理刷新、停用用户和改密后作废。

`generate_secure_token(length=10)` 返回**恰好 `length` 个字符**,字母表已排除易混淆的 I、L、O、0、1。

浏览器端一份加密载荷会复用 `ttlMs`(默认 240000ms),服务端按 `timestamp_max_diff`
(默认 300000ms)判断时间戳是否过期。**`ttlMs` 必须明显小于 `timestamp_max_diff`**:
两者相等时,请求在载荷寿命的最后几毫秒发出、加上网络延迟就会越过容差拿到 403,
而客户端认为载荷仍然有效、下次还发同一份,表现为偶发且无法复现的 403;时钟漂移会放大这个窗口。
调低 `timestamp_max_diff` 时要同步调低前端的 `ttlMs`。`tests/test_oldman_web_security.py`
守着这两个默认值之间的余量。

`validate_payload(payload, max_diff)` 要求已解析字典及可计算的毫秒时间戳，返回 `(有效, 原因, visitor_id)`。`log_fake_fingerprint_attempt(ip, reason)` 写入 **Web 安全状态所在的 Redis**(由 `oldman.web.security.store.security_redis_alias()` 决定，跟随 `web.session.redis_alias`)并可能拉黑 IP；限流器读同一个连接,所以写进去的黑名单才会被看到;`get_stats(fingerprint)` 返回统计 JSON，**自身没有鉴权装饰器**。只有受保护的管理接口才能调用后公开结果。

浏览器能参与生成的指纹不是用户身份凭证。这些工具也不会因 settings 存在就自动覆盖所有路由；需要具体业务接线，不替代密码、Session、CSRF 或服务器权限判断。
