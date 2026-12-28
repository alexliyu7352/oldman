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
- 相邻的几段输出一次放进列表；
- 循环里提到 ``loop`` 就有一个对象，每一轮都要更新；只问第几轮的（``index``、``index0``、``first``、``cycle``）用一个数字代替。

认不出的写法保持 Jinja 原来的样子：只是慢，不会错。有两处结果不同：函数漏出 ``StopIteration`` 时 Jinja 当成空值，这里是错误；
循环里定义的宏留到循环结束后才调用，它读到的 ``loop`` 在 Jinja 里是空值，这里可能是错误（循环变量在两边都已经没有了）。
渲染时交给模板的全局变量也少复制两遍（``_Template``）。
"""

from __future__ import annotations

import ast
import copy
from collections import ChainMap
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from functools import lru_cache
from itertools import groupby
from types import BuiltinFunctionType, CodeType, FunctionType, MethodType
from typing import Any, cast

from jinja2 import Environment, Template
from jinja2.runtime import Context, Undefined, new_context
from jinja2.utils import internalcode
from markupsafe import Markup, escape

try:
    from markupsafe._speedups import _escape_inner as escape_text
except ImportError:  # not a public name of MarkupSafe: without it pages are slower, not broken

    def escape_text(value: str, /) -> str:
        return str(escape(value))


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
#: What a loop can be asked that the number of rounds before this one answers; ``cycle`` is the fourth.
_FROM_THE_COUNT = {"index0": "VALUE", "index": "VALUE + 1", "first": "VALUE == 0"}
_IMPORTS = """
from inspect import isawaitable as _isawaitable
from types import FunctionType as _function, MethodType as _method
from jinja2.async_utils import auto_to_list as _auto_to_list
from oldman.web.template._environment import PLAIN_TYPES as _plain_types, escape_text as _escape_text, as_generator as _as_generator, text_of as _text_of
"""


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


def _is_output(statement: ast.stmt) -> bool:
    """Whether the statement only adds one piece to the page."""
    return isinstance(statement, ast.Expr) and isinstance(call := statement.value, ast.Call) and _is_method(call.func, "_output", "append")


def _at_once(statements: list[ast.stmt]) -> list[ast.stmt]:
    """The statements, with the pieces of output that follow each other added in one go."""
    result: list[ast.stmt] = []
    for is_output, group in groupby(statements, _is_output):
        first, *more = group
        if is_output and more:
            pieces = [cast("ast.Call", cast("ast.Expr", statement).value).args[0] for statement in (first, *more)]
            cast("ast.Expr", first).value = _expression("_output.extend(VALUE)", ast.copy_location(ast.Tuple(pieces, ast.Load()), first))
            more = []
        result += [first, *more]
    return result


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

    _writes_output = False

    def generic_visit(self, node: ast.AST) -> ast.AST:
        super().generic_visit(node)
        for field in ("body", "orelse"):
            if isinstance(statements := getattr(node, field, None), list):
                setattr(node, field, _at_once(_without_iterating(statements)))
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        outer = self._writes_output
        # 只有这两种函数逐段交出页面；带条件的循环也是异步生成器，交出的是元素，不能动。
        self._writes_output = node.name == "root" or node.name.startswith("block_")
        self.generic_visit(node)
        if self._writes_output:
            node.body = [*ast.parse("_output = []").body, *node.body, *ast.parse("return ''.join(_output)").body]
            node.decorator_list = [ast.Name("_as_generator", ast.Load())]
        self._writes_output = outer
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
        return _expression("_v if type(_v := VALUE) in _plain_types or not _isawaitable(_v) else await _v", call.args[0])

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
        inner = _without_waiting(value)
        rest = "_v" if inner is value else "_v if _t in _plain_types or not _isawaitable(_v) else await _v"
        source = f"_escape_text(_v) if (_t := type(_v := VALUE)) is str else _v if _t is Markup else str(_v) if _t is int else escape({rest})"
        found = self.visit(inner)
        texts = [outcome for outcome in _outcomes(found) if isinstance(outcome, ast.Constant) and isinstance(outcome.value, str)]
        if len(texts) < len(_outcomes(found)):
            return _expression(source, found)
        for text in texts:
            text.value = str(escape(text.value))
        return found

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

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AsyncFor | ast.For:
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
        return ast.copy_location(ast.For(node.target, values, node.body, node.orelse), node)

    @staticmethod
    def _count(node: ast.AsyncFor) -> bool:
        """Have the loop count its rounds instead of keeping Jinja's ``loop``, if that is all its body asks for."""
        item, loop = cast("ast.Tuple", node.target).elts
        counter = _Counted(cast("ast.Name", loop).id)
        body = [counter.visit(copy.deepcopy(statement)) for statement in node.body]
        if counter.enough:
            node.target, node.body = ast.copy_location(ast.Tuple([loop, item], ast.Store()), node.target), body
        return counter.enough


class _Template(Template):
    """A template that hands its globals to a rendering as one dict, and whose text is awaited in one piece.

    Jinja 把模板自己的全局和环境的全局叠成 ``ChainMap``，每次渲染都用 Python 逐个取出来复制两遍；表单和表格的每个片段都是一次渲染。
    """

    async def render_async(self, *args: Any, **kwargs: Any) -> str:
        whole = getattr(self.root_render_func, "whole", None)
        if whole is None:  # compiled by Jinja itself: in a synchronous environment, or ahead of time for a ModuleLoader
            return await super().render_async(*args, **kwargs)
        context = self.new_context(dict(*args, **kwargs))
        try:
            return await whole(context)
        except Exception:
            return self.environment.handle_exception()

    def new_context(self, vars: dict[str, Any] | None = None, shared: bool = False, locals: Mapping[str, Any] | None = None) -> Context:
        own, common = cast("ChainMap[str, Any]", self.globals).maps
        return new_context(self.environment, self.name, self.blocks, vars, shared, {**common, **own} if own else common, locals)


@lru_cache(maxsize=64)
def _rewritten(source: str, filename: str) -> CodeType:
    """The code of a template; Jinja compiles one given as text (``template_source``) anew for every rendering."""
    module = _OnlyWhatIsNeeded().visit(ast.parse(source, filename))
    module.body[:0] = ast.parse(_IMPORTS).body
    return compile(ast.fix_missing_locations(module), filename, "exec")


class TemplateEnvironment(Environment):
    """A Jinja ``Environment`` whose templates do, in asynchronous mode, only the work and the waiting a page needs."""

    template_class = _Template

    def _compile(self, source: str, filename: str) -> CodeType:
        return _rewritten(source, filename) if self.is_async else super()._compile(source, filename)


__all__ = ["TemplateEnvironment"]
