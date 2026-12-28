# Oldman public API index

Generated from the source of this version by `scripts/api_index.py`; do not edit by hand.

A name is public when a package or module listed here exports it in `__all__`; import it from that
package or module exactly as its page shows. Anything not listed is internal and may change without
notice. Open a page for signatures, docstring summaries and class members.

| Package | Names | Summary |
| --- | --- | --- |
| [`oldman`](oldman.md) | 2 | The framework's root package: `bootstrap_service` prepares settings, Apps and models outside a running service. |
| [`oldman.apps`](oldman.apps.md) | 5 | App declarations: one `AppConfig` per App package, and the registry that loads the Apps a service lists. |
| [`oldman.apps.admin`](oldman.apps.admin.md) | 17 | Built-in Admin application. |
| [`oldman.apps.roles`](oldman.apps.roles.md) | 21 | Roles: named sets of permissions that users hold. |
| [`oldman.auth`](oldman.auth.md) | 73 | Framework authentication models and identity services. |
| [`oldman.cache`](oldman.cache.md) | 16 | Native cache contracts. |
| [`oldman.cache.backends`](oldman.cache.backends.md) | 5 | The in-memory and Redis caches that `oldman.cache` offers; import them from there. |
| [`oldman.cli`](oldman.cli.md) | 35 | Lazy public entry point for the Oldman command line. |
| [`oldman.cli.tui`](oldman.cli.tui.md) | 25 | Terminal interaction for Oldman commands and ops tools. |
| [`oldman.conf`](oldman.conf.md) | 53 | Application settings bootstrap and public configuration API. |
| [`oldman.contrib.http`](oldman.contrib.http.md) | 16 | Async client for calling other HTTP services: httpx, aiohttp or curl-cffi behind one interface, with retries and streams. |
| [`oldman.contrib.http.backends`](oldman.contrib.http.backends.md) | 3 | HTTP client backend implementations. |
| [`oldman.contrib.proxy`](oldman.contrib.proxy.md) | 7 | Relay a media stream (HLS, DASH, MPEG-TS) from an upstream server, with its addresses hidden or sealed. |
| [`oldman.db`](oldman.db.md) | 23 | Public database models and lazy sessions; deployments use migrations. |
| [`oldman.db.sqlalchemy`](oldman.db.sqlalchemy.md) | 6 | What oldman adds to SQLAlchemy models: a Redis cache for rows and query results that follows the ORM's writes. |
| [`oldman.i18n`](oldman.i18n.md) | 36 | Runtime-independent internationalization API. |
| [`oldman.logging`](oldman.logging.md) | 19 | Stable public logging API for Oldman applications. |
| [`oldman.mail`](oldman.mail.md) | 18 | Outgoing mail: django.core.mail's shape, async, on the stdlib email package and aiosmtplib. |
| [`oldman.mail.backends`](oldman.mail.backends.md) | 6 | Built-in outgoing mail backends. |
| [`oldman.mcp`](oldman.mcp.md) | 7 | Offer the installed Apps' tools, resources and prompts to agents over the Model Context Protocol. |
| [`oldman.ops`](oldman.ops.md) | 10 | Building blocks for server maintenance and deployment tools. |
| [`oldman.processes`](oldman.processes.md) | 12 | Process execution primitives with explicit lifecycle ownership. |
| [`oldman.providers.nats`](oldman.providers.nats.md) | 6 | Live messages between running services over NATS: publish, subscribe, queue groups, request and reply. |
| [`oldman.providers.redis`](oldman.providers.redis.md) | 8 | Redis connections by alias, every key in the project's own namespace; native commands, locks and publish/subscribe. |
| [`oldman.runtime`](oldman.runtime.md) | 16 | Lazy public exports for service discovery, bootstrap, and runtimes. |
| [`oldman.security`](oldman.security.md) | 6 | Framework-independent security primitives. |
| [`oldman.security.rate_limiter`](oldman.security.rate_limiter.md) | 2 | Framework-independent rate-limiting policies. |
| [`oldman.serializers`](oldman.serializers.md) | 9 | Turn values into bytes and back for caches and messages: JSON, MessagePack, pickle and typed `MsgspecModel` structs. |
| [`oldman.storage`](oldman.storage.md) | 27 | Public async storage API. |
| [`oldman.storage.backends`](oldman.storage.backends.md) | 2 | The file-system and in-memory storages that `oldman.storage` offers; import them from there. |
| [`oldman.tasks`](oldman.tasks.md) | 8 | Background work inside one service: one-time and periodic coroutines, and pools of long-lived worker processes. |
| [`oldman.tasks.distributed`](oldman.tasks.distributed.md) | 2 | Native task declaration and scheduling objects for the configured process. |
| [`oldman.testing`](oldman.testing.md) | 55 | Local verification tools for real browsers, process trees, and PNG evidence. |
| [`oldman.utils`](oldman.utils.md) | 14 | Small helpers: encryption, sealed URL tokens, random tokens, naive UTC time, import by dotted path. |
| [`oldman.web`](oldman.web.md) | 32 | What oldman adds to the server for applications: class views, route registration, the action protocol, templates. |
| [`oldman.web.api`](oldman.web.api.md) | 24 | Public browser response protocol. |
| [`oldman.web.auth`](oldman.web.auth.md) | 68 | Public Web authentication adapters. |
| [`oldman.web.authentication`](oldman.web.authentication.md) | 41 | Request authentication: who is calling, and how they proved it. |
| [`oldman.web.components`](oldman.web.components.md) | 4 | Server-rendered modals; the packages below hold forms, tables, charts and remote selects. |
| [`oldman.web.components.charts`](oldman.web.components.charts.md) | 11 | Backend Chart component entry point. |
| [`oldman.web.components.forms`](oldman.web.components.forms.md) | 139 | Backend Form component package entry point. |
| [`oldman.web.components.selects`](oldman.web.components.selects.md) | 13 | Backend Oldman Select/Autocomplete component entry point. |
| [`oldman.web.components.tables`](oldman.web.components.tables.md) | 27 | Backend Oldman Table component entry point. |
| [`oldman.web.i18n`](oldman.web.i18n.md) | 24 | Web internationalization service. |
| [`oldman.web.messages`](oldman.web.messages.md) | 17 | Public browser user-message APIs. |
| [`oldman.web.messages.notifications`](oldman.web.messages.notifications.md) | 20 | Public strong types for persistent and realtime user notifications. |
| [`oldman.web.middlewares`](oldman.web.middlewares.md) | 4 | Web middleware entry points. |
| [`oldman.web.security`](oldman.web.security.md) | 13 | Web-facing fingerprint security helpers. |
| [`oldman.web.security.csrf`](oldman.web.security.csrf.md) | 7 | CSRF protection: the token a page carries, the check on requests that write, and how to exempt a route. |
| [`oldman.web.security.rate_limiter`](oldman.web.security.rate_limiter.md) | 7 | HTTP path and browser-fingerprint rate-limiting policies. |
| [`oldman.web.session`](oldman.web.session.md) | 5 | Public Web session extension and typed request accessor. |
| [`oldman.web.sse`](oldman.web.sse.md) | 18 | Server-Sent Events support. |
| [`oldman.web.staticfiles`](oldman.web.staticfiles.md) | 19 | Static asset bundle registry. |
| [`oldman.web.template`](oldman.web.template.md) | 16 | Template integration. |
| [`oldman.web.websocket`](oldman.web.websocket.md) | 2 | WebSocket routing and connection protocol. |
