"""The Jinja environment of the framework: templates may call async functions and cost less than synchronous ones.

模板里直接写 ``{{ form.render() }}``，不用写 await，所以环境必须是异步的。Jinja 的异步模式却让每一次取值、每一次调用都多建一个协程，
每一小段输出还要逐层穿过区块、父模板、子模板的异步生成器，一个页面要花同步模式近两倍的时间。

``TemplateEnvironment`` 在编译模板时改写 Jinja 生成的代码，只在真的要等时才等：

- 取到的值不用等待就直接用；
- 能同步迭代的对象用普通循环，异步的先读完再循环；
- 一个区块的输出收进列表，最后一次交出去。

另有三处，Jinja 同步模式也一样多做的事，占一个普通页面渲染的六成：

- ``row.name`` 的 ``row`` 是字典时，Jinja 先当属性取，抛出异常后才当键取；字典自己没有这个属性时直接取键；
- 每一段输出都为了马上拼接而先包成 ``Markup``；字符串直接转义，整数和已经是 ``Markup`` 的原样写出；
- 每次调用函数都重新检查要不要传入 context；普通的 Python 函数和方法没有这个标记就直接调用。

认不出的写法保持 Jinja 原来的样子：只是慢，不会错。只有一处结果不同：函数漏出 ``StopIteration`` 时 Jinja 当成空值，这里是错误。
渲染时交给模板的全局变量也少复制两遍（``_Template``）。
"""

from __future__ import annotations

import ast
from collections import ChainMap
from collections.abc import Mapping
from functools import lru_cache
from types import BuiltinFunctionType, CodeType, FunctionType, MethodType
from typing import Any, cast

from jinja2 import Environment, Template
from jinja2.runtime import Context, Undefined, new_context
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
_IMPORTS = """
from inspect import isawaitable as _isawaitable
from types import FunctionType as _function, MethodType as _method
from jinja2.async_utils import auto_to_list as _auto_to_list
from oldman.web.template._environment import PLAIN_TYPES as _plain_types, escape_text as _escape_text
"""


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


def _is_method(node: ast.expr, owner: str, name: str) -> bool:
    """Whether the expression is this method of the object with this name."""
    return isinstance(node, ast.Attribute) and node.attr == name and isinstance(node.value, ast.Name) and node.value.id == owner


class _OnlyWhatIsNeeded(ast.NodeTransformer):
    """Rewrite the module Jinja generated for one template."""

    _writes_output = False

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        outer = self._writes_output
        # 只有这两种函数逐段交出页面；带条件的循环也是异步生成器，交出的是元素，不能动。
        self._writes_output = node.name == "root" or node.name.startswith("block_")
        self.generic_visit(node)
        if self._writes_output:
            node.body = [*ast.parse("_output = []").body, *node.body, *ast.parse("yield ''.join(_output)").body]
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
        waited = _call_of("auto_await", value.value) if isinstance(value, ast.Await) else None
        rest = "_v" if waited is None else "_v if _t in _plain_types or not _isawaitable(_v) else await _v"
        source = f"_escape_text(_v) if (_t := type(_v := VALUE)) is str else _v if _t is Markup else str(_v) if _t is int else escape({rest})"
        return _expression(source, self.visit(value if waited is None else waited.args[0]))

    @staticmethod
    def _attribute(node: ast.Call) -> ast.expr:
        name = cast("ast.Constant", node.args[1]).value
        if name in _NAMES_OF_DICT:
            return node
        return _expression(f"_v[{name!r}] if type(_v := VALUE) is dict and {name!r} in _v else environment.getattr(_v, {name!r})", node.args[0])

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
        # Jinja 自己加的两个参数，只有要 context 的函数用得到。
        own = [keyword for keyword in node.keywords if keyword.arg not in ("_block_vars", "_loop_vars")]
        test = _expression(_IS_PLAIN_FUNCTION, function)
        direct = ast.Call(ast.Name("_f", ast.Load()), arguments, own)
        node.args[0] = ast.Name("_f", ast.Load())
        return ast.copy_location(ast.IfExp(test, ast.copy_location(direct, node), node), node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AsyncFor | ast.For:
        self.generic_visit(node)
        plain, extended = _call_of("auto_aiter", node.iter), _call_of("AsyncLoopContext", node.iter)
        call = plain or extended
        if call is None or (extended and isinstance(call.args[0], ast.Call)):
            # ``for x in xs if …`` 又用到 ``loop``：Jinja 把条件放进一个生成器，走到一个元素才问一次，循环体可以改变后面的答案。
            return node
        values = _expression("await _auto_to_list(_v) if hasattr(_v := VALUE, '__aiter__') else _v", call.args[0])
        iterated = values if plain else ast.Call(ast.Name("LoopContext", ast.Load()), [values, *call.args[1:]], [])
        return ast.copy_location(ast.For(node.target, iterated, node.body, node.orelse), node)


class _Template(Template):
    """A template that hands its globals to a rendering as one dict.

    Jinja 把模板自己的全局和环境的全局叠成 ``ChainMap``，每次渲染都用 Python 逐个取出来复制两遍；表单和表格的每个片段都是一次渲染。
    """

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
