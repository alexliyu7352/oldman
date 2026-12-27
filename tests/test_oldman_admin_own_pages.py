"""Pages of the project's own inside the built-in Admin: who gets in, what surrounds them, the menu and the index."""

from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from oldman_server import OldmanServer, Request, json
from oldman_server.views import HTTPMethodView

import oldman.conf as conf
from oldman.apps.admin import AdminSite
from oldman.apps.admin.settings import AdminSettings
from oldman.web.template import app_template_environment, template_globals
from tests.test_oldman_admin_runtime import FakeSession, RuntimeAdminRecord, install_admin, runtime_settings

TEMPLATES = {
    "ops/today.html": "{% extends 'admin/base.html' %}{% block content %}<p id='own'>{{ rows | length }} waiting</p>{% endblock %}",
    "admin/index.html": "{% extends 'admin/base.html' %}{% block content %}<p id='own'>{{ waiting(request) | length }} at home</p>{% endblock %}",
}


class OwnMenuSite(AdminSite):
    """The project's group ahead of the models."""

    async def menu_groups(self, request: Any) -> list[dict[str, Any]]:
        own = [{"url": f"{self.prefix}/today", "label": "Today"}, {"url": f"{self.prefix}/reviews", "label": "Reviews"}]
        return [{"app_label": "ops", "label": "Operations", "icon": "ri-todo-line", "models": own}, *await super().menu_groups(request)]


class OwnAdminPagesTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="oldman-admin-pages-"))
        for name in ("ops/today.html", "admin/index.html"):
            file = Path(directory, name)
            file.parent.mkdir()
            file.write_text(TEMPLATES[name])
        settings = runtime_settings()
        settings.web.template.dir = directory
        self.enterContext(patch.dict(conf.__dict__, {"settings": settings}))

    def build(self, name: str, *, require_superuser: bool = False) -> OldmanServer:
        app, site = OldmanServer(name, strict_slashes=True), OwnMenuSite(name)
        site.register(RuntimeAdminRecord)

        # Decorated before the site is installed, as a module of views is.
        @app.get("/control/today", name="ops_today")
        @site.admin_view
        async def today(request: Request) -> Any:
            return await site.render(request, "ops/today.html", rows=[1, 2])

        class Reviews(HTTPMethodView):
            @site.admin_view
            async def get(self, request: Request, number: int) -> Any:
                return await site.render(request, "ops/today.html", rows=[None] * number)

        app.add_route(Reviews.as_view(), "/control/reviews/<number:int>", name="ops_reviews")

        @app.get("/control/version", name="ops_version")
        @site.admin_view
        def version(request: Request) -> Any:
            return json({"version": 1})

        @app.on_request
        async def sign_in(request: Request) -> None:
            who = request.headers.get("x-user")
            request.ctx.session = (
                FakeSession(user_id=7, username="mia", is_active=True, is_staff=who != "member", is_superuser=who == "superuser")
                if who
                else FakeSession()
            )

        install_admin(app, db_manager=Mock(), admin_site=site, admin_settings=AdminSettings(prefix="/control", require_superuser=require_superuser))

        async def waiting(request: Request) -> list[int]:
            return [1, 2, 3]

        template_globals(app_template_environment(app))["waiting"] = waiting
        return app

    @staticmethod
    def get(app: OldmanServer, path: str, who: str = "") -> Any:
        headers = {"accept": "text/html"} | ({"x-user": who} if who else {})
        return asyncio.run(app.async_test_client.get(path, headers=headers, follow_redirects=False))[1]

    def test_the_same_people_get_in_as_on_the_admins_own_pages(self) -> None:
        for name, require_superuser, expected in (
            ("own_pages_staff", False, [302, 403, 200, 200]),
            ("own_pages_superuser", True, [302, 403, 403, 200]),
        ):
            app = self.build(name, require_superuser=require_superuser)
            for path in ("/control", "/control/today", "/control/reviews/4", "/control/version"):
                with self.subTest(path, require_superuser=require_superuser):
                    self.assertEqual(expected, [self.get(app, path, who).status for who in ("", "member", "staff", "superuser")])
            self.assertEqual("/control/login?next=%2Fcontrol%2Ftoday", self.get(app, "/control/today").headers["location"])

    def test_a_page_stands_inside_the_admin_with_its_own_entry_marked(self) -> None:
        app = self.build("own_pages_shell")
        page = self.get(app, "/control/today", "staff").text
        self.assertIn("2 waiting", page)
        self.assertIn("4 waiting", self.get(app, "/control/reviews/4", "staff").text)
        for shell in ("Oldman Admin", 'name="csrf-token"', "Operations", "/control/user-session"):
            self.assertIn(shell, page)
        entries = {path: "active" in entry for entry, path in re.findall(r'(<a[^>]*href="(/control/[a-z_]+)"[^>]*>)', page) if "menu" in entry}
        self.assertTrue(entries.pop("/control/today"))
        self.assertFalse(entries.pop("/control/reviews"))

    def test_the_project_puts_its_own_page_in_the_place_of_the_index(self) -> None:
        self.assertIn("3 at home", self.get(self.build("own_pages_index"), "/control", "staff").text)

    def test_what_a_page_passes_comes_before_what_the_admin_gives(self) -> None:
        site = AdminSite("own_pages_context")
        site.prefix = "/control"
        with patch("oldman.apps.admin.site.render_template", new=AsyncMock()) as rendered:
            request = Mock(spec=Request)
            request.ctx.session = FakeSession()
            asyncio.run(site.render(request, "ops/today.html", locale="de", request_of="page"))
        context = rendered.await_args_list[0].kwargs["context"]
        self.assertEqual(("de", "page", "/control"), (context["locale"], context["request_of"], context["admin_prefix"]))

    def test_a_site_that_is_not_installed_lets_nobody_in(self) -> None:
        """Another site of the service may be for superusers only, this one cannot know."""
        app, forgotten = self.build("own_pages_other", require_superuser=True), AdminSite("own_pages_nowhere")
        entered = Mock(return_value=json({}))

        @app.get("/control/export", name="export")
        @forgotten.admin_view
        def export(request: Request) -> Any:
            return entered()

        self.assertEqual([500] * 4, [self.get(app, "/control/export", who).status for who in ("", "member", "staff", "superuser")])
        entered.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "install_admin"):
            asyncio.run(forgotten.render(Mock(spec=Request), "ops/today.html"))


if __name__ == "__main__":
    unittest.main()
