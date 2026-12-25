"""Addresses the framework hands out while language-prefixed paths are on."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs

from oldman_server import OldmanServer

import oldman.conf as conf
from oldman.i18n.registry import LanguageRegistry
from oldman.web.i18n import language_switch_url, translation
from oldman.web.i18n.paths import rewrite_language_prefix
from oldman.web.security.csrf import StatelessCSRFManager
from oldman.web.template.i18n_extension import I18nExtension
from tests.test_oldman_admin_runtime import FakeSession, make_request, runtime_settings
from tests.test_oldman_web_auth_login_flow import RoutesApp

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

        self.assertEqual("/zh-Hans/items/7", translation.build_url(app, "item", "zh-Hans", number=7))
        external = translation.build_url(app, "item", "zh-Hans", number=7, _external=True, _scheme="https", _server="example.com")
        self.assertEqual("https://example.com/zh-Hans/items/7", external)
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
        self.assertIn("/zh-Hans/evil.example", html)


if __name__ == "__main__":
    unittest.main()
