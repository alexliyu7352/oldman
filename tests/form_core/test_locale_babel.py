# Adapted from WTForms 3.2.2 (tag 3.2.2 of pallets-eco/wtforms), ported from pytest to unittest.
# Original path: tests/test_locale_babel.py.
# BSD 3-Clause notice: LICENSES/WTForms-BSD-3-Clause.txt.

import asyncio
from decimal import ROUND_UP, Decimal
from typing import Any, cast

from babel.numbers import get_group_symbol

from oldman.web.components.forms._core import Form
from oldman.web.components.forms._core.fields import DecimalField, FieldList
from oldman.web.components.forms._core.utils import unset_value
from tests.form_core.support import DummyPostData, UpstreamTestCase, raises


class F(Form):
    class Meta:
        locales = ["hi_IN", "en_US"]

        def get_translations(self, form):
            return None

    a = DecimalField(use_locale=True)


def _format_test(expected, val, locales: Any = unset_value):
    meta = None
    if locales is not unset_value:
        meta = {"locales": locales}
    form = F(meta=meta, a=Decimal(val))
    assert form.a._value() == expected


def _parse_test(raw_val, expected, locales: Any = unset_value):
    meta = None
    if locales is not unset_value:
        meta = {"locales": locales}
    form = F(DummyPostData(a=raw_val), meta=meta)
    assert asyncio.run(form.validate()), f"Expected value {raw_val} to parse as a decimal, instead got {form.a.errors}"
    assert form.a.data == expected


def _fail_parse(raw_val, expected_error, locales: Any = unset_value):
    meta = None
    if locales is not unset_value:
        meta = {"locales": locales}
    form = F(DummyPostData(a=raw_val), meta=meta)
    assert not asyncio.run(form.validate())
    assert form.a.errors[0] == expected_error


class TestLocaleBabel(UpstreamTestCase):
    fixture_functions = {}

    def test_typeerror(self):

        def build(**kw):
            form = F()
            # Oldman: builds a bound field directly, as binding does; FieldOptions leaves the binding keywords out.
            cast(Any, DecimalField)(use_locale=True, name="a", _form=form, _translations=form.meta.get_translations(form), **kw)

        with raises(TypeError):
            build(places=2)
        with raises(TypeError):
            build(rounding=ROUND_UP)

    def test_formatting(self):
        val = Decimal("123456.789")
        neg = Decimal("-5.2")
        _format_test("1,23,456.789", val)
        _format_test("-12,52,378.2", "-1252378.2")
        _format_test("123,456.789", val, ["en_US"])
        _format_test("-5.2", neg, ["en_US"])
        _format_test("123.456,789", val, ["es_ES"])
        _format_test("123.456,789", val, ["de_DE"])
        _format_test("-5,2", neg, ["de_DE"])
        # Babel's data decides the Swiss separator: ’ up to 2.18, ' from 2.19.
        _format_test(f"-12{get_group_symbol('de_CH')}345.2", "-12345.2", ["de_CH"])

    def test_parsing(self):
        expected = Decimal("123456.789")
        swiss = get_group_symbol("de_CH")
        _parse_test("1,23,456.789", expected)
        _parse_test("1,23,456.789", expected, ["en_US"])
        _parse_test("1.23.456,789", expected, ["de_DE"])
        _parse_test(f"1{swiss}23{swiss}456.789", expected, ["de_CH"])
        _fail_parse("1,23,456.5", "Not a valid decimal value.", ["de_DE"])
        _fail_parse("1.234.567,5", "Not a valid decimal value.", ["en_US"])

    # Oldman: a locale-aware entry of a list is bound with the list's meta and no form; reading the locale
    # from kwargs["_form"] failed on it with AttributeError.
    def test_list_entries_parse_with_the_form_locale(self):
        class G(F):
            amounts = FieldList(DecimalField(use_locale=True), min_entries=1)

        form = G(DummyPostData({"a": ["1"], "amounts-0": ["1,23,456.789"]}))
        assert asyncio.run(form.validate()), form.errors
        assert form.amounts.data == [Decimal("123456.789")]
