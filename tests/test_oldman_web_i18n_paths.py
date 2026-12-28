"""With language-prefixed paths on, the addresses the framework hands out keep the visitor's language."""

from __future__ import annotations

import asyncio
import json
import re
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment
from oldman_server import OldmanServer

import oldman.conf as conf
from oldman.auth import AuthSettings
from oldman.auth.models import User
from oldman.i18n.registry import LanguageRegistry
from oldman.web.auth import LoginFlow, PasswordResetFlow
from oldman.web.auth.user_management import finish_user_change
from oldman.web.http import authentication_required_response, build_login_url
from oldman.web.i18n import language_switch_url, translation
from oldman.web.i18n.paths import localized_path, path_in_language, rewrite_language_prefix
from oldman.web.security.csrf import StatelessCSRFManager
from oldman.web.sse.extension import _resolve_login_url
from oldman.web.template.i18n_extension import I18nExtension
from tests.test_oldman_admin_runtime import FakeSession, make_post_request, make_request, render_with_request_environment, runtime_settings
from tests.test_oldman_web_auth_account_flow import TEMPLATES as ACCOUNT_TEMPLATES
from tests.test_oldman_web_auth_account_flow import make_flow as make_account_flow
from tests.test_oldman_web_auth_account_flow import member_session
from tests.test_oldman_web_auth_login_flow import RoutesApp
from tests.test_oldman_web_auth_login_flow import make_flow as make_login_flow
from tests.test_oldman_web_auth_password_reset_routes import TEMPLATES as RESET_TEMPLATES
from tests.test_oldman_web_auth_password_reset_routes import make_flow as make_reset_flow

LANGUAGES = {"en": {"aliases": ["en-US"]}, "zh-Hans": {"aliases": ["zh-CN"]}}


def routed(request: Any) -> Any:
    """Do to a request what the server does before routing it."""
    clean_path = rewrite_language_prefix(request)
    if clean_path is not None:
        request.path = clean_path
    return request


class LanguagePathTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(conf.__dict__, {"settings": runtime_settings()}))
        self.enterContext(patch.multiple(cast(Any, translation), registry=LanguageRegistry(LANGUAGES), default_language="en", use_i18n_path=True))
        self.app = RoutesApp()
        StatelessCSRFManager(cast(Any, self.app))

    def get(self, path: str, *, query: str = "", session: FakeSession | None = None) -> Any:
        request = make_request(cast(Any, self.app), path=path, session=session)
        request.query_string = query
        request.args = {name: values[0] for name, values in parse_qs(query).items()}
        return routed(request)


class LocalizedPathTest(LanguagePathTestCase):
    def test_a_path_takes_the_language_the_request_came_in_with(self) -> None:
        request = self.get("/zh-hans/items/7")
        self.assertEqual("/zh-hans/login", localized_path(request, "/login"))
        self.assertEqual("/zh-hans/", localized_path(request, "/"))
        self.assertEqual("/zh-hans/login?next=%2F", localized_path(request, "/login?next=%2F"))

    def test_a_prefixed_path_and_another_site_are_left_alone(self) -> None:
        request = self.get("/zh-hans/items/7")
        for path in ("/zh-CN/login", "/en/login?x=1", "/zh-Hans?x=1", "https://sso.example.com/login", "//cdn.example.com/a", ""):
            self.assertEqual(path, localized_path(request, path))

    def test_without_a_prefix_or_in_the_default_language_nothing_changes(self) -> None:
        self.assertEqual("/login", localized_path(self.get("/items/7"), "/login"))
        self.assertEqual("/login", localized_path(self.get("/en/items/7"), "/login"))
        self.assertEqual("/login", localized_path(SimpleNamespace(path="/items/7"), "/login"))

    def test_a_language_alone_only_counts_while_language_paths_are_on(self) -> None:
        self.assertEqual("/zh-hans/login", path_in_language("/login", "zh-CN"))
        self.assertEqual("/login", path_in_language("/login", "fr"))
        self.assertEqual("/login", path_in_language("/login", None))
        with patch.object(translation, "use_i18n_path", False):
            self.assertEqual("/login", path_in_language("/login", "zh-CN"))


class AlternateAddressTest(LanguagePathTestCase):
    def test_each_language_of_a_page_has_its_address_in_lower_case(self) -> None:
        """hreflang takes the code as it is; the address is spelled as every other one the framework hands out."""
        request = self.get("/items/7", query="q=1")
        extension = I18nExtension(Environment())
        with patch.object(extension, "_get_host", AsyncMock(return_value="https://example.test")):
            links = str(asyncio.run(extension._render_alternate_urls(request)))
        self.assertEqual(
            [("en", "/items/7?q=1"), ("zh-Hans", "/zh-hans/items/7?q=1"), ("x-default", "/items/7?q=1")],
            re.findall(r'hreflang="([^"]+)" href="https://example\.test([^"]+)"', links),
        )


class SignInAddressTest(LanguagePathTestCase):
    def test_the_redirect_returns_to_the_page_in_its_language(self) -> None:
        url = build_login_url(self.get("/zh-hans/items/7", query="q=1"), "/login")
        self.assertEqual("/zh-hans/login", urlsplit(url).path)
        self.assertEqual({"next": ["/zh-hans/items/7?q=1"]}, parse_qs(urlsplit(url).query))
        self.assertEqual("/login?next=%2Fitems%2F7", build_login_url(self.get("/items/7"), "/login"))

    def test_the_json_answer_and_the_event_stream_name_the_same_page(self) -> None:
        request = self.get("/zh-hans/items/7")
        response = authentication_required_response(request, "json", login_url="/login")
        self.assertEqual({"login_url": "/zh-hans/login"}, json.loads(cast(bytes, response.body))["data"])
        self.assertEqual("/zh-hans/login", _resolve_login_url("/login", request))
        self.assertEqual("/zh-hans/login", _resolve_login_url(lambda _request: "/login", request))
        self.assertEqual("/zh-hans/login", _resolve_login_url(None, request))

    def test_ending_the_own_logins_sends_the_browser_to_the_same_page(self) -> None:
        with patch("oldman.web.auth.user_management.revoke_user_logins", AsyncMock(return_value=True)):
            response = cast(Any, asyncio.run(finish_user_change(self.get("/zh-hans/users/7"), 7, login_url="/login")))
        self.assertEqual("/zh-hans/login", json.loads(response.body)["actions"][-1]["url"])


class AccountPagesTest(LanguagePathTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch("oldman.web.auth.flows.render_template", side_effect=render_with_request_environment))

    def call(self, path: str, method: str, request: Any, **kwargs: Any) -> Any:
        return asyncio.run(cast(Any, self.app.route_handlers[(path, (method,))])(request, **kwargs))

    def submit(self, path: str, form: dict[str, str]) -> Any:
        return routed(make_post_request(cast(Any, self.app), path=path, session=FakeSession(), accept="text/html", form=form))

    def install(self, flow: LoginFlow | PasswordResetFlow, prefix: str) -> None:
        flow.register_routes(cast(Any, self.app), template_prefix=prefix)

    def test_the_login_page_its_failure_and_sign_out_stay_in_the_language(self) -> None:
        self.install(make_login_flow(password_reset_path="/signin/reset"), "account")

        page = self.call("/signin", "GET", self.get("/zh-hans/signin")).body.decode()
        self.assertEqual(["/zh-hans/signin", "/zh-hans/home", "", "/zh-hans/signin/reset"], page.split("|")[1:5])

        with patch("oldman.web.auth.login.authenticate_credentials", AsyncMock(return_value=None)):
            refused = self.call("/signin", "POST", self.submit("/zh-hans/signin", {"username": "mia", "password": "no", "next": "/zh-hans/reports"}))
        self.assertEqual("/zh-hans/signin", urlsplit(refused.headers["Location"]).path)
        self.assertEqual(["/zh-hans/reports"], parse_qs(urlsplit(refused.headers["Location"]).query)["next"])

        # Without a `next` a sign-in lands on the site's own page, in the language as well.
        with (
            patch("oldman.web.auth.login.authenticate_credentials", AsyncMock(return_value=User(id=7, username="mia", is_active=True))),
            patch("oldman.web.auth.login.login_user", AsyncMock(side_effect=lambda _request, _user, *, response, **_options: response)),
        ):
            landed = self.call("/signin", "POST", self.submit("/zh-hans/signin", {"username": "mia", "password": "yes"}))
        self.assertEqual("/zh-hans/home", landed.headers["Location"])

        with patch("oldman.web.auth.login.Session.logout_session", AsyncMock()):
            left = self.call("/signout", "GET", self.get("/zh-hans/signout"))
        self.assertEqual("/zh-hans/signin", left.headers["Location"])

    def test_the_reset_pages_and_the_mailed_link_stay_in_the_language(self) -> None:
        self.app.ctx.template_environment.loader.mapping.update(RESET_TEMPLATES)
        flow = make_reset_flow()
        self.install(flow, "reset")

        page = self.call("/account/reset", "GET", self.get("/zh-hans/account/reset")).body.decode()
        self.assertEqual(["/zh-hans/account/login", "/zh-hans/account/reset", "24", "/zh-hans/account/reset"], page.split("|")[1:5])
        signed_in = self.call("/account/reset", "GET", self.get("/zh-hans/account/reset", session=FakeSession(user_id=5, is_active=True)))
        self.assertEqual("/zh-hans/", signed_in.headers["Location"])

        request = self.submit("/zh-hans/account/reset", {"email": "mia@example.com"})
        request.client_ip = "203.0.113.9"
        limited = self.call("/account/reset", "POST", request)
        self.assertEqual((429, "/zh-hans/account/reset"), (limited.status, limited.body.decode().split("|")[4]))

        confirm = "/account/reset/<uidb64:str>/<token:str>"
        user = User(id=7, username="mia")
        with patch.object(PasswordResetFlow, "verify", AsyncMock(return_value=user)):
            body = self.call(confirm, "GET", self.get("/zh-hans/account/reset/x/y"), uidb64="x", token="y").body.decode()
        self.assertIn("/zh-hans/account/reset/x/y", body)

        with patch.object(PasswordResetFlow, "generator", return_value=SimpleNamespace(make_token=lambda _user: "t")):
            self.assertIn("/zh-hans/account/reset/", flow.reset_url(user, language="zh-Hans"))
            self.assertNotIn("zh-Hans", flow.reset_url(user, language="en"))

    def test_the_steps_of_a_reset_lead_to_each_other_in_the_language(self) -> None:
        self.app.ctx.template_environment.loader.mapping.update(RESET_TEMPLATES)
        self.install(make_reset_flow(rate_limiter=SimpleNamespace(is_rate_limited=AsyncMock(return_value=False))), "reset")
        user = User(id=7, username="mia", email="mia@example.com", password_hash="", is_active=True)
        spawned: list[Any] = []
        self.app.ctx.tasks = SimpleNamespace(spawn=lambda job, *args, **options: spawned.append(job(*args, **options)))

        request = self.submit("/zh-hans/account/reset", {"email": "mia@example.com"})
        request.ctx.locale = "zh-Hans"
        with (
            patch("oldman.web.auth.password_reset.get_user_by_email", AsyncMock(return_value=user)),
            patch("oldman.web.auth.password_reset.send_templated_mail", AsyncMock(return_value=1)) as sent,
        ):
            asked = self.call("/account/reset", "POST", request)
            asyncio.run(spawned.pop())
        self.assertEqual("/zh-hans/account/reset/sent", asked.headers["Location"])
        assert sent.await_args is not None
        self.assertEqual("zh-Hans", sent.await_args.kwargs["language"])
        self.assertIn("/zh-hans/account/reset/", sent.await_args.args[1]["reset_url"])

        chosen = self.submit("/zh-hans/account/reset/x/y", {"password": "NewPass2026", "confirm_password": "NewPass2026"})
        with (
            patch.object(PasswordResetFlow, "verify", AsyncMock(return_value=user)),
            patch.object(PasswordResetFlow, "complete", AsyncMock()) as complete,
        ):
            done = self.call("/account/reset/<uidb64:str>/<token:str>", "POST", chosen, uidb64="x", token="y")
        complete.assert_awaited_once()
        self.assertEqual("/zh-hans/account/reset/done", done.headers["Location"])

    def test_the_own_account_pages_stay_in_the_language(self) -> None:
        self.app.ctx.template_environment.loader.mapping.update(ACCOUNT_TEMPLATES)
        make_account_flow().register_routes(cast(Any, self.app), template_prefix="account")

        page = self.call("/me", "GET", self.get("/zh-hans/me", session=member_session())).body.decode()
        self.assertEqual("session|mia|/zh-hans/me|/zh-hans/me/password-modal|/zh-hans/signout", page)
        with patch("oldman.web.auth.account.render_session_password_modal", AsyncMock()) as modal:
            self.call("/me/password-modal", "GET", self.get("/zh-hans/me/password-modal", session=member_session()))
        assert modal.await_args is not None
        self.assertEqual("/zh-hans/me/password", modal.await_args.kwargs["action"])

        form = {"current_password": "OldPass2026", "password": "NewPass2026", "confirm_password": "NewPass2026"}
        request = make_post_request(cast(Any, self.app), path="/zh-hans/me/password", session=member_session(), accept="application/json", form=form)
        user = User(id=7, username="mia")
        with (
            patch("oldman.web.auth.user_session.get_user_by_id", AsyncMock(return_value=user)),
            patch("oldman.auth.password_validation._auth_settings", return_value=AuthSettings()),
            patch("oldman.web.auth.user_session.check_user_password", AsyncMock(return_value=True)),
            patch("oldman.web.auth.user_session.change_user_password", AsyncMock(return_value=user)),
            patch("oldman.web.auth.user_session.revoke_user_logins", AsyncMock(return_value=True)),
        ):
            changed = self.call("/me/password", "POST", routed(request))
        self.assertEqual("/zh-hans/signin", json.loads(changed.body)["actions"][-1]["url"])


class BuiltURLTest(LanguagePathTestCase):
    def test_only_the_path_of_a_page_takes_a_prefix(self) -> None:
        """A prefix before the scheme is no address, and static files have no language."""
        app = OldmanServer("language_paths")

        async def item(request: Any, number: int) -> None:
            del request, number

        app.add_route(cast(Any, item), "/items/<number:int>", name="item")
        app.static("/static", "tests", name="static")
        app.static("/media", "tests", name="media")
        app.finalize()

        self.assertEqual("/zh-hans/items/7", translation.build_url(app, "item", "zh-Hans", number=7))
        external = translation.build_url(app, "item", "zh-Hans", number=7, _external=True, _scheme="https", _server="example.com")
        self.assertEqual("https://example.com/zh-hans/items/7", external)
        self.assertEqual("/static/a.css", translation.build_url(app, "static", "zh-Hans", filename="a.css"))
        self.assertEqual("/media/a.jpg", translation.build_url(app, "media", "zh-Hans", filename="a.jpg"))


class SwitchURLTest(LanguagePathTestCase):
    def test_a_language_link_never_leaves_the_site(self) -> None:
        """A browser reads a path that starts with two slashes, or a slash and a backslash, as another host."""
        for path in ("//evil.example", "/en//evil.example", "/\\evil.example", "/zh-hans/\\/evil.example"):
            for path_mode in (True, False):
                url = language_switch_url(self.get(path), "en", default_language="en", use_i18n_path=path_mode)
                self.assertEqual("/evil.example", url, (path, path_mode))

    def test_the_template_switcher_uses_the_same_links(self) -> None:
        extension = I18nExtension(self.app.ctx.template_environment)
        html = str(asyncio.run(extension._render_lang_switcher(self.get("//evil.example"))))
        self.assertNotIn('"//evil.example', html)
        self.assertIn("/zh-hans/evil.example", html)


if __name__ == "__main__":
    unittest.main()
