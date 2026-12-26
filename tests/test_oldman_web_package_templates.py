"""Oldman Web package template tests."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from xml.etree import ElementTree

from jinja2 import BaseLoader, ChoiceLoader, DictLoader, Environment, PrefixLoader, TemplateNotFound, nodes
from jinja2.ext import Extension

from oldman.apps.admin.template import admin_template_dir, install_admin_template_loader
from oldman.web.package_data import package_template_dir
from oldman.web.template import (
    build_template_loader,
    framework_template_dirs,
    install_template_loaders,
    render_component_template,
    template_globals,
)


def prefix_loaders(loader: BaseLoader | None) -> list[PrefixLoader]:
    """Every PrefixLoader in a loader tree, however deeply the installs wrapped it."""
    if isinstance(loader, PrefixLoader):
        return [loader]
    if isinstance(loader, ChoiceLoader):
        return [found for child in loader.loaders for found in prefix_loaders(child)]
    return []


class MarkerExtension(Extension):
    """Small extension proving sync overlays retain app-owned extensions."""

    tags = {"marker"}

    def parse(self, parser):
        token = next(parser.stream)
        return nodes.Output([nodes.Const(" EXT")], lineno=token.lineno)


class OldmanWebPackageTemplatesTest(unittest.TestCase):
    """Verify project templates override bundled framework templates."""

    def test_package_form_templates_are_bundled_under_oldman_web(self) -> None:
        """Framework form templates must be available without project copies."""
        template_dir = package_template_dir()

        self.assertTrue((template_dir / "oldman" / "forms" / "default" / "form.html").is_file())
        self.assertTrue((template_dir / "oldman" / "forms" / "default" / "field.html").is_file())
        self.assertTrue((template_dir / "oldman" / "dashboard" / "base.html").is_file())

    def test_dashboard_topbar_separates_user_notifications_and_activity(self) -> None:
        """Persistent notifications and local activity must expose disjoint DOM APIs."""
        environment = Environment(
            loader=build_template_loader(),
            autoescape=True,
        )
        template_globals(environment)["_"] = lambda value: value
        rendered = environment.from_string(
            """
            {% from "oldman/dashboard/partials/topbar.html" import dashboard_topbar with context %}
            {{ dashboard_topbar(
                activity_notifications=activity,
                activity_href="/activity",
                user_notification_urls={"topbar": "/user-notifications/topbar", "center": "/user-notifications"}
            ) }}
            """
        ).render(
            activity=[
                SimpleNamespace(
                    tone="warning",
                    icon="ri-alert-line",
                    href="/activity/1",
                    title="Activity",
                    description="Local only",
                    time="Now",
                )
            ]
        )

        self.assertIn("data-om-user-notification-topbar", rendered)
        self.assertIn('data-om-topbar-url="/user-notifications/topbar"', rendered)
        self.assertIn('data-om-center-url="/user-notifications"', rendered)
        self.assertIn("data-om-user-notification-slot", rendered)
        self.assertGreaterEqual(rendered.count("data-om-user-notification-count"), 2)
        self.assertIn("data-om-activity-notifications", rendered)
        self.assertIn("data-om-activity-notification-item", rendered)
        self.assertIn("data-om-activity-notification-select", rendered)
        self.assertNotIn("data-om-user-notification-id", rendered)
        self.assertNotIn("data-om-user-notification-select", rendered)

    def test_project_template_loader_precedes_package_loader(self) -> None:
        """Project templates should override package templates by path."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_template = Path(tmp_dir) / "oldman" / "forms" / "default" / "form.html"
            project_template.parent.mkdir(parents=True)
            project_template.write_text("PROJECT TEMPLATE", encoding="utf-8")
            environment = Environment(loader=build_template_loader(tmp_dir), enable_async=True)

            self.assertEqual(environment.get_template("oldman/forms/default/form.html").render(), "PROJECT TEMPLATE")

    def test_install_template_loaders_updates_existing_environment(self) -> None:
        """An environment created elsewhere receives the same project/package lookup."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_template = Path(tmp_dir) / "sample.html"
            project_template.write_text("sample", encoding="utf-8")
            environment = install_template_loaders(Environment(), tmp_dir)

            self.assertEqual(environment.get_template("sample.html").render(), "sample")

    def test_a_second_directory_joins_after_the_first_and_before_the_framework(self) -> None:
        """Passing another directory to an installed environment adds it; the same one again changes nothing."""
        with tempfile.TemporaryDirectory() as first_dir, tempfile.TemporaryDirectory() as second_dir:
            first, second = Path(first_dir), Path(second_dir)
            (first / "both.html").write_text("FIRST", encoding="utf-8")
            (second / "both.html").write_text("SECOND", encoding="utf-8")
            (second / "second-only.html").write_text("SECOND ONLY", encoding="utf-8")
            override = second / "oldman" / "errors" / "404.html"
            override.parent.mkdir(parents=True)
            override.write_text("SECOND 404", encoding="utf-8")
            environment = install_template_loaders(Environment(), first)
            # Loaded once from the framework, so the cache holds it before the second directory exists.
            self.assertNotEqual("SECOND 404", environment.get_template("oldman/errors/404.html").filename)

            install_template_loaders(environment, second)
            chain = cast(ChoiceLoader, environment.loader)
            loader_count = len(chain.loaders)
            install_template_loaders(environment, second)
            install_template_loaders(environment, first)

            self.assertEqual("SECOND ONLY", environment.get_template("second-only.html").render())
            self.assertEqual("FIRST", environment.get_template("both.html").render())
            self.assertEqual(str(override), environment.get_template("oldman/errors/404.html").filename)
            self.assertEqual(loader_count, len(chain.loaders))

    def test_install_template_loaders_is_idempotent_for_the_same_environment(
        self,
    ) -> None:
        """Repeated installation must retain one loader and refresh filters only."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_template = Path(tmp_dir) / "shared.html"
            project_template.write_text("PROJECT", encoding="utf-8")
            environment = Environment(
                loader=DictLoader(
                    {
                        "shared.html": "ORIGINAL",
                        "original-only.html": "ORIGINAL ONLY",
                    }
                )
            )

            install_template_loaders(environment, tmp_dir)
            installed_loader = environment.loader
            environment.filters.pop("html_attrs")
            environment.globals.pop("_")

            install_template_loaders(environment, tmp_dir)

            self.assertIs(installed_loader, environment.loader)
            self.assertIn("html_attrs", environment.filters)
            self.assertIn("_", environment.globals)
            self.assertEqual("PROJECT", environment.get_template("shared.html").render())
            self.assertEqual(
                "ORIGINAL ONLY",
                environment.get_template("original-only.html").render(),
            )
            self.assertIsNotNone(environment.get_template("oldman/forms/default/form.html"))

    def test_a_project_page_extends_the_framework_original_and_changes_one_block(self) -> None:
        """`framework:` reaches the framework's own copy even where the project overrides the same path."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            override = Path(tmp_dir) / "oldman" / "errors" / "403.html"
            override.parent.mkdir(parents=True)
            override.write_text('{% extends "framework:oldman/errors/403.html" %}{% block title %}Members only{% endblock %}', encoding="utf-8")
            # The original extends its base by the ordinary name, so the project's base applies to it.
            (Path(tmp_dir) / "oldman" / "errors" / "_base.html").write_text(
                "<title>{% block title %}{% endblock %}</title><main>{% block content %}{% endblock %}</main>", encoding="utf-8"
            )
            environment = install_template_loaders(Environment(), tmp_dir)

            html = environment.get_template("oldman/errors/403.html").render(description=None)

        self.assertIn("<title>Members only</title>", html)
        self.assertIn('<div class="status" aria-hidden="true">403</div>', html)
        self.assertTrue(html.startswith("<title>"), "the project's base wraps the framework page")

    def test_one_project_file_replaces_the_brand_mark_everywhere(self) -> None:
        """The sidebar, the sign-in page and both error pages draw `oldman/brand_mark.html`; a project file changes all four.

        语言切换、页脚和站点名与标志无关，用空模板和固定值代替。
        """
        pages = {
            "sidebar": '{% from "oldman/dashboard/partials/shell.html" import dashboard_sidebar %}{% call dashboard_sidebar("/", "Menu") %}{% endcall %}',
            "sign-in": '{% from "oldman/auth/partials/auth_layout.html" import auth_layout %}{% call auth_layout("/", "Acme") %}{% endcall %}',
            "site error": '{% extends "oldman/errors/404.html" %}',
            "dashboard error": '{% extends "oldman/dashboard/errors/404.html" %}',
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            project = Path(tmp_dir)
            for name in ("language_switcher.html", "footer.html"):
                stub = project / "oldman" / "dashboard" / "partials" / name
                stub.parent.mkdir(parents=True, exist_ok=True)
                stub.write_text("", encoding="utf-8")

            def render(source: str) -> str:
                environment = install_template_loaders(Environment(autoescape=True), project)
                template_globals(environment).update(
                    _=lambda value: value, site_name=lambda: "Acme", account_urls=lambda _request: SimpleNamespace(home="/")
                )
                return environment.from_string(source).render(request=SimpleNamespace(ctx=SimpleNamespace(locale="en")), status_code=404)

            shipped = {name: render(source) for name, source in pages.items()}
            (project / "oldman" / "brand_mark.html").write_text('<img src="/static/acme.png" alt="">', encoding="utf-8")
            replaced = {name: render(source) for name, source in pages.items()}

        mark = (package_template_dir() / "oldman" / "brand_mark.html").read_text(encoding="utf-8").strip()
        for name in pages:
            with self.subTest(page=name):
                self.assertEqual(1, shipped[name].count(mark))
                self.assertEqual(1, replaced[name].count('<img src="/static/acme.png" alt="">'))
                self.assertNotIn("<svg", replaced[name])

    def test_the_brand_mark_file_is_a_plain_svg(self) -> None:
        """The documentation site reads the template as text, for its header, its favicon and the README's picture.

        所以文件里只能有 SVG：Jinja 语法会原样印在网页上，`<svg>` 前面的文字会让单独的图片文件损坏。
        """
        source = (package_template_dir() / "oldman" / "brand_mark.html").read_text(encoding="utf-8")

        self.assertTrue(source.startswith("<svg "))
        self.assertNotRegex(source, r"\{[{%#]")
        self.assertEqual("{http://www.w3.org/2000/svg}svg", ElementTree.fromstring(source).tag)

    def test_framework_names_reach_only_framework_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "sample.html").write_text("project only", encoding="utf-8")
            environment = install_template_loaders(Environment(), tmp_dir)

            with self.assertRaises(TemplateNotFound):
                environment.get_template("framework:sample.html")
            with self.assertRaises(TemplateNotFound):
                environment.get_template("framework:oldman/no-such-page.html")
        self.assertEqual((package_template_dir(),), framework_template_dirs(environment))

    def test_the_framework_prefix_is_installed_once_and_takes_the_admin_templates(self) -> None:
        """Services, the Admin, notifications and error pages each install the loaders; one prefix serves them all."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            environment = install_template_loaders(Environment(), tmp_dir)
            install_template_loaders(environment)
            install_admin_template_loader(environment)
            install_admin_template_loader(environment)
            # A component render after the Admin replaced the loader wraps it once more.
            install_template_loaders(environment)

            self.assertEqual(1, len(prefix_loaders(environment.loader)))
            self.assertEqual((package_template_dir(), admin_template_dir()), framework_template_dirs(environment))
            self.assertIsNotNone(environment.get_template("framework:admin/login.html"))

    def test_component_rendering_uses_the_async_app_environment(self) -> None:
        """Component fragments render in the app's own async environment, with its loader and customizations."""

        def suffix(value: object) -> str:
            return f"{value}-FILTER"

        environment = Environment(
            loader=DictLoader({"only-app.html": "{{ app_global|app_filter }}{% marker %}"}),
            enable_async=True,
            extensions=[MarkerExtension],
        )
        template_globals(environment)["app_global"] = "CUSTOM"
        environment.filters["app_filter"] = suffix
        owner = SimpleNamespace(request=SimpleNamespace(app=SimpleNamespace(ctx=SimpleNamespace(template_environment=environment))))

        rendered = asyncio.run(render_component_template(owner, "only-app.html", {}))

        self.assertEqual("CUSTOM-FILTER EXT", rendered)


if __name__ == "__main__":
    unittest.main()
