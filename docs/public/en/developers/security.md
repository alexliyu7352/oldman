# Security boundaries and rate limiting

This chapter explains existing security responsibilities. A configured key does not establish whole-site security. See [Web requests, templates, and permissions](web.md) for sign-in, Session, CSRF, and error negotiation, and [Deployment and operation](../users/deployment.md) for deployment checks.

## Credentials, sessions, and trusted HTML

- Passwords use the configured User's password methods and Auth services. Do not store raw passwords in ordinary database fields or logs.
- Authentication identifies callers; staff/superuser provide coarse framework permissions. Business queries still enforce object ownership and tenant scope. Only superusers manage staff/superuser accounts: others must not create/edit/delete/activate/deactivate them, change their passwords, or grant staff/superuser flags to any account.
- Sessions and access tokens are sign-in snapshots of password validity and active/staff/superuser flags. Framework password changes (self-service, administrator, recovery, CLI `changepassword`, `createsuperuser --update`) and Admin deactivation/deletion/flag changes invalidate all user Sessions/access tokens. Use `revoke_user_logins` with requests and `end_user_logins` without them. Custom user management views must do likewise. Compare `oldman.auth.user_access_flags(user)` before/after saving to detect flag changes.
- CSRF protects Cookie-based browser writes. It replaces neither sign-in nor object permissions and is not automatic authentication for every API.
- Trusted HTML may appear in explicitly defined Table/message/notification bodies. Applications choose trusted templates and escape inserted untrusted values. Do not manually HTML-escape plain text before assigning textContent.
- Attachment paths are Storage logical names. Do not pass client-supplied local paths directly to the filesystem. Upload extensions establish neither content authenticity nor safety.

## Shared security keys

```python
from oldman.web.security import (
    WebSecurityPurpose,
    configured_web_security_key,
    derive_web_security_key,
)
```

`configured_web_security_key(purpose)` reads global `settings.web.security.secret_key` and derives URL-safe purpose-specific keys. Empty roots fail explicitly and request settings sync, without temporary generated replacements.

`derive_web_security_key(root_secret, purpose)` reads no settings. Roots require at least 32 characters; purpose must be WebSecurityPurpose, currently CSRF, SELECT_BINDING, FLASH, or PROXY_URL. Purposes have different signing values. Do not borrow unrelated purposes for business protocols or send root keys to browsers.

Root rotation invalidates dependent existing tokens/signatures. Coordinate service settings and client token renewal. Workers use the same persistent configuration; do not generate separate random worker secrets.

## Password reset tokens

`oldman.auth.password_reset.PasswordResetTokenGenerator` follows Django's `PasswordResetTokenGenerator`: a key derived from `web.security.secret_key` signs user ID, current password hash, last sign-in time, email, and issuance time with HMAC-SHA256. Tokens look like `<base36-timestamp>-<32-character-digest>`. No database storage is used; password changes, subsequent sign-in, expiry (`auth.password_reset.expiry`, default 24 hours), or tampering invalidates them. `encode_user_id()` generates the link's user identifier; `decode_user_id()` returns None for invalid input.

Web `oldman.web.auth.PasswordResetFlow` connects requests, email, validation, password changes, and ending other sessions. Admin `/password-reset` uses this flow. It takes one `base_path`: requests at the base, “Check your email” at `<base_path>/sent`, email confirmation at `<base_path>/<uidb64>/<token>`, completion at `<base_path>/done`. They are available through `request_path`, `sent_path`, `done_path`, and `confirm_path(uidb64, token)`. Dashboards pass `web.account.password_reset_url`, also used by sign-in's “Forgot password?” link (see [ready-made account flows](web.md#ready-made-account-flows)); if unset, no reset flow is installed.

```python
account = settings.web.account
flow = PasswordResetFlow(
    base_path=account.password_reset_url,
    login_path=account.login_url,
    home_path=account.login_redirect_url,
)
flow.register_routes(template_prefix="pages/password_reset")
```

`settings` comes from project `config.settings`; execute this only when `account.password_reset_url` is not None. Emails use `core.site_name`, falling back to `core.app_name`. Override with `site_name=` if needed; built-in Admin passes `site_title`.

To use different subpaths (for example, when all addresses of your site end in a slash), subclass `PasswordResetFlow` and override `sent_path`, `done_path`, and `confirm_path()`: the routes, the redirects, and the link in the email all read from these. The address of the request page is `base_path` itself, so there is nothing to override for it.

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

An overridden `confirm_path()` may only join strings and must not parse or encode its arguments: route registration calls it with the placeholders `<uidb64:str>` and `<token:str>`. Both must appear in the address, and each must take up a whole path segment.

`register_routes()` installs six views: the request page and its submission, the "check your mail" page, the new-password page and its submission, and the completion page. The CSRF decorators, `no-store`/`Referrer-Policy: same-origin` (a URL carrying the token is not sent as Referer to other sites, while form submissions within the site still carry the real Origin), `Retry-After` on 429, and the redirect of signed-in users to `home_path` are all included, so you do not need to write them again. `template_prefix` must contain the five templates `request/sent/confirm/invalid/done.html`. The templates receive `csrf_token`, `login_url`, `request_url`, and `expiry_hours`. The request page and the new-password page also receive `form` and `action`, the new-password page receives `username`, and a rate-limited request page receives `rate_limited`. If you need your own rendering context (for example, Admin needs its menus), pass `render=` to replace the default rendering; its signature is `async def render(request, page, /, **context)`. You can give only one of these two parameters. `name_prefix=` determines the route name prefix. When you omit the first argument, the routes are registered through the `router` of `oldman.web`. Passing it explicitly is still supported (Admin passes the instance it received at installation). The request endpoint uses the fixed-window limits below: it returns 429 when an IP exceeds its limit, and silently sends nothing when an email address exceeds its limit, so the limits themselves cannot be used to probe for accounts. The IP is taken from `request.client_ip`. Behind a reverse proxy, list the proxy in `web.trusted_proxies` (see [client addresses and proxies](web.md#client-addresses-and-proxies)); otherwise all visitors share the proxy's single counter. The mail is sent by an in-process background task (`request.app.ctx.tasks.spawn()`), so the page does not wait for the SMTP round trip, and a sending failure is only logged and does not change the page's answer. Neither the response time nor the status code therefore reveals whether an account exists.

## Rules for new passwords

The Auth App's setting `password_validators` lists the checks a new password must pass, in the same way as Django's `AUTH_PASSWORD_VALIDATORS`. Every place in the framework where someone enters a new password uses this one list: password recovery, changing your own password, creating users and changing other people's passwords in `UserManagementFlow` and the built-in Admin, and the `createsuperuser` and `changepassword` commands. Leaving it unset is the same as:

```yaml
app_settings:
  auth:
    password_validators:
      - validator: oldman.auth.password_validation.LengthValidator
      - validator: oldman.auth.password_validation.LettersAndNumbersValidator
```

`validator` is the import path of a class. `options` holds the keyword arguments used to construct it and can be omitted. A list you write replaces the default list completely, so to keep the default rules, include them in your list. An empty list only requires the password to be non-empty. The framework ships four classes, all in `oldman.auth.password_validation`:

| Class | Checks | `options` |
| --- | --- | --- |
| `LengthValidator` | Number of characters | `min_length` (default 8), `max_length` (default 128, `null` for no limit) |
| `LettersAndNumbersValidator` | At least one English letter and one digit | None |
| `CommonPasswordValidator` | Not in a list of common passwords, ignoring case; by default the 20,000 that Django ships | `password_list_path`: your own list instead, as UTF-8 text, one password per line, all lowercase; a file name ending in `.gz` is decompressed first |
| `UserAttributeSimilarityValidator` | Not too similar to the account's details; each word in the details is also compared separately | `user_attributes` (default `username`, `email`, `display_name`), `max_similarity` (default 0.7, lower is stricter) |

The following requires at least 10 characters, rejects common passwords and passwords similar to the account's details, and adds one rule of the project's own:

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

`validate` must be `async def`. When the password does not meet the rule, it raises `PasswordValidationError` with at least one reason; otherwise it does not need to return anything. It may query the database. `user` is the account the password belongs to. When an account is being created, it is not stored in the database yet and has only the fields filled in on the form; while the form has other errors, `user` is `None`. Every rule runs, and all the reasons are recorded in the form's `errors`; pages and JSON responses show only the first one for each field. The Web service constructs all rules when it starts, so a wrong path or argument raises an error at startup instead of waiting until someone changes a password.

- **The command line only warns and does not block**: when a password does not meet the rules, `createsuperuser` and `changepassword` list the reasons and then ask whether to use it anyway. With `--noinput` or a password preset through an environment variable, nobody can answer, so the commands only list the reasons.
- **Existing passwords are not affected**: the rules are checked only when a new password is set, not at sign-in.
- **When several services share users, each service needs the same list**: settings belong to each service. A service that leaves it out still uses the default rules, so a password that does not meet your rules can be set through that service.

`set_password()`, `set_user_password()`, `change_user_password()`, and `ensure_superuser()` do not check: the code that calls them is written by a developer. When a page of your project lets someone enter a new password, call `validate_password(password, user)` before writing it. For example, in a registration form:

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

`validate_password` and `PasswordValidationError` come from `oldman.auth`. `User` is the project's user model; here it is only used for comparison and is not saved. A page that changes the password of an existing account can use `oldman.web.auth.UserPasswordForm` directly, which already performs these checks. You must pass `user=` (the account whose password is being changed) when constructing it; omitting it is an error.

## Request rate limiting

This is public API usage, not site-wide limiting installed in the demo. Applications supply namespace, subject, and path for their endpoints. Settings or limiter construction alone do not intercept requests.

```python
from oldman.providers.redis import redis_client
from oldman.web.security.rate_limiter import RedisFixedWindowRateLimiter

limiter = RedisFixedWindowRateLimiter(
    redis_client.using("DEFAULT"),
    namespace="taskboard:production:http-limit",
)
```

Place this in a business module loaded after bootstrap. Construction does not connect to Redis. Applications use a verified user ID or trusted IP as subject:

```python
limited = await limiter.is_rate_limited(
    subject=user_id,
    path="/reports/export",
    limit=10,
    period=60,
)
```

Here user_id comes from verified identity and the excerpt runs in an async view. True means this window's limit was exceeded. Every call counts: ten allowed, the eleventh rejected. period must be positive and limit nonnegative. Windows use server time rather than sliding windows; boundary bursts are possible.

It registers no middleware or HTTP responses. Views return 429 based on decisions. Redis failures propagate; business code chooses rejection/fallback rather than silently assuming permission. Namespaces isolate projects/environments; keep server clocks reasonably synchronized.

### Limiting your own calls to another service

When another service limits how many calls you may make per minute, let `TokenBucketRateLimiter` queue them instead of timing them yourself:

```python
from oldman.security.rate_limiter import TokenBucketRateLimiter

inventory_limit = TokenBucketRateLimiter(30, time_unit=60)  # 30 calls every 60 seconds


async def fetch_stock(client, sku: str):
    await inventory_limit.acquire()
    return await client.get(f"https://inventory.example.com/stock/{sku}")
```

- When no call is left, `acquire()` **waits**. It neither refuses nor raises. To limit the wait, wrap it in `asyncio.timeout()`. To limit visitors, use `RedisFixedWindowRateLimiter` above.
- It starts full: 30 calls can go out at once, and then one more becomes available every 2 seconds.
- It covers the current process only. Four workers have four limiters, which add up to four times the limit. When the other service counts all your calls together, divide the limit by the number of processes, or send the calls from one background service.

## Combined fingerprint and IP policies

When scripts could easily flood an endpoint that needs no sign-in, `fingerprint_required` makes the browser send an encrypted visitor ID, and limits requests by that ID and by IP:

```python
from oldman_server import Request, json

from oldman.web import router
from oldman.web.security import fingerprint_required


@router.post("/quotes", name="quotes.create")
@fingerprint_required("quotes")
async def create_quote(request: Request):
    return json({"visitor": request.ctx.visitor_id})
```

- Set `web.security.fingerprint.enabled: true` first. Using the decorator without it raises `RuntimeError` rather than silently letting requests through. The argument selects a rule in `web.security.fingerprint.rate_limits`; without a rule of that name, `default` applies. `@fingerprint_required` without an argument also uses `default`.
- A missing or undecipherable ID gets a 403, and too many requests get a 429 with `Retry-After`. After the check, the ID is in `request.ctx.visitor_id`. The decorator needs Redis.
- In the browser, use `createFingerprintSender({ key })` from `oldman-web/core` and add `await sender.headers()` to the request. `key` is the 32 bytes decoded from `web.security.fingerprint.aes_secret_key`. Inject it when the project builds its front end; do not write it into the page or serve it from an endpoint.
- The key is in the browser, so anyone who can read the script can get it. This only raises the cost of abuse and cannot tell you who someone is.

The parts below are what the decorator is made of. You need them only to build a combination of your own.

`FingerprintIPRateLimiter(client, *, fail_open=True)` uses one Redis Lua evaluation for fingerprint/IP counts, relationships, and blacklists. Call `await limiter.check(fingerprint, ip, endpoint, config)` with `settings.web.security.fingerprint`. endpoint selects rate_limits or falls back to default.

It returns `FingerprintRateLimitDecision`: allowed, reason, fingerprint_count, ip_count, and anomalies. Default fail_open allows Redis failures; set false explicitly for rejection and handle visible errors. Count, relationship, blacklist, and log keys all use `<core.namespace>:fingerprint:`. Services sharing Redis use different `core.namespace` values for isolation or the same namespace for a shared blacklist.

`get_fingerprint_from_front(encrypted_b64, aes_secret_key, max_diff)` parses browser AES-GCM through `AESGcmDecrypt.decrypt()`. Success returns `(visitor_id, "success")`; failures return an empty ID and reason. Wire format is Base64 of a 12-byte IV, ciphertext, and 16-byte tag. Decoded business fields are vid and millisecond ts. Callers still bound request size and handle failures; this is not a full request schema validator. `validate_payload` checks `vid`/`ts` types, returning reasons such as `invalid_timestamp` rather than raising for forged types.

### Cryptographic primitives versus business behavior

AES-GCM lives in `oldman.utils.crypto`; `AESGcmDecrypt` handles only the browser wire format:

- `aes_gcm_encrypt(plaintext: bytes, key: bytes) -> bytes` returns `IV || ciphertext || tag` with a fresh random IV.
- `aes_gcm_decrypt(payload: bytes, key: bytes) -> (ok, reason, plaintext)`. **Failures include reasons**:
  `data_too_short`, `authentication_failed:…`, `decryption_error:…`.
  Callers need to distinguish encryption with a different key from truncated transmission; they imply different conclusions about senders.
- `AESGcmDecrypt.decrypt(encrypted_b64, aes_secret_key)` adds a Base64 envelope and JSON parsing,
  with additional reasons `invalid_encoding:…` and `invalid_json`.

To put a value into a URL that nobody should be able to read or change, use `UrlSealer`:

```python
from oldman.utils.crypto import UrlSealer

sealer = UrlSealer(key)  # at least 16 bytes; keep it yourself, for example in App settings
token = sealer.seal(b"order:42")
data = sealer.unseal(token)  # b"order:42"; None when edited, forged, or malformed
```

The same content always gives the same token, so URLs can be cached. A token has no expiry and is not limited to one use. If you need that, put a time into the content and check it yourself.

`jwt_encode(payload, secret_key, *, algorithm="HS256", expires_delta=None)` and `jwt_decode(token, secret_key)` in `oldman.security` only sign, verify, and check `exp` and `nbf`, for code that exchanges JWTs with other systems. A wrong signature raises `InvalidTokenError`; an expired token raises its subclass `ExpiredTokenError`. A token without `exp` never expires, so pass `expires_delta` when issuing one. To issue access tokens to your own users, use [`TokenFlow`](web.md#bearer-access-tokens-jwt), which also handles refreshing, disabled users, and invalidation after a password change.

`generate_secure_token(length=10)` returns **exactly `length` characters** from an alphabet excluding confusing I, L, O, 0, and 1.

Browsers reuse encrypted payloads for `ttlMs` (default 240000ms); servers check timestamp age using `timestamp_max_diff`
(default 300000ms). **`ttlMs` must be noticeably less than `timestamp_max_diff`**:
if equal, requests in the payload's last milliseconds cross the tolerance after network delay and get 403,
while clients still consider the payload valid and resend it, causing intermittent hard-to-reproduce 403s. Clock drift widens this window.
Reduce frontend `ttlMs` whenever reducing `timestamp_max_diff`. `tests/test_oldman_web_security.py`
guards the margin between these defaults.

`validate_payload(payload, max_diff)` requires a parsed dictionary and computable millisecond timestamp, returning `(valid, reason, visitor_id)`. `log_fake_fingerprint_attempt(ip, reason)` writes to **Redis holding Web security state** (selected by `oldman.web.security.store.security_redis_alias()`, following `web.session.redis_alias`) and may blacklist IPs. The limiter reads that same connection to observe these blacklists. `get_stats(fingerprint)` returns statistics JSON **without its own authentication decorator**. Expose results only through protected administrative endpoints.

Fingerprints browsers help generate are not user credentials. These tools do not cover all routes merely because settings exist. They need business wiring and replace neither passwords, Session, CSRF, nor server permission checks.

<!-- source: zh/developers/security.md @ 57ed9a79 -->
