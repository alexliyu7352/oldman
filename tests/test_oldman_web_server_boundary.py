"""oldman.web holds what oldman adds to the server; the server's own names are imported from oldman_server."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from oldman_server import OldmanServer, Request
from oldman_server.blueprints import Blueprint
from oldman_server.response import BaseHTTPResponse
from oldman_server.views import HTTPMethodView

import oldman.web as web
import oldman.web.exceptions as web_exceptions
import oldman.web.request as web_request
import oldman.web.response as web_response
import oldman.web.routing as web_routing
import oldman.web.template as template
from oldman.web.routing import Router

ROOT = Path(__file__).resolve().parents[1]

#: Names oldman.web used to hand on unchanged or under a new name; they come from oldman_server now.
SERVER_NAMES = {
    web: (
        "Request",
        "WebApp",
        "Response",
        "StreamingResponse",
        "StreamWriter",
        "get_current_request",
        "BadRequest",
        "Forbidden",
        "NotFound",
        "Unauthorized",
        "TooManyRequests",
        "json_response",
        "html_response",
        "text_response",
        "redirect_response",
        "empty_response",
        "raw_response",
        "stream_response",
    ),
    web_response: (
        "Response",
        "StreamingResponse",
        "StreamWriter",
        "json_response",
        "html_response",
        "text_response",
        "redirect_response",
        "empty_response",
        "raw_response",
        "stream_response",
    ),
    web_request: ("Request", "get_current_request", "client_ip"),
    web_exceptions: ("BadRequest", "Forbidden", "NotFound", "Unauthorized", "TooManyRequests"),
    web_routing: ("WebApp", "OldmanServer"),
}

#: The deleted names that are the server's own spelling too, so a module can hold them by importing the server object.
SERVER_OWN_SPELLINGS = {"OldmanServer", "Request", "BadRequest", "Forbidden", "NotFound", "Unauthorized", "TooManyRequests"}


class OldmanWebServerBoundaryTest(unittest.TestCase):
    """oldman.web exports oldman's own additions and no second name for a server object."""

    def test_server_names_are_not_handed_on(self) -> None:
        """A second name for a server object made two spellings of one thing; applications import oldman_server.

        这些名字原来是为“换上游时应用不用改”而设的转出或改名转发。服务器现在由我们自己维护，两套名字只会让文档、
        脚手架和应用代码各写各的，所以全部去掉，这里防止加回来。
        """
        for module, names in SERVER_NAMES.items():
            for name in names:
                with self.subTest(module=module.__name__, name=name):
                    self.assertNotIn(name, getattr(module, "__all__", ()))
                    # A module may import a server object for its own use (a base class, an annotation); the package
                    # namespace applications import from, and the old wrapper names, must not exist at all.
                    if module is web or name not in SERVER_OWN_SPELLINGS:
                        self.assertFalse(hasattr(module, name))

    def test_what_oldman_adds_stays(self) -> None:
        """The class view, the route registry, the action protocol, templates and request helpers are oldman's own."""
        # The class view is the server's plus the login and staff protocol, both off by default.
        self.assertIsNot(web.HTTPMethodView, HTTPMethodView)
        self.assertTrue(issubclass(web.HTTPMethodView, HTTPMethodView))
        self.assertIs(web.render_template, template.render_template)
        for name in ("api_response", "replace_html_response", "get_arg", "request_accepts_json", "autodiscover", "import_app_modules"):
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(web, name)))
        self.assertEqual(403, web_exceptions.CSRFFailure.status_code)

    def test_route_registration_does_not_expose_the_server(self) -> None:
        """router 是框架自己的边界,不是底层服务器的别名。

        它取代的 get_app() 把整个服务器实例交给了应用;实测那些调用**全部**只是
        注册路由,没有一处需要 app.ctx 或 app.config。把入口收窄成路由注册之后,
        底层服务器不再出现在公开 API 里——将来替换上游时应用不受影响。
        """
        self.assertNotIn("get_app", web.__all__)
        self.assertFalse(hasattr(web, "get_app"))
        self.assertIsInstance(web.router, Router)
        self.assertNotIsInstance(web.router, OldmanServer)
        for name in ("add_route", "route", "websocket", "get", "post", "put", "patch", "delete", "head", "options"):
            self.assertTrue(callable(getattr(web.router, name)), name)
        # 路由之外的服务器能力不在这一层暴露。
        for name in ("ctx", "config", "static", "listener", "middleware", "blueprint"):
            self.assertFalse(hasattr(web.router, name), name)

    def test_registrations_wait_for_a_server_and_land_once(self) -> None:
        """Importing views where no Web server runs — a shell, a script, an App command — must not fail."""
        from oldman_server.response import text

        from oldman.runtime import base
        from oldman.web import routing

        async def listing(request: Request) -> BaseHTTPResponse:
            return text("list")

        async def detail(request: Request) -> BaseHTTPResponse:
            return text("detail")

        with patch.object(base, "_current_service", None), patch.object(routing, "_pending_registrations", []):
            self.assertIs(listing, web.router.get("/pending/list", name="pending_list")(listing))
            self.assertIs(detail, web.router.add_route(detail, "/pending/detail", name="pending_detail"))

            first = OldmanServer("pending_routes_first")
            later = OldmanServer("pending_routes_later")
            try:
                routing._register_pending_routes(first)
                routing._register_pending_routes(later)
                names = {route.name for route in first.router.routes}
                self.assertIn("pending_routes_first.pending_list", names)
                self.assertIn("pending_routes_first.pending_detail", names)
                self.assertEqual([], list(later.router.routes), "recorded routes land on one application, once")
            finally:
                OldmanServer.unregister_app(first)
                OldmanServer.unregister_app(later)

    def test_registrations_go_straight_to_the_running_server(self) -> None:
        """Once the service has its application, registering is immediate, as before."""
        from oldman_server.response import text

        from oldman.runtime import BaseApplication, base
        from oldman.web import routing

        async def now(request: Request) -> BaseHTTPResponse:
            return text("now")

        app = OldmanServer("immediate_routes")
        running = Mock(spec=BaseApplication)
        running.runtime_app = app
        try:
            with patch.object(base, "_current_service", running), patch.object(routing, "_pending_registrations", []) as pending:
                web.router.get("/now", name="now")(now)
                self.assertEqual([], pending)
            self.assertIn("immediate_routes.now", {route.name for route in app.router.routes})
        finally:
            OldmanServer.unregister_app(app)

    def test_lightweight_aggregate_does_not_import_db_components(self) -> None:
        """Importing common Web primitives cannot initialize component DB modules."""
        probe = (
            "import sys\n"
            "import oldman.web\n"
            "loaded = sorted(name for name in sys.modules "
            "if name.startswith('oldman.web.components'))\n"
            "if loaded:\n"
            "    raise SystemExit(','.join(loaded))\n"
        )

        completed = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, completed.returncode, completed.stderr or completed.stdout)

    def test_autodiscover_retains_oldman_blueprint_discovery(self) -> None:
        """The one custom routing helper remains owned by Oldman."""
        module = ModuleType("sample_views")
        module.__file__ = None
        blueprint = Blueprint("sample")
        module.__dict__["sample"] = blueprint
        app = Mock()
        app.__module__ = "sample"

        web.autodiscover(app, module)

        app.blueprint.assert_called_once_with(blueprint)

    def test_autodiscover_registers_blueprints_in_the_order_it_finds_them(self) -> None:
        """Two blueprints may answer the same URL; each worker process has to pick the same one."""
        modules, expected = [], []
        for module_name in ("second_views", "first_views"):
            module = ModuleType(module_name)
            module.__file__ = None
            for index in range(8):
                blueprint = Blueprint(f"{module_name}_{index}")
                setattr(module, f"blueprint_{index}", blueprint)
                expected.append(blueprint)
            modules.append(module)
        app = Mock()
        app.__module__ = "sample"

        web.autodiscover(app, *modules)

        self.assertEqual(expected, [call.args[0] for call in app.blueprint.call_args_list])

    def test_autodiscover_reads_the_files_of_a_package_in_the_order_of_their_paths(self) -> None:
        """The file system lists them in an order of its own, which may differ from one machine to the next."""
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory, f"views_{index}.py") for index in range(4)]
            for path in paths:
                path.write_text(f"from oldman_server import Blueprint\nblueprint = Blueprint({path.stem!r})\n", encoding="utf-8")
            package = ModuleType("package")
            package.__file__ = str(Path(directory, "__init__.py"))
            app = Mock()
            app.__module__ = "sample"

            with patch("oldman.web.routing.glob", return_value=[str(path) for path in reversed(paths)]):
                web.autodiscover(app, package, recursive=True)

        self.assertEqual([path.stem for path in paths], [call.args[0].name for call in app.blueprint.call_args_list])

    def test_production_code_has_no_runtime_adapter_reference(self) -> None:
        """The deleted adapter cannot survive through a deferred production import."""
        references = []
        for path in (ROOT / "oldman").rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            if "oldman.web.runtime" in source or "WebRuntimeAdapter" in source:
                references.append(path.relative_to(ROOT).as_posix())

        self.assertEqual([], references)


if __name__ == "__main__":
    unittest.main()
