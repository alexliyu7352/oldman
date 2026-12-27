"""The Jinja environment of the framework: templates may call async functions and cost no more than synchronous ones.

模板里直接写 ``{{ form.render() }}``，不用写 await，所以环境必须是异步的。Jinja 的异步模式却让每一次取值、每一次调用都多建一个协程，
每一小段输出还要逐层穿过区块、父模板、子模板的异步生成器，一个页面要花同步模式近两倍的时间。

``TemplateEnvironment`` 在编译模板时改写 Jinja 生成的代码，只在真的要等时才等：

- 取到的值不用等待就直接用；
- 能同步迭代的对象用普通循环，异步的先读完再循环；
- 一个区块的输出收进列表，最后一次交出去。

认不出的写法保持 Jinja 原来的样子：只是慢，不会错。渲染时交给模板的全局变量也少复制两遍（``_Template``）。
"""

from __future__ import annotations

import ast
from collections import ChainMap
from collections.abc import Mapping
from types import BuiltinFunctionType, CodeType, FunctionType, MethodType
from typing import Any, cast

from jinja2 import Environment, Template
from jinja2.runtime import Context, Undefined, new_context
from markupsafe import Markup

#: Types whose values are never awaitable, the ones templates meet most; asking ``isawaitable`` costs more than looking here.
PLAIN_TYPES = frozenset(
    {str, int, float, bool, type(None), list, dict, tuple, Markup, Undefined, FunctionType, MethodType, BuiltinFunctionType},
)
_IMPORTS = """
from inspect import isawaitable as _isawaitable
from jinja2.async_utils import auto_to_list as _auto_to_list
from oldman.web.template._environment import PLAIN_TYPES as _plain_types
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


class _WaitOnlyWhenNeeded(ast.NodeTransformer):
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

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AsyncFor | ast.For:
        self.generic_visit(node)
        plain, extended = _call_of("auto_aiter", node.iter), _call_of("AsyncLoopContext", node.iter)
        call = plain or extended
        if call is None:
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


class TemplateEnvironment(Environment):
    """A Jinja ``Environment`` that waits, in asynchronous mode, only where something has to be waited for."""

    template_class = _Template

    def _compile(self, source: str, filename: str) -> CodeType:
        if not self.is_async:
            return super()._compile(source, filename)
        module = _WaitOnlyWhenNeeded().visit(ast.parse(source, filename))
        module.body[:0] = ast.parse(_IMPORTS).body
        return compile(ast.fix_missing_locations(module), filename, "exec")


__all__ = ["TemplateEnvironment"]
