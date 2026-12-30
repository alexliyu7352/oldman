"""Templates render the same as with Jinja's own asynchronous environment, and do only the work and the waiting a page needs."""

from __future__ import annotations

import functools
import gc
import itertools
import marshal
import os
import sys
import tempfile
import traceback
import unittest
import weakref
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import CodeType, SimpleNamespace
from typing import Any
from unittest import mock

from jinja2 import (
    DictLoader,
    Environment,
    ModuleLoader,
    StrictUndefined,
    UndefinedError,
    pass_context,
    pass_environment,
    pass_eval_context,
    select_autoescape,
)
from jinja2.nodes import EvalContext
from jinja2.runtime import Context
from markupsafe import Markup
from markupsafe._speedups import _escape_inner

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.i18n.catalogs import LoadedTranslations
from oldman.i18n.translations import current_translations, gettext
from oldman.web.template import _environment, app_template_environment, default_template_environment
from oldman.web.template._environment import Passages, Segment, TemplateEnvironment, escape_text

TEMPLATES = {
    "layout.html": "<title>{% block title %}Site{% endblock %}</title>{% for n in rows %}{% block row scoped %}[{{ n }}]{% endblock %}{% endfor %}{% block body %}{% endblock %}!",
    "child.html": "{% extends 'layout.html' %}{% block title %}<{{ super() }}> {{ name }}{% endblock %}{% block body %}{{ self.title() }}{{ slow(name) }}{% endblock %}",
    "grandchild.html": "{% extends 'child.html' %}{% block body %}{{ super() }}+{{ super.super() }}{% endblock %}",
    "maybe_child.html": "{% if parent %}{% extends parent %}{% endif %}{% block title %}own{% endblock %} tail",
    "macros.html": "{% macro cell(value, kind='td') %}<{{ kind }}>{{ value }}{{ caller() if caller else '' }}</{{ kind }}>{% endmacro %}{% set shared = 'x' %}",
    "counter.html": "<{{ loop.index }} of {{ loop.length }}>",
    "failing.html": "\n{% block part %}{{ fails() }}{% endblock %}",
    "part.html": "({{ name }}{{ loop_value }}{{ slow('part') }})",
    "said_macros.html": "{{ _('Top') }}{% macro title() %}<b>{{ _('Email') }}</b>{% endmacro %}{% macro rows_of(rows) %}{% for n in rows %}{{ _('Save') }}{{ caller() }}{% endfor %}{% endmacro %}",
    "said.html": "({{ _('Email') }}: {{ name }})",
}
CASES = {
    "text": "plain <b>text</b>",
    "nothing": "",
    "values": "{{ name }} {{ user.name }} {{ data.key }} {{ data['key'] }} {{ rows[1:] }} {{ missing }} {{ user.missing }} {{ 1 + 2 }} {{ markup() }}",
    "dictionaries": "{{ row.name }}{{ row.items() | length }}{{ row.absent }}{{ row.keys() | list }}{{ row.inner.name }}{{ row['name'] }}{{ row.nothing }}{{ user.row.name }}{{ data.absent }}{{ odd.name }}{{ odd.own }}",
    "what is written as it is": "{% for v in written %}{{ v }}|{% endfor %}{{ yes }}{{ 1.5 }}{{ -3 }}{{ none }}{{ words() }}{{ [unsafe] }}",
    "functions": "{{ kinds.plain(1, b=2) }}{{ kinds.plain(unsafe, b=row.name) }}{{ kinds.plain(*rows[:1], **{'b': 3}) }}{{ kinds.context(1) }}{{ kinds.evaluation() }}{{ kinds.environment() }}{{ kinds.built_in(rows) }}{{ kinds.partial(4) }}{{ kinds.callable(5) }}{{ kinds.marked.method() }}{{ kinds.marked.of_class(6) }}",
    "function called more than once": "{{ words() }}{{ words() }}{% for n in rows %}{{ words() }}{{ of_context(n) }}{% endfor %}{{ of_context(4) }}{% macro at(n) %}{{ words() }}{{ of_context(n) }}{% endmacro %}{{ at(5) }}",
    "function set to another between calls": "{{ words() }}{% if yes %}{% set words = of_context %}{% endif %}{{ words(1) }}{% block later %}{{ words(2) }}{% endblock %}",
    "texts the template chooses from": "{{ '<a>' if yes else '&' }}{{ '<a>' if none else ('&' if none else '\"') }}{{ '<a>' if none }}{{ '<a>' if yes else unsafe }}{{ ('<a>', '&', 'c')[yes:] }}{% for n in rows %}{{ loop.cycle('<a>', '&') }}{{ loop.cycle('<a>', '&' if n == 2 else '>') }}{% endfor %}{% autoescape false %}{{ '<a>' if yes else '&' }}{% endautoescape %}",
    "attributes": "{{ user.name }}{{ user.both }}{{ user.only_item }}{{ user.absent }}{{ user.refused }}{{ odd.absent }}{{ rows.absent }}{{ missing.name if missing }}",
    "texts one after another": "{{ name }}a{% with %}<b>{% endwith %}c{{ user.name }}",
    "more values in a row than one Segment takes": "{{ name }}, {{ user.name }}; " * 70,
    "values of an outer loop": "{% for outer in [user, row] %}{% for n in rows %}<{{ outer.name }}{{ outer.absent }}>{% endfor %}{% endfor %}",
    "context of a function inside a loop": "{% for n in rows %}{% set mine = n %}{{ kinds.context(n) }}{% endfor %}{% block inner %}{% set mine = 'b' %}{{ kinds.context(0) }}{% endblock %}",
    "keywords of Python as arguments": "{% for n in rows %}{{ kinds.keywords(class='x', n=n) }}{% endfor %}{% block kept %}{{ kinds.keywords(for='y') }}{% endblock %}",
    "calls within calls": "{{ kinds.plain(kinds.plain(kinds.plain(1)), b=kinds.context(slow(2))) }}{{ user.method(user.method(name)).upper() }}{{ user.method('x').join(['a', 'b']) }}",
    "async calls": "{{ slow(name) }} {{ slow(slow(name)) }} {{ slow(name) | upper }} {{ (slow(name) ~ '!') }} {{ user.later }} {{ data.later }}",
    "async results in conditions": "{% if slow('') %}yes{% elif slow('x') %}elif{% else %}no{% endif %} {{ 'a' if slow('') else 'b' }}",
    "async filter and test": "{{ name | shout }} {{ 'yes' if name is loud else 'no' }} {{ rows | map('string') | join('-') }} {{ rows | sum }}",
    "generator filters": "{{ rows | select('odd') | list }} {{ things() | map('upper') | join(',') }} {{ rows | groupby(attribute='real') | list | length }}",
    "loop": "{% for n in rows %}{{ loop.index }}/{{ loop.length }}:{{ n }}{{ loop.cycle('a', 'b') }}{{ loop.changed(n) }}{{ loop.previtem }}{{ loop.nextitem }}{{ ',' if not loop.last }}{% else %}none{% endfor %}",
    "counted loop": "{% for n in rows %}{{ loop.index }}{{ loop.index0 * 2 }}{{ loop.first }}{{ n }}{{ loop.cycle('<a>', row.name, slow(n)) }}{{ ',' if not loop.first }}{% else %}none{% endfor %}{% for a, b in pairs %}{{ loop.index }}{{ a }}{{ b }}{% endfor %}{% for n in [] %}{{ loop.index }}{% else %}none{% endfor %}{% for n in absent %}{{ loop.index }}{% endfor %}",
    "counted loops within each other": "{% for a, b in pairs %}{{ loop.index }}{% for n in rows %}{{ loop.index0 }}{{ loop.cycle(a, n) }}{% if loop.first %}{{ b }}{% endif %}{% endfor %}{{ loop.cycle('x', loop.cycle(loop.index, 'y')) }}{% endfor %}",
    "counted loop read by what is defined in it": "{% from 'macros.html' import cell %}{% for n in rows %}{% macro at() %}{{ loop.index }}{% endmacro %}{{ at() }}{% call cell(n) %}{{ loop.cycle('a', 'b') }}{% endcall %}{% for t in rows if t > loop.index0 %}{{ t }}{% endfor %}{% endfor %}",
    "counted loop in a block, over what a filter or a function gives": "{% block part %}{% for n in rows | sort(reverse=true) %}{{ loop.index }}{{ n }}{{ loop.cycle('a', 'b') }}{% endfor %}{% for t in things() %}{{ loop.index }}{{ t }}{% endfor %}{% for t in stream() %}{{ loop.index }}{{ t }}{% endfor %}{% for t in later_list() %}{{ loop.first }}{{ t }}{% endfor %}{% endblock %}",
    "loop handed on, or asked for more than a number": "{% for n in rows %}{{ loop.index }}{% include 'counter.html' %}{% endfor %}{% for n in rows %}{{ loop.cycle(*rows) }}{{ loop.index }}{% endfor %}{% for n in rows %}{{ loop['index'] }}{{ loop.absent }}{{ loop.index }}{% endfor %}{% for n in rows %}{% set mine = loop %}{{ mine.index }}{{ loop.first }}{% endfor %}{% for n in rows %}{% set turn = loop.cycle %}{{ turn('a', 'b') }}{% endfor %}{% for node in tree recursive %}{{ loop.index }}{{ node.name }}{% endfor %}",
    "conditions the template settles": "{% if false %}a{% else %}b{% endif %}{% if 0 %}a{% endif %}{% block part %}{% if false %}{{ name }}{% else %}{{ user.name }}{% endif %}{% if none %}a{% elif true %}{{ n }}{% endif %}{% endblock %}",
    "blocks that write nothing, one piece, and more": "{% block none %}{% endblock %}{% block unset %}{% set a = name %}{% endblock %}{% block one %}{{ unsafe }}{% endblock %}{% block html %}{{ markup() }}{% endblock %}{% block text %}<b>{% endblock %}{% block more %}{{ name }}{% if yes %}{{ slow(name) }}{% endif %}{% endblock %}",
    "names only a macro of a block uses": "{% block part %}{% macro at(n) %}{{ missing }}{{ n }}{{ name }}{{ 'a' if none }}{% endmacro %}{{ at(1) }}{% endblock %}{% block mine %}{% set n = 5 %}{% macro of() %}{{ n }}{% endmacro %}{{ of() }}{% endblock %}",
    "simple loop": "{% for n in rows %}{{ n }}{% endfor %}{% for a, b in pairs %}{{ a }}{{ b }}{% endfor %}{% for n in [] %}{% else %}none{% endfor %}",
    "filtered loop": "{% for n in rows if n > 1 %}{{ n }};{% endfor %}{% for n in rows if n is odd %}{{ loop.index }}{{ n }};{% else %}none{% endfor %}",
    "condition the loop itself changes": "{% set seen = namespace(n=0) %}{% for n in rows if seen.n < 2 %}{% set seen.n = seen.n + 1 %}{{ loop.index }}{{ n }};{% endfor %}",
    "loop over a generator": "{% for t in things() %}{{ t }}{% endfor %}{% for t in things() %}{{ loop.index }}{{ t }}{{ loop.length }}{% endfor %}",
    "loop over an async iterable": "{% for t in stream() %}{{ t }}{% endfor %}{% for t in stream() if t != 'a' %}{{ loop.index }}{{ t }}{{ loop.last }}{% endfor %}",
    "loop over an awaited list": "{% for t in later_list() %}{{ t }}{% endfor %}{% for t in later_list() %}{{ loop.revindex }}{{ t }}{% endfor %}",
    "nested loops": "{% for a, b in pairs %}{% set outer = loop %}{% for n in rows %}{{ outer.index }}{{ loop.index }}{{ a }}{{ n }}{{ slow(n) }}{% endfor %}{% endfor %}",
    "recursive loop": "{% for node in tree recursive %}<{{ node.name }}{{ loop.depth }}{% if node.children %}{{ loop(node.children) }}{% endif %}>{% endfor %}",
    "macro": "{% from 'macros.html' import cell, shared %}{{ cell(name) }}{{ cell(slow(name), kind='th') }}{% call cell('x') %}{{ slow(name) }}{% endcall %}{{ shared }}",
    "module": "{% import 'macros.html' as m with context %}{{ m.cell(1) }}{{ m.shared }}",
    "include": "{% for n in rows %}{% set loop_value = n %}{% include 'part.html' %}{% endfor %}{% include 'part.html' without context %}{% include 'absent.html' ignore missing %}",
    "set, with and filter blocks": "{% set text %}{{ slow(name) }}{% for n in rows %}{{ n }}{% endfor %}{% endset %}{{ text }}{% with n = slow(1) %}{{ n }}{% endwith %}{% filter upper %}{{ slow(name) }}{% endfilter %}",
    "namespace": "{% set ns = namespace(total=0) %}{% for n in rows %}{% set ns.total = ns.total + n %}{% endfor %}{{ ns.total }}",
    "autoescape": "{% autoescape false %}{{ unsafe }}{{ slow(unsafe) }}{% endautoescape %}{{ unsafe }}{{ slow(unsafe) }}{{ unsafe | safe }}",
    "inheritance": "{% extends 'grandchild.html' %}",
    "parent another environment compiled": "{% extends foreign %}{% block title %}{{ super() }}{{ slow(name) }}{% endblock %}{% block body %}{{ self.title() }}{% include foreign_part %}{% endblock %}",
    "chosen parent": "{% set parent = 'layout.html' %}{% include 'maybe_child.html' %}{% set parent = none %}{% include 'maybe_child.html' %}",
}


#: Templates with messages, each rendered with the framework's ``_`` and with others.
MESSAGES = {
    "messages": "<h1>{{ _('Email') }}</h1> {{ _('Save') }}, {{ _('a <b> & c') }}{{ _('100%') }}{{ _('') }}",
    "between values": "{{ name }} {{ _('Email') }} {{ user.name }}{{ _('Save') }}{{ row.name }}",
    "in a loop, a macro, a block and an include": "{% for n in rows %}<p>{{ _('Email') }}{{ n }}</p>{% endfor %}{% macro m(n) %}{{ _('Save') }}{{ n }}{% endmacro %}{{ m(1) }}{% block b %}[{{ _('Email') }}]{% for n in rows %}{% set mine = n %}{{ _('Save') }}{% endfor %}{% endblock %}{% include 'said.html' %}{% include 'said.html' without context %}",
    "only in a loop and a macro": "{% for n in rows %}{{ _('Email') }}{% endfor %}{% for n in rows %}{{ _('Save') }}{% endfor %}{% macro m() %}{% for n in rows %}{{ _('Save') }}{% endfor %}{% endmacro %}{{ m() }}",
    "in scopes next to each other": "{% with n = 1 %}{{ _('Email') if n }}{% endwith %}{% for n in rows %}{{ _('Save') }}{% endfor %}",
    "in scopes within each other": "{% block b %}{% with n = 1 %}{{ _('Email') if n }}{% for n in rows %}{% filter upper %}{{ _('Save') }}{% endfilter %}{% endfor %}{% endwith %}{% with n = 2 %}{{ _(name) }}{% endwith %}{% endblock %}",
    "chosen": "{{ _('Email') if yes else _('Save') }}{{ _('Email') if none else '<x>' }}{{ _('Email') if none }}{{ _('Email') if none else (_('Save') if yes else name) }}{{ name if yes else _('Save') }}",
    "used otherwise": "{{ _(name) }}{{ _('Email') | upper }}{{ _('Email') ~ '<' }}{{ slow(_('Email')) }}{% set t = _('Save') %}{{ t }}{% if _('Save') %}yes{% endif %}{{ _('Email').lower() }}",
    "in macros of another file, which Jinja keeps": "{% import 'said_macros.html' as m %}{{ m.title() }}{% call m.rows_of(rows) %}{{ _('Email') }}{% endcall %}{% from 'said_macros.html' import title with context %}{{ title() }}",
    "texts one after another": "{{ _('Email') }}a{% with %}<b>{% endwith %}c{{ _('Save') }}",
    "next to a macro without any": "{% if yes %}{{ _('Email') }}{% endif %}{% macro m() %}x{% endmacro %}{{ m() }}",
    "in what is kept or escaped otherwise": "{% set kept %}<b>{{ _('Email') }}</b>{% endset %}{{ kept }}{% filter upper %}{{ _('Save') }}{% endfilter %}{% autoescape false %}{{ _('a <b> & c') }}{% endautoescape %}{% from 'macros.html' import cell %}{% call cell('x') %}{{ _('Email') }}{% endcall %}",
    "name set in the template": "{{ _('Email') }}{% block early %}{{ _('Email') }}{% endblock %}{% set _ = of_context %}{{ _('Email') }}{% block late %}{{ _('Save') }}{% endblock %}",
    "name set in a condition": "{% if yes %}{% set _ = slow %}{% endif %}{{ _('a <b> & c') }}",
    "name of a loop, an argument or a scope": "{% for _ in pairs %}{{ _[0] }}{% endfor %}{% for _ in [slow] %}{{ _('Email') }}{% endfor %}{% macro m(_) %}{{ _('Email') }}{% endmacro %}{{ m(slow) }}{% with _ = of_context %}{{ _('Email') }}{% endwith %}{{ _('Email') }}",
    "in an inherited page": "{% extends 'layout.html' %}{% block title %}{{ _('Email') }}{% endblock %}{% block body %}{{ self.title() }} {{ _('Save') }}{% endblock %}",
}


def loaded(messages: dict[str, str] | None = None) -> LoadedTranslations:
    """A catalog like those the framework reads from files."""
    catalog = LoadedTranslations()
    catalog._catalog = {"Email": "邮箱", "a <b> & c": "甲 <b> & 丙", "Save": "保存"} if messages is None else messages  # type: ignore[attr-defined]
    return catalog


@dataclass
class OwnCatalog:
    """A project's own, whose answers can change."""

    word: str = "<own>"

    def gettext(self, message: str, /) -> str:
        return f"{self.word} {message}"

    def ngettext(self, singular: str, plural: str, n: int, /) -> str:
        return singular if n == 1 else plural

    def pgettext(self, context: str, message: str, /) -> str:
        return message


async def slow(value: Any) -> Any:
    return value


async def stream() -> AsyncIterator[str]:
    for letter in "abc":
        yield letter


async def later_list() -> list[str]:
    return ["x", "y"]


def things() -> Iterator[str]:
    yield from ("p", "q")


class User:
    name = "Mia & co"
    row = {"name": "her <row>"}

    def method(self, value: Any) -> str:
        return f"<{value}>"

    @property
    def later(self) -> Any:
        return slow("later")

    @property
    def both(self) -> str:
        return "attribute"

    @property
    def refused(self) -> str:
        raise AttributeError

    def __getitem__(self, key: str) -> str:
        return {"both": "item", "only_item": "<item>", "refused": "item in its place"}[key]


class Data(dict[str, Any]):
    def __getitem__(self, key: str) -> Any:
        return slow("item") if key == "later" else super().__getitem__(key)


class Odd(dict[str, Any]):
    """A dictionary with attributes of its own: they come before its keys."""

    own = "attribute"


class Word(str):
    def __html__(self) -> str:
        return f"<b>{self}</b>"


class Framed(Markup):
    def __html__(self) -> str:  # type: ignore[override]
        return f"[{self}]"


class Number(int):
    def __str__(self) -> str:
        return "<number>"


class Callable:
    def __call__(self, value: int) -> str:
        return f"called {value}"


@pass_context
def of_context(context: Context, value: Any) -> str:
    return f"{value}/{context['name']}/{context.get('mine')};"


class Marked:
    @pass_context
    def method(self, context: Context) -> str:
        return str(context["name"])

    @classmethod
    def of_class(cls, value: int) -> str:
        return f"{cls.__name__} {value}"


@pass_eval_context
def of_evaluation(evaluation: EvalContext) -> str:
    return f"<{evaluation.autoescape}>"


@pass_environment
def of_environment(environment: Environment) -> str:
    return environment.block_start_string


KINDS = SimpleNamespace(
    plain=lambda a, b=None: f"<{a}, {b}>",
    context=of_context,
    evaluation=of_evaluation,
    environment=of_environment,
    built_in=len,
    partial=functools.partial("{}{}".format, "<p>"),
    callable=Callable(),
    marked=Marked(),
    keywords=lambda **keywords: sorted(keywords.items()),
)


def context() -> dict[str, Any]:
    leaf = SimpleNamespace(name="leaf", children=[])
    return {
        "name": "<Mia>",
        "user": User(),
        "data": Data(key="<value>"),
        "rows": [1, 2, 3],
        "pairs": [("a", 1), ("b", 2)],
        "tree": [SimpleNamespace(name="root", children=[leaf, leaf]), leaf],
        "unsafe": "<i>",
        "row": {"name": "<key>", "items": "never reached", "inner": {"name": "'\"&"}, "nothing": None},
        "odd": Odd(name="<odd>", own="key"),
        "written": ["<&>'\"", Markup("<br>"), Framed("<hr>"), Word("word"), Number(7), 7, True, None, 2.5, "", b"<b>", ["<"]],
        "words": lambda: Word("said"),
        "yes": True,
        "kinds": KINDS,
        "of_context": of_context,
        "stream": stream,
        "later_list": later_list,
        "things": things,
        "markup": lambda: SimpleNamespace(__html__=lambda: "<hr>"),
    }


async def shout(value: str) -> str:
    return value.upper() + "!"


async def loud(value: str) -> bool:
    return value.isupper()


def build(kind: type[Environment], **options: Any) -> Environment:
    environment = kind(loader=DictLoader(TEMPLATES), autoescape=select_autoescape(default_for_string=True), enable_async=True, **options)
    environment.filters["shout"] = shout
    environment.tests["loud"] = loud  # type: ignore[assignment]
    environment.globals["slow"] = slow  # type: ignore[assignment]
    foreign = Environment(loader=DictLoader(TEMPLATES), autoescape=True, enable_async=True)
    foreign.globals["slow"] = slow  # type: ignore[assignment]
    environment.globals["foreign"] = foreign.get_template("layout.html")  # type: ignore[assignment]
    environment.globals["foreign_failing"] = foreign.get_template("failing.html")  # type: ignore[assignment]
    environment.globals["foreign_part"] = foreign.get_template("part.html")  # type: ignore[assignment]
    return environment


def names_used_inside(code: CodeType) -> set[str]:
    """The names the functions of a module use, without the module's own, which import whatever Jinja might need."""
    functions = [inner for inner in code.co_consts if isinstance(inner, CodeType)]
    return set().union(*({*function.co_names, *names_used_inside(function)} for function in functions))


@contextmanager
def written_with(segment: Any) -> Iterator[None]:
    """Compile templates with this ``Segment``; with None as on a platform whose server has none."""
    _environment._rewritten.cache_clear()
    with mock.patch.object(_environment, "Segment", segment):
        yield
    _environment._rewritten.cache_clear()


class TemplateEnvironmentTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_construct_renders_as_jinja_renders_it(self) -> None:
        for segment in (Segment, None):
            with written_with(segment):
                jinja, ours = build(Environment), build(TemplateEnvironment)
                for name, source in CASES.items():
                    with self.subTest(name, segment=segment):
                        expected = await jinja.from_string(source).render_async(context())
                        self.assertEqual(expected, await ours.from_string(source).render_async(context()))
                        self.assertNotIn("<coroutine", expected)

    async def test_values_next_to_each_other_are_written_in_one_call(self) -> None:
        """The server's extension does it; a release without it would make every table of a page slow again without breaking one."""
        self.assertIsNotNone(Segment)
        environment = build(TemplateEnvironment)
        for source, used in {
            "<b>{{ user.name }}</b> {{ name }}": {"_segment0"},
            "{% for row in rows %}<td>{{ row.name }}</td><td>{{ row.id }}</td>{% endfor %}": {"_segment0", "rows"},
            "{% for row in rows %}<td>{{ row.name }}</td>{{ name }}{% endfor %}": {"_segment0"},
            "{% macro cell(row) %}{{ row.name }}{{ row.id }}{% endmacro %}": {"_segment0"},
            "{{ slow() }}": set(),
        }.items():
            with self.subTest(source):
                self.assertEqual(used, {"_segment0", "rows"} & names_used_inside(environment.compile(source)))

    async def test_values_are_asked_for_in_the_order_jinja_asks(self) -> None:
        """A ``Segment`` gets all its arguments before it takes the first field out of one."""

        class Asked:
            def __init__(self, log: list[str]) -> None:
                self._log = log

            def __getattr__(self, name: str) -> Any:
                if name.startswith("__"):
                    raise AttributeError(name)
                self._log.append(name)
                return self if name.startswith("inner") else (lambda *_: self._log.append(f"{name}()")) if name.startswith("call") else name

        source = (
            "{{ a.one }}{{ a.two }}{{ a.call1(a.three) }}{{ a.four }}{{ a.inner1.five }}{{ a.six }}"
            "{% for x in [a, a] %}{{ x.seven }}{{ x.eight }}{% endfor %}{% for x in [a] %}{{ x.nine }}{{ x.call2() }}{{ x.ten }}{% endfor %}"
        )
        logs: list[list[str]] = []
        for kind in (Environment, TemplateEnvironment):
            logs.append([])
            await build(kind).from_string(source).render_async(a=Asked(logs[-1]))
        self.assertEqual(logs[0], logs[1])

    async def test_a_value_that_needs_no_waiting_is_not_waited_for(self) -> None:
        """An upgrade of Jinja that writes these differently would make every page slow again without breaking one."""
        environment = build(TemplateEnvironment)
        for name in ("values", "loop", "counted loop", "simple loop", "async calls"):
            with self.subTest(name):
                names = names_used_inside(environment.compile(CASES[name]))
                self.assertFalse({"auto_await", "auto_aiter", "AsyncLoopContext"} & names)

    async def test_a_loop_that_only_counts_has_no_loop_object(self) -> None:
        """Jinja's is written to in every round, which costs more than a short row of a table."""
        environment = build(TemplateEnvironment)
        for body, counts in {
            "{{ loop.index }}{{ loop.index0 }}{{ loop.first }}{{ loop.cycle('a', 'b') }}": True,
            "{{ loop.cycle(loop.index, 'b') }}": True,
            "{{ loop.index }}{{ loop.last }}": False,
            "{{ loop.index }}{% include 'counter.html' %}": False,
            "{{ loop.cycle() }}": False,
        }.items():
            with self.subTest(body):
                names = names_used_inside(environment.compile(f"{{% for n in rows %}}{body}{{% endfor %}}"))
                self.assertEqual(("enumerate" in names, "LoopContext" in names), (counts, not counts))

    async def test_nothing_is_tried_or_wrapped_in_vain(self) -> None:
        """The same upgrade could bring back, on every value of a page, what the rewriting leaves out."""
        self.assertIs(_escape_inner, escape_text)
        in_vain = mock.Mock(side_effect=AssertionError)
        for source, unused in {
            "{{ row.name }}": mock.patch.object(Environment, "getattr", in_vain),
            "{{ _('text') }}{{ _(n) }}{{ user.method(1) }}": mock.patch.object(Context, "call", in_vain),
            "{{ row['name'] }}{{ n }}{{ html }}": mock.patch("jinja2.runtime.escape", in_vain),
            "{{ user.name }}": mock.patch.object(Environment, "getattr", in_vain),
        }.items():
            with self.subTest(source), unused:
                values = {"row": {"name": "<key>"}, "n": 7, "html": Markup("<br>"), "user": User(), "_": lambda text: text}
                await build(TemplateEnvironment).from_string(source).render_async(values)

    async def test_what_the_template_settles_is_not_asked_while_rendering(self) -> None:
        environment = build(TemplateEnvironment)
        names = names_used_inside(
            environment.compile("{% for n in rows %}<a>{{ loop.cycle('<odd>', 'even') }}</a>{{ 'on' if n else 'off' }}{% endfor %}")
        )
        self.assertFalse({"_escape_text", "escape"} & names)
        self.assertIn("extend", names)

    async def test_a_function_prepares_only_what_it_uses(self) -> None:
        """Jinja starts every page and block with the same five names, and a page has many blocks."""
        prepared = {"resolve_or_missing", "undefined", "concat", "append", "extend"}
        for source, used in {
            "text": set(),
            "": set(),
            "{{ name }}": {"resolve_or_missing", "undefined"},
            "{% if yes %}a{% endif %}b": {"resolve_or_missing", "undefined", "append"},
        }.items():
            with self.subTest(source):
                self.assertEqual(used, prepared & names_used_inside(build(TemplateEnvironment).compile(source)))

    async def test_a_context_has_what_jinja_gives_it(self) -> None:
        """Its constructor is a copy of Jinja's; a version of Jinja that sets one attribute more must not go unnoticed."""
        environment = build(TemplateEnvironment)

        def attributes(of: Context) -> dict[str, Any]:
            return {**vars(of), "eval_ctx": vars(of.eval_ctx)}

        for known in (None, {"site": "x"}):
            blocks: dict[str, Any] = {"part": iter}
            of_jinja, ours = (kind(environment, {"n": 1}, "page.txt", blocks, known) for kind in (Context, environment.context_class))
            self.assertIs(ours.eval_ctx, ours.eval_ctx)
            self.assertEqual(attributes(of_jinja), attributes(ours))
            self.assertFalse(hasattr(ours, "absent"))

    async def test_escaping_settings_are_made_only_for_what_asks_for_them(self) -> None:
        with mock.patch.object(_environment, "EvalContext", side_effect=_environment.EvalContext) as made:
            environment = build(TemplateEnvironment)
            await environment.from_string("{{ n }}{% include 'part.html' %}").render_async(context())
            made.assert_not_called()
            await environment.from_string("{% macro m() %}x{% endmacro %}{{ m() }}{{ m() }}").render_async()
            made.assert_called_once()

    async def test_messages_render_as_jinja_renders_them(self) -> None:
        """In every language, whoever translates: the framework, or a function or a catalog of the project's own.

        每个模板只取一次，再轮流用各种语言渲染：网站也是这样，前一个访客的语言不能留给下一个。
        """
        for segment in (Segment, None):
            with written_with(segment):
                jinja, ours = build(Environment), build(TemplateEnvironment)
                jinja.globals["_"] = ours.globals["_"] = gettext  # type: ignore[assignment]
                pages = {name: (jinja.from_string(source), ours.from_string(source)) for name, source in MESSAGES.items()}
                for catalog in (None, loaded(), OwnCatalog(), loaded({"Email": "Mél"})):
                    token = current_translations.set(catalog)
                    try:
                        for (name, (theirs, page)), own in itertools.product(
                            pages.items(), ({}, {"_": lambda text: f"<{text}>"}, {"_": slow}, {"_": of_context})
                        ):
                            with self.subTest(name, segment=segment, catalog=catalog, own=own):
                                values = {**context(), **own}
                                self.assertEqual(await theirs.render_async(values), await page.render_async(values))
                    finally:
                        current_translations.reset(token)

    async def test_a_message_and_the_texts_around_it_are_looked_up_once_for_a_language(self) -> None:
        """A page says the same in one language every time; each message used to cost it 3,000 instructions."""
        environment = build(TemplateEnvironment)
        environment.globals["_"] = gettext  # type: ignore[assignment]
        page = environment.from_string("<h1>{{ _('Email') }}</h1>{% for n in rows %}<p>{{ _('Save') if n > 1 else _('Email') }}</p>{% endfor %}")
        french, plain = loaded({"Email": "Mél & co", "Save": "Garder"}), "<h1>Email</h1><p>Email</p><p>Save</p><p>Save</p>"
        translated = "<h1>Mél &amp; co</h1><p>Mél &amp; co</p><p>Garder</p><p>Garder</p>"
        for catalog, expected in ((french, translated), (None, plain), (french, translated)):
            token = current_translations.set(catalog)
            try:
                self.assertEqual(expected, await page.render_async(rows=[1, 2, 3]))
                with mock.patch.object(french, "gettext", side_effect=AssertionError), mock.patch.object(Context, "call", side_effect=AssertionError):
                    self.assertEqual(expected, await page.render_async(rows=[1, 2, 3]))
            finally:
                current_translations.reset(token)

    async def test_a_message_is_written_together_with_the_texts_around_it(self) -> None:
        environment = build(TemplateEnvironment)
        with mock.patch.object(_environment, "Passages", wraps=Passages) as passages:
            environment.from_string("<h1>{{ _('Email') }}</h1>\n{{ _('Save') }}, {{ name }}<p>{% if yes %}{{ _('Save') }}{% endif %}")
        passages.assert_called_once()
        self.assertCountEqual([("<h1>", "Email", "</h1>\n", "Save", ", "), ("", "Save", "")], passages.call_args.args)

    async def test_each_function_asks_for_the_language_once(self) -> None:
        """Not in every round of a loop: a table with a message in each row would ask as often as it has rows."""
        environment = build(TemplateEnvironment)
        environment.globals["_"] = gettext  # type: ignore[assignment]
        row = "{% macro row(n) %}{% for m in rows %}{{ _('Save') }}{% endfor %}{% endmacro %}"
        with mock.patch.object(Passages, "of", autospec=True, side_effect=Passages.of) as asked:
            for source, times in {"{% for n in rows %}{{ _('Email') }}{% endfor %}": 1, row + "{{ row(1) }}{{ row(2) }}": 2, row: 0}.items():
                with self.subTest(source):
                    asked.reset_mock()
                    await environment.from_string(source).render_async(rows=[1, 2, 3])
                    self.assertEqual(times, asked.call_count)

    async def test_catalogs_loaded_again_and_again_are_not_kept(self) -> None:
        """A job that loads its own for every mail must not fill the memory of its worker."""
        environment = build(TemplateEnvironment)
        environment.globals["_"] = gettext  # type: ignore[assignment]
        page, kept = environment.from_string("{{ _('Email') }}"), weakref.WeakSet[LoadedTranslations]()
        for n in range(300):
            kept.add(catalog := loaded({"Email": str(n)}))
            token = current_translations.set(catalog)
            try:
                self.assertEqual(str(n), await page.render_async())
            finally:
                current_translations.reset(token)
        gc.collect()
        self.assertLess(len(kept), 100)

    async def test_a_catalog_of_the_project_is_asked_every_time(self) -> None:
        """Its answers may change, there may be a new one for every request, and it need not even be hashable."""
        environment = build(TemplateEnvironment)
        environment.globals["_"] = gettext  # type: ignore[assignment]
        page, catalog = environment.from_string("<b>{{ _('Email') }}</b>"), OwnCatalog()
        self.assertRaises(TypeError, hash, catalog)
        token = current_translations.set(catalog)
        try:
            self.assertEqual("<b>&lt;own&gt; Email</b>", await page.render_async())
            catalog.word = "new"
            self.assertEqual("<b>new Email</b>", await page.render_async())
        finally:
            current_translations.reset(token)

    async def test_only_a_template_with_a_plain_message_asks_for_the_language(self) -> None:
        environment = build(TemplateEnvironment)
        for source, asks in {
            "{{ _('Email') }}": True,
            "{% macro m() %}{{ _('Email') }}{% endmacro %}": True,
            "{{ _('Email') if yes }}": True,
            "{% for n in rows %}{{ _('Email') }}{% endfor %}": True,
            "{{ _('%(n)s rows', n=n) }}{{ _(name) }}{{ slow(_('Email')) }}": False,
            "{% set _ = slow %}{{ _('Email') }}": False,
            "{% autoescape false %}{{ _('Email') }}{% endautoescape %}": False,
            "{{ name }}": False,
        }.items():
            with self.subTest(source):
                self.assertEqual(asks, "_passages" in names_used_inside(environment.compile(source)))
        page = environment.compile("{% block one %}{{ _('Email') }}{% endblock %}{% block two %}{{ _(name) }}{% endblock %}")
        blocks = {code.co_name: "_passages" in code.co_names for code in page.co_consts if isinstance(code, CodeType) and "block" in code.co_name}
        self.assertEqual({"block_one": True, "block_two": False}, blocks)
        self.assertNotIn("auto_await", names_used_inside(environment.compile("{{ _('Email') if user.method(1) else _('Save') }}")))

    async def test_no_page_block_or_include_is_iterated_over(self) -> None:
        """The event loop registers every asynchronous generator, and a page of small templates would make many."""
        body = (
            "{% block title %}{{ name }}{% endblock %}{% block body %}{% include 'part.html' %}{% include 'part.html' ignore missing %}{% endblock %}"
        )
        page = build(TemplateEnvironment).from_string("{% extends 'layout.html' %}" + body)
        begun: list[Any] = []
        before = sys.get_asyncgen_hooks()
        sys.set_asyncgen_hooks(firstiter=begun.append)
        try:
            await page.render_async(rows=[1, 2], name="Mia")
        finally:
            sys.set_asyncgen_hooks(*before)
        self.assertEqual([], begun)

    async def test_a_template_jinja_compiled_ahead_of_time_renders(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        build(Environment).compile_templates(directory, zip=None)
        environment = build(TemplateEnvironment)
        expected = await environment.get_template("grandchild.html").render_async(context())
        environment.loader, environment.cache = ModuleLoader(directory), None
        self.assertEqual(expected, await environment.get_template("grandchild.html").render_async(context()))

    async def test_calls_within_calls_do_not_double_the_code(self) -> None:
        def size(depth: int) -> int:
            return len(marshal.dumps(build(TemplateEnvironment).compile("{{ " + "_(" * depth + "1" + ")" * depth + " }}")))

        self.assertLess(size(10), 2 * size(5))

    async def test_a_template_given_as_text_is_rewritten_once(self) -> None:
        environment = build(TemplateEnvironment)
        self.assertIs(environment.compile("{{ name }}, again"), environment.compile("{{ name }}, again"))

    async def test_a_page_arrives_in_one_piece(self) -> None:
        template = build(TemplateEnvironment).get_template("grandchild.html")
        pieces = [piece async for piece in template.generate_async(context())]
        self.assertEqual([await template.render_async(context())], pieces)

    async def test_a_page_is_a_plain_string(self) -> None:
        """Also one that is a single value marked as safe, which must not turn what is added to the page later into safe text."""
        for source in ("{{ markup() }}", "{% block one %}{{ markup() }}{% endblock %}", "text", ""):
            with self.subTest(source):
                self.assertIs(str, type(await build(TemplateEnvironment).from_string(source).render_async(context())))

    async def test_globals_are_found_where_jinja_finds_them(self) -> None:
        """One template's own come before the environment's, and one registered after the template was loaded is there."""
        templates = {
            "page": "{{ site }} {{ year }} {% include 'part' %} {% import 'macros' as m %}{{ m.show() }}",
            "part": "[{{ site }} {{ year }}{{ of_part }}]",
            "macros": "{% macro show() %}<{{ site }} {{ year }}{{ of_page }}>{% endmacro %}",
        }
        answers = []
        for kind in (Environment, TemplateEnvironment):
            environment = kind(loader=DictLoader(templates), enable_async=True)
            environment.globals["site"] = "ours"  # type: ignore[assignment]
            said = [await environment.get_template("page").render_async()]
            environment.globals["year"] = 2026  # type: ignore[assignment]
            said.append(await environment.get_template("page").render_async())
            said.append(await environment.get_template("page").render_async(site="given"))
            said.append(await environment.get_template("page", globals={"site": "its own"}).render_async())
            said.append(await environment.get_template("part").render_async())
            said.append(await environment.from_string("{{ site }}", globals={"site": "its own"}).render_async())
            # An imported template sees the globals of the one that imports it, an included one only those.
            said.append(await environment.get_template("page", globals={"of_page": "!"}).render_async())
            said.append(await environment.get_template("part", globals={"of_part": "?"}).render_async())
            said.append(await environment.get_template("page").render_async())
            self.assertEqual("ours", environment.globals["site"])
            answers.append(said)
        self.assertEqual(answers[0], answers[1])
        self.assertEqual("[ours 2026]", answers[1][4])
        self.assertEqual(["its own 2026 [its own 2026] <ours 2026!>", "[ours 2026?]"], answers[1][6:8])

    async def test_an_error_names_the_line_of_the_template(self) -> None:
        async def fails(*_: Any) -> None:
            raise ValueError

        async def breaks_off() -> AsyncIterator[int]:
            yield 1
            raise ValueError

        def breaks_off_at_once() -> Iterator[int]:
            yield 1
            raise ValueError

        def refuses() -> None:
            raise ValueError

        class Failing:
            fine = 1
            now = property(lambda self: refuses())
            later = property(lambda self: fails())

        values = {**context(), "fails": fails, "refuses": refuses, "breaks_off": breaks_off, "breaks_off_at_once": breaks_off_at_once}
        values["failing"] = Failing()
        values["unwritable"] = SimpleNamespace(__html__=refuses)
        for source, line in {
            "first\n{% for n in rows %}\n{{ n }}\n{{ absent }}\n{% endfor %}": 4,
            "\n\n{{ fails() }}": 3,
            "{{ name }}\n{{ data.key }}\n{{ absent.name }}\n{{ name }}": 3,
            "{{ name }}\n{{ failing.later }}\n{{ name }}": 2,
            "{% for x in [failing] %}\n{{ x.now }}{% endfor %}": 2,
            "{% for x in [failing] %}{{ x.fine }}\n{{ x.later }}{% endfor %}": 2,
            "\n\n{{ refuses() }}": 3,
            "\n\n{{ 1 | fails }}": 3,
            "\n\n{{ fails().name }}": 3,
            "\n\n{% if fails() %}{% endif %}": 3,
            "\n\n{% for n in breaks_off() %}{{ n }}{% endfor %}": 3,
            "\n\n{% for n in breaks_off_at_once() %}{{ n }}{% endfor %}": 3,
            "\n\n{% for n in breaks_off_at_once() %}{{ loop.index }}{% endfor %}": 3,
            "\n\n{% for n in 1 %}{{ loop.index }}{% endfor %}": 3,
            "{% for n in rows %}\n{{ loop.index }}\n{{ loop.cycle(1, absent.name) }}{% endfor %}": 3,
            "{% for n in rows %}\n{{ loop.cycle() }}{% endfor %}": 2,
            "{% for n in rows %}\n{{ loop.cycle(1, k=2) }}{% endfor %}": 2,
            "{% for n in rows %}\n{{ loop.cycle(unwritable, 1) }}{% endfor %}": 2,
            "\n{% block part %}\n\n{{ fails() }}{% endblock %}": 4,
            "{% extends 'failing.html' %}{% block part %}\n{{ super() }}{% endblock %}": 2,
            "{% extends foreign_failing %}": 1,
        }.items():
            lines: list[list[int | None]] = []
            for kind, segment in ((Environment, None), (TemplateEnvironment, None), (TemplateEnvironment, Segment)):
                with written_with(segment):
                    environment = build(kind, undefined=StrictUndefined)
                    environment.filters["fails"] = fails
                    try:
                        await environment.from_string(source).render_async(values)
                    except (UndefinedError, ValueError, TypeError) as error:
                        steps = traceback.extract_tb(error.__traceback__)
                        self.assertFalse({"generator", "_read", "finish"} & {frame.name for frame in steps})
                        lines.append([frame.lineno for frame in steps if frame.filename == "<template>"])
            with self.subTest(source=source):
                jinja, ours, in_segments = lines
                self.assertEqual(jinja, ours)
                self.assertIn(line, ours)
                self.assertEqual(jinja[-1], in_segments[-1])  # the line before it is that of the whole ``Segment``, when it is another one

    async def test_a_changed_file_shows_without_a_restart_only_where_the_settings_say_so(self) -> None:
        for configured, debug, development, shows in (
            (None, False, "", False),
            (None, True, "", True),
            (None, False, "1", True),  # `web dev`: Vite reloads the page when a template changes
            (True, False, "", True),
            (False, True, "1", False),
        ):
            directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
            layout, page = directory / "layout.html", directory / "page.html"
            layout.write_text("old {% block body %}{% endblock %}")
            page.write_text("{% extends 'layout.html' %}{% block body %}page{% endblock %}")
            settings = DefaultSettings.model_validate({"core": {"debug": debug}, "web": {"template": {"dir": directory, "auto_reload": configured}}})
            app: Any = SimpleNamespace(ctx=SimpleNamespace(), url_for=str)
            with mock.patch.dict(conf.__dict__, {"settings": settings}), mock.patch.dict(os.environ, {"OLDMAN_DEV": development}):
                # With an app, and without one: mail that a worker sends.
                environments = {"app": app_template_environment(app), "no app": default_template_environment.__wrapped__()}
            for environment in environments.values():
                self.assertEqual("old page", await environment.get_template("page.html").render_async())
            layout.write_text("new {% block body %}{% endblock %}")
            os.utime(layout, (1, 1))
            for name, environment in environments.items():
                with self.subTest(configured=configured, debug=debug, development=development, environment=name):
                    self.assertEqual("new page" if shows else "old page", await environment.get_template("page.html").render_async())

    async def test_finding_a_loaded_template_does_not_search_through_the_others(self) -> None:
        """Jinja's limited cache looks for the name in a queue of all loaded ones, every time; a dictionary does not."""
        self.assertIs(dict, type(TemplateEnvironment().cache))
        self.assertIsNone(TemplateEnvironment(cache_size=0).cache)

    async def test_a_synchronous_environment_is_left_alone(self) -> None:
        environment = TemplateEnvironment(loader=DictLoader(TEMPLATES))
        self.assertEqual("[1][2]", environment.from_string("{% for n in rows %}[{{ n }}]{% endfor %}").render(rows=[1, 2]))


if __name__ == "__main__":
    unittest.main()
