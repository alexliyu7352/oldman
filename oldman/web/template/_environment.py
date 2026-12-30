"""The Jinja environment of the framework: templates may call async functions and cost less than synchronous ones.

模板里直接写 ``{{ form.render() }}``，不用写 await，所以环境必须是异步的。Jinja 的异步模式却让每一次取值、每一次调用都多建一个协程，
每一小段输出还要逐层穿过区块、父模板、子模板的异步生成器，一个页面要花同步模式近两倍的时间。

``TemplateEnvironment`` 在编译模板时改写 Jinja 生成的代码，只在真的要等时才等：

- 取到的值不用等待就直接用；
- 能同步迭代的对象用普通循环，异步的先读完再循环；
- 一个区块的输出收进列表，最后一次交出去；包含它的模板等一次就拿到，不逐层迭代。

另有几处，Jinja 同步模式也一样多做的事，占一个普通页面渲染的大半：

- ``row.name`` 的 ``row`` 是字典时，Jinja 先当属性取，抛出异常后才当键取；字典自己没有这个属性时直接取键；
- 每一段输出都为了马上拼接而先包成 ``Markup``；字符串直接转义，整数和已经是 ``Markup`` 的原样写出；
- 每次调用函数都重新检查要不要传入 context；普通的 Python 函数和方法没有这个标记就直接调用；
- ``row.name`` 的 ``row`` 是普通对象时，先直接取属性，取不到才交给 Jinja（键也没有时，它会再取一次属性）；
- 只可能是模板里写好的几段文字（``'active' if … else ''``、``loop.cycle('odd', 'even')``），编译时就转义好；
- 相邻的几段输出一次放进列表；整个区块一次就写完的不建列表，区块开头 Jinja 固定准备、这个区块用不到的变量不准备；
- 相邻的值连同中间的文字，由 oldman-server 的 ``Segment`` 一次取出、转义、拼好；一个循环只写自己变量的字段时，整个循环交给它。
  没有这个扩展的平台逐段写，结果相同；差别只有一处：跨行的一段出错时，回溯里多一步（最后一步仍是出错那一行）；
- 循环里提到 ``loop`` 就有一个对象，每一轮都要更新；只问第几轮的（``index``、``index0``、``first``、``cycle``）用一个数字代替；
- ``{{ _('Save') }}`` 这样写死的文字，每种语言只翻译、转义一次，连同前后的文字备成一段，之后直接写出。``_`` 或目录是项目自己的就照旧逐次问。

认不出的写法保持 Jinja 原来的样子：只是慢，不会错。有三处结果不同：函数漏出 ``StopIteration`` 时 Jinja 当成空值，这里是错误；
循环里定义的宏留到循环结束后才调用，它读到的 ``loop`` 在 Jinja 里是空值，这里可能是错误（循环变量在两边都已经没有了），
只在循环里用到的 ``_`` 则照常可用；
模板调用的函数中途换了语言（``bind_translations``），正在渲染的那个模板、块或宏里写死的译文仍是原来的语言，之后才调用的用新的。
渲染时交给模板的全局变量也少复制两遍（``_Template``），转义设定有人问才建（``_Context``）。
"""

from __future__ import annotations

import ast
import copy
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, MutableMapping
from functools import lru_cache
from itertools import groupby
from types import BuiltinFunctionType, CodeType, FunctionType, MethodType
from typing import Any, cast

from jinja2 import Environment, Template
from jinja2.nodes import EvalContext
from jinja2.runtime import Context, Undefined, new_context
from jinja2.utils import internalcode
from markupsafe import Markup, escape

from oldman.i18n.catalogs import LoadedTranslations
from oldman.i18n.translations import gettext, translation_catalog

try:
    from markupsafe._speedups import _escape_inner as escape_text
except ImportError:  # not a public name of MarkupSafe: without it pages are slower, not broken

    def escape_text(value: str, /) -> str:
        return str(escape(value))


try:
    from oldman_server.segment import Segment
except ImportError:  # only the wheels for Linux have it: elsewhere pages are slower, not different
    Segment = None


#: Types whose values are never awaitable, the ones templates meet most; asking ``isawaitable`` costs more than looking here.
PLAIN_TYPES = frozenset(
    {str, int, float, bool, type(None), list, dict, tuple, Markup, Undefined, FunctionType, MethodType, BuiltinFunctionType},
)
#: Whether ``_f`` is a Python function or method without the mark ``pass_context`` and its like leave on a function.
#: A method is asked through its function: a name it lacks costs an exception on the method, and none there.
_IS_PLAIN_FUNCTION = """(
    not hasattr(_f, 'jinja_pass_arg') if (_t := type(_f := VALUE)) is _function else _t is _method and not hasattr(_f.__func__, 'jinja_pass_arg')
)"""
#: ``row.items`` is the method, whatever the keys are; any other name can only be a key.
_NAMES_OF_DICT = frozenset(dir(dict))
#: Arguments Jinja adds to a call; only a function that wants the context has a use for them.
_ADDED_BY_JINJA = frozenset({"_block_vars", "_loop_vars"})
#: What Jinja sets at the start of every function, whether the function has a use for it or not.
_SET_BY_JINJA = frozenset({"resolve", "undefined", "concat", "cond_expr_undefined", "_block_vars"})
#: What a loop can be asked that the number of rounds before this one answers; ``cycle`` is the fourth.
_FROM_THE_COUNT = {"index0": "VALUE", "index": "VALUE + 1", "first": "VALUE == 0"}
_IMPORTS = """
from inspect import isawaitable as _isawaitable
from types import FunctionType as _function, MethodType as _method
from jinja2.async_utils import auto_to_list as _auto_to_list
from oldman.web.template._environment import PLAIN_TYPES as _plain_types, escape_text as _escape_text, as_generator as _as_generator, text_of as _text_of
from oldman.web.template._environment import Passages as _Passages, Segment as _Segment, finish as _finish
"""
#: The value of an expression, once it is there.
_AWAITED = "_v if type(_v := VALUE) in _plain_types or not _isawaitable(_v) else await _v"
#: What a ``Segment`` returned, once every value in it is there.
_WRITTEN = "_r if type(_r := VALUE) is str else await _finish(_r)"
#: The most values one ``Segment`` takes.
_MOST = 64
#: How many catalogs a template keeps its passages for: a site has one for each language, but a job may load its own every time.
_CATALOGS = 64


class Passages:
    """What one template says in each language: every message with the texts around it, escaped and ready to be written."""

    def __init__(self, *passages: tuple[str, ...]) -> None:
        self._passages = passages  # each: a text of the template, a message, a text, a message, …, a text
        self._said: dict[LoadedTranslations | None, tuple[str, ...]] = {}

    def of(self, translate: object) -> tuple[str, ...] | None:
        """The passages in the language of the page, or None if every message has to be asked for on its own.

        ``translate`` 是这个模板里的 ``_``：不是框架的 ``gettext``，或目录不是框架从文件载入的，答案就可能每次不同。
        """
        if translate is not gettext:
            return None
        catalog = translation_catalog()
        if catalog is not None and not isinstance(catalog, LoadedTranslations):
            return None
        said = self._said.get(catalog)
        if said is None:
            if len(self._said) >= _CATALOGS:
                self._said.clear()
            said = self._said[catalog] = tuple(
                "".join([escape(gettext(part)) if place % 2 else part for place, part in enumerate(passage)]) for passage in self._passages
            )
        return said


def as_generator(whole: Callable[[Context], Awaitable[str]]) -> Callable[[Context], AsyncIterator[str]]:
    """The generator Jinja takes a template or a block for, made of the function that returns its text."""

    @internalcode
    async def generator(context: Context) -> AsyncIterator[str]:
        yield await whole(context)

    generator.whole = whole  # type: ignore[attr-defined]
    return generator


def text_of(generator: Callable[[Context], AsyncIterator[str]], context: Context) -> Awaitable[str]:
    """The text of a template or a block without iterating over it, unless Jinja itself compiled it."""
    whole = getattr(generator, "whole", None)
    return _read(generator(context)) if whole is None else whole(context)


@internalcode
async def _read(pieces: AsyncIterator[str]) -> str:
    return "".join([piece async for piece in pieces])


@internalcode
async def finish(result: Any) -> str:
    """The text of a ``Segment`` that has values to wait for."""
    while type(result) is not str:
        try:
            value = await result.value
        except BaseException as error:
            result.throw(error)  # raises it, with the line of the template the value is on
        else:
            result = result.send(value)
    return result


def _expression(source: str, value: ast.expr) -> ast.expr:
    """The expression ``source`` with ``value`` in the place of its ``VALUE``, and on the same line: errors name it."""

    class Fill(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.expr:
            return value if node.id == "VALUE" else node

    expression = ast.parse(source, mode="eval").body
    for part in ast.walk(expression):
        ast.copy_location(part, value)
    return Fill().visit(expression)


def _call_of(name: str, node: ast.expr) -> ast.Call | None:
    """The expression if it is a call of the function with this name."""
    return node if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name else None


def _without_waiting(value: ast.expr) -> ast.expr:
    """The expression whose result Jinja waits for, if it must: ``await auto_await(…)``, and any other as it is."""
    waited = _call_of("auto_await", value.value) if isinstance(value, ast.Await) else None
    return value if waited is None else waited.args[0]


def _is_method(node: ast.expr, owner: str, name: str) -> bool:
    """Whether the expression is this method of the object with this name."""
    return isinstance(node, ast.Attribute) and node.attr == name and isinstance(node.value, ast.Name) and node.value.id == owner


def _outcomes(value: ast.expr) -> list[ast.expr]:
    """What an expression that only chooses can turn out to be; any other is its own one outcome."""
    if isinstance(value, ast.IfExp):
        return [*_outcomes(value.body), *_outcomes(value.orelse)]
    if isinstance(value, ast.Subscript) and isinstance(value.value, ast.Tuple) and not isinstance(value.slice, ast.Slice):
        return [outcome for choice in value.value.elts for outcome in _outcomes(choice)]
    return [value]


def _added_to(statement: ast.stmt) -> str:
    """The name of the list the statement adds pieces of the page to, and does nothing else; or nothing."""
    match statement:
        case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="append" | "extend"))):
            return name
    return ""


def _names_read(node: ast.AST) -> set[str]:
    """The names read anywhere in it, also by a function defined inside."""
    return {name.id for name in ast.walk(node) if isinstance(name, ast.Name) and not isinstance(name.ctx, ast.Store)}


def _without_unused(node: ast.AsyncFunctionDef) -> list[ast.stmt]:
    """The body without what Jinja puts at the start of every function, where nothing in this one uses it."""
    read = _names_read(node)
    kept: list[ast.stmt] = []
    for statement in node.body:
        match statement:
            case ast.Assign(targets=[ast.Name(id=name)]) if name in _SET_BY_JINJA and name not in read:
                continue
            # ``if 0: yield None``, there to make it a generator. ``{% if false %}`` looks the same (0 == False), but may have an ``{% else %}``.
            case ast.If(test=ast.Constant(value=0), orelse=[]):
                continue
        kept.append(statement)
    return kept


def _returning_its_text(body: list[ast.stmt]) -> list[ast.stmt]:
    """The body of a function that returns what it writes; it keeps a list only if it does not write everything at once and last."""
    writing = [statement for statement in body if "_output" in _names_read(statement)]
    if not writing:
        return [*body, *ast.parse("return ''").body]
    last = writing[-1]
    if writing != body[-1:] or not _added_to(last):
        return [*ast.parse("_output = []").body, *body, *ast.parse("return ''.join(_output)").body]
    call = cast("ast.Call", cast("ast.Expr", last).value)
    text = call.args[0]
    if not isinstance(text, ast.Constant):
        pieces = text if cast("ast.Attribute", call.func).attr == "extend" else ast.copy_location(ast.Tuple([text], ast.Load()), text)
        text = _expression("''.join(VALUE)", pieces)
    return [*body[:-1], ast.copy_location(ast.Return(text), last)]


def _translators(module: ast.Module) -> frozenset[str]:
    """The variables that are what the page calls ``_`` wherever they are used, never anything the template set itself."""
    set_to: Counter[str] = Counter()
    found = set()
    for node in ast.walk(module):
        match node:
            case ast.Name(id=name, ctx=ast.Store()):
                set_to[name] += 1
            case ast.Assign(targets=targets, value=ast.Name(id="missing")):  # what Jinja leaves behind at the end of a scope
                set_to.subtract(target.id for target in targets if isinstance(target, ast.Name))
            case ast.Assign(targets=[ast.Name(id=name)], value=ast.Call(func=ast.Name(id="resolve"), args=[ast.Constant(value="_")])):
                set_to[name] -= 1
                found.add(name)
    return frozenset(name for name in found if not set_to[name])


def _is_variable(value: ast.expr) -> bool:
    """Whether evaluating the expression only reads a variable of the template, which may be missing."""
    return isinstance(value, ast.Name) or (
        isinstance(value, ast.IfExp) and _call_of("undefined", value.body) is not None and isinstance(value.orelse, ast.Name)
    )


def _without_iterating(statements: list[ast.stmt]) -> list[ast.stmt]:
    """The statements, with the text of a block or of another template awaited where Jinja iterates over it."""
    result: list[ast.stmt] = []
    for statement in statements:
        match result[-1] if result else None, statement:
            case (
                ast.Assign(targets=[ast.Name(id=made)], value=ast.Call(func=generator, args=[context])),
                ast.Try(
                    body=[
                        ast.AsyncFor(iter=ast.Name(id=read), body=[ast.Expr(value=ast.Call(args=[ast.Name(id="event")]) as added) as output]) as loop
                    ]
                ),
            ) if read == made:
                added.args = [
                    _expression("await VALUE", ast.copy_location(ast.Call(ast.Name("_text_of", ast.Load()), [generator, context], []), loop))
                ]
                result[-1] = output
            case _:
                result.append(statement)
    return result


class _Counted(ast.NodeTransformer):
    """Rewrite the body of one loop for a ``loop`` that is only the number of rounds before this one.

    ``enough`` 为假时改写的结果不能用：循环体还问了别的，或者把 ``loop`` 整个交了出去（``include``、``set``、递归……）。
    """

    def __init__(self, loop: str) -> None:
        self._loop = loop
        self.enough = True

    def _asked(self, node: ast.expr) -> str:
        """What the expression asks this loop for, or nothing: ``environment.getattr(l_1_loop, 'index')``."""
        if isinstance(node, ast.Call) and _is_method(node.func, "environment", "getattr"):
            owner, name = node.args
            if isinstance(owner, ast.Name) and owner.id == self._loop:
                return cast("str", cast("ast.Constant", name).value)
        return ""

    def visit_Name(self, node: ast.Name) -> ast.expr:
        self.enough = self.enough and node.id != self._loop
        return node

    def visit_Call(self, node: ast.Call) -> ast.expr:
        if (source := _FROM_THE_COUNT.get(self._asked(node))) is not None:
            return _expression(source, node.args[0])
        if _is_method(node.func, "context", "call") and self._asked(_without_waiting(node.args[0])) == "cycle":
            choices = node.args[1:]
            if choices and not any(isinstance(choice, ast.Starred) for choice in choices) and {key.arg for key in node.keywords} <= _ADDED_BY_JINJA:
                chosen = ast.Subscript(
                    ast.copy_location(ast.Tuple([self.visit(choice) for choice in choices], ast.Load()), node),
                    _expression(f"VALUE % {len(choices)}", ast.copy_location(ast.Name(self._loop, ast.Load()), node)),
                    ast.Load(),
                )
                return ast.copy_location(chosen, node)
        self.generic_visit(node)
        return node


class _OnlyWhatIsNeeded(ast.NodeTransformer):
    """Rewrite the module Jinja generated for one template."""

    def __init__(self, module: ast.Module) -> None:
        self._writes_output = False
        #: For a value on its way into the page: what a ``Segment`` is given for it, and the name to take from that.
        self._values: dict[ast.expr, tuple[ast.expr, str | None]] = {}
        self._calls: dict[ast.expr, ast.Call] = {}
        #: The statements that make the segments.
        self.segments: list[str] = []
        self._translators = _translators(module)
        #: The text of each message on its way into the page.
        self._messages: dict[ast.expr, str] = {}
        self.passages: list[tuple[str, ...]] = []
        #: Whether the function being rewritten writes passages.
        self._says = False
        info = cast("ast.Constant", cast("ast.Assign", module.body[-1]).value).value
        self._starts = [int(pair.partition("=")[2]) for pair in str(info).split("&") if pair]

    def _line(self, node: ast.AST) -> int:
        """The first of the generated lines that stand for the same line of the template: errors there look alike to ``Segment``."""
        return max((start for start in self._starts if start <= cast("ast.expr", node).lineno), default=1)

    def generic_visit(self, node: ast.AST) -> ast.AST:
        super().generic_visit(node)
        for field in ("body", "orelse"):
            if isinstance(statements := getattr(node, field, None), list):
                setattr(node, field, self._at_once(_without_iterating(statements)))
        return node

    def _at_once(self, statements: list[ast.stmt]) -> list[ast.stmt]:
        """The statements, with the pieces of output that follow each other added in one go."""
        result: list[ast.stmt] = []
        for name, group in groupby(statements, _added_to):
            if not name:
                result += group
                continue
            pieces = []
            for statement in (added := list(group)):
                call = cast("ast.Call", cast("ast.Expr", statement).value)
                pieces += [call.args[0]] if cast("ast.Attribute", call.func).attr == "append" else cast("ast.Tuple", call.args[0]).elts
            first = cast("ast.Expr", added[0])
            if len(pieces := self._in_segments(self._in_passages(pieces))) == 1:
                first.value = _expression(f"{name}.append(VALUE)", pieces[0])
            else:
                first.value = _expression(f"{name}.extend(VALUE)", ast.copy_location(ast.Tuple(pieces, ast.Load()), first))
            result.append(first)
        return result

    def _in_passages(self, pieces: list[ast.expr]) -> list[ast.expr]:
        """The pieces, with each run of messages and of the texts around them written as one passage."""
        result: list[ast.expr] = []
        run: list[ast.expr] = []
        for piece in pieces:
            if piece in self._messages or isinstance(piece, ast.Constant):
                run.append(piece)
            else:
                result += [*self._passage(run), piece]
                run = []
        return result + self._passage(run)

    def _passage(self, run: list[ast.expr]) -> list[ast.expr]:
        if not any(piece in self._messages for piece in run):
            return run
        parts = [""]
        for piece in run:
            if piece in self._messages:
                parts += [self._messages[piece], ""]
            else:
                parts[-1] += cast("str", cast("ast.Constant", piece).value)
        self.passages.append(tuple(parts))
        self._says = True
        one_by_one = run[0] if len(run) == 1 else _expression("''.join(VALUE)", ast.copy_location(ast.Tuple(run, ast.Load()), run[0]))
        said = _expression(f"_said[{len(self.passages) - 1}] if _said is not None else VALUE", one_by_one)
        return [said]

    def _in_segments(self, pieces: list[ast.expr]) -> list[ast.expr]:
        """The pieces, with each run of values and of the texts around them written by one ``Segment``.

        ``Segment`` 的参数在取第一个字段之前就全部算好，所以只有第一个可以是变量以外的表达式，否则求值的次序和 Jinja 不同。
        """
        if Segment is None:
            return pieces
        runs: list[list[ast.expr]] = [[]]
        count = 0
        for piece in pieces:
            if piece in self._values:
                if count == _MOST or (count and not _is_variable(self._values[piece][0])):
                    runs.append([])
                    count = 0
                count += 1
            elif not isinstance(piece, ast.Constant):
                runs += [[piece], []]
                count = 0
                continue
            runs[-1].append(piece)
        return [piece for run in runs for piece in self._segment(run)]

    def _segment(self, run: list[ast.expr]) -> list[ast.expr]:
        values = [piece for piece in run if piece in self._values]
        if not values or (len(values) == 1 and self._values[values[0]][1] is None):
            return run  # one value that is there already is written faster without the call
        texts = [""]
        for piece in run:
            if piece in self._values:
                texts.append("")
            else:
                texts[-1] += cast("str", cast("ast.Constant", piece).value)
        arguments, fields = zip(*(self._values[piece] for piece in values), strict=True)
        lines = tuple(map(self._line, values))
        name = f"_segment{len(self.segments)}"
        self.segments.append(f"{name} = _Segment({tuple(texts)!r}, {fields!r}, Markup, escape, environment.undefined, {lines!r})")
        call = ast.copy_location(ast.Call(ast.Name(name, ast.Load()), list(arguments), []), values[0])
        call.lineno = lines[0]
        written = _expression(_WRITTEN, call)
        self._calls[written] = call
        return [written]

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        outer = self._writes_output, self._says
        # 只有这两种函数逐段交出页面；带条件的循环也是异步生成器，交出的是元素，不能动。
        self._writes_output = node.name == "root" or node.name.startswith("block_")
        self._says = False
        self.generic_visit(node)
        # Every call asks for the language, a macro's as well: Jinja keeps an imported file for later pages, in other languages.
        if self._says:
            node.body[:0] = ast.parse("_said = _passages.of(context.resolve_or_missing('_'))").body
        if self._writes_output:
            node.body = _returning_its_text(_without_unused(node))
            node.decorator_list = [ast.Name("_as_generator", ast.Load())]
        self._writes_output, self._says = outer
        return node

    def visit_Expr(self, node: ast.Expr) -> ast.Expr:
        self.generic_visit(node)
        if self._writes_output and isinstance(node.value, ast.Yield) and node.value.value is not None:
            node.value = _expression("_output.append(VALUE)", node.value.value)
        return node

    def visit_Await(self, node: ast.Await) -> ast.expr:
        self.generic_visit(node)
        call = _call_of("auto_await", node.value)
        if call is None:
            return node
        return _expression(_AWAITED, call.args[0])

    def visit_Call(self, node: ast.Call) -> ast.expr:
        if _call_of("escape", node) is not None:
            return self._written(node.args[0])
        self.generic_visit(node)
        if _is_method(node.func, "environment", "getattr"):
            return self._attribute(node)
        if _is_method(node.func, "context", "call"):
            return self._call(node)
        return node

    def _written(self, value: ast.expr) -> ast.expr:
        """A value on its way into the page: one look at its type tells how to escape it and whether it needs waiting for."""
        if isinstance(value, ast.IfExp) and any(map(self._message, _outcomes(value))):
            value.test = self.visit(value.test)
            value.body, value.orelse = (self._passage([self._written(outcome)])[0] for outcome in (value.body, value.orelse))
            return value
        message = self._message(value)
        inner = _without_waiting(value)
        rest = "_v" if inner is value else "_v if _t in _plain_types or not _isawaitable(_v) else await _v"
        source = f"_escape_text(_v) if (_t := type(_v := VALUE)) is str else _v if _t is Markup else str(_v) if _t is int else escape({rest})"
        found = self.visit(inner)
        texts = [outcome for outcome in _outcomes(found) if isinstance(outcome, ast.Constant) and isinstance(outcome.value, str)]
        if len(texts) < len(_outcomes(found)):
            written = _expression(source, found)
            if isinstance(inner, ast.Call) and _is_method(inner.func, "environment", "getattr"):
                self._values[written] = inner.args[0], cast("str", cast("ast.Constant", inner.args[1]).value)
            else:
                self._values[written] = found if inner is value else _expression(_AWAITED, found), None
            if message is not None:
                self._messages[written] = message
            return written
        for text in texts:
            text.value = str(escape(text.value))
        return found

    def _message(self, value: ast.expr) -> str | None:
        """The text of ``_('text')``, a call with nothing else in it, if the page decides what ``_`` is; None for any other expression."""
        call = _without_waiting(value)
        if not (isinstance(call, ast.Call) and _is_method(call.func, "context", "call") and {key.arg for key in call.keywords} <= _ADDED_BY_JINJA):
            return None
        match call.args:
            case [ast.IfExp(orelse=ast.Name(id=name)) as function, ast.Constant(value=str(text))] if (
                _is_variable(function) and name in self._translators
            ):
                return text
        return None

    @staticmethod
    def _attribute(node: ast.Call) -> ast.expr:
        name = cast("ast.Constant", node.args[1]).value
        if name in _NAMES_OF_DICT:
            return node
        key = f"_v[{name!r}] if type(_v := VALUE) is dict and {name!r} in _v"
        attribute = f"_a if (_a := getattr(_v, {name!r}, missing)) is not missing"
        return _expression(f"{key} else {attribute} else environment.getitem(_v, {name!r})", node.args[0])

    @staticmethod
    def _call(node: ast.Call) -> ast.expr:
        function, *arguments = node.args
        if any(keyword.arg is None for keyword in node.keywords) or any(
            _is_method(part, "context", "call")
            for argument in (*arguments, *node.keywords)
            for part in ast.walk(argument)
            if isinstance(part, ast.expr)
        ):
            return node  # the arguments are written twice: calls within calls would double at every level
        own = [keyword for keyword in node.keywords if keyword.arg not in _ADDED_BY_JINJA]
        test = _expression(_IS_PLAIN_FUNCTION, function)
        direct = ast.Call(ast.Name("_f", ast.Load()), arguments, own)
        node.args[0] = ast.Name("_f", ast.Load())
        return ast.copy_location(ast.IfExp(test, ast.copy_location(direct, node), node), node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AsyncFor | ast.For | ast.Expr:
        plain, extended = _call_of("auto_aiter", node.iter), _call_of("AsyncLoopContext", node.iter)
        call = plain or extended
        if call is None or (extended and isinstance(call.args[0], ast.Call)):
            # ``for x in xs if …`` 又用到 ``loop``：Jinja 把条件放进一个生成器，走到一个元素才问一次，循环体可以改变后面的答案。
            self.generic_visit(node)
            return node
        counted = extended is not None and self._count(node)
        self.generic_visit(node)
        values = _expression("await _auto_to_list(_v) if hasattr(_v := VALUE, '__aiter__') else _v", call.args[0])
        if counted:
            values = _expression("enumerate(VALUE)", values)
        elif extended:
            values = ast.Call(ast.Name("LoopContext", ast.Load()), [values, *call.args[1:]], [])
        elif (rows := self._rows(node, values)) is not None:
            return rows
        return ast.copy_location(ast.For(node.target, values, node.body, node.orelse), node)

    def _rows(self, node: ast.AsyncFor, values: ast.expr) -> ast.Expr | None:
        """The whole loop as one call, if all it does is to write one ``Segment`` of its own variable."""
        match [statement for statement in node.body if not isinstance(statement, ast.Pass)], node.orelse, node.target:
            case [ast.Assign(targets=[ast.Name(id="_loop_vars")]), ast.Expr(value=ast.Call(func=add, args=[written])) as statement], [], ast.Name(
                id=item
            ):
                call = self._calls.get(written)
                if call is None or any(not isinstance(argument, ast.Name) or argument.id != item for argument in call.args):
                    return None
                call.func, call.args = ast.Attribute(call.func, "rows", ast.Load()), [values]
                call.lineno = self._line(node)
                statement.value = ast.copy_location(ast.Call(add, [_expression(_WRITTEN, call)], []), call)
                return statement
        return None

    @staticmethod
    def _count(node: ast.AsyncFor) -> bool:
        """Have the loop count its rounds instead of keeping Jinja's ``loop``, if that is all its body asks for."""
        item, loop = cast("ast.Tuple", node.target).elts
        counter = _Counted(cast("ast.Name", loop).id)
        body = [counter.visit(copy.deepcopy(statement)) for statement in node.body]
        if counter.enough:
            node.target, node.body = ast.copy_location(ast.Tuple([loop, item], ast.Store()), node.target), body
        return counter.enough


class _Context(Context):
    """The variables of one rendering, whose escaping settings (``eval_ctx``) are made when something asks for them.

    每个页面、每个 include 都有一个 context，问的只有 macro、``super()``、``self.区块()``、``{% autoescape %}`` 和少数 filter 与函数。
    构造函数是 Jinja 的那一份，只少了 ``eval_ctx``：Jinja 以后多设一个属性，这里要跟着加，测试比对两边的属性。
    """

    def __init__(
        self,
        environment: Environment,
        parent: dict[str, Any],
        name: str | None,
        blocks: dict[str, Callable[[Context], Iterator[str]]],
        globals: MutableMapping[str, Any] | None = None,
    ) -> None:
        self.parent = parent
        self.vars = {}
        self.environment = environment
        self.exported_vars = set()
        self.name = name
        self.globals_keys = set() if globals is None else set(globals)
        self.blocks = {block: [render] for block, render in blocks.items()}

    def __getattr__(self, name: str) -> Any:
        if name != "eval_ctx":
            raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
        self.eval_ctx = settings = EvalContext(self.environment, self.name)
        return settings


class _Template(Template):
    """A template that hands its globals to a rendering as one dict, and whose text is awaited in one piece.

    Jinja 把模板自己的全局和环境的全局叠成 ``ChainMap``，每次渲染都用 Python 逐个取出来复制两遍；表单和表格的每个片段都是一次渲染。
    """

    async def render_async(self, *args: Any, **kwargs: Any) -> str:
        whole = getattr(self.root_render_func, "whole", None)
        if whole is None:  # compiled by Jinja itself: in a synchronous environment, or ahead of time for a ModuleLoader
            return await super().render_async(*args, **kwargs)
        context = self.new_context(dict(*args, **kwargs) if args else kwargs)
        try:
            return await whole(context)
        except Exception:
            return self.environment.handle_exception()

    def new_context(self, vars: dict[str, Any] | None = None, shared: bool = False, locals: Mapping[str, Any] | None = None) -> Context:
        own, common = self.globals.maps  # type: ignore[attr-defined] -- a ChainMap, see Environment.make_globals()
        known = {**common, **own} if own else common
        # What Jinja calls shared is a dict it need not copy, which holds for the one made here as well.
        values = vars if shared else {**known, **(vars or {})}
        context = new_context(self.environment, self.name, self.blocks, values, True, None, locals)
        # Only an import asks for these names, to leave them out; Jinja copies them into a set for every rendering.
        context.globals_keys = known.keys()  # type: ignore[assignment]
        return context


@lru_cache(maxsize=64)
def _rewritten(source: str, filename: str) -> CodeType:
    """The code of a template; Jinja compiles one given as text (``template_source``) anew for every rendering."""
    rewriter = _OnlyWhatIsNeeded(module := ast.parse(source, filename))
    rewriter.visit(module)
    module.body[:0] = ast.parse(_IMPORTS).body
    passages = [f"_passages = _Passages(*{rewriter.passages!r})"] if rewriter.passages else []
    module.body += ast.parse("\n".join([*rewriter.segments, *passages])).body
    return compile(ast.fix_missing_locations(module), filename, "exec")


class TemplateEnvironment(Environment):
    """A Jinja ``Environment`` whose templates do, in asynchronous mode, only the work and the waiting a page needs."""

    template_class = _Template
    context_class = _Context

    def __init__(self, *args: Any, cache_size: int = -1, **options: Any) -> None:
        """Keep every loaded template: their number is the number of files, so nothing has to be thrown out.

        有上限的缓存（Jinja 默认 400 个）每次命中都要在一个队列里找到这个名字、挪到最后：载入 200 个模板时，找一次要 5 万条指令，
        而一页要找十几次。
        """
        super().__init__(*args, cache_size=cache_size, **options)

    def _compile(self, source: str, filename: str) -> CodeType:
        return _rewritten(source, filename) if self.is_async else super()._compile(source, filename)


__all__ = ["TemplateEnvironment"]
