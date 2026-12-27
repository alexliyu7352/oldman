"""Core-safe translation functions shared by CLI and Web consumers."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from typing import Any, Protocol


class TranslationCatalog(Protocol):
    """Small Babel-compatible catalog contract used by the public helpers."""

    def gettext(self, message: str, /) -> str: ...

    def ngettext(self, singular: str, plural: str, n: int, /) -> str: ...

    def pgettext(self, context: str, message: str, /) -> str | object: ...


current_translations: ContextVar[TranslationCatalog | None] = ContextVar("current_translations", default=None)


def bind_translations(catalog: TranslationCatalog) -> Token[TranslationCatalog | None]:
    """Bind a request catalog without importing a Web runtime from this module."""
    return current_translations.set(catalog)


def reset_translations(token: Token[TranslationCatalog | None]) -> None:
    """Restore the translation context associated with a completed request."""
    current_translations.reset(token)


#: The catalog of the request being answered, set by the Web runtime; it is asked where nothing is bound.
_catalog_of_current_request: Callable[[], TranslationCatalog | None] | None = None


def follow_current_request(find: Callable[[], TranslationCatalog | None]) -> None:
    """Have messages translated without a request speak the language of the one being answered."""
    global _catalog_of_current_request
    _catalog_of_current_request = find


def translation_catalog(request: Any | None = None) -> TranslationCatalog | None:
    """The catalog a message is translated with: the given request's, the one bound to this task, the current request's.

    None 表示没有译文，用原文。
    """
    if request is not None:
        catalog = getattr(getattr(request, "ctx", None), "translations", None)
        if catalog is not None:
            return catalog
    catalog = current_translations.get()
    if catalog is None and _catalog_of_current_request is not None:
        return _catalog_of_current_request()
    return catalog


def gettext(message: str, request: Any | None = None, **variables: Any) -> str:
    """Translate a singular message, falling back to the source string outside Web requests."""
    catalog = translation_catalog(request)
    result = catalog.gettext(message) if catalog is not None else message
    return result % variables if variables else result


def gettext_noop(message: str) -> str:
    """Mark deferred source text for extraction without translating it."""
    return message


def ngettext(singular: str, plural: str, n: int, request: Any | None = None, **variables: Any) -> str:
    """Translate a plural message, falling back to the matching source string."""
    catalog = translation_catalog(request)
    result = catalog.ngettext(singular, plural, n) if catalog is not None else (singular if n == 1 else plural)
    variables = dict(variables)
    variables.setdefault("num", n)
    return result % variables if variables else result


def template_ngettext(singular: str, plural: str, n: int, request: Any | None = None, **variables: Any) -> str:
    """The ``ngettext`` that templates call: without variables the message keeps its placeholders.

    模板里的 ``{% trans n=count %}…{% pluralize %}…{% endtrans %}`` 会编译成「先取译文，再由 Jinja 填变量」；
    ngettext() 自己先填 ``num`` 的话，别的变量名会报错，百分号也会少掉一个。
    """
    if variables:
        return ngettext(singular, plural, n, request, **variables)
    catalog = translation_catalog(request)
    return catalog.ngettext(singular, plural, n) if catalog is not None else (singular if n == 1 else plural)


def pgettext(context: str, message: str, request: Any | None = None, **variables: Any) -> str:
    """Translate a contextual message, falling back to the source string."""
    catalog = translation_catalog(request)
    result = str(catalog.pgettext(context, message)) if catalog is not None else message
    return result % variables if variables else result


class LazyTranslation:
    """Resolve a message only when converted to text."""

    def __init__(self, singular: str, plural: str | None = None, n: int | None = None, **variables: Any) -> None:
        """Store source messages without resolving the current task catalog."""
        self.singular = singular
        self.plural = plural
        self.n = n
        self.variables = dict(variables)

    def __str__(self) -> str:
        if self.plural is None:
            return gettext(self.singular, **self.variables)
        assert self.n is not None
        return ngettext(self.singular, self.plural, self.n, **self.variables)


def gettext_lazy(message: str, **variables: Any) -> LazyTranslation:
    """Create a lazy singular translation."""
    return LazyTranslation(message, **variables)


def ngettext_lazy(singular: str, plural: str, n: int, **variables: Any) -> LazyTranslation:
    """Create a lazy plural translation."""
    return LazyTranslation(singular, plural, n, **variables)


__all__ = [
    "LazyTranslation",
    "TranslationCatalog",
    "bind_translations",
    "current_translations",
    "follow_current_request",
    "gettext",
    "gettext_noop",
    "gettext_lazy",
    "ngettext",
    "ngettext_lazy",
    "pgettext",
    "reset_translations",
    "translation_catalog",
]
