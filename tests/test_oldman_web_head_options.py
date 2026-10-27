"""HEAD wherever GET is routed and OPTIONS on every path: added once, before Sanic fixes the route table."""

from __future__ import annotations

import tempfile
import unittest
from functools import partial
from pathlib import Path
from typing import get_type_hints
from uuid import uuid4

from sanic import Sanic
from sanic.response import empty, text

from oldman.web.http import HTTPMethodView
from oldman.web.routing import add_head_and_options_routes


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
        self.app = Sanic(f"oldman-head-options-{uuid4().hex}", configure_logging=False)
        # Sanic would otherwise start Sanic-Ext on its own, which answers HEAD and OPTIONS by itself.
        self.app.config.AUTO_EXTEND = False
        self.addCleanup(Sanic.unregister_app, self.app)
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

        self.app.add_route(PageView.as_view(), "/pages/<slug>")
        self.app.add_route(OwnHeadView.as_view(), "/own-head")
        self.app.static("/static", str(static_root), name="static")
        add_head_and_options_routes(self.app)

    async def test_head_runs_the_get_handler_of_functions_and_class_views(self) -> None:
        _, plain = await self.app.asgi_client.head("/plain")
        _, page = await self.app.asgi_client.head("/pages/about")

        self.assertEqual((200, "1"), (plain.status, plain.headers.get("x-plain")))
        self.assertEqual(["plain"], self.calls)
        self.assertEqual((200, "get"), (page.status, page.headers.get("x-view")))

    async def test_options_lists_the_paths_methods_in_order(self) -> None:
        cases = {
            "/plain": "GET,HEAD,OPTIONS",
            "/form": "GET,HEAD,OPTIONS,POST",
            "/submit": "OPTIONS,POST",
            "/pages/about": "GET,HEAD,OPTIONS",
            # The static directory's route answers even for a file it does not have, as its GET would route.
            "/static/missing.css": "GET,HEAD,OPTIONS",
        }
        for path, allow in cases.items():
            with self.subTest(path=path):
                _, response = await self.app.asgi_client.options(path)
                self.assertEqual(204, response.status)
                self.assertEqual(allow, response.headers.get("allow"))

    async def test_what_the_app_registered_itself_is_left_alone(self) -> None:
        _, options = await self.app.asgi_client.options("/own-options")
        _, head = await self.app.asgi_client.head("/own-head")

        self.assertEqual((200, "mine"), (options.status, options.text))
        self.assertEqual("own head", head.headers.get("x-view"))

    def test_the_added_handlers_annotations_resolve(self) -> None:
        """Tools read route handlers' annotations at startup (get_type_hints); the added ones must resolve."""
        partials: list[partial[object]] = [route.handler for route in self.app.router.routes if isinstance(route.handler, partial)]
        added = [handler for handler in partials if handler.func.__module__ == "oldman.web.routing"]

        self.assertEqual({"_answer_head", "_answer_options"}, {handler.func.__name__ for handler in added})
        for handler in added:
            with self.subTest(handler=handler.func.__name__):
                get_type_hints(handler.func)

    async def test_no_head_without_get_and_nothing_for_an_unrouted_path(self) -> None:
        _, head = await self.app.asgi_client.head("/submit")
        _, options = await self.app.asgi_client.options("/no-such-page")

        self.assertEqual(405, head.status)
        self.assertEqual(404, options.status)


if __name__ == "__main__":
    unittest.main()
