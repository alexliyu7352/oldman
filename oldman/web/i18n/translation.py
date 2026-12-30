"""Process-level Web translation service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from babel.support import Translations
from jinja2 import pass_context
from oldman_server import OldmanServer, Request
from oldman_server.exceptions import OldmanServerException

import oldman.conf as conf
from oldman.i18n.catalogs import CatalogLoader
from oldman.i18n.registry import LanguageDefinition, LanguageRegistry
from oldman.i18n.translations import TranslationCatalog, follow_current_request, gettext, pgettext, template_ngettext
from oldman.i18n.utils import language_prefix
from oldman.logging import logger
from oldman.utils.singleton import singleton
from oldman.web.context import on_first_read
from oldman.web.i18n.assets import direct_flag_url
from oldman.web.request import existing_context, query_args, request_cookies
from oldman.web.template_globals import template_globals


class I18nSettings(Protocol):
    """Settings fields required by the Web translation service."""

    @property
    def default_language(self) -> str:
        """Return the configured default language value."""
        ...

    @property
    def languages(self) -> Mapping[str, object]:
        """Return canonical project language definitions."""
        ...

    @property
    def use_i18n_path(self) -> bool:
        """Return whether language-prefixed routes are enabled."""
        ...


@singleton
class TranslationService:
    """Own one project's immutable language registry and lazy catalog cache."""

    def __init__(self) -> None:
        """Create an uninitialized process-level service."""
        self.is_initialized = False
        self.default_language = "en"
        self.use_i18n_path = False
        self.public_domain = ""
        self.static_url = ""
        self.registry = LanguageRegistry({})
        self._loader = CatalogLoader(())
        self._translations_cache: dict[str, Translations] = {}

    @property
    def definitions(self) -> tuple[LanguageDefinition, ...]:
        """Return configured languages in stable project order."""
        return tuple(self.registry)

    def initialize(
        self,
        app: OldmanServer,
        config: I18nSettings,
        *,
        catalog_roots: Sequence[str | Path],
        public_domain: str = "",
        static_url: str = "",
    ) -> None:
        """Initialize the unique server/Jinja environment exactly once."""
        if self.is_initialized:
            return

        registry = LanguageRegistry(config.languages)
        if not registry:
            raise ValueError("i18n.languages must not be empty when i18n is enabled")
        default_language = registry.resolve(config.default_language)
        if not default_language:
            raise ValueError("i18n.default_language must resolve to one configured language")

        loader = CatalogLoader(catalog_roots)
        # oldman.web.template imports this package (its i18n tag), so the accessor is imported here.
        from oldman.web.template import app_template_environment

        environment = app_template_environment(app)
        environment.add_extension("jinja2.ext.i18n")
        if config.use_i18n_path:
            from oldman.web.template.i18n_extension import I18nExtension

            environment.add_extension(I18nExtension)

        # Without a request they speak the language of the one being answered, see install_request_language().
        template_globals(environment)["_"] = gettext
        template_globals(environment)["gettext"] = gettext
        template_globals(environment)["ngettext"] = template_ngettext
        template_globals(environment)["pgettext"] = pgettext

        @pass_context
        def get_current_locale(context: Mapping[str, Any]) -> str:
            """Return the request locale or the configured default."""
            request = context.get("request")
            request_context = getattr(request, "ctx", None)
            return str(getattr(request_context, "locale", "") or default_language)

        template_globals(environment)["get_locale"] = get_current_locale

        # Publish state only after every initialization step succeeds.
        self.registry = registry
        self.default_language = default_language
        self.use_i18n_path = bool(config.use_i18n_path)
        self.public_domain = public_domain.rstrip("/")
        self.static_url = static_url.rstrip("/")
        self._loader = loader
        self._translations_cache.clear()
        self.is_initialized = True
        logger.info("Web i18n initialized for languages: %s", ", ".join(registry.codes))

    def resolve_language(self, value: str | None) -> str:
        """Resolve a request value to a canonical configured code."""
        return self.registry.resolve(value)

    def get_translations(self, language: str) -> Translations:
        """Return the lazily loaded catalog for a code, locale, or alias."""
        if not self.is_initialized:
            raise RuntimeError("Web i18n is not initialized")

        catalog = self._translations_cache.get(language)
        if catalog is not None:
            return catalog
        definition = self.registry.definition(language)
        catalog = self._translations_cache.get(definition.code)
        if catalog is None:
            catalog = self._loader.load(definition.babel_locale)
            self._translations_cache[definition.code] = catalog
            logger.info("Loaded translations: %s", definition.babel_locale)
        return catalog

    def get_locale(self, request: Request, *, auto_detect: bool = True) -> str:
        """Select a canonical request language using the migrated priority order.

        多数访客的请求没有写明语言，只有 Accept-Language；没有值就不去解析，每个页面都要走这里。
        """
        if not self.is_initialized:
            raise RuntimeError("Web i18n is not initialized")

        value = getattr(request.ctx, "detected_lang", None)
        if value and (detected := self.resolve_language(str(value))):
            return detected
        if not auto_detect:
            return self.default_language

        value = query_args(request).get("lang")
        if value and (asked := self.resolve_language(str(value))):
            return asked

        cookies = request_cookies(request)
        value = cookies.get(conf.settings.i18n.cookie_name) if cookies else None
        if value and (chosen := self.resolve_language(str(value))):
            return chosen

        value = request.headers.get("accept-language")
        return self.registry.accepted(str(value or "")) or self.default_language

    def build_url(
        self,
        app: OldmanServer,
        route_name: str,
        current_language: str,
        *,
        target_language: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Build a route URL with a non-default canonical language prefix; static files have no language."""
        language = self.resolve_language(target_language or current_language)
        if not language:
            raise ValueError(f"unsupported language: {target_language or current_language!r}")

        url = app.url_for(route_name, **kwargs)
        if language == self.default_language or _is_static_route(app, route_name):
            return url
        # With _external=True the URL starts with the scheme and host; the prefix belongs to the path.
        parts = urlsplit(url)
        return parts._replace(path=f"{language_prefix(language)}{parts.path}").geturl()


def _is_static_route(app: OldmanServer, route_name: str) -> bool:
    """Whether the route serves files, found by the name `url_for` looks up."""
    view_name = route_name if "." in route_name else f"{app.name}.{route_name}"
    if view_name.endswith(".static"):
        return True
    route = app.router.find_route_by_view_name(view_name)
    return bool(getattr(getattr(route, "extra", None), "static", False))


translation = TranslationService()


def install_request_language(app: OldmanServer) -> None:
    """Every request knows its language: ``request.ctx.locale`` and ``.translations``, worked out when first read.

    译文也跟着走：``gettext()`` 和模板里的 ``_()`` 不必传请求，用正在回应的那个请求的语言；请求之外用原文。
    """
    on_first_read(app, "locale", lambda request: translation.get_locale(request, auto_detect=not translation.use_i18n_path))
    on_first_read(app, "translations", lambda request: translation.get_translations(request.ctx.locale))
    follow_current_request(_catalog_of_current_request)


def _catalog_of_current_request() -> TranslationCatalog | None:
    try:
        request = Request.get_current()
    except OldmanServerException:  # a task that belongs to no request, or one too broken to become a request
        return None
    return getattr(request.ctx, "translations", None)


def build_i18n_url(
    app: OldmanServer,
    route_name: str,
    current_lang: str,
    target_lang: str | None = None,
    _lang: str | None = None,
    **kwargs: Any,
) -> str:
    """Build an i18n URL through the configured process-level service."""
    return translation.build_url(
        app,
        route_name,
        current_lang,
        target_language=_lang or target_lang,
        **kwargs,
    )


def build_i18n_url_with_request(route: str, **kwargs: Any) -> str:
    """Build an i18n URL from the current server request."""
    request = Request.get_current()
    return translation.build_url(
        request.app,
        route,
        str(request.ctx.locale),
        target_language=kwargs.pop("_lang", None) or kwargs.pop("target_lang", None),
        **kwargs,
    )


__all__ = [
    "I18nSettings",
    "TranslationService",
    "build_i18n_url",
    "build_i18n_url_with_request",
    "translation",
]


def language_registry(request: Any = None) -> LanguageRegistry:
    """The project's language registry: the initialized service's, else the settings', never empty.

    Without i18n a one-entry registry is built from the request locale or the default language so
    templates and menus keep working.
    """
    if translation.is_initialized and translation.registry:
        return translation.registry
    config = conf.settings.i18n
    if config.use_i18n:
        registry = LanguageRegistry(config.languages)
        if registry:
            return registry
    # Nothing works a locale out here, so there is one only if the project wrote it; asking for it otherwise raises inside.
    context = existing_context(request)
    written = None if context is None else vars(context).get("locale")
    return _only_language(str(written or config.default_language or "en"))


@lru_cache(maxsize=16)
def _only_language(code: str) -> LanguageRegistry:
    """The registry of a site without i18n; templates ask for it on every page."""
    return LanguageRegistry({code: {"aliases": [], "name": code, "flag": ""}})


def current_language(request: Any = None) -> str:
    """The canonical language of a request: its resolved locale, then the language cookie, then the default."""
    registry = language_registry(request)
    if len(registry) == 1:
        return registry.codes[0]
    # The later ones are read only when the ones before them name no configured language.
    return (
        registry.resolve(str(getattr(getattr(request, "ctx", None), "locale", "") or ""))
        or registry.resolve(str(request_cookies(request).get(conf.settings.i18n.cookie_name, "") or ""))
        or registry.resolve(conf.settings.i18n.default_language)
        or registry.codes[0]
    )


def language_switch_url(request: Any, language: str, *, default_language: str, use_i18n_path: bool) -> str:
    """The current page in `language`: a path prefix when i18n paths are on, never a stale ?lang= override."""
    request_context = getattr(request, "ctx", None)
    clean_path = str(getattr(request_context, "clean_path", "") or getattr(request, "path", "") or "/")
    # A browser takes a path that starts with two slashes, or a slash and a backslash, for another host.
    clean_path = "/" + clean_path.lstrip("/\\")
    target_path = clean_path
    if use_i18n_path and language != default_language:
        target_path = f"{language_prefix(quote(language, safe=''))}{clean_path}"
    query_items = [(key, value) for key, value in parse_qsl(str(getattr(request, "query_string", "") or ""), keep_blank_values=True) if key != "lang"]
    query = urlencode(query_items)
    return f"{target_path}?{query}" if query else target_path


def language_menu_items(request: Any = None) -> list[dict[str, Any]]:
    """The language menu entries: code, locale, aliases, name, flag, flagUrl, is_current and url."""
    config = conf.settings.i18n
    registry = language_registry(request)
    current = current_language(request)
    default_language = registry.resolve(config.default_language) or registry.codes[0]
    items: list[dict[str, Any]] = []
    for definition in registry:
        try:
            flag_url = direct_flag_url(definition.flag, static_url=conf.settings.web.static.url)
        except ValueError as exc:
            raise RuntimeError(f"Language {definition.code} flag {definition.flag!r} cannot be resolved without settings.web.static.url") from exc
        items.append(
            {
                "code": definition.code,
                "locale": definition.code,
                "aliases": list(definition.aliases),
                "name": definition.name,
                "flag": definition.flag,
                "flagUrl": flag_url,
                "is_current": definition.code == current,
                "url": language_switch_url(request, definition.code, default_language=default_language, use_i18n_path=bool(config.use_i18n_path)),
            }
        )
    return items
