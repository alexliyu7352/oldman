"""
@author:alex
@date:2025/11/24
@time:07:23
"""

__author__ = "alex"

import inspect
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, ParamSpec, Protocol, TypeVar, cast, overload

_P = ParamSpec("_P")
_R = TypeVar("_R")


class _AsyncMethodDecorator(Protocol):
    @overload
    def __call__(self, func: Callable[_P, Awaitable[_R]], /) -> Callable[_P, Awaitable[_R]]: ...

    @overload
    def __call__(self, *args: Any, **kwargs: Any) -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]: ...


def is_method(func: Callable[..., Any]) -> bool:
    """Whether a view is a method, by the name of its first parameter: ``self`` or ``cls``.

    装饰时函数还没有绑定到类，只能看名字；方法的第一个参数若不叫 self/cls，会被当成普通函数。
    """
    first = next(iter(inspect.signature(func).parameters), None)
    return first in ("self", "cls")


def optional_arguments(decorator_factory: Callable[..., Any]) -> _AsyncMethodDecorator:
    """Let one decorator factory be written ``@decorator`` as well as ``@decorator(...)``.

    只传了一个可调用对象、没有关键字参数时视为无参用法。因此工厂的唯一参数本身是可调用对象时（例如一个回调），必须用关键字传。
    """

    @wraps(decorator_factory)
    def adapted_factory(*args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return decorator_factory()(args[0])
        return decorator_factory(*args, **kwargs)

    return cast(_AsyncMethodDecorator, adapted_factory)


def method_adaptor(decorator_factory: Callable[..., Any]) -> _AsyncMethodDecorator:
    """
    让一个装饰器同时用于普通视图函数和类视图方法。

    **只适配一种内层签名**:decorator_factory 返回的装饰器,包出来的函数必须是
    `wrapper(view, request, *args, **kwargs)`,并且 view 为 None 时按普通函数调用。
    框架的 CSRF、指纹装饰器都是这个形状;别的形状用它会把参数错位。

    函数还是方法由 `is_method` 在**装饰时**判断;普通函数调用时在最前面补一个 None 作 view。
    两种写法 @decorator 和 @decorator(...) 都支持,见 `optional_arguments`。

    每次调用多一层 `async def` 包装和一次 await,不是零开销。
    """

    @wraps(decorator_factory)
    def adapted_factory(*factory_args: Any, **factory_kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        decorate = decorator_factory(*factory_args, **factory_kwargs)

        def apply(func: Callable[..., Any]) -> Callable[..., Any]:
            decorated_function = decorate(func)
            view: tuple[None, ...] = () if is_method(func) else (None,)

            @wraps(func)
            async def wrapper(*args: Any, **kwargs: Any) -> Any:
                return await decorated_function(*view, *args, **kwargs)

            return wrapper

        return apply

    return optional_arguments(adapted_factory)
