"""Oldman Web application runtime on oldman-server."""

from __future__ import annotations

import multiprocessing
from functools import partial
from multiprocessing.util import Finalize
from pathlib import Path
from typing import Any, ClassVar, cast

from oldman_server import OldmanServer, Request
from oldman_server.config import Config
from oldman_server.mixins.listeners import ListenerEvent
from oldman_server.native.listen import address as worker_listen_address
from oldman_server.worker.loader import AppLoader
from oldman_server.worker.manager import WorkerManager
from oldman_server.worker.process import WorkerProcess

import oldman.conf as conf
import oldman.web.messages as messages
from oldman.auth.backends import resolve_login_backends
from oldman.auth.password_validation import resolve_password_validators
from oldman.conf.constants import _find_project_root
from oldman.conf.schemas import CORSConfig
from oldman.i18n.catalogs import translation_roots
from oldman.logging import ChildLoggingContext, logger
from oldman.runtime.base import BaseApplication
from oldman.runtime.bootstrap import (
    ServiceBootstrapContext,
    bootstrap_service,
)
from oldman.runtime.discovery import get_service_definition, load_service_class
from oldman.storage import storages
from oldman.tasks.simple import BackgroundTaskManager
from oldman.web.authentication import install_authentication, resolve_authenticators
from oldman.web.context import _use_request_context
from oldman.web.errors import ErrorPageHandler
from oldman.web.routing import _register_pending_routes
from oldman.web.session import SessionData, session
from oldman.web.sse import sse
from oldman.web.template import app_template_environment
from oldman.web.template_globals import template_globals


def prepare_process_context() -> None:
    """Let the server establish its multiprocessing method before logging starts."""
    if OldmanServer.START_METHOD_SET:
        return

    expected = OldmanServer._get_startup_method()
    actual = multiprocessing.get_start_method(allow_none=True)
    if actual is None:
        # The server must create the global context before application initialization
        # can construct any other multiprocessing primitives.
        OldmanServer._set_startup_method()
        return
    if actual != expected:
        raise RuntimeError(f"oldman-server requires multiprocessing start method {expected!r}, but {actual!r} is already active")


def _translation_catalog_roots(application: WebApplication) -> tuple[Path, ...]:
    """This service's translation roots: the project's, then those of the Apps it installs."""
    return translation_roots(Path(conf.PROJECT_BASE_PATH), application.bootstrap_context.apps.packages)


class WebApplication(BaseApplication):
    """Base application for Oldman services served by the server."""

    name = "web"
    SESSION_MODEL: ClassVar[type[SessionData]] = SessionData

    def __init__(
        self,
        app_name: str | None = None,
        pid_file_path: str | None = None,
        log_file_path: str | None = None,
        config: ServiceBootstrapContext | None = None,
    ) -> None:
        """Initialize the server primary as the sole rotation coordinator owner."""
        prepare_process_context()
        super().__init__(
            app_name,
            pid_file_path,
            log_file_path,
            config,
        )
        self.task_manager = BackgroundTaskManager()
        self._app: OldmanServer | None = None

    @property
    def runtime_app(self) -> OldmanServer | None:
        """Return the initialized Web application without requiring a server import."""
        return self._app

    def get_runtime_config(self) -> dict[str, Any] | None:
        """Return low-level server configuration overrides."""
        return None

    def init(self) -> None:
        """Create and configure the OldmanServer application owned by this service."""
        settings = self.bootstrap_context.settings
        self._app = OldmanServer(
            self.app_name,
            error_handler=ErrorPageHandler(),
            strict_slashes=True,
            configure_logging=False,
        )
        if settings.i18n.use_i18n_path:
            from oldman.web.i18n.paths import rewrite_language_prefix

            # The language prefix comes off before routing.
            self._app.rewrite_path(rewrite_language_prefix)
        self._app.ctx.app_registry = self.bootstrap_context.apps
        # Handlers spawn fire-and-forget work here; the worker cancels it in before_server_stop.
        self._app.ctx.tasks = self.task_manager
        # The one template environment: messages, the session, CSRF and the views below register on it.
        app_template_environment(self._app)
        # The primary runs init() too, so its reloader also restarts the workers when a template changes.
        self._app.state.reload_dirs.add(Path(settings.web.template.dir))

        server_settings = {
            "RESPONSE_TIMEOUT": settings.web.response_timeout,
            "REQUEST_TIMEOUT": settings.web.request_timeout,
            "KEEP_ALIVE_TIMEOUT": settings.web.keep_alive_timeout,
            "REAL_IP_HEADER": settings.web.real_ip_header,
            "PROXIES_COUNT": settings.web.proxies_count,
            "FORWARDED_SECRET": settings.web.forwarded_secret,
            "TRUSTED_PROXIES": settings.web.trusted_proxies or None,
            "UNIX_SOCKET_MODE": settings.web.unix_socket_mode,
            "NATIVE_SERVER": settings.web.native.server,
            "NATIVE_SHARDS": settings.web.native.shards,
            "NATIVE_WORKER_CPUS": settings.web.native.worker_cpus,
            "NATIVE_WORKER_LISTEN": settings.web.native.worker_listen,
            "FALLBACK_ERROR_FORMAT": settings.web.fallback_error_format,
            "WEBSOCKET_MAX_SIZE": settings.web.websocket_max_size,
            "WEBSOCKET_PING_INTERVAL": settings.web.websocket_ping_interval,
            "WEBSOCKET_PING_TIMEOUT": settings.web.websocket_ping_timeout,
            **_cors_settings(settings.web.cors),
            "WORKER_HEALTH_TIMEOUT": settings.web.worker_health_timeout,
            "NO_COLOR": True,
        }
        # An unset web setting leaves the server's own value: its default, or an OLDMAN_SERVER_* environment variable.
        # 每个 None 都等于服务器的默认值，不传不改变什么，只是不盖掉环境变量（例如测试集用 OLDMAN_SERVER_NATIVE_SERVER=false 换成 asyncio 服务器）。
        self._app.update_config({key: value for key, value in server_settings.items() if value is not None})
        runtime_config = self.get_runtime_config()
        if runtime_config:
            self._app.update_config(runtime_config)
        _read_forwarded_for_from_trusted_proxies(self._app.config, settings.web.listen_unix)
        # The server must not pre-color records that may also reach plain file sinks.
        self._app.update_config({"NO_COLOR": True})

        if settings.i18n.use_i18n:
            from oldman.web.i18n.translation import install_request_language

            install_request_language(self._app)
        if settings.web.messages.enabled:
            messages.init_app(self._app)
        if settings.web.session.enabled:
            session.init_app(
                self._app,
                session_model=self.SESSION_MODEL,
            )
        # Behind the Session middleware, whose user is the request's until somebody asks the other
        # methods; without a method listed nothing is installed.
        install_authentication(
            self._app,
            resolve_authenticators(settings.web.auth.authenticators, session_enabled=settings.web.session.enabled),
            session_enabled=settings.web.session.enabled,
        )
        # Sign-in resolves these on demand; building them now reports a misnamed backend at
        # startup instead of at the first login.
        resolve_login_backends(tuple(settings.web.auth.login_backends))
        storages.init_app(self._app)
        # SSE route decorators are loaded with application views, so bind their
        # process-local extension before importing registered application modules.
        sse.init_app(self._app)

        self.bootstrap_context.apps.load_models()
        if "oldman.auth" in self.bootstrap_context.apps.packages:
            # Built now for the same reason as the login backends, but after the models: a project's rule may import them.
            resolve_password_validators()
        # Modules imported before this application existed — App commands, the service
        # module's own imports — registered through router as well; their routes join
        # here, where the views' routes would, ahead of the views themselves.
        _register_pending_routes(self._app)
        # Views check permissions by the declared objects; the whole catalog exists before them.
        self.bootstrap_context.apps.load_permissions()
        self.bootstrap_context.apps.load_views()
        if settings.nats_bus.enabled and settings.nats_bus.consume:
            self.bootstrap_context.apps.load_events()

        if settings.web.static.url and settings.web.static.root:
            self._app.static(settings.web.static.url, settings.web.static.root, name="static")

        self._app.register_listener(
            self._services_before_server_start if settings.taskiq.enabled or settings.nats_bus.enabled else self.before_server_start,
            "before_server_start",
        )
        self._app.register_listener(
            self._services_after_server_start if settings.nats_bus.enabled else self.after_server_start,
            "after_server_start",
        )
        # Always the wrapper: it also waits for the model cache's invalidations before Redis closes.
        self._app.register_listener(self._services_after_server_stop, "after_server_stop")
        self._app.register_listener(
            self._services_before_server_stop if settings.nats_bus.enabled else self.before_server_stop,
            "before_server_stop",
        )
        self._app.register_listener(
            self.main_process_ready,
            ListenerEvent.MAIN_PROCESS_READY,
        )
        logger.info("Registered routes:")
        for _key, route in self._app.router.routes_all.items():
            logger.info(
                "[%s] url is: %s method is: %s",
                route.name,
                route.uri,
                route.methods,
            )
        self._setup_system_signals()

    async def main_process_ready(self, app: OldmanServer) -> None:
        """Run after the server primary process is ready."""
        return None

    async def before_server_start(self, app: OldmanServer) -> None:
        """Initialize request-time Web services inside each server worker."""
        app.ctx.is_running = True
        settings = self.bootstrap_context.settings
        if settings.i18n.use_i18n:
            from oldman.web.i18n.translation import (
                build_i18n_url_with_request,
                translation,
            )

            translation.initialize(
                app,
                settings.i18n,
                catalog_roots=_translation_catalog_roots(self),
                public_domain=settings.web.domain,
                static_url=settings.web.static.url,
            )

            if settings.i18n.use_i18n_path:
                template_globals(app_template_environment(app))["url_for"] = build_i18n_url_with_request

    async def after_server_start(self, app: OldmanServer) -> None:
        """Run after one server worker starts."""
        return None

    async def _services_before_server_start(self, app: OldmanServer) -> None:
        """Prepare sending in the actual worker.

        失败时不在这里收拾：服务器的监听器成对执行，before_server_start 失败照样执行 after_server_stop，
        框架的关闭在那里做一次。
        """
        self._check_nats_consuming()
        await self._start_nats()
        await self._start_taskiq()
        await self.before_server_start(app)

    async def _services_after_server_start(self, app: OldmanServer) -> None:
        """Start Core handlers only after the user has initialized their dependencies."""
        await self.after_server_start(app)
        await self._start_nats_consuming()

    async def _services_before_server_stop(self, app: OldmanServer) -> None:
        """End handlers before user cleanup.

        这里失败时服务器照样执行 after_server_stop，框架的关闭在那里做。
        """
        await self._stop_nats_consuming()
        await self.before_server_stop(app)

    async def _services_after_server_stop(self, app: OldmanServer) -> None:
        """Run after_server_stop while taskiq and NATS are still open, then the framework's cleanup.

        Registered with every configuration; without taskiq or NATS, closing the publishers does nothing.
        """
        failure: BaseException | None = None
        try:
            await self.after_server_stop(app)
        except BaseException as error:
            failure = error
            raise
        finally:
            await self._close_services(failure)

    async def before_server_stop(self, app: OldmanServer) -> None:
        """Cancel worker-owned background tasks before resources are closed."""
        app.ctx.is_running = False
        await self.task_manager.stop_all()

    async def after_server_stop(self, app: OldmanServer) -> None:
        """Hook after the server stopped, while taskiq and NATS are still open.

        The framework closes them, the memory cache, Redis and the database engine after it, so an
        override need not call super().
        """
        return None

    def create_app(self) -> OldmanServer:
        """Initialize and return this service's server application."""
        self.init()
        if self._app is None:
            raise RuntimeError("Failed to create app")
        if self._app.request_class is not Request:  # the project's init() may have set one of its own
            _use_request_context(self._app)
        self._app.name = self.app_name
        return self._app

    def prepare_server(self, app: OldmanServer) -> None:
        """Configure the server's listener from the `web` settings.

        `single_process` 是**推导**出来的而不是写死的：写死 True 的话，配了多 worker 或 auto_reload
        的服务会被服务器在 `prepare()` 里直接拒绝（RuntimeError）。要注意它到这里也只参与那条校验——
        真正据此选 `serve_single` 的是 `app.run()`，而这里走的是 `OldmanServer.serve()`，进程模型始终由
        WorkerManager 决定。想要别的接法就覆盖这个方法，仍然可以调 `super().prepare_server(app)`。
        """
        web = conf.settings.web
        app.prepare(
            host=web.listen_host,
            port=web.listen_port,
            # A unix socket replaces the TCP listener when it is set.
            unix=web.listen_unix,
            debug=conf.settings.core.debug,
            auto_reload=web.auto_reload,
            workers=web.workers,
            access_log=web.access_log,
            single_process=web.workers <= 1 and not web.auto_reload,
        )

    def run(self, *args: Any, **kwargs: Any) -> None:
        """Create the primary app and enter the server's lifecycle."""
        del args, kwargs
        try:
            primary = self.create_app()
            factory = partial(
                _create_app_factory,
                self.bootstrap_context.service_module,
                self.bootstrap_context.config_file,
                self.app_name,
                self.logging_runtime.child_context,
            )
            loader = AppLoader(factory=factory)
            self.prepare_server(primary)

            settings = self.bootstrap_context.settings
            logger.info("Starting %s service", self.app_name)
            logger.info("Listening on %s", primary.serve_location)
            logger.info("Data directory: %s", settings.core.data_dir)
            logger.info("Logs directory: %s", settings.logging.dir)
            _warn_about_untrusted_proxy_headers(primary)
            if settings.web.worker_startup_timeout is not None:
                # In units of 0.1 s, and two of them: the manager's limit is for the start of the service,
                # the process's for the replacement in a restart without downtime.
                limit = round(settings.web.worker_startup_timeout * 10)
                WorkerManager.THRESHOLD = limit  # pyright: ignore[reportAttributeAccessIssue]
                WorkerProcess.THRESHOLD = limit  # pyright: ignore[reportAttributeAccessIssue]
            OldmanServer.serve(primary=primary, app_loader=loader)
        except Exception:
            # With the traceback: the CLI only prints the message, and a startup error's repr says
            # little about where it came from.
            logger.exception("Error while running the server")
            raise
        finally:
            # OldmanServer.serve returns only after its WorkerManager joined workers.
            self._close_logging()


def _read_forwarded_for_from_trusted_proxies(config: Config, listen_unix: str | None) -> None:
    """Without a proxy header setting, take the client address from the X-Forwarded-For a trusted proxy sends.

    列出可信代理就说明服务在代理后面，再要求写明读哪个头，漏写时所有访客会共用代理的地址。监听 unix socket 时连上来的只有本机的代理，
    而且这种连接没有地址可以退回去用，所以没列可信代理时信任 unix 连接。

    取最右一段（``PROXIES_COUNT = 1``）：它是代理自己加上的，左边的内容由客户端控制。不退回 X-Real-IP：代理没设这个头时，
    客户端写的会原样透传。``REAL_IP_HEADER``、``PROXIES_COUNT``、``FORWARDED_SECRET`` 写了任何一项就不动（``PROXIES_COUNT = 0`` 即不读）。
    看的是服务器最终的配置，``OLDMAN_SERVER_*`` 环境变量和 ``get_runtime_config()`` 给的值也算。
    """
    if config.REAL_IP_HEADER or config.PROXIES_COUNT is not None or config.FORWARDED_SECRET:
        return
    worker_listen = config.NATIVE_WORKER_LISTEN
    if config.TRUSTED_PROXIES is None and (listen_unix or (worker_listen and worker_listen_address(worker_listen, 0)[0] == "unix")):
        config.TRUSTED_PROXIES = ["unix"]
    if config.TRUSTED_PROXIES:
        config.PROXIES_COUNT = 1


def _warn_about_untrusted_proxy_headers(app: OldmanServer) -> None:
    """Warn when a proxy header gives the client address while no proxy is listed as trusted.

    这时能直接连上服务端口的人都能用这个头冒充任意地址，而登录、找回密码、MCP 的限流和 IP 白名单都按这个地址算。
    项目 YAML 里常有 settings sync 早先写进去的 ``real_ip_header: X-Real-IP``，默认值改了也碰不到它。读的是服务器最终的配置，
    ``OLDMAN_SERVER_*`` 环境变量给的值也算；``forwarded_secret`` 自带密钥，不在此列。
    """
    config = app.config
    if (config.REAL_IP_HEADER or config.PROXIES_COUNT) and not config.TRUSTED_PROXIES:
        logger.warning(
            "web.real_ip_header or web.proxies_count gives the client address but web.trusted_proxies is empty: "
            "anyone who reaches this port directly can claim any address. List the proxies in web.trusted_proxies"
        )


def _cors_settings(config: CORSConfig) -> dict[str, Any]:
    """The server's CORS settings for ``web.cors``: one to one, and off (no origins) while ``origins`` is empty."""
    return {
        "CORS_ORIGINS": config.origins or None,
        "CORS_ALLOW_CREDENTIALS": config.allow_credentials,
        "CORS_ALLOW_METHODS": config.allow_methods,
        "CORS_ALLOW_HEADERS": config.allow_headers,
        "CORS_EXPOSE_HEADERS": config.expose_headers or None,
        "CORS_MAX_AGE": config.max_age,
    }


def _create_app_factory(
    service_module: str,
    config_file: str | Path,
    app_name: str,
    child_context: ChildLoggingContext,
) -> OldmanServer:
    """Bootstrap one spawned worker before importing its service module."""
    worker_runtime = child_context.install()
    try:
        bootstrap_context = bootstrap_service(
            service_module,
            config_file=config_file,
        )
        definition = get_service_definition(
            service_module,
            _find_project_root(),
        )
        cls = cast(type[WebApplication], load_service_class(definition))
        instance = cls(app_name, config=bootstrap_context)
        app = instance.create_app()
        # The server writes its final worker record after after_server_stop, so the
        # process finalizer owns the writer shutdown.
        Finalize(None, worker_runtime.close, exitpriority=100)
        return app
    except BaseException:
        worker_runtime.close()
        raise


__all__ = ["WebApplication"]
