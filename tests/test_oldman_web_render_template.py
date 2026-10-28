"""render_template and app_template_environment: the app's one template environment, owned by oldman."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from jinja2 import DictLoader, Environment
from oldman_server import OldmanServer

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.web.template import app_template_environment, render_template, render_to_string


class RenderTemplateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.templates = Path(self.enterContext(TemporaryDirectory()))
        (self.templates / "page.html").write_text("{{ request.path }}|{{ name }}|{{ markup }}", encoding="utf-8")
        settings = DefaultSettings.model_validate({"web": {"template": {"dir": str(self.templates)}}})
        self.enterContext(patch.dict(conf.__dict__, {"settings": settings}))
        self.app = OldmanServer(f"oldman-render-template-{uuid4().hex}", configure_logging=False)
        self.addCleanup(OldmanServer.unregister_app, self.app)

    async def test_a_named_template_renders_from_the_project_directory_with_the_request(self) -> None:
        seen: dict[str, Any] = {}

        @self.app.get("/page")
        async def page(_request):
            context = {"name": "Ada", "markup": "<b>"}
            response = await render_template("page.html", status=201, headers={"x-probe": "1"}, context=context)
            # The request goes into the caller's own dict, as the context the template saw.
            seen.update(context)
            return response

        _, response = await self.app.async_test_client.get("/page")

        self.assertEqual(201, response.status)
        self.assertEqual("1", response.headers["x-probe"])
        self.assertEqual("text/html; charset=utf-8", response.content_type)
        self.assertEqual("/page|Ada|&lt;b&gt;", response.text)
        self.assertIn("request", seen)

    async def test_a_source_renders_and_the_content_type_can_change(self) -> None:
        @self.app.get("/source")
        async def source(_request):
            return await render_template(template_source="{{ request.method }} {{ 1 + 1 }}", content_type="text/plain")

        _, response = await self.app.async_test_client.get("/source")

        self.assertEqual("GET 2", response.text)
        self.assertEqual("text/plain", response.content_type)

    async def test_exactly_one_of_a_name_and_a_source(self) -> None:
        failures: list[str] = []

        @self.app.get("/both")
        async def both(_request):
            cases: tuple[dict[str, Any], ...] = ({"template_name": "page.html", "template_source": "x"}, {})
            for arguments in cases:
                try:
                    await render_template(**arguments)
                except ValueError as error:
                    failures.append(str(error))
            return await render_template(template_source="done")

        _, response = await self.app.async_test_client.get("/both")

        self.assertEqual("done", response.text)
        self.assertEqual(2, len(failures))


class RenderToStringTest(unittest.IsolatedAsyncioTestCase):
    """Every framework render goes through render_to_string, which follows the environment's mode."""

    async def test_async_and_sync_environments_render_alike(self) -> None:
        for is_async in (True, False):
            environment = Environment(loader=DictLoader({"row.html": "{{ name }}!"}), enable_async=is_async)
            with self.subTest(is_async=is_async):
                self.assertEqual("Ada!", await render_to_string(environment.get_template("row.html"), {"name": "Ada"}))

    async def test_render_template_accepts_a_sync_environment(self) -> None:
        app = OldmanServer(f"oldman-render-sync-{uuid4().hex}", configure_logging=False)
        self.addCleanup(OldmanServer.unregister_app, app)
        environment = Environment(loader=DictLoader({"page.html": "sync {{ request.path }}"}))

        @app.get("/page")
        async def page(_request):
            return await render_template("page.html", environment=environment)

        _, response = await app.async_test_client.get("/page")

        self.assertEqual("sync /page", response.text)


class AppTemplateEnvironmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.templates = Path(self.enterContext(TemporaryDirectory()))
        settings = DefaultSettings.model_validate({"web": {"template": {"dir": str(self.templates)}}})
        self.enterContext(patch.dict(conf.__dict__, {"settings": settings}))
        self.app = OldmanServer(f"oldman-app-environment-{uuid4().hex}", configure_logging=False)
        self.addCleanup(OldmanServer.unregister_app, self.app)

    def test_one_environment_per_app_kept_on_its_context(self) -> None:
        environment = app_template_environment(self.app)

        self.assertIs(environment, app_template_environment(self.app))
        self.assertIs(environment, self.app.ctx.template_environment)
        self.assertTrue(environment.is_async)
        self.assertEqual(self.app.url_for, environment.globals["url_for"])

    def test_project_templates_come_first_and_the_framework_original_stays_reachable(self) -> None:
        override = self.templates / "oldman" / "errors" / "404.html"
        override.parent.mkdir(parents=True)
        override.write_text('PROJECT {% extends "framework:oldman/errors/404.html" %}', encoding="utf-8")
        environment = app_template_environment(self.app)

        self.assertEqual(str(override), environment.get_template("oldman/errors/404.html").filename)
        self.assertNotEqual(str(override), environment.get_template("framework:oldman/errors/404.html").filename)

    def test_autoescape_covers_html_htm_and_xml(self) -> None:
        for suffix in ("html", "htm", "xml"):
            (self.templates / f"value.{suffix}").write_text("{{ value }}", encoding="utf-8")
        (self.templates / "value.txt").write_text("{{ value }}", encoding="utf-8")
        environment = app_template_environment(self.app)

        for suffix in ("html", "htm", "xml"):
            with self.subTest(suffix=suffix):
                self.assertEqual("&lt;i&gt;", _render(environment, f"value.{suffix}"))
        self.assertEqual("<i>", _render(environment, "value.txt"))


def _render(environment: Any, name: str) -> str:
    return asyncio.run(environment.get_template(name).render_async(value="<i>"))


if __name__ == "__main__":
    unittest.main()
