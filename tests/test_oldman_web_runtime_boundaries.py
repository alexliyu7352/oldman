"""Direct server integration and Web logging lifecycle contracts."""

# ruff: noqa: E402 -- project settings must exist before importing runtime consumers.

from __future__ import annotations

import asyncio
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock, Mock, patch

from oldman_server import Request
from oldman_server.compat import Header
from oldman_server.helpers import Default
from oldman_server.response import text
from oldman_server.router import Router
from oldman_server.signals import RESERVED_NAMESPACES
from oldman_server.worker.manager import WorkerManager
from oldman_server.worker.process import WorkerProcess
from pydantic import ValidationError

import oldman.conf as conf
from oldman.auth import AuthSettings
from oldman.conf.schemas import DefaultSettings, WebConfig

# Web consumers intentionally require project settings before import. Preserve an
# existing project instance, but provide the same bootstrap order in isolated tests.
from oldman.logging import LOGGING_CONFIG_DEFAULTS
from oldman.runtime import ServiceBootstrapContext
from oldman.runtime.web import (
    OldmanServer,
    WebApplication,
    _create_app_factory,
    prepare_process_context,
)
from oldman.web.context import Request as ContextRequest
from oldman.web.context import RequestContext
from oldman.web.errors import ErrorPageHandler
from oldman.web.i18n.paths import rewrite_language_prefix
from oldman.web.session import Session, SessionData

ROOT = Path(__file__).resolve().parents[1]


class ConcreteWebApplication(WebApplication):
    """Minimal concrete service used to exercise the server lifecycle."""

    def prepare_server(self, app: OldmanServer) -> None:
        """Prepare one in-memory server description without opening a socket."""
        app.prepare(host="127.0.0.1", port=0, workers=1)


class RuntimeSessionData(SessionData, kw_only=True):
    """Concrete runtime model used to verify application-level selection."""

    account_name: str = ""


class SessionWebApplication(ConcreteWebApplication):
    """Web service selecting one application-owned typed Session model."""

    SESSION_MODEL: ClassVar[type[SessionData]] = RuntimeSessionData


class OldmanWebRuntimeBoundariesTest(unittest.TestCase):
    """Verify the main process, worker factory and formatter ownership boundaries."""

    def setUp(self) -> None:
        """Install isolated settings and a process-local logging runtime mock."""
        self.settings = DefaultSettings()
        self.settings_patch = patch.dict(conf.__dict__, {"settings": self.settings})
        self.settings_patch.start()
        self.app_registry = Mock(packages=())
        self.bootstrap_context = ServiceBootstrapContext(
            service_module="web",
            config_file=Path("data/web_settings.yaml"),
            settings=self.settings,
            apps=cast(Any, self.app_registry),
        )
        self.bootstrap_context_patch = patch(
            "oldman.runtime.base._get_bootstrap_context",
            return_value=self.bootstrap_context,
        )
        self.bootstrap_context_patch.start()
        self.logging_runtime = Mock(
            log_config={
                "version": 1,
                "handlers": {
                    "console": {"class": "logging.StreamHandler"},
                    "file": {
                        "class": "oldman.logging.handlers.AtomicAppendFileHandler",
                        "filename": "/tmp/web.log",
                    },
                },
            },
            closed=False,
            installed_from_context=False,
            process_id=os.getpid(),
        )
        self.logging_runtime.child_context = Mock()
        self.runtime_context_patch = patch("oldman.runtime.web.prepare_process_context")
        self.prepare_runtime_context = self.runtime_context_patch.start()
        self.initialize_patch = patch(
            "oldman.runtime.base.init_logging",
            return_value=self.logging_runtime,
        )
        self.initialize = self.initialize_patch.start()
        self.active_runtime_patch = patch("oldman.runtime.base.get_active_runtime", return_value=None)
        self.active_runtime_patch.start()
        self.sse_extension = Mock()
        self.sse_runtime_patch = patch("oldman.runtime.web.sse", self.sse_extension)
        self.sse_runtime_patch.start()
        self.storage_registry = Mock()
        self.storage_runtime_patch = patch(
            "oldman.runtime.web.storages",
            self.storage_registry,
        )
        self.storage_runtime_patch.start()

    def tearDown(self) -> None:
        """Restore logging construction and process-wide settings."""
        self.storage_runtime_patch.stop()
        self.sse_runtime_patch.stop()
        self.active_runtime_patch.stop()
        self.initialize_patch.stop()
        self.runtime_context_patch.stop()
        self.bootstrap_context_patch.stop()
        self.settings_patch.stop()

    def test_web_main_process_initializes_the_coordinator_owner(self) -> None:
        """The server primary initializes logging after fixing the process context."""
        events: list[str] = []
        self.prepare_runtime_context.side_effect = lambda: events.append("runtime-context")
        self.initialize.side_effect = lambda *args, **kwargs: (events.append("logging"), self.logging_runtime)[1]
        application = ConcreteWebApplication("web-main-role")

        self.assertEqual(["runtime-context", "logging"], events)
        self.assertNotIn("mode", self.initialize.call_args.kwargs)
        self.assertNotIn("role", self.initialize.call_args.kwargs)
        self.assertIs(self.logging_runtime, application.logging_runtime)

    def test_server_constructor_does_not_reapply_dict_config(self) -> None:
        """The server must retain handlers already owned and tracked by LoggingRuntime."""
        application = ConcreteWebApplication("server-config-owner")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app) as server_type,
        ):
            application.init()

        self.assertFalse(server_type.call_args.kwargs["configure_logging"])
        self.assertIsInstance(
            server_type.call_args.kwargs["error_handler"],
            ErrorPageHandler,
        )
        self.assertNotIn("log_config", server_type.call_args.kwargs)

    def test_process_service_exposes_the_server_it_created(self) -> None:
        """runtime_app is the very application requests see, ctx included."""
        application = ConcreteWebApplication("process-service")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with patch("oldman.runtime.web.OldmanServer", return_value=web_app):
            application.init()

        self.assertIs(application, ConcreteWebApplication.current())
        running = WebApplication.current()
        assert running is not None
        server = running.runtime_app
        assert server is not None
        self.assertIs(web_app, server)
        self.assertIs(application.task_manager, server.ctx.tasks)

    def test_routes_recorded_before_the_server_land_ahead_of_the_views(self) -> None:
        """Modules imported before the application exists register through router too."""
        from oldman.web import routing
        from oldman.web.routing import router

        events: list[str] = []
        # The service exists but has no application yet, as on the command line before init().
        application = ConcreteWebApplication("pending-routes")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        web_app.get.side_effect = lambda *args, **kwargs: lambda handler: (events.append("recorded-route"), handler)[1]
        self.app_registry.load_views.side_effect = lambda: events.append("views")

        async def early(request: Any) -> None:
            return None

        with patch.object(routing, "_pending_registrations", []):
            router.get("/early", name="early")(early)
            self.assertEqual([], events)
            with patch("oldman.runtime.web.OldmanServer", return_value=web_app):
                application.init()

        self.assertEqual(["recorded-route", "views"], events)

    def test_a_misnamed_login_backend_stops_startup(self) -> None:
        """Found at startup, not at the first sign-in."""
        self.settings.web.auth.login_backends = ["ldap"]
        application = ConcreteWebApplication("bad-login-backend")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with patch("oldman.runtime.web.OldmanServer", return_value=web_app), self.assertRaisesRegex(ValueError, "web.auth.login_backends"):
            application.init()

    def test_a_misnamed_password_rule_stops_startup_where_auth_is_installed(self) -> None:
        """Found at startup, not by the first visitor who changes a password; the models a rule may import are loaded by then."""
        settings = AuthSettings.model_validate({"password_validators": [{"validator": "no.such.module.Rule"}]})
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch("oldman.auth.password_validation._auth_settings", return_value=settings),
        ):
            ConcreteWebApplication("no-auth-app").init()
            self.app_registry.load_models.reset_mock()
            self.app_registry.packages = ("oldman.auth",)
            with self.assertRaisesRegex(ValueError, "auth.password_validators: 'no.such.module.Rule'"):
                ConcreteWebApplication("bad-password-rule").init()
        self.app_registry.load_models.assert_called_once_with()

    def test_server_fallback_error_format_comes_from_web_settings(self) -> None:
        """Allow each Web service to select the server's fallback response negotiation."""
        self.settings.web.fallback_error_format = "html"
        application = ConcreteWebApplication("server-error-format")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with patch("oldman.runtime.web.OldmanServer", return_value=web_app):
            application.init()

        initial_config = web_app.update_config.call_args_list[0].args[0]
        self.assertEqual("html", initial_config["FALLBACK_ERROR_FORMAT"])

    def test_session_runtime_is_disabled_by_default(self) -> None:
        """A Web service without Session enabled installs no Session middleware."""
        application = SessionWebApplication("session-disabled")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch("oldman.runtime.web.session.init_app") as install_session,
        ):
            application.init()

        install_session.assert_not_called()

    def test_messages_runtime_is_disabled_by_default(self) -> None:
        """A Web service without Messages enabled installs no flash middleware."""
        application = ConcreteWebApplication("messages-disabled")
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch("oldman.runtime.web.messages.init_app") as install_messages,
        ):
            application.init()

        install_messages.assert_not_called()

    def test_messages_initialize_before_session_when_both_are_enabled(self) -> None:
        """Registration order lets flash observe Session's final response."""
        self.settings.web.messages.enabled = True
        self.settings.web.session.enabled = True
        application = ConcreteWebApplication("messages-session-order")
        web_app = Mock(request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        events: list[str] = []

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch(
                "oldman.runtime.web.messages.init_app",
                side_effect=lambda app: events.append("messages"),
            ) as install_messages,
            patch(
                "oldman.runtime.web.session.init_app",
                side_effect=lambda app, **kwargs: events.append("session"),
            ) as install_session,
        ):
            application.init()

        self.assertEqual(["messages", "session"], events)
        install_messages.assert_called_once_with(web_app)
        install_session.assert_called_once_with(
            web_app,
            session_model=application.SESSION_MODEL,
        )

    def test_session_runtime_delegates_enabled_installation_and_model_selection(self) -> None:
        """A real server app delegates installation and retains the selected model."""
        self.settings.web.session.enabled = True
        self.settings.web.session.redis_alias = "RUNTIME_SESSION"
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        application = SessionWebApplication("session-enabled")
        manager = Session()

        with (
            patch("oldman.runtime.web.session", manager),
            patch.object(application, "_setup_system_signals"),
        ):
            web_app = application.create_app()

        try:
            self.assertIs(manager, web_app.ctx.session)
            self.assertIsNotNone(manager.interface)
            assert manager.interface is not None
            self.assertEqual("RUNTIME_SESSION", manager.interface.redis_alias)
            self.assertIs(RuntimeSessionData, manager.interface.session_model)
            # The user is worked out from the session when somebody reads it.
            self.assertEqual(
                ["add_session_to_request"],
                [cast(Any, getattr(middleware, "func", middleware)).__name__ for middleware in web_app.request_middleware],
            )
            self.assertEqual(1, len(web_app.response_middleware))
            # A session is read on demand, so the request class is ours. It adds a context and nothing else: overriding
            # any other member of the server's Request would take the native host off its fast path.
            self.assertEqual({"make_context"}, {name for name in vars(web_app.request_class) if not name.startswith("__")})
            self.assertEqual((Request,), web_app.request_class.__bases__)
        finally:
            OldmanServer.unregister_app(web_app)

    def create_with_request_class(self, request_class: type[Request]) -> OldmanServer:
        """Create an application whose service sets this request class in its init()."""

        class OwnRequestApplication(ConcreteWebApplication):
            def init(self) -> None:
                super().init()
                assert self._app is not None
                self._app.request_class = request_class

        application = OwnRequestApplication(f"own-request-class-{request_class.__name__}")
        with patch.object(application, "_setup_system_signals"):
            try:
                return application.create_app()
            finally:
                assert application.runtime_app is not None
                self.addCleanup(OldmanServer.unregister_app, application.runtime_app)

    def test_a_request_class_set_in_init_keeps_what_the_framework_puts_on_requests(self) -> None:
        class Shouting(Request):
            @property
            def loud_path(self) -> str:
                return self.path.upper()

        web_app = self.create_with_request_class(Shouting)
        request = web_app.request_class(b"/read", Header({}), "1.1", "GET", cast(Any, None), web_app)
        self.assertEqual(("/READ", RequestContext), (cast(Any, request).loud_path, type(request.ctx)))
        # The server's log names the class when it costs the fast path: it has to be the project's name.
        self.assertEqual(repr(Shouting), repr(web_app.request_class))

    def test_a_request_class_with_a_context_of_its_own_stops_the_start(self) -> None:
        """The language, the session and the user live on request.ctx: on an object of the project's own nobody would find them."""

        class OfTheServer(Request):
            @staticmethod
            def make_context() -> Any:
                return SimpleNamespace()

        class OfOldman(ContextRequest):
            def make_context(self) -> Any:
                return SimpleNamespace()

        for request_class in (OfTheServer, OfOldman):
            with self.subTest(request_class.__name__), self.assertRaisesRegex(TypeError, rf"{request_class.__name__} overrides make_context\(\)"):
                self.create_with_request_class(request_class)

    def test_language_paths_need_no_request_class_of_their_own(self) -> None:
        """With i18n paths on, a path rewriter removes the language prefix."""
        self.settings.i18n.use_i18n_path = True
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        application = ConcreteWebApplication("i18n-paths")

        with patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            self.assertIs(Request, web_app.request_class)
            self.assertEqual([rewrite_language_prefix], web_app.path_rewriters)
        finally:
            OldmanServer.unregister_app(web_app)

    def test_sse_extension_binds_before_app_views_are_loaded(self) -> None:
        """View decorators must see the process-local extension after it is bound."""
        application = ConcreteWebApplication("sse-runtime-order")
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        events: list[str] = []
        self.sse_extension.init_app.side_effect = lambda app: events.append("sse")

        self.app_registry.load_views.side_effect = lambda: events.append("apps")
        with patch("oldman.runtime.web.OldmanServer", return_value=web_app):
            application.init()

        self.assertEqual(["sse", "apps"], events)
        self.sse_extension.init_app.assert_called_once_with(web_app)

    def test_web_runtime_loads_models_then_extensions_then_views(self) -> None:
        """Views see complete models and every decorator-backed Web extension."""
        events: list[str] = []
        apps = Mock(packages=())
        apps.load_models.side_effect = lambda: events.append("models")
        apps.load_views.side_effect = lambda: events.append("views")
        context = ServiceBootstrapContext(
            service_module="web",
            config_file=Path("data/web_settings.yaml"),
            settings=self.settings,
            apps=apps,
        )
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        self.storage_registry.init_app.side_effect = lambda app: events.append("storage")
        self.sse_extension.init_app.side_effect = lambda app: events.append("sse")

        with (
            patch(
                "oldman.runtime.base._get_bootstrap_context",
                return_value=context,
            ),
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
        ):
            application = ConcreteWebApplication("stage-order")
            application.init()

        self.assertEqual(["storage", "sse", "models", "views"], events)

    def test_i18n_roots_are_the_project_the_installed_apps_then_the_framework(self) -> None:
        """An App's catalog counts only where the App is installed; the framework's own catalog is always the last."""
        from oldman.runtime.web import _translation_catalog_roots

        apps = Mock(packages=("reports_app",))
        context = ServiceBootstrapContext(
            service_module="web",
            config_file=Path("data/web_settings.yaml"),
            settings=self.settings,
            apps=apps,
        )
        with (
            patch(
                "oldman.runtime.base._get_bootstrap_context",
                return_value=context,
            ),
            patch(
                "oldman.i18n.catalogs.package_locale_root",
                side_effect=lambda package: Path(f"/packages/{package}/locales"),
            ) as package_locale_root,
        ):
            application = ConcreteWebApplication("catalog-roots")
            roots = _translation_catalog_roots(application)

        self.assertEqual(
            (
                Path(conf.PROJECT_BASE_PATH) / "locales",
                Path("/packages/reports_app/locales"),
                Path("/packages/oldman/locales"),
            ),
            roots,
        )
        self.assertEqual(["reports_app", "oldman"], [call.args[0] for call in package_locale_root.call_args_list])

    def test_runtime_initializes_web_extensions_before_app_views(self) -> None:
        """Every decorator-backed runtime exists before registered apps import."""
        events: list[str] = []

        class MediaSettingsWithoutRoot:
            storage = "default"
            url = "/media/"

            @property
            def root(self) -> str:
                raise AssertionError("Web runtime must not read media.root")

        self.settings.web.messages.enabled = True
        self.settings.web.session.enabled = True
        self.settings.web.static.url = ""
        self.settings.web.media = cast(Any, MediaSettingsWithoutRoot())
        application = ConcreteWebApplication("runtime-extension-order")
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        messages_runtime = Mock()
        messages_runtime.init_app.side_effect = lambda app: events.append("messages")
        session_runtime = Mock()
        session_runtime.init_app.side_effect = lambda *args, **kwargs: events.append("session")
        self.storage_registry.init_app.side_effect = lambda app: events.append("storage")
        self.sse_extension.init_app.side_effect = lambda app: events.append("sse")

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch("oldman.runtime.web.messages", messages_runtime),
            patch("oldman.runtime.web.session", session_runtime),
        ):
            self.app_registry.load_views.side_effect = lambda: events.append("apps")
            application.init()

        self.assertEqual(["messages", "session", "storage", "sse", "apps"], events)
        self.storage_registry.init_app.assert_called_once_with(web_app)
        web_app.static.assert_not_called()

    def test_the_template_environment_exists_before_anything_registers_on_it(self) -> None:
        """Messages, the session and the views add globals to the app's one environment; the reloader watches its directory."""
        self.settings.web.messages.enabled = True
        application = ConcreteWebApplication("runtime-template-environment")
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.state = SimpleNamespace(reload_dirs=set())
        web_app.router.routes_all = {}
        seen_by_messages: list[object] = []
        messages_runtime = Mock()
        messages_runtime.init_app.side_effect = lambda app: seen_by_messages.append(getattr(app.ctx, "template_environment", None))

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch("oldman.runtime.web.messages", messages_runtime),
        ):
            application.init()

        self.assertIsNotNone(seen_by_messages[0])
        self.assertIs(seen_by_messages[0], web_app.ctx.template_environment)
        self.assertIn(Path(self.settings.web.template.dir), web_app.state.reload_dirs)

    def test_cors_settings_reach_the_server(self) -> None:
        """web.cors becomes the server's CORS settings; the server applies the policy, oldman adds no middleware for it."""
        self.settings.web.cors.origins = ["https://app.example.com"]
        self.settings.web.cors.max_age = 30
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        application = ConcreteWebApplication("runtime-cors")

        with patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            self.assertEqual(["https://app.example.com"], web_app.config.CORS_ORIGINS)
            self.assertEqual(30, web_app.config.CORS_MAX_AGE)
            names = [cast(Any, getattr(middleware, "func", middleware)).__name__ for middleware in web_app.response_middleware]
            self.assertNotIn("add_cors_headers", names)
        finally:
            OldmanServer.unregister_app(web_app)

    def test_worker_health_timeout_reaches_the_server(self) -> None:
        """web.worker_health_timeout becomes WORKER_HEALTH_TIMEOUT: the server's worker manager restarts a worker whose loop is stuck."""
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        for timeout in (None, 30):
            with self.subTest(timeout=timeout):
                self.settings.web.worker_health_timeout = timeout
                application = ConcreteWebApplication(f"runtime-worker-health-{timeout}")
                with patch.object(application, "_setup_system_signals"):
                    web_app = application.create_app()
                try:
                    self.assertEqual(timeout, web_app.config.WORKER_HEALTH_TIMEOUT)
                finally:
                    OldmanServer.unregister_app(web_app)
        # The server refuses less than a second: the timeout must span at least two heartbeats.
        with self.assertRaises(ValidationError):
            WebConfig(worker_health_timeout=0.5)

    def test_worker_startup_timeout_reaches_both_limits_of_the_server(self) -> None:
        """One is for the start of the service, the other for the replacement of a restart without downtime."""
        web = self.settings.web
        web.static.url = web.media.url = ""
        self.assertIsNone(web.worker_startup_timeout)
        default = WorkerManager.THRESHOLD
        self.addCleanup(setattr, WorkerManager, "THRESHOLD", default)
        self.addCleanup(setattr, WorkerProcess, "THRESHOLD", WorkerProcess.THRESHOLD)
        for timeout, expected in ((None, default), (2.5, 25), (90, 900)):
            with self.subTest(timeout=timeout):
                web.worker_startup_timeout = timeout
                application = ConcreteWebApplication(f"runtime-worker-startup-{expected}")
                with patch.object(application, "_setup_system_signals"), patch.object(OldmanServer, "serve") as serve:
                    application.run()
                assert application.runtime_app is not None
                self.addCleanup(OldmanServer.unregister_app, application.runtime_app)
                serve.assert_called_once()
                self.assertEqual((expected, expected), (WorkerManager.THRESHOLD, WorkerProcess.THRESHOLD))
        with self.assertRaises(ValidationError):
            WebConfig(worker_startup_timeout=0.5)

    def test_native_host_and_proxy_settings_reach_the_server(self) -> None:
        """web.native, web.trusted_proxies, web.unix_socket_mode and web.listen_unix are handed to the server as they are."""
        web = self.settings.web
        web.static.url = ""
        web.media.url = ""
        web.native.server = False
        web.native.shards = 1
        web.native.worker_cpus = "0,1;2,3"
        web.native.worker_listen = "/run/app/{n}.sock"
        web.trusted_proxies = ["unix", "10.0.0.0/8"]
        web.unix_socket_mode = 0o660
        web.listen_unix = "/run/app/shared.sock"
        application = ConcreteWebApplication("runtime-native-settings")

        with patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            config = web_app.config
            self.assertEqual(
                (False, 1, "0,1;2,3", "/run/app/{n}.sock", ["unix", "10.0.0.0/8"], 0o660),
                (
                    config.NATIVE_SERVER,
                    config.NATIVE_SHARDS,
                    config.NATIVE_WORKER_CPUS,
                    config.NATIVE_WORKER_LISTEN,
                    config.TRUSTED_PROXIES,
                    config.UNIX_SOCKET_MODE,
                ),
            )
            # The base class's listener, not the test service's in-memory one.
            WebApplication.prepare_server(application, web_app)
            self.assertEqual("/run/app/shared.sock", web_app.state.server_info[0].settings["unix"])
        finally:
            OldmanServer.unregister_app(web_app)

    def test_unset_settings_leave_the_servers_defaults(self) -> None:
        """Unset, the native host serves on Linux and every connection's forwarded headers count, as before these settings."""
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        application = ConcreteWebApplication("runtime-native-defaults")
        # The server's own defaults, not what an OLDMAN_SERVER_* variable of the test run gave it.
        environment = {key: value for key, value in os.environ.items() if not key.startswith("OLDMAN_SERVER_")}

        with patch.dict(os.environ, environment, clear=True), patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            config = web_app.config
            self.assertEqual(
                (None, None, None, None, None, 0o666),
                (
                    config.NATIVE_SERVER,
                    config.NATIVE_SHARDS,
                    config.NATIVE_WORKER_CPUS,
                    config.NATIVE_WORKER_LISTEN,
                    config.TRUSTED_PROXIES,
                    config.UNIX_SOCKET_MODE,
                ),
            )
        finally:
            OldmanServer.unregister_app(web_app)

    def test_an_unset_setting_leaves_the_servers_environment_override(self) -> None:
        """Unset in web settings, a server setting keeps what an OLDMAN_SERVER_* variable gave it; set, the web setting wins.

        测试集要在 asyncio 服务器上再跑一遍（OLDMAN_SERVER_NATIVE_SERVER=false），运维也可能这样临时切换；oldman 把没设的值当 None 传过去，
        就把环境变量盖掉了。
        """
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        for configured, expected in ((None, False), (True, True)):
            with self.subTest(configured=configured):
                self.settings.web.native.server = configured
                application = ConcreteWebApplication(f"runtime-native-env-{configured}")
                with patch.dict(os.environ, {"OLDMAN_SERVER_NATIVE_SERVER": "false"}), patch.object(application, "_setup_system_signals"):
                    web_app = application.create_app()
                try:
                    self.assertIs(expected, web_app.config.NATIVE_SERVER)
                finally:
                    OldmanServer.unregister_app(web_app)

    def test_the_client_address_is_the_connection_until_a_proxy_header_is_configured(self) -> None:
        """No proxy header is believed by default, as the server itself and most frameworks do; a configured one is handed over."""
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        for configured in (None, "X-Real-IP"):
            with self.subTest(configured=configured):
                if configured is not None:
                    self.settings.web.real_ip_header = configured
                application = ConcreteWebApplication(f"runtime-real-ip-{configured}")
                with patch.object(application, "_setup_system_signals"):
                    web_app = application.create_app()
                try:
                    self.assertEqual(configured, web_app.config.REAL_IP_HEADER)
                finally:
                    OldmanServer.unregister_app(web_app)

    def test_a_trusted_proxy_is_enough_for_the_client_address(self) -> None:
        """Naming the proxy, or listening on a unix socket, reads X-Forwarded-For; a header setting is left as written.

        取最右一段：那是可信代理自己加上的，左边的内容由客户端控制。兜底不用 X-Real-IP：代理没设这个头时，客户端写的会原样透传。
        """
        web = self.settings.web
        web.static.url = ""
        web.media.url = ""
        cases: dict[str, tuple[dict[str, Any], tuple[Any, Any, Any]]] = {
            "nothing": ({}, (None, None, None)),
            "a listed proxy": ({"trusted_proxies": ["127.0.0.1"]}, (["127.0.0.1"], 1, None)),
            "a unix socket": ({"listen_unix": "/run/app/app.sock"}, (["unix"], 1, None)),
            "unix sockets of the workers": ({"worker_listen": "/run/app/{n}.sock"}, (["unix"], 1, None)),
            "ports of the workers": ({"worker_listen": "127.0.0.1:81{n:02d}"}, (None, None, None)),
            "a unix socket and a listed proxy": ({"listen_unix": "/run/app/app.sock", "trusted_proxies": ["10.0.0.1"]}, (["10.0.0.1"], 1, None)),
            "a header": ({"trusted_proxies": ["127.0.0.1"], "real_ip_header": "X-Real-IP"}, (["127.0.0.1"], None, "X-Real-IP")),
            "a header on a unix socket": ({"listen_unix": "/run/app/app.sock", "real_ip_header": "X-Real-IP"}, (None, None, "X-Real-IP")),
            "two proxies": ({"trusted_proxies": ["127.0.0.1"], "proxies_count": 2}, (["127.0.0.1"], 2, None)),
            "turned off": ({"trusted_proxies": ["127.0.0.1"], "proxies_count": 0}, (["127.0.0.1"], 0, None)),
            "a forwarded secret": ({"trusted_proxies": ["127.0.0.1"], "forwarded_secret": "edge"}, (["127.0.0.1"], None, None)),
        }
        environment = {key: value for key, value in os.environ.items() if not key.startswith("OLDMAN_SERVER_")}
        for number, (name, (configured, expected)) in enumerate(cases.items()):
            with self.subTest(name):
                web.trusted_proxies = configured.get("trusted_proxies", [])
                web.listen_unix = configured.get("listen_unix")
                web.native.worker_listen = configured.get("worker_listen")
                web.real_ip_header = configured.get("real_ip_header")
                web.proxies_count = configured.get("proxies_count")
                web.forwarded_secret = configured.get("forwarded_secret")
                application = ConcreteWebApplication(f"runtime-proxy-default-{number}")
                with patch.dict(os.environ, environment, clear=True), patch.object(application, "_setup_system_signals"):
                    web_app = application.create_app()
                try:
                    config = web_app.config
                    self.assertEqual(expected, (config.TRUSTED_PROXIES, config.PROXIES_COUNT, config.REAL_IP_HEADER))
                finally:
                    OldmanServer.unregister_app(web_app)

    def test_a_trusted_proxy_from_the_environment_or_the_runtime_config_counts_too(self) -> None:
        """The default follows the server's final configuration, not only the web settings."""
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        for source in ("environment", "runtime config"):
            with self.subTest(source):
                application = ConcreteWebApplication(f"runtime-proxy-{source.split()[0]}")
                environment = {"OLDMAN_SERVER_TRUSTED_PROXIES": "127.0.0.1"} if source == "environment" else {}
                runtime_config = None if source == "environment" else {"TRUSTED_PROXIES": "127.0.0.1"}
                with (
                    patch.dict(os.environ, environment),
                    patch.object(application, "_setup_system_signals"),
                    patch.object(application, "get_runtime_config", return_value=runtime_config),
                ):
                    web_app = application.create_app()
                try:
                    self.assertEqual(("127.0.0.1", 1), (web_app.config.TRUSTED_PROXIES, web_app.config.PROXIES_COUNT))
                finally:
                    OldmanServer.unregister_app(web_app)

    def test_proxy_headers_believed_from_every_connection_are_warned_about_at_startup(self) -> None:
        """A proxy header with no trusted proxy listed lets anyone who reaches the port claim any address.

        项目 YAML 里常有 settings sync 早先写进去的 real_ip_header: X-Real-IP，改默认值碰不到它，所以启动时提醒。读的是服务器最终的配置，
        OLDMAN_SERVER_* 环境变量给的值也算。
        """
        cases = {
            "header without trusted proxies": ({"REAL_IP_HEADER": "X-Real-IP"}, True),
            "proxies_count without trusted proxies": ({"PROXIES_COUNT": 1}, True),
            "header from a listed proxy": ({"REAL_IP_HEADER": "X-Real-IP", "TRUSTED_PROXIES": ["127.0.0.1"]}, False),
            "forwarded secret only": ({"FORWARDED_SECRET": "edge-secret"}, False),
            "nothing configured": ({}, False),
        }
        for name, (server_config, warned) in cases.items():
            with self.subTest(name):
                config = {"REAL_IP_HEADER": None, "PROXIES_COUNT": None, "FORWARDED_SECRET": None, "TRUSTED_PROXIES": None, **server_config}
                application = ConcreteWebApplication("primary")
                primary = Mock(serve_location="http://127.0.0.1:9000", config=SimpleNamespace(**config))
                application.create_app = Mock(return_value=primary)  # type: ignore[method-assign]
                application.prepare_server = Mock()  # type: ignore[method-assign]
                application._close_logging = Mock()  # type: ignore[method-assign]
                with patch("oldman.runtime.web.AppLoader"), patch("oldman.runtime.web.OldmanServer.serve"):
                    if warned:
                        with self.assertLogs("default", level="WARNING") as logs:
                            application.run()
                        self.assertIn("web.trusted_proxies is empty", "\n".join(logs.output))
                    else:
                        with self.assertNoLogs("default", level="WARNING"):
                            application.run()

    def test_the_default_app_meets_the_native_fast_path_conditions(self) -> None:
        """The native host keeps its fast path only for the server's request class, or one that adds nothing but its context, the server's router and app class, TouchUp, no parameterized http signals.

        每一条不满足都让每个请求多花几微秒；原生主机启动时会记一条 INFO 说明原因。这里按服务器的条件逐条断言框架的默认应用。
        """
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""
        application = ConcreteWebApplication("runtime-fast-path")

        with patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            # Nothing of this app is worked out on demand, and a context of ours would cost every request that writes on it.
            self.assertIs(Request, web_app.request_class)
            self.assertIs(Router, type(web_app.router))
            self.assertIs(OldmanServer, type(web_app))
            # Unset until startup, when it becomes True unless debug mode turns it off.
            self.assertIsInstance(web_app.config.TOUCHUP, Default)
            self.assertFalse(self.settings.core.debug)
            http_events = RESERVED_NAMESPACES["http"]
            parameterized = [
                route.name for route in web_app.signal_router.routes if route.name not in http_events and route.name.startswith(("http", "<"))
            ]
            self.assertEqual([], parameterized)
        finally:
            OldmanServer.unregister_app(web_app)

    def test_create_app_registers_no_routes_for_head_and_options(self) -> None:
        """The server answers HEAD for GET routes and OPTIONS for every path; the route table is the service's own."""
        self.settings.web.static.url = ""
        self.settings.web.media.url = ""

        async def page(request: Any) -> Any:
            return text("page")

        class Service(ConcreteWebApplication):
            def init(self) -> None:
                super().init()
                assert self._app is not None
                self._app.add_route(page, "/page", name="page")

        application = Service("runtime-head-options")
        with patch.object(application, "_setup_system_signals"):
            web_app = application.create_app()

        try:
            names = {route.name.removeprefix(f"{web_app.name}.") for route in web_app.router.routes}
            self.assertIn("page", names)
            self.assertFalse({name for name in names if name.endswith(("_head", "_options"))}, names)
            self.assertTrue(web_app.config.HTTP_AUTO_HEAD)
            self.assertTrue(web_app.config.HTTP_AUTO_OPTIONS)
        finally:
            OldmanServer.unregister_app(web_app)

    def test_sse_stop_listener_is_registered_before_runtime_resource_cleanup(self) -> None:
        """SSE can close Pub/Sub and streams before the runtime closes Redis pools."""
        application = ConcreteWebApplication("sse-stop-order")
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}
        sse_stop = AsyncMock()
        self.sse_extension.init_app.side_effect = lambda app: app.register_listener(
            sse_stop,
            "before_server_stop",
        )

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
        ):
            application.init()

        stop_handlers = [call.args[0] for call in web_app.register_listener.call_args_list if call.args[1] == "before_server_stop"]
        self.assertEqual([sse_stop, application.before_server_stop], stop_handlers)

    def test_server_process_context_is_coordinated_before_logging_starts(self) -> None:
        """Match an existing spawn context and reject an incompatible global method early."""
        with (
            patch("oldman.runtime.web.OldmanServer.START_METHOD_SET", False),
            patch("oldman.runtime.web.multiprocessing.get_start_method", return_value=None),
            patch("oldman.runtime.web.OldmanServer._set_startup_method") as initialize,
        ):
            prepare_process_context()
            initialize.assert_called_once_with()

        with (
            patch("oldman.runtime.web.OldmanServer.START_METHOD_SET", False),
            patch("oldman.runtime.web.OldmanServer._get_startup_method", return_value="spawn"),
            patch("oldman.runtime.web.multiprocessing.get_start_method", return_value="spawn"),
            patch("oldman.runtime.web.OldmanServer._set_startup_method") as initialize,
        ):
            prepare_process_context()
            # The expected context is already active: nothing to set (the server accepts it as it is).
            self.assertFalse(OldmanServer.START_METHOD_SET)
            initialize.assert_not_called()

        with (
            patch("oldman.runtime.web.OldmanServer.START_METHOD_SET", False),
            patch("oldman.runtime.web.OldmanServer._get_startup_method", return_value="spawn"),
            patch("oldman.runtime.web.multiprocessing.get_start_method", return_value="fork"),
        ):
            with self.assertRaisesRegex(RuntimeError, "requires multiprocessing start method 'spawn'.*'fork'"):
                prepare_process_context()

    def test_runtime_config_cannot_reenable_server_message_colors(self) -> None:
        """Force the server's producer messages plain after applying project overrides."""
        application = ConcreteWebApplication("server-no-color")
        application.get_runtime_config = Mock(return_value={"NO_COLOR": False})  # type: ignore[method-assign]
        web_app = Mock()
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
        ):
            application.init()

        self.assertEqual({"NO_COLOR": True}, web_app.update_config.call_args_list[-1].args[0])

    def test_oldman_formatters_are_not_replaced_by_server_auto_formatters(self) -> None:
        """Neither defaults nor WebApplication may introduce the server formatters."""
        source = (ROOT / "oldman" / "runtime" / "web.py").read_text(encoding="utf-8")

        self.assertNotIn("oldman_server.logging.formatter", repr(LOGGING_CONFIG_DEFAULTS))
        self.assertNotIn("AutoAccessFormatter", source)

    def test_primary_app_is_created_without_loading_the_worker_factory(self) -> None:
        """Only spawned server workers may execute the context-installing factory."""
        application = ConcreteWebApplication("primary")
        primary = Mock(serve_location="http://127.0.0.1:9000")
        primary.state.workers = 1
        application.create_app = Mock(return_value=primary)  # type: ignore[method-assign]
        application.prepare_server = Mock()  # type: ignore[method-assign]
        application._close_logging = Mock()  # type: ignore[method-assign]
        loader = Mock()

        with (
            patch("oldman.runtime.web.AppLoader", return_value=loader) as loader_type,
            patch("oldman.runtime.web.OldmanServer.serve") as serve,
        ):
            application.run()

        application.create_app.assert_called_once_with()
        loader.load.assert_not_called()
        loader_type.assert_called_once()
        serve.assert_called_once_with(primary=primary, app_loader=loader)
        application._close_logging.assert_called_once_with()

    def test_a_server_error_is_raised_with_its_traceback_logged(self) -> None:
        application = ConcreteWebApplication("primary")
        application.create_app = Mock(return_value=Mock(serve_location="http://127.0.0.1:9000"))  # type: ignore[method-assign]
        application.prepare_server = Mock()  # type: ignore[method-assign]
        application._close_logging = Mock()  # type: ignore[method-assign]

        def broken_listener(**_kwargs: Any) -> None:
            raise OSError("address already in use")

        with (
            patch("oldman.runtime.web.AppLoader"),
            patch("oldman.runtime.web.OldmanServer.serve", side_effect=broken_listener),
            self.assertLogs("default", level="ERROR") as logs,
            self.assertRaises(OSError),
        ):
            application.run()
        failure = next(record for record in logs.records if "Error while running the server" in record.getMessage())
        self.assertIsNotNone(failure.exc_info)
        self.assertIn("broken_listener", logging.Formatter().format(failure))

    def test_a_worker_failing_after_it_acknowledged_ends_the_primary_process(self) -> None:
        """A worker whose after_server_start fails after it acknowledged ends the service instead of leaving the primary idle."""
        script = textwrap.dedent(
            """
            import asyncio
            import sys

            from oldman_server import OldmanServer
            from oldman_server.response import text

            app = OldmanServer("LateFailure")


            @app.get("/")
            async def index(request):
                return text("ok")


            @app.after_server_start
            async def fail_late(app):
                # Long enough after the acknowledgement for the primary to have left its startup wait.
                await asyncio.sleep(0.5)
                raise RuntimeError("expected late startup failure")


            if __name__ == "__main__":
                # Two workers: one runs as a single process without the worker manager this is about.
                app.run(host="127.0.0.1", port=int(sys.argv[1]), workers=2, access_log=False)
            """
        )
        with tempfile.TemporaryDirectory() as directory, socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()
            path = Path(directory) / "late_failure.py"
            path.write_text(script)
            process = subprocess.Popen(
                [sys.executable, str(path), str(port)],
                cwd=directory,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                output, _ = process.communicate(timeout=15)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    assert process.stdout is not None
                    process.stdout.close()
            text = output.decode(errors="replace")
            self.assertIn("expected late startup failure", text)
            self.assertNotEqual(0, process.returncode, text)
            self.assertNotIn("Failed to restart processes", text)

    def test_a_shutdown_signal_while_workers_start_ends_the_primary_process(self) -> None:
        """A shutdown signal while the workers start ends the primary process instead of leaving it waiting."""
        script = textwrap.dedent(
            """
            import asyncio
            import sys

            from oldman_server import OldmanServer
            from oldman_server.response import text

            app = OldmanServer("SlowStart")


            @app.get("/")
            async def index(request):
                return text("ok")


            @app.before_server_start
            async def slow(app):
                print("worker starting", flush=True)
                await asyncio.sleep(30)


            if __name__ == "__main__":
                # Two workers: one runs as a single process without the worker manager this is about.
                app.run(host="127.0.0.1", port=int(sys.argv[1]), workers=2, access_log=False)
            """
        )
        with tempfile.TemporaryDirectory() as directory, socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()
            path = Path(directory) / "slow_start.py"
            path.write_text(script)
            process = subprocess.Popen(
                [sys.executable, str(path), str(port)],
                cwd=directory,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            stdout = process.stdout
            assert stdout is not None
            try:
                output = b""
                deadline = time.monotonic() + 20
                while b"worker starting" not in output:
                    self.assertLess(time.monotonic(), deadline, output.decode(errors="replace"))
                    ready, _, _ = select.select([stdout], [], [], 0.1)
                    if ready:
                        output += os.read(stdout.fileno(), 4096)
                os.kill(process.pid, signal.SIGTERM)
                process.wait(timeout=15)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                stdout.close()

    def test_spawn_worker_bootstraps_before_importing_service_module(self) -> None:
        """A spawned worker rebuilds settings and Apps before importing service code."""
        files = {
            "pyproject.toml": "[project]\nname = 'spawn-worker-fixture'\nversion = '0'\n",
            "config/__init__.py": "",
            "config/schemas.py": """
                from oldman.conf import DefaultSettings

                class Settings(DefaultSettings):
                    marker: str
            """,
            "config/settings.py": """
                from typing import cast

                import oldman.conf as conf
                from config.schemas import Settings

                settings = cast(Settings, conf.settings)
            """,
            "data/web_settings.yaml": """
                apps: []
                app_settings: {}
                marker: worker-ready
                web:
                  security:
                    secret_key: xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
                    fingerprint:
                      aes_secret_key: AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
            """,
            "services/__init__.py": "",
            "services/web.py": """
                import os
                from pathlib import Path

                from config.settings import settings
                from oldman.runtime import ServiceBootstrapContext, WebApplication

                assert settings.marker == "worker-ready"

                class SpawnWebApplication(WebApplication):
                    def __init__(
                        self,
                        app_name: str,
                        *,
                        config: ServiceBootstrapContext,
                    ) -> None:
                        assert config.settings is settings
                        self.app_name = app_name

                    def create_app(self):
                        Path(os.environ["OLDMAN_SPAWN_MARKER"]).write_text(
                            self.app_name,
                            encoding="utf-8",
                        )
                        return object()

                    def prepare_server(self, app) -> None:
                        pass
            """,
            "run.py": """
                import multiprocessing
                from pathlib import Path

                from oldman.runtime.web import _create_app_factory

                class AttachedRuntime:
                    def close(self) -> None:
                        pass

                class ChildContext:
                    def install(self) -> AttachedRuntime:
                        return AttachedRuntime()

                if __name__ == "__main__":
                    process = multiprocessing.get_context("spawn").Process(
                        target=_create_app_factory,
                        args=(
                            "web",
                            Path.cwd() / "data/web_settings.yaml",
                            "spawn-worker",
                            ChildContext(),
                        ),
                    )
                    process.start()
                    process.join(10)
                    if process.is_alive():
                        process.terminate()
                        process.join(5)
                        raise RuntimeError("spawn worker did not finish")
                    raise SystemExit(process.exitcode)
            """,
        }

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for relative_path, source in files.items():
                path = root / relative_path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(textwrap.dedent(source), encoding="utf-8")
            marker = root / "worker-marker.txt"
            environment = os.environ.copy()
            environment["OLDMAN_SPAWN_MARKER"] = str(marker)
            environment["PYTHONPATH"] = os.pathsep.join(
                filter(
                    None,
                    (str(ROOT), environment.get("PYTHONPATH")),
                )
            )
            completed = subprocess.run(
                [sys.executable, "run.py"],
                cwd=root,
                env=environment,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )

            self.assertEqual(
                0,
                completed.returncode,
                completed.stdout + completed.stderr,
            )
            self.assertEqual("spawn-worker", marker.read_text(encoding="utf-8"))

    def test_worker_factory_installs_context_before_application_construction(self) -> None:
        """Every server child installs its writer context before app construction."""
        events: list[str] = []
        context = Mock()
        attached = Mock()
        context.install.side_effect = lambda: (events.append("install"), attached)[1]
        native_app = Mock()

        class WorkerApplication:
            def __init__(
                self,
                app_name: str,
                *,
                config: ServiceBootstrapContext,
            ) -> None:
                events.append(f"construct:{app_name}")
                assert config is self_bootstrap_context

            def create_app(self) -> Any:
                events.append("create")
                return native_app

        self_bootstrap_context = self.bootstrap_context
        definition = Mock()
        with (
            patch(
                "oldman.runtime.web.bootstrap_service",
                side_effect=lambda *args, **kwargs: (
                    events.append("bootstrap"),
                    self_bootstrap_context,
                )[1],
            ),
            patch(
                "oldman.runtime.web.get_service_definition",
                return_value=definition,
            ),
            patch(
                "oldman.runtime.web.load_service_class",
                side_effect=lambda value: (
                    events.append("load-service"),
                    WorkerApplication,
                )[1],
            ),
            patch("oldman.runtime.web._find_project_root", return_value=ROOT),
            patch("oldman.runtime.web.Finalize") as finalize,
        ):
            result = _create_app_factory(
                "web",
                Path("data/web_settings.yaml"),
                "worker",
                context,
            )

        self.assertIs(native_app, result)
        self.assertEqual(
            [
                "install",
                "bootstrap",
                "load-service",
                "construct:worker",
                "create",
            ],
            events,
        )
        attached.close.assert_not_called()
        finalize.assert_called_once_with(None, attached.close, exitpriority=100)

    def test_reloader_factory_uses_the_same_writer_only_context(self) -> None:
        """Reloader and server children share the same topology-free factory path."""
        child_context = Mock()
        attached = child_context.install.return_value

        class ReloaderApplication:
            def __init__(
                self,
                app_name: str,
                *,
                config: ServiceBootstrapContext,
            ) -> None:
                del app_name
                assert config is self_bootstrap_context

            def create_app(self) -> Any:
                return Mock()

        self_bootstrap_context = self.bootstrap_context
        with (
            patch(
                "oldman.runtime.web.bootstrap_service",
                return_value=self_bootstrap_context,
            ),
            patch("oldman.runtime.web.get_service_definition", return_value=Mock()),
            patch(
                "oldman.runtime.web.load_service_class",
                return_value=ReloaderApplication,
            ),
            patch("oldman.runtime.web._find_project_root", return_value=ROOT),
            patch("oldman.runtime.web.Finalize") as finalize,
        ):
            _create_app_factory(
                "web",
                Path("data/web_settings.yaml"),
                "reloader",
                child_context,
            )

        child_context.install.assert_called_once_with()
        finalize.assert_called_once_with(None, attached.close, exitpriority=100)

    def test_worker_factory_closes_context_when_construction_fails(self) -> None:
        """A worker that cannot construct its application must release attached resources."""
        context = Mock()
        attached = context.install.return_value

        class BrokenApplication:
            def __init__(
                self,
                app_name: str,
                *,
                config: ServiceBootstrapContext,
            ) -> None:
                del app_name, config
                raise RuntimeError("worker-construction-failed")

        with (
            patch(
                "oldman.runtime.web.bootstrap_service",
                return_value=self.bootstrap_context,
            ),
            patch("oldman.runtime.web.get_service_definition", return_value=Mock()),
            patch(
                "oldman.runtime.web.load_service_class",
                return_value=BrokenApplication,
            ),
            patch("oldman.runtime.web._find_project_root", return_value=ROOT),
            self.assertRaisesRegex(RuntimeError, "worker-construction-failed"),
        ):
            _create_app_factory(
                "web",
                Path("data/web_settings.yaml"),
                "broken",
                context,
            )

        attached.close.assert_called_once_with()

    def test_worker_hook_keeps_logging_open_after_resource_cleanup(self) -> None:
        """The server still emits Worker complete after this hook, so finalization owns close."""
        events: list[str] = []
        application = ConcreteWebApplication("worker-close")
        self.logging_runtime.close.side_effect = lambda: events.append("close")

        with (
            patch("oldman.cache.memory_cache.close", new=AsyncMock(side_effect=lambda: events.append("memory"))),
            patch("oldman.providers.redis.redis_client.close", new=AsyncMock(side_effect=lambda: events.append("redis"))),
            patch("oldman.db.db_manager.close", new=AsyncMock(side_effect=lambda: events.append("database"))),
            patch("oldman.runtime.base.logger.info", side_effect=lambda *args, **kwargs: events.append("log")),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", AsyncMock()),
        ):
            asyncio.run(application._services_after_server_stop(cast(Any, SimpleNamespace())))

        self.assertEqual(["memory", "redis", "database", "log"], events)
        self.logging_runtime.close.assert_not_called()

    def test_worker_cleanup_closes_every_resource_even_when_one_fails(self) -> None:
        """一个资源关闭失败不能让后面的资源留着连接。"""
        events: list[str] = []
        application = ConcreteWebApplication("worker-close-failure")

        with (
            patch("oldman.cache.memory_cache.close", new=AsyncMock(side_effect=RuntimeError("cache is stuck"))),
            patch("oldman.providers.redis.redis_client.close", new=AsyncMock(side_effect=lambda: events.append("redis"))),
            patch("oldman.db.db_manager.close", new=AsyncMock(side_effect=lambda: events.append("database"))),
            self.assertRaisesRegex(RuntimeError, "cache is stuck"),
        ):
            asyncio.run(application._close_shared_resources())

        self.assertEqual(["redis", "database"], events)

    def test_after_server_stop_runs_before_the_publishers_and_the_resources_close(self) -> None:
        """The hook ran after taskiq and NATS were closed, so it could no longer publish or enqueue.

        taskiq 的 shutdown 钩子可能还要写库，所以资源仍在发布连接之后才关，否则会惰性新建一个没人关的引擎。
        """
        events: list[str] = []
        application = ConcreteWebApplication("shutdown-order")

        async def close_publishers(self: object, original_error: object = None) -> None:
            del self, original_error
            events.append("publishers")

        async def after_server_stop(self: object, app: object) -> None:
            del self, app
            events.append("hook")

        async def close_shared_resources(self: object) -> None:
            del self
            events.append("resources")

        async def wait_for_invalidations() -> None:
            events.append("invalidations")

        with (
            patch.object(ConcreteWebApplication, "_close_publishers", close_publishers),
            patch.object(ConcreteWebApplication, "after_server_stop", after_server_stop),
            patch.object(ConcreteWebApplication, "_close_shared_resources", close_shared_resources),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", wait_for_invalidations),
        ):
            asyncio.run(application._services_after_server_stop(cast(Any, SimpleNamespace())))

        # The last requests' commits still invalidate the model cache while Redis is open.
        self.assertEqual(["hook", "publishers", "invalidations", "resources"], events)

    def test_a_failing_after_server_stop_still_closes_the_publishers_and_the_resources(self) -> None:
        events: list[str] = []
        application = ConcreteWebApplication("failing-stop-hook")

        async def after_server_stop(self: object, app: object) -> None:
            del self, app
            raise ValueError("hook failed")

        with (
            patch.object(ConcreteWebApplication, "after_server_stop", after_server_stop),
            patch.object(ConcreteWebApplication, "_close_publishers", AsyncMock(side_effect=lambda *args: events.append("publishers"))),
            patch.object(ConcreteWebApplication, "_close_shared_resources", AsyncMock(side_effect=lambda: events.append("resources"))),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", AsyncMock()),
            self.assertRaisesRegex(ValueError, "hook failed"),
        ):
            asyncio.run(application._services_after_server_stop(cast(Any, SimpleNamespace())))

        self.assertEqual(["publishers", "resources"], events)

    def test_a_failing_before_server_stop_leaves_the_closing_to_after_server_stop(self) -> None:
        """The server still runs after_server_stop once before_server_stop failed, so the resources close there, once."""
        events: list[str] = []
        application = ConcreteWebApplication("failing-before-stop")

        async def before_server_stop(self: object, app: object) -> None:
            del self, app
            raise ValueError("before stop failed")

        with (
            patch.object(ConcreteWebApplication, "before_server_stop", before_server_stop),
            patch.object(ConcreteWebApplication, "_stop_nats_consuming", AsyncMock()),
            patch.object(ConcreteWebApplication, "_close_publishers", AsyncMock(side_effect=lambda *args: events.append("publishers"))),
            patch.object(ConcreteWebApplication, "_close_shared_resources", AsyncMock(side_effect=lambda: events.append("resources"))),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", AsyncMock()),
            self.assertRaisesRegex(ValueError, "before stop failed"),
        ):
            asyncio.run(application._services_before_server_stop(cast(Any, SimpleNamespace())))
        self.assertEqual([], events)

        with (
            patch.object(ConcreteWebApplication, "_close_publishers", AsyncMock(side_effect=lambda *args: events.append("publishers"))),
            patch.object(ConcreteWebApplication, "_close_shared_resources", AsyncMock(side_effect=lambda: events.append("resources"))),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", AsyncMock()),
        ):
            asyncio.run(application._services_after_server_stop(cast(Any, SimpleNamespace())))

        self.assertEqual(["publishers", "resources"], events)

    def test_without_taskiq_or_nats_the_stop_listener_still_waits_for_invalidations(self) -> None:
        """The default configuration used to register after_server_stop itself, which closed Redis without waiting."""
        self.settings.taskiq.enabled = False
        self.settings.nats_bus.enabled = False
        events: list[str] = []
        application = ConcreteWebApplication("default-stop")
        web_app = Mock(spec=OldmanServer, request_class=Request)
        web_app.ctx = SimpleNamespace()
        web_app.router.routes_all = {}

        async def after_server_stop(self: object, app: object) -> None:
            del self, app
            events.append("hook")

        async def close_shared_resources(self: object) -> None:
            del self
            events.append("resources")

        async def wait_for_invalidations() -> None:
            events.append("invalidations")

        with (
            patch("oldman.runtime.web.OldmanServer", return_value=web_app),
            patch.object(ConcreteWebApplication, "after_server_stop", after_server_stop),
            patch.object(ConcreteWebApplication, "_close_shared_resources", close_shared_resources),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", wait_for_invalidations),
        ):
            application.init()
            [listener] = [call.args[0] for call in web_app.register_listener.call_args_list if call.args[1] == "after_server_stop"]
            asyncio.run(listener(web_app))

        self.assertEqual(["hook", "invalidations", "resources"], events)

    def test_resources_close_when_the_invalidation_wait_is_cancelled(self) -> None:
        events: list[str] = []
        application = ConcreteWebApplication("cancelled-stop")

        async def close_shared_resources(self: object) -> None:
            del self
            events.append("resources")

        with (
            patch.object(ConcreteWebApplication, "_close_shared_resources", close_shared_resources),
            patch("oldman.db.sqlalchemy.cache.wait_for_invalidations", AsyncMock(side_effect=asyncio.CancelledError)),
            self.assertRaises(asyncio.CancelledError),
        ):
            asyncio.run(application._services_after_server_stop(cast(Any, SimpleNamespace())))

        self.assertEqual(["resources"], events)

    def test_prepare_server_derives_the_listener_from_the_web_settings(self) -> None:
        """默认监听参数来自配置，单进程只在没有多 worker、没有 auto_reload 时成立。"""
        application = WebApplication("listener")
        self.settings.web.listen_host = "127.0.0.1"
        self.settings.web.listen_port = 17997
        self.settings.web.access_log = True
        # 三个值显式写出来：靠 runtime_settings() 的默认值碰巧成立的话，默认值一改这条就空转了。
        self.settings.web.workers = 1
        self.settings.web.auto_reload = False
        self.settings.core.debug = False

        single = Mock()
        application.prepare_server(cast(Any, single))
        single.prepare.assert_called_once_with(
            host="127.0.0.1",
            port=17997,
            unix=None,
            debug=False,
            auto_reload=False,
            workers=1,
            access_log=True,
            single_process=True,
        )

        # 服务器拒绝 single_process 和多 worker / auto_reload 同时出现。
        self.settings.web.workers = 4
        multi_worker = Mock()
        application.prepare_server(cast(Any, multi_worker))
        self.assertEqual(
            {"workers": 4, "single_process": False}, {key: multi_worker.prepare.call_args.kwargs[key] for key in ("workers", "single_process")}
        )

        self.settings.web.workers = 1
        self.settings.web.auto_reload = True
        reloading = Mock()
        application.prepare_server(cast(Any, reloading))
        self.assertEqual(
            {"auto_reload": True, "single_process": False},
            {key: reloading.prepare.call_args.kwargs[key] for key in ("auto_reload", "single_process")},
        )

    def test_i18n_commands_are_not_owned_by_web_application(self) -> None:
        """Catalog commands belong to the CLI feature instead of Web services."""
        self.settings.i18n.use_i18n = True

        commands = WebApplication.get_default_commands()

        self.assertTrue({"start", "stop", "restart"} <= commands.keys())
        self.assertTrue(
            {
                "trans_init",
                "trans_extract",
                "trans_update",
                "trans_compile",
            }.isdisjoint(commands)
        )

    def test_web_application_uses_the_server_directly_without_an_adapter_package(self) -> None:
        """Internal code uses oldman-server directly while the public class keeps its name."""
        application_source = (ROOT / "oldman" / "runtime" / "web.py").read_text(encoding="utf-8")
        adapter_root = ROOT / "oldman" / "web" / "runtime"

        self.assertIn("from oldman_server import OldmanServer", application_source)
        self.assertNotIn("RuntimeAdapter", application_source)
        self.assertFalse((adapter_root / "base.py").exists())
        self.assertFalse((adapter_root / "__init__.py").exists())


if __name__ == "__main__":
    unittest.main()
