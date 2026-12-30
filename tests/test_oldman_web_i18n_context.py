"""Shared language and CSRF template helpers."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from oldman_server import OldmanServer, Request
from oldman_server.compat import Header

import oldman.conf as conf
from oldman.i18n.registry import LanguageRegistry
from oldman.web.i18n import TranslationService, current_language, language_menu_items, language_registry
from oldman.web.security.csrf import csrf_token_for

LANGUAGES = {
    "en": {"aliases": ["en-US"], "name": "English", "flag": "oldman/images/flags/us.svg"},
    "zh-Hans": {"aliases": ["zh-CN"], "name": "简体中文", "flag": "oldman/images/flags/cn.svg"},
}


def fake_settings(*, use_i18n: bool = True, use_i18n_path: bool = False, cookie_name: str = "preferred_language") -> Any:
    return SimpleNamespace(
        i18n=SimpleNamespace(use_i18n=use_i18n, languages=LANGUAGES, default_language="en", use_i18n_path=use_i18n_path, cookie_name=cookie_name),
        web=SimpleNamespace(static=SimpleNamespace(url="/static")),
    )


def request_with(*, locale: str = "", cookies: dict[str, str] | None = None, path: str = "/users", query: str = "") -> Any:
    return SimpleNamespace(ctx=SimpleNamespace(locale=locale, clean_path=path), cookies=cookies or {}, path=path, query_string=query)


class LanguageContextTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(conf.__dict__, {"settings": fake_settings()}))

    def test_current_language_prefers_the_request_locale_then_the_cookie_then_the_default(self) -> None:
        self.assertEqual("zh-Hans", current_language(request_with(locale="zh-CN", cookies={"preferred_language": "en"})))
        self.assertEqual("zh-Hans", current_language(request_with(cookies={"preferred_language": "zh-CN"})))
        # Only the configured cookie (i18n.cookie_name) counts; the old second name is not read.
        self.assertEqual("en", current_language(request_with(cookies={"lang": "zh-Hans"})))
        self.assertEqual("en", current_language(request_with(cookies={"preferred_language": "fr"})))
        self.assertEqual("en", current_language(None))

    def test_the_cookies_are_not_read_when_the_request_knows_its_language(self) -> None:
        class KnowsItsLanguage:
            ctx = SimpleNamespace(locale="zh-Hans")

            @property
            def cookies(self) -> Any:
                raise AssertionError("the cookies were read")

        self.assertEqual("zh-Hans", current_language(KnowsItsLanguage()))

    def test_menu_items_carry_flags_current_marker_and_switch_urls(self) -> None:
        items = language_menu_items(request_with(locale="zh-Hans", query="lang=en&page=2"))

        self.assertEqual(["en", "zh-Hans"], [item["code"] for item in items])
        self.assertEqual(("简体中文", ["zh-CN"], True), (items[1]["name"], items[1]["aliases"], items[1]["is_current"]))
        self.assertFalse(items[0]["is_current"])
        self.assertTrue(items[1]["flagUrl"].startswith("/static/"))
        # The stale ?lang= override is dropped; without i18n paths both point at the same page.
        self.assertEqual(["/users?page=2", "/users?page=2"], [item["url"] for item in items])

        with patch.dict(conf.__dict__, {"settings": fake_settings(use_i18n_path=True)}):
            urls = [item["url"] for item in language_menu_items(request_with(locale="en"))]
        self.assertEqual(["/users", "/zh-hans/users"], urls)

    def test_an_accept_language_header_names_the_first_configured_language(self) -> None:
        registry = LanguageRegistry(LANGUAGES)
        for header, expected in {
            "zh-CN,zh;q=0.9,en;q=0.8": "zh-Hans",
            "fr-FR, fr;q=0.9, en-GB;q=0.8, zh-CN;q=0.7": "en",
            "EN_us": "en",
            "fr, *;q=0.5": "",
            " ;q=1,,": "",
            "": "",
        }.items():
            with self.subTest(header):
                self.assertEqual(expected, registry.accepted(header))

    def test_a_language_is_parsed_once_however_many_requests_name_it(self) -> None:
        """Every page of a site asks; Babel takes tens of microseconds to parse one code, a known or an unknown one."""
        from oldman.i18n import registry as module

        registry = LanguageRegistry(LANGUAGES)
        with patch.object(module, "canonical_language_code", side_effect=module.canonical_language_code) as parsed:
            for _ in range(3):
                self.assertEqual("en", registry.accepted("tlh;q=1,en-AU;q=0.4"))
                self.assertEqual("", registry.resolve("tlh"))
                self.assertEqual("zh-Hans", registry.resolve("zh-cn"))
        self.assertLessEqual({call.args[0] for call in parsed.call_args_list}, {"tlh", "en-AU", "en", "zh-cn"})
        self.assertEqual(len({call.args[0] for call in parsed.call_args_list}), parsed.call_count)

    def test_a_site_without_languages_keeps_its_registry(self) -> None:
        with patch.dict(conf.__dict__, {"settings": fake_settings(use_i18n=False)}):
            self.assertIs(language_registry(request_with(locale="de")), language_registry(request_with(locale="de")))

    def test_registry_falls_back_to_one_language_without_i18n(self) -> None:
        with patch.dict(conf.__dict__, {"settings": fake_settings(use_i18n=False)}):
            registry = language_registry(request_with(locale="de"))
            self.assertEqual(["de"], list(registry.codes))
            self.assertEqual("de", current_language(request_with(locale="de")))
            self.assertEqual(1, len(language_menu_items(request_with(locale="de"))))

    def test_get_locale_honours_the_preferred_language_cookie(self) -> None:
        service = cast(Any, TranslationService).__wrapped__()
        service.registry = LanguageRegistry(LANGUAGES)
        service.default_language = "en"
        service.is_initialized = True
        request = SimpleNamespace(ctx=SimpleNamespace(), args={}, cookies={"preferred_language": "zh-CN"}, headers={})

        self.assertEqual("zh-Hans", service.get_locale(request))

    def test_the_language_of_a_request_comes_from_the_first_place_that_names_a_configured_one(self) -> None:
        service = cast(Any, TranslationService).__wrapped__()
        service.registry = LanguageRegistry(LANGUAGES)
        service.default_language = "en"
        service.is_initialized = True
        app = OldmanServer("language_of_a_request")
        self.addCleanup(OldmanServer.unregister_app, app)
        for address, headers, expected in (
            (b"/", {}, "en"),
            (b"/", {"accept-language": "zh-CN,en;q=0.5"}, "zh-Hans"),
            (b"/", {"accept-language": "zh-CN", "cookie": "preferred_language=en"}, "en"),
            (b"/", {"accept-language": "zh-CN", "cookie": "preferred_language=xx; other=en"}, "zh-Hans"),
            (b"/", {"accept-language": "zh-CN", "cookie": "preferred_language="}, "zh-Hans"),
            (b"/?lang=zh-CN", {"cookie": "preferred_language=en"}, "zh-Hans"),
            (b"/?lang=xx", {"cookie": "preferred_language=zh-CN"}, "zh-Hans"),
            (b"/?lang=", {"accept-language": "zh-CN"}, "zh-Hans"),
        ):
            with self.subTest(address=address, headers=headers):
                self.assertEqual(expected, service.get_locale(Request(address, Header(headers), "1.1", "GET", cast(Any, None), app)))

    def test_a_renamed_language_cookie_is_the_one_read(self) -> None:
        cookies = {"site_language": "zh-CN", "preferred_language": "en"}
        service = cast(Any, TranslationService).__wrapped__()
        service.registry = LanguageRegistry(LANGUAGES)
        service.default_language = "en"
        service.is_initialized = True
        with patch.dict(conf.__dict__, {"settings": fake_settings(cookie_name="site_language")}):
            self.assertEqual("zh-Hans", current_language(request_with(cookies=cookies)))
            self.assertEqual("zh-Hans", service.get_locale(SimpleNamespace(ctx=SimpleNamespace(), args={}, cookies=cookies, headers={})))


class CsrfTokenForTest(unittest.TestCase):
    def test_token_comes_from_the_installed_manager_or_is_empty(self) -> None:
        manager = SimpleNamespace(generate_token=lambda request: f"token-for-{request.path}")
        self.assertEqual("token-for-/x", csrf_token_for(SimpleNamespace(app=SimpleNamespace(ctx=SimpleNamespace(csrf=manager)), path="/x")))
        self.assertEqual("", csrf_token_for(SimpleNamespace(app=SimpleNamespace(ctx=SimpleNamespace()))))
        self.assertEqual("", csrf_token_for(None))


if __name__ == "__main__":
    unittest.main()
