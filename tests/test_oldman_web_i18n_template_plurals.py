"""Plural translations in templates, rendered through the environment the Web i18n service prepares."""

from __future__ import annotations

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from babel.messages.catalog import Catalog
from babel.messages.mofile import write_mo
from jinja2 import Environment

from oldman.conf.schemas import I18nConfig
from oldman.i18n import bind_translations, reset_translations
from oldman.web.i18n import TranslationService

MESSAGES = {
    ("%(count)s reply", "%(count)s replies"): ("%(count)s 条回复",),
    ("%(num)s reply by %(who)s", "%(num)s replies by %(who)s"): ("%(who)s 的 %(num)s 条回复",),
    ("%(num)s%% of one", "%(num)s%% of them"): ("其中的 %(num)s%%",),
}


class TemplatePluralTest(unittest.TestCase):
    """ngettext() used to fill in `num` before Jinja filled in the variables of the tag, and any other name raised KeyError."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target = Path(directory.name) / "zh_Hans/LC_MESSAGES/messages.mo"
        target.parent.mkdir(parents=True)
        catalog = Catalog(locale="zh_Hans")
        for message, translated in MESSAGES.items():
            catalog.add(message, translated)
        compiled = BytesIO()
        write_mo(compiled, catalog)
        target.write_bytes(compiled.getvalue())

        self.environment = Environment(autoescape=True)
        self.service = cast(Any, TranslationService).__wrapped__()
        config = I18nConfig.model_validate({"use_i18n": True, "default_language": "en", "languages": {"en": {}, "zh-Hans": {}}})
        self.service.initialize(
            cast(Any, SimpleNamespace(ctx=SimpleNamespace(template_environment=self.environment))), config, catalog_roots=[directory.name]
        )

    def render(self, source: str, language: str, **variables: Any) -> str:
        token = bind_translations(self.service.get_translations(language))
        try:
            return self.environment.from_string(source).render(**variables)
        finally:
            reset_translations(token)

    def test_the_variables_of_a_plural_tag_can_have_any_name(self) -> None:
        source = "{% trans count=n %}{{ count }} reply{% pluralize %}{{ count }} replies{% endtrans %}"
        self.assertEqual("1 reply", self.render(source, "en", n=1))
        self.assertEqual("3 replies", self.render(source, "en", n=3))
        self.assertEqual("3 条回复", self.render(source, "zh-Hans", n=3))

    def test_every_variable_is_filled_in_and_escaped(self) -> None:
        source = "{% trans num=n, who=who %}{{ num }} reply by {{ who }}{% pluralize %}{{ num }} replies by {{ who }}{% endtrans %}"
        self.assertEqual("3 replies by &lt;i&gt;", self.render(source, "en", n=3, who="<i>"))
        self.assertEqual("&lt;i&gt; 的 3 条回复", self.render(source, "zh-Hans", n=3, who="<i>"))

    def test_a_percent_sign_stays(self) -> None:
        source = "{% trans num=n %}{{ num }}% of one{% pluralize %}{{ num }}% of them{% endtrans %}"
        self.assertEqual("3% of them", self.render(source, "en", n=3))
        self.assertEqual("其中的 3%", self.render(source, "zh-Hans", n=3))

    def test_a_direct_call_fills_in_the_variables_it_is_given(self) -> None:
        source = "{{ ngettext('%(count)s reply', '%(count)s replies', n, count=n) }}"
        self.assertEqual("3 replies", self.render(source, "en", n=3))
        self.assertEqual("3 条回复", self.render(source, "zh-Hans", n=3))


if __name__ == "__main__":
    unittest.main()
