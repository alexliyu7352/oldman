"""Oldman HTML fallback error page contracts."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from jinja2 import Environment, FileSystemLoader
from oldman_server import OldmanServer, errorpages
from oldman_server.exceptions import Forbidden, NotFound, OldmanServerException, Unauthorized
from oldman_server.response import html

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.web import errors, template
from oldman.web.errors import ErrorPageHandler
from oldman.web.exceptions import CSRFFailure
from oldman.web.template import app_template_environment, install_template_loaders


class OldmanErrorPagesTest(unittest.IsolatedAsyncioTestCase):
    """Verify HTML pages without changing API error negotiation."""

    def setUp(self) -> None:
        # Error pages name the site (core.site_name), as every page a running service renders does.
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    async def test_dashboard_errors_are_static_documents(self) -> None:
        """Inherited error pages need no JS Page registration to display or leave."""
        environment = Environment(enable_async=True)
        install_template_loaders(environment)
        request = SimpleNamespace(ctx=SimpleNamespace(locale="en"))
        for status in (403, 404, 500, 418):
            template_name = str(status) if status != 418 else "default"
            template = environment.get_template(f"oldman/dashboard/errors/{template_name}.html")
            content = await template.render_async(request=request, status_code=status)
            with self.subTest(status=status):
                self.assertIn(str(status), content)
                self.assertIn('href="/"', content)
                self.assertNotIn("data-om-page=", content)

    async def test_error_pages_name_the_site_from_the_settings(self) -> None:
        """The brand is core.site_name (core.app_name when unset), on both the site and the dashboard pages."""
        from oldman.conf.schemas import CoreConfig

        environment = Environment(enable_async=True)
        install_template_loaders(environment)
        request = SimpleNamespace(ctx=SimpleNamespace(locale="en"))
        for core, expected in (
            (CoreConfig(app_name="acme_ops", site_name="Acme Operations"), "Acme Operations"),
            (CoreConfig(app_name="acme_ops"), "acme_ops"),
        ):
            settings = DefaultSettings().model_copy(update={"core": core})
            with patch.dict(conf.__dict__, {"settings": settings}):
                for name in ("oldman/errors/404.html", "oldman/dashboard/errors/404.html"):
                    content = await environment.get_template(name).render_async(request=request, status_code=404)
                    with self.subTest(name=name, expected=expected):
                        self.assertIn(f'aria-label="{expected}"', content)
                        self.assertIn(f"· {expected}</title>", content)
                        self.assertNotIn("Oldman", content)
                footer = await environment.get_template("oldman/dashboard/partials/footer.html").render_async(request=request)
                self.assertIn(expected, footer)

    async def test_the_way_back_is_the_dashboard_home_or_the_site_root(self) -> None:
        """Dashboard error pages lead to where a sign-in lands; the site's own lead to its root."""
        from oldman.conf.schemas import AccountConfig

        environment = Environment(enable_async=True)
        install_template_loaders(environment)
        request = SimpleNamespace(ctx=SimpleNamespace(locale="en"))
        settings = DefaultSettings()
        settings.web.account = AccountConfig(login_redirect_url="/console")
        with patch.dict(conf.__dict__, {"settings": settings}):
            dashboard = await environment.get_template("oldman/dashboard/errors/404.html").render_async(request=request, status_code=404)
            site = await environment.get_template("oldman/errors/404.html").render_async(request=request, status_code=404)

        self.assertIn('<a class="error-action" href="/console">', dashboard)
        self.assertIn('<a class="brand" href="/console"', dashboard)
        self.assertNotIn('href="/"', dashboard)
        self.assertIn('<a class="action" href="/">', site)
        self.assertTrue(dashboard.startswith("<!doctype html>") and site.startswith("<!doctype html>"), "nothing before the doctype")

    async def test_csrf_failure_page_says_how_to_recover(self) -> None:
        """A rejected form is not a permission problem; only the opted-in sentence reaches the page."""
        app = OldmanServer(f"oldman-csrf-error-page-{uuid4().hex}", error_handler=ErrorPageHandler())
        app.config.FALLBACK_ERROR_FORMAT = "auto"

        @app.post("/form")
        async def form(_request):
            raise CSRFFailure("private-csrf-detail", page_description="Reload the page and try again.")

        @app.post("/denied")
        async def denied(_request):
            raise Forbidden("private-forbidden-detail")

        _request, rejected = await app.async_test_client.post("/form", headers={"accept": "text/html"})
        _request, forbidden = await app.async_test_client.post("/denied", headers={"accept": "text/html"})

        self.assertEqual(403, rejected.status)
        self.assertIn("Reload the page and try again.", rejected.text)
        self.assertNotIn("You do not have permission", rejected.text)
        self.assertNotIn("private-csrf-detail", rejected.text)
        self.assertIn("You do not have permission", forbidden.text)
        self.assertNotIn("private-forbidden-detail", forbidden.text)

        environment = Environment(enable_async=True)
        install_template_loaders(environment)
        dashboard = environment.get_template("oldman/dashboard/errors/403.html")
        request = SimpleNamespace(ctx=SimpleNamespace(locale="en"))
        content = await dashboard.render_async(request=request, status_code=403, description="Reload the page and try again.")
        self.assertIn("Reload the page and try again.", content)
        self.assertNotIn("You do not have permission", content)

    async def test_permission_callers_use_html_templates_or_json_by_resolved_mode(self) -> None:
        """Explicit modes survive Accept conflicts; every shared caller awaits rendering."""
        from oldman.apps.admin.table import AdminModelTable
        from oldman.web.auth import staff_required, superuser_required
        from oldman.web.authentication import request_user
        from oldman.web.http import HTTPMethodView, access_denied_response, permission_denied_response, resolve_response_mode
        from oldman.web.session import SessionData

        app = OldmanServer(f"permission-pages-{uuid4().hex}", error_handler=ErrorPageHandler())
        app.config.FALLBACK_ERROR_FORMAT = "auto"
        temporary_directory = self.enterContext(TemporaryDirectory())
        error_templates = Path(temporary_directory) / "errors"
        error_templates.mkdir()
        (error_templates / "403.html").write_text("CUSTOM DENIED {{ status_code }}", encoding="utf-8")
        # The project's templates are the app's environment's first directory, as web.template.dir sets them.
        self.enterContext(
            patch.dict(conf.__dict__, {"settings": DefaultSettings.model_validate({"web": {"template": {"dir": temporary_directory}}})})
        )

        @app.on_request
        async def logged_in(request):
            request.ctx.session = SessionData(user_id=7, is_active=True)

        @app.get("/permission")
        async def permission(request):
            return await permission_denied_response(request, resolve_response_mode(request))

        @app.get("/staff")
        @staff_required()
        async def staff(request):
            raise AssertionError("denied handler must not execute")

        @app.get("/superuser")
        @superuser_required()
        async def superuser(request):
            raise AssertionError("denied handler must not execute")

        class StaffView(HTTPMethodView):
            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return request_user(request).is_staff, None

            async def get(self, request):
                raise AssertionError("denied handler must not execute")

        app.add_route(StaffView.as_view(), "/view")

        @app.get("/admin")
        async def admin(request):
            return await access_denied_response(request, login_url="/admin/login")

        @app.get("/admin-table")
        async def admin_table(request):
            # Exercise the adapter's callback bridge without touching a database.
            table = object.__new__(AdminModelTable)
            table._permission_denied_response = lambda current: access_denied_response(current, login_url="/admin/login")
            return await table.render_permission_denied_response(request)

        for path in ("/permission", "/staff", "/superuser", "/view", "/admin", "/admin-table"):
            with self.subTest(path=path):
                _, response = await app.async_test_client.get(f"{path}?response_mode=html", headers={"accept": "application/json"})
                self.assertEqual(response.status, 403)
                self.assertEqual(response.content_type, "text/html; charset=utf-8")
                self.assertEqual(response.text, "CUSTOM DENIED 403")
                _, response = await app.async_test_client.get(f"{path}?response_mode=json", headers={"accept": "text/html"})
                self.assertEqual(response.status, 403)
                self.assertEqual(response.content_type, "application/json")
                self.assertEqual(response.json["actions"], [])

        # A broken project template must not turn a denied request into a 500/JSON.
        with patch.object(app_template_environment(app), "select_template", side_effect=RuntimeError("broken template")):
            for accept in ("text/html", "application/json"):
                _, response = await app.async_test_client.get("/permission?response_mode=html", headers={"accept": accept})
                self.assertEqual(response.status, 403)
                self.assertEqual(response.content_type, "text/html; charset=utf-8")
                self.assertNotIn("broken template", response.text)

    async def test_only_the_servers_own_exceptions_name_the_status(self) -> None:
        """Redis errors carry ``status_code = None`` when nothing answers, an HTTP client's the status of the upstream."""

        class Foreign(Exception):
            headers = {"set-cookie": "upstream=1"}

            def __init__(self, status_code: object) -> None:
                super().__init__("private-detail")
                self.status_code = status_code

        app = OldmanServer(f"foreign-errors-{uuid4().hex}", error_handler=ErrorPageHandler())
        app.config.FALLBACK_ERROR_FORMAT = "auto"
        failures = {"none": Foreign(None), "word": Foreign("LOADING"), "upstream": Foreign(404), "redirect": Foreign(302)}

        @app.get("/<kind>")
        async def fail(_request, kind: str):
            raise failures[kind] if kind in failures else OldmanServerException("Come back later", status_code=503, headers={"Retry-After": "9"})

        for kind in (*failures, "own"):
            status, retry = (503, "9") if kind == "own" else (500, None)
            for accept in ("text/html", "application/json"):
                with self.subTest(kind=kind, accept=accept):
                    _request, response = await app.async_test_client.get(f"/{kind}", headers={"accept": accept})
                    self.assertEqual((status, retry), (response.status, response.headers.get("retry-after")))
                    self.assertTrue(response.content_type.startswith(accept), response.text)
                    self.assertNotIn("set-cookie", response.headers)
                    self.assertNotIn("private-detail", response.text)

    async def test_html_errors_use_template_chain_but_json_stays_json(self) -> None:
        """The fallback must remain safe for both browser and API consumers."""
        app = OldmanServer(
            f"oldman-error-pages-{uuid4().hex}",
            error_handler=ErrorPageHandler(),
        )
        app.config.FALLBACK_ERROR_FORMAT = "auto"

        temporary_directory = self.enterContext(TemporaryDirectory())
        error_templates = Path(temporary_directory) / "errors"
        error_templates.mkdir()
        (error_templates / "401.html").write_text("CUSTOM 401", encoding="utf-8")
        (error_templates / "default.html").write_text(
            "CUSTOM DEFAULT {{ status_code }}",
            encoding="utf-8",
        )
        self.enterContext(
            patch.dict(conf.__dict__, {"settings": DefaultSettings.model_validate({"web": {"template": {"dir": temporary_directory}}})})
        )

        @app.get("/boom")
        async def boom(_request):
            raise RuntimeError("private-error-detail")

        @app.get("/forbidden")
        async def forbidden(_request):
            raise Forbidden("private-forbidden-detail")

        @app.get("/unauthorized")
        async def unauthorized(_request):
            raise Unauthorized("private-unauthorized-detail")

        @app.get("/teapot")
        async def teapot(_request):
            raise OldmanServerException("private-teapot-detail", status_code=418)

        _request, missing = await app.async_test_client.get(
            "/missing",
            headers={"accept": "text/html"},
        )
        _request, api_missing = await app.async_test_client.get(
            "/missing",
            headers={"accept": "application/json"},
        )
        _request, failed = await app.async_test_client.get(
            "/boom",
            headers={"accept": "text/html"},
        )
        _request, denied = await app.async_test_client.get(
            "/forbidden",
            headers={"accept": "text/html"},
        )
        _request, custom = await app.async_test_client.get(
            "/unauthorized",
            headers={"accept": "text/html"},
        )
        _request, generic = await app.async_test_client.get(
            "/teapot",
            headers={"accept": "text/html"},
        )

        self.assertEqual((404, "text/html; charset=utf-8"), (missing.status, missing.content_type))
        self.assertIn("Page not found", missing.text)
        self.assertEqual("application/json", api_missing.content_type)
        self.assertEqual(404, api_missing.json["status"])
        self.assertEqual(500, failed.status)
        self.assertIn("Server error", failed.text)
        self.assertNotIn("private-error-detail", failed.text)
        self.assertEqual(403, denied.status)
        self.assertIn("Access denied", denied.text)
        self.assertNotIn("private-forbidden-detail", denied.text)
        self.assertEqual((401, "CUSTOM 401"), (custom.status, custom.text))
        self.assertEqual((418, "CUSTOM DEFAULT 418"), (generic.status, generic.text))

    async def test_an_environment_of_the_project_without_a_loader_still_gets_the_framework_pages(self) -> None:
        app: Any = SimpleNamespace(ctx=SimpleNamespace(template_environment=Environment(enable_async=True)))
        response = await errors.render_html_error_response(SimpleNamespace(app=app, ctx=SimpleNamespace(locale="en")), NotFound("nothing here"))
        self.assertEqual(404, response.status)
        self.assertIn(b"Page not found", response.body or b"")

    async def test_an_answer_repeats_no_work_of_the_answers_before_it(self) -> None:
        """Looking for four templates, three of which are usually not there, or for the format twice costs more than the answer itself."""
        for auto_reload in (False, True):
            directory = Path(self.enterContext(TemporaryDirectory()))
            (directory / "errors").mkdir()
            settings = {"web": {"template": {"dir": str(directory), "auto_reload": auto_reload}}}
            app = OldmanServer(f"repeated-errors-{uuid4().hex}", error_handler=ErrorPageHandler())
            app.config.FALLBACK_ERROR_FORMAT = "auto"

            @app.get("/")
            async def home(_request):
                return html("home")

            with (
                self.subTest(auto_reload=auto_reload),
                patch.dict(conf.__dict__, {"settings": DefaultSettings.model_validate(settings)}),
                patch.object(errors, "guess_mime", wraps=errors.guess_mime) as guessed,
                patch.object(errorpages, "guess_mime", side_effect=AssertionError),
                patch.object(template, "register_component_filters", wraps=template.register_component_filters) as registered,
                patch.object(FileSystemLoader, "get_source", autospec=True, side_effect=FileSystemLoader.get_source) as looked,
            ):
                _request, first = await app.async_test_client.get("/missing", headers={"accept": "text/html"})
                (directory / "errors" / "404.html").write_text("NEW", encoding="utf-8")
                for spy in (guessed, registered, looked):
                    spy.reset_mock()
                _request, second = await app.async_test_client.get("/missing", headers={"accept": "text/html"})
                _request, data = await app.async_test_client.get("/missing", headers={"accept": "application/json"})
                self.assertEqual((404, 404, 404), (first.status, second.status, data.json["status"]))
                self.assertEqual("NEW" if auto_reload else first.text, second.text)
                self.assertEqual((2, 0), (guessed.call_count, registered.call_count))
                self.assertEqual(auto_reload, looked.called)


if __name__ == "__main__":
    unittest.main()
