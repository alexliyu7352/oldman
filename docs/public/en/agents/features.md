# What Oldman already has

Look here before you design or write anything, also when the need seems small: a lock, a counter, a file address or a
permission check is easy to write again and easy to get wrong. If a row fits, read its page and use what it names. Write
your own only when the page shows that it does not fit, and tell the user why.

## Guides

Read the guide for your task completely before you write code.

| Task | Guide |
| --- | --- |
| Create a project, a service, an App or an API endpoint | [create-service.md](create-service.md) |
| A dashboard page: a table with create, edit and delete | [dashboard-crud.md](dashboard-crud.md) |
| Add or change a database model, example data, file uploads | [data-and-files.md](data-and-files.md) |
| Cache, Redis, locks, calls to other HTTP services, messages between services | [cache-and-network.md](cache-and-network.md) |
| Work that goes on after the response, external programs | [background-work.md](background-work.md) |
| A persistent queue, job results, schedules | [distributed-tasks.md](distributed-tasks.md) |
| Pages that change by themselves, notifications | [realtime.md](realtime.md) |
| The built-in Admin | [admin.md](admin.md) |
| Tools, resources or prompts for AI agents (MCP) | [mcp.md](mcp.md) |

## When you need this, use that

Import each name from the module written before it.

| When you need | Use | Page |
| --- | --- | --- |
| **Data** | | |
| Tables, sessions, transactions; the time to store | `oldman.db`: `DatabaseModel`, `db_manager`; `oldman.utils.date`: `naive_utcnow` | [database.md](../developers/database.md) |
| Create or change tables | `db makemigrations`, `db migrate`; never SQL or `create_all` | [migrations.md](../developers/migrations.md) |
| Load or export example data | `loaddata`, `dumpdata` | [fixtures.md](../developers/fixtures.md) |
| One row by id, or a 404 | `oldman.web.shortcuts`: `get_object_or_404` | [web.md](../developers/web.md#routes-and-request-objects) |
| Cached model rows and queries that follow writes | `oldman.db.sqlalchemy.cache`: `cached_model` | [cache.md](../developers/cache.md#model-caching) |
| **Files** | | |
| Store uploads; a file field on a model; the address of a stored file | `oldman.storage`: `media_storage`, `file_column`, `media_url` | [storage.md](../developers/storage.md) |
| Keep downloaded images, as the original and WebP, until they expire | `oldman.cache.images`: `ImageCache` | [cache.md](../developers/cache.md#image-caching) |
| **Redis and shared state** | | |
| Stop the same action from running twice at once (double click, two workers) | `oldman.providers.redis`: `redis_client`, its `get_locker` | [cache-and-network.md](cache-and-network.md#redis-lock) |
| Any Redis command, keys in the project's namespace | `oldman.providers.redis`: `redis_client`, `redis_key` | [providers.md](../developers/providers.md#redis-connections) |
| A cache other processes see too | `oldman.cache`: `redis_cache`, `TwoLevelCache` | [cache.md](../developers/cache.md) |
| Cache a function's result or a whole response | `oldman.cache`: `cache_async_response`, `cache_response` | [cache.md](../developers/cache.md#function-result-and-http-response-caching) |
| Typed values changed while running, shared by processes | `oldman.conf.containers`: `RedisStore`, `YamlStore`, `RedisSet`; `oldman.serializers`: `MsgspecModel` | [configuration.md](../developers/configuration.md#mutable-runtime-configuration) |
| **Users and access** | | |
| Sign-in, sign-out, own profile, password change and reset, user management pages | `oldman.web.auth`: `LoginFlow`, `AccountFlow`, `PasswordResetFlow`, `UserManagementFlow` | [web.md](../developers/web.md#ready-made-account-flows) |
| Who is calling | `request.ctx.user` | [web.md](../developers/web.md#request-authentication-requestctxuser) |
| Allow a page only to some users | `oldman.web.auth`: `login_required`, `api_login_required`, `staff_required`, `require_perm` | [web.md](../developers/web.md#permission-entry-points) |
| Own permissions, roles and their pages | `oldman.auth`: `declare_permission`; `oldman.apps.roles.management`: `RoleManagementFlow` | [permissions.md](../developers/permissions.md) |
| A log of what was done to users and roles | `on_change` of `UserManagementFlow` and `RoleManagementFlow` | [web.md](../developers/web.md#ready-made-account-flows) |
| Access and refresh tokens (JWT) for an app or a script | `oldman.web.auth`: `TokenFlow` | [web.md](../developers/web.md#bearer-access-tokens-jwt) |
| API keys, HTTP Basic, allowed addresses | `oldman.web.auth`: `authenticated_by`; `web.auth` settings | [web.md](../developers/web.md#service-and-internal-tool-caller-authentication) |
| Rules for new passwords | `password_validators` setting; `oldman.auth`: `validate_password` | [security.md](../developers/security.md#rules-for-new-passwords) |
| A value kept between a visitor's requests | `oldman.web.session`: `session`, `get_session_data` | [web.md](../developers/web.md#session-and-authentication-are-not-automatic-sign-in-systems) |
| **Security** | | |
| CSRF tokens in forms and requests | `oldman.web.security.csrf`: `csrf_protect`, `add_csrf_token` | [web.md](../developers/web.md#csrf) |
| Limit how often someone may do something | `oldman.web.security.rate_limiter`: `RedisFixedWindowRateLimiter` | [security.md](../developers/security.md#request-rate-limiting) |
| Make scripts pay for abusing a page that needs no sign-in | `oldman.web.security`: `fingerprint_required` | [security.md](../developers/security.md#combined-fingerprint-and-ip-policies) |
| Random tokens, sealed values in URLs, encryption, signed tokens | `oldman.utils.crypto`: `generate_secure_token`, `UrlSealer`, `aes_gcm_encrypt`; `oldman.security`: `jwt_encode` | [security.md](../developers/security.md#cryptographic-primitives-versus-business-behavior) |
| The visitor's real address behind a proxy | `request.client_ip`; `web.trusted_proxies` | [web.md](../developers/web.md#client-addresses-and-proxies) |
| Calls from other origins (CORS) | `web.cors.origins` | [web.md](../developers/web.md#cross-origin-requests-cors) |
| **Pages** | | |
| A list with search, filters, sorting, paging, CSV export | `oldman.web.components.tables`: `SQLAlchemyTableView` | [tables.md](../developers/tables.md) |
| Text from users in a CSV file you write yourself | `oldman.web.components.tables`: `csv_safe_text` | [tables.md](../developers/tables.md#toolbar) |
| Forms with validation, also from a model; a question before unsaved changes are lost | `oldman.web.components.forms`: `Form`, `ModelForm`; `render(warn_unsaved=True)` | [forms.md](../developers/forms.md) |
| A select that searches the database or depends on another field | `oldman.web.components.selects`: `ModelSelectProvider` | [forms.md](../developers/forms.md#database-choices-and-remote-selection) |
| Charts from a query | `oldman.web.components.charts`: `SQLAlchemyChartView` | [charts.md](../developers/charts.md) |
| A dialog | `oldman.web.components`: `render_modal` | [frontend.md](../developers/frontend.md#modal-is-only-a-container) |
| What happens after saving (message, reload, close) | `oldman.web.api`: `form_saved_response`, `feedback_response` | [responses.md](../developers/responses.md) |
| A region of a page that updates itself every few seconds, such as the state of a job | `data-om-refresh-interval`; `oldman.web.response`: `replace_html_response` | [frontend.md](../developers/frontend.md#http-actions-and-navigation) |
| Page heads, cards, badges, tabs, a record's fields with their values, lists to reorder, other interface parts | the framework's template macros and browser components | [components.md](../users/components.md) |
| Render a template, a fragment | `oldman.web.template`: `render_template`, `render_fragment` | [web.md](../developers/web.md#template-environment) |
| A message on the next page; a notification that stays | `oldman.web.messages`: `success`; `oldman.web.messages.notifications`: `notifications` | [messages.md](../developers/messages.md) |
| Push to an open page | `oldman.web.sse`: `sse`, `SSEPublisher` | [sse.md](../developers/sse.md) |
| Two-way connections | `oldman.web.websocket`: `websocket` | [sse.md](../developers/sse.md#use-websocket-for-bidirectional-communication) |
| Own error pages | `templates/errors/<status>.html` | [web.md](../developers/web.md#error-pages-and-content-negotiation) |
| Styles, scripts, icons, built files | `oldman.web.staticfiles`: `register_project_bundle` | [assets.md](../developers/assets.md) |
| Several languages; a language menu | `oldman.i18n`: `gettext`, `gettext_lazy`, `ngettext`; `oldman.web.i18n`: `language_menu_items` | [assets.md](../developers/assets.md#marking-text-in-python) |
| Times in the visitor's time zone | `oldman.web.middlewares`: `install_timezone` | [web.md](../developers/web.md#optional-per-request-timezone-parsing) |
| A value worked out once per request, only when read | `oldman.web.context`: `on_first_read` | [web.md](../developers/web.md#worked-out-on-the-first-reading-the-values-on-requestctx) |
| **Other services and programs** | | |
| Call another HTTP service, with retries and streams | `oldman.contrib.http`: `MultiHttpClient` | [http-client.md](../developers/http-client.md) |
| Keep our own calls under another service's limit | `oldman.security.rate_limiter`: `TokenBucketRateLimiter` | [security.md](../developers/security.md#limiting-your-own-calls-to-another-service) |
| Relay a video stream | `oldman.contrib.proxy`: `SimpleStreamProxy` | [proxy.md](../developers/proxy.md) |
| Send mail, from templates, to the admins | `oldman.mail`: `send_mail`, `send_templated_mail`, `mail_admins` | [mail.md](../developers/mail.md) |
| Messages or calls between running services | `oldman.providers.nats`: `bus` | [providers.md](../developers/providers.md#nats-connections-and-publishing) |
| **Work outside the request** | | |
| Go on after the response; repeat every few seconds | `request.app.ctx.tasks.spawn`; `oldman.tasks`: `BackgroundTaskManager` | [background.md](../developers/background.md#same-process-coroutines) |
| A queue that survives a restart, schedules | `oldman.tasks.distributed`: `broker` | [distributed-tasks.md](../developers/distributed-tasks.md) |
| Run a program, a slow or blocking function | `oldman.processes`: `run_subprocess_exec`, `run_foreground`, `AsyncProcessManager` | [background.md](../developers/background.md#external-commands) |
| **Commands and operation** | | |
| A command of the project | `oldman.cli`: `Command` | [cli.md](../developers/cli.md#custom-app-commands) |
| Questions, menus, tables, progress in the terminal | `oldman.cli.tui`: `ask`, `choose`, `run_menu`, `table`, `progress` | [tui.md](../developers/tui.md) |
| Edit server configuration, manage systemd units | `oldman.ops`: `edit_marked_block`, `set_directive`, `systemd` | [ops.md](../developers/ops.md) |
| Settings of an App; code outside a service | `oldman.apps`: `AppConfig`; `oldman`: `bootstrap_service` | [configuration.md](../developers/configuration.md#app-settings) |
| Logs, with rotation | `oldman.logging`: `get_logger` | [logging.md](../developers/logging.md) |
| Tests with a real browser, Redis or service | `oldman.testing` | [testing.md](../developers/testing.md) |

The server itself (`oldman_server`: requests, responses, file downloads, streaming, cookies, its test client) has its own
[chapter](../oldman-server/README.md). Every public name is in the [API index](../api/README.md).
