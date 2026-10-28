"""HEAD wherever GET is routed and OPTIONS on every path: the server answers both, oldman adds no routes for them."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from oldman_server import Blueprint, OldmanServer
from oldman_server.response import empty, text

from oldman.web.http import HTTPMethodView


class PageView(HTTPMethodView):
    async def get(self, request, slug: str):
        return text(f"page {slug}", headers={"x-view": "get"})


class OwnHeadView(HTTPMethodView):
    async def get(self, request):
        return text("get")

    async def head(self, request):
        return empty(headers={"x-view": "own head"})


class HeadAndOptionsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app = OldmanServer(f"oldman-head-options-{uuid4().hex}", configure_logging=False)
        self.addCleanup(OldmanServer.unregister_app, self.app)
        self.calls: list[str] = []
        static_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (static_root / "site.css").write_text("body {}", encoding="utf-8")

        @self.app.get("/plain")
        async def plain(_request):
            self.calls.append("plain")
            return text("plain body", headers={"x-plain": "1"})

        @self.app.route("/form", methods=["GET", "POST"])
        async def form(_request):
            return text("form")

        @self.app.post("/submit")
        async def submit(_request):
            return text("submitted")

        @self.app.route("/own-options", methods=["GET", "OPTIONS"])
        async def own_options(request):
            return text("mine" if request.method == "OPTIONS" else "get")

        pages = Blueprint("pages", url_prefix="/section")

        @pages.middleware("request")
        async def mark(request):
            self.calls.append(f"blueprint middleware {request.method}")

        @pages.get("/index")
        async def section_index(_request):
            return text("section")

        self.app.blueprint(pages)
        self.app.add_route(PageView.as_view(), "/pages/<slug>")
        self.app.add_route(OwnHeadView.as_view(), "/own-head")
        self.app.static("/static", str(static_root), name="static")

    async def test_head_runs_the_get_handler_of_functions_and_class_views(self) -> None:
        _, plain = await self.app.async_test_client.head("/plain")
        _, page = await self.app.async_test_client.head("/pages/about")

        self.assertEqual((200, "1", b""), (plain.status, plain.headers.get("x-plain"), plain.body))
        self.assertEqual(["plain"], self.calls)
        self.assertEqual((200, "get"), (page.status, page.headers.get("x-view")))

    async def test_head_runs_the_blueprints_middleware_as_get_does(self) -> None:
        """The HEAD routes oldman used to add were the app's own, so a blueprint's middleware did not run for them."""
        _, response = await self.app.async_test_client.head("/section/index")

        self.assertEqual(200, response.status)
        self.assertEqual(["blueprint middleware HEAD"], self.calls)

    async def test_options_lists_the_paths_methods_in_order(self) -> None:
        cases = {
            "/plain": "GET, HEAD, OPTIONS",
            "/form": "GET, HEAD, OPTIONS, POST",
            "/submit": "OPTIONS, POST",
            "/pages/about": "GET, HEAD, OPTIONS",
            # The static directory's route answers even for a file it does not have, as its GET would route.
            "/static/missing.css": "GET, HEAD, OPTIONS",
        }
        for path, allow in cases.items():
            with self.subTest(path=path):
                _, response = await self.app.async_test_client.options(path)
                self.assertEqual(204, response.status)
                self.assertEqual(allow, response.headers.get("allow"))

    async def test_what_the_app_registered_itself_is_left_alone(self) -> None:
        _, options = await self.app.async_test_client.options("/own-options")
        _, head = await self.app.async_test_client.head("/own-head")

        self.assertEqual((200, "mine"), (options.status, options.text))
        self.assertEqual("own head", head.headers.get("x-view"))

    async def test_no_head_without_get_and_nothing_for_an_unrouted_path(self) -> None:
        _, head = await self.app.async_test_client.head("/submit")
        _, options = await self.app.async_test_client.options("/no-such-page")

        self.assertEqual((405, "OPTIONS, POST"), (head.status, head.headers.get("allow")))
        self.assertEqual(404, options.status)

    async def test_route_names_are_only_the_apps_own(self) -> None:
        await self.app.async_test_client.head("/plain")

        names = {route.name.removeprefix(f"{self.app.name}.") for route in self.app.router.routes}
        self.assertEqual({"plain", "form", "submit", "own_options", "pages.section_index", "PageView", "OwnHeadView", "static"}, names)


if __name__ == "__main__":
    unittest.main()
