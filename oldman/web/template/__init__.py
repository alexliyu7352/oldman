"""Template integration."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jinja2 import BaseLoader, ChoiceLoader, Environment, FileSystemLoader, PrefixLoader, select_autoescape
from markupsafe import Markup
from sanic.response import HTTPResponse

import oldman.conf as conf
from oldman.i18n import gettext
from oldman.web.html import html_attrs
from oldman.web.package_data import package_template_dir
from oldman.web.request import get_current_request
from oldman.web.template.i18n_extension import I18nExtension
from oldman.web.template_globals import template_globals

_TEMPLATE_LOADERS_MARKER = "_oldman_template_loaders_installed"
_FRAMEWORK_LOADER_MARKER = "_oldman_framework_template_loader"

#: Names starting with this and a colon (``framework:oldman/...``) are looked up only in the
#: framework's own template directories. A project that overrides a page can still extend the
#: framework's original of that page and change one block.
FRAMEWORK_TEMPLATE_PREFIX = "framework"


def project_template_dir() -> Path:
    """Return configured project template directory."""
    try:
        return Path(conf.settings.web.template.dir)
    except RuntimeError:
        return package_template_dir()


def _framework_prefix_loader(framework_loader: ChoiceLoader) -> PrefixLoader:
    """Serve `framework:<name>` from the framework directories behind `framework_loader`."""
    return PrefixLoader({FRAMEWORK_TEMPLATE_PREFIX: framework_loader}, delimiter=":")


def build_template_loader(project_dir: str | Path | None = None) -> ChoiceLoader:
    """Build loader with project templates taking priority over package templates."""
    loaders: list[BaseLoader] = []
    resolved_project_dir = Path(project_dir) if project_dir is not None else project_template_dir()
    loaders.append(FileSystemLoader(str(resolved_project_dir)))
    loaders.append(FileSystemLoader(str(package_template_dir())))
    loaders.append(_framework_prefix_loader(ChoiceLoader([FileSystemLoader(str(package_template_dir()))])))
    return ChoiceLoader(loaders)


def install_template_loaders(environment: Environment, project_dir: str | Path | None = None) -> Environment:
    """Install Oldman project/package template lookup on an existing environment."""
    installed_loader = getattr(environment, _TEMPLATE_LOADERS_MARKER, None)
    if installed_loader is not None and installed_loader is environment.loader:
        register_component_filters(environment)
        return environment

    loaders: list[BaseLoader] = []
    if project_dir is not None:
        loaders.append(FileSystemLoader(str(Path(project_dir))))
    if environment.loader is not None:
        loaders.append(environment.loader)
    elif project_dir is None:
        loaders.append(FileSystemLoader(str(project_template_dir())))
    loaders.append(FileSystemLoader(str(package_template_dir())))
    # One `framework:` loader per environment. A second call wraps the previous loader, which
    # already holds it, so it is added only the first time.
    if getattr(environment, _FRAMEWORK_LOADER_MARKER, None) is None:
        framework_loader = ChoiceLoader([FileSystemLoader(str(package_template_dir()))])
        setattr(environment, _FRAMEWORK_LOADER_MARKER, framework_loader)
        loaders.append(_framework_prefix_loader(framework_loader))
    environment.loader = ChoiceLoader(loaders)
    register_component_filters(environment)
    setattr(environment, _TEMPLATE_LOADERS_MARKER, environment.loader)
    return environment


def add_framework_template_dir(environment: Environment, directory: str | Path) -> None:
    """Add an installed framework App's template directory (the Admin's) to the `framework:` names.

    The project's own templates still come first for ordinary names; this only decides what a
    `framework:` name can reach. Adding the same directory again changes nothing.
    """
    install_template_loaders(environment)
    framework_loader: ChoiceLoader = getattr(environment, _FRAMEWORK_LOADER_MARKER)
    path = str(Path(directory))
    if path not in _framework_search_paths(framework_loader):
        framework_loader.loaders = [*framework_loader.loaders, FileSystemLoader(path)]


def framework_template_dirs(environment: Environment) -> tuple[Path, ...]:
    """The directories `framework:` names resolve in, in lookup order: the shared templates, then installed framework Apps."""
    framework_loader = getattr(environment, _FRAMEWORK_LOADER_MARKER, None)
    if framework_loader is None:
        return ()
    return tuple(Path(path) for path in _framework_search_paths(framework_loader))


def _framework_search_paths(framework_loader: ChoiceLoader) -> list[str]:
    """Every search path of the file loaders behind the `framework:` prefix."""
    return [path for loader in framework_loader.loaders if isinstance(loader, FileSystemLoader) for path in loader.searchpath]


def app_template_environment(app: Any) -> Environment:
    """The template environment of one app, created on first use at `app.ctx.template_environment`.

    The project's templates (`web.template.dir`) come first, then the framework's; rendering is async, autoescape
    covers html, htm and xml, and `url_for` is the app's. `WebApplication.init()` creates it before the views load,
    so a project's `init()` adds its own globals to this one environment.
    """
    environment = getattr(app.ctx, "template_environment", None)
    if environment is None:
        environment = Environment(autoescape=select_autoescape(), enable_async=True)
        install_template_loaders(environment, project_template_dir())
        template_globals(environment)["url_for"] = app.url_for
        app.ctx.template_environment = environment
    return environment


def get_template_environment(owner: Any = None) -> Environment:
    """Return a template environment usable by server-rendered components.

    `owner.request.app` 的环境；没有请求或 app 时（测试、脱离请求的渲染）用 `default_template_environment()`。
    """
    request = getattr(owner, "request", None)
    app = getattr(request, "app", None)
    if app is None:
        environment = default_template_environment()
    else:
        environment = app_template_environment(app)
        if getattr(environment, _TEMPLATE_LOADERS_MARKER, None) is not environment.loader:
            install_template_loaders(environment)
    register_component_filters(environment)
    return environment


@lru_cache(maxsize=1)
def default_template_environment() -> Environment:
    """Create async component template environment for tests and no-app rendering."""
    environment = Environment(
        loader=build_template_loader(),
        autoescape=select_autoescape(["html", "xml"]),
        enable_async=True,
    )
    register_component_filters(environment)
    return environment


def site_name() -> str:
    """The site's name for templates (brand, error pages): `core.site_name`, or `core.app_name` when unset."""
    return conf.settings.core.resolved_site_name()


def current_year() -> int:
    """Return the calendar year for footers; evaluated per render so long-running processes stay right."""
    return datetime.now().year


def register_component_filters(environment: Environment) -> None:
    """Register globals and filters required by component templates."""
    environment.filters.setdefault("html_attrs", html_attrs)
    template_globals(environment).setdefault("_", gettext)
    template_globals(environment).setdefault("current_year", current_year)
    # Shell partials read the language and CSRF state through these; imported lazily (they import settings).
    from oldman.web.auth.account import account_urls
    from oldman.web.i18n.translation import current_language, language_menu_items
    from oldman.web.security.csrf.csrf_extension import CsrfExtension
    from oldman.web.security.csrf.manager import csrf_token_for

    template_globals(environment).setdefault("current_language", current_language)
    template_globals(environment).setdefault("language_menu_items", language_menu_items)
    template_globals(environment).setdefault("csrf_token_for", csrf_token_for)
    # A dashboard's topbar and base read the site's account addresses (settings.web.account) through this.
    template_globals(environment).setdefault("account_urls", account_urls)
    template_globals(environment).setdefault("site_name", site_name)
    # 框架自带的表单片段用 `{% csrf_token %}`（web.md 里记的那个写法），所以这个标签必须跟着组件
    # 环境一起到位，而不是只在装了 CSRF manager 的 app 上可用。标签本身只读 request.ctx，没有别的依赖。
    environment.add_extension(CsrfExtension)


async def render_component_template(owner: Any, template_name: str, context: dict[str, Any]) -> Markup:
    """Render component template asynchronously when supported."""
    template = get_template_environment(owner).get_template(template_name)
    if getattr(template.environment, "is_async", False):
        return Markup(await template.render_async(**context))
    return Markup(template.render(**context))


async def render_template(
    template_name: str = "",
    status: int = 200,
    headers: dict[str, str] | None = None,
    content_type: str = "text/html; charset=utf-8",
    app: Any = None,
    environment: Environment | None = None,
    context: dict[str, Any] | None = None,
    *,
    template_source: str = "",
) -> HTTPResponse:
    """Render a template, or `template_source`, into an HTML response for the current request.

    The current request goes into `context` as `request` (into the passed dict itself), which
    `{% csrf_token %}` and the shell partials read. `environment` defaults to the app's, `app` to the request's.
    """
    if bool(template_name) == bool(template_source):
        raise ValueError("render_template takes exactly one of template_name and template_source")
    request = get_current_request()
    values = context if context else {}
    values["request"] = request
    if environment is None:
        environment = app_template_environment(app if app is not None else request.app)
    template = environment.get_template(template_name) if template_name else environment.from_string(template_source)
    content = await template.render_async(**values)
    return HTTPResponse(content, status=status, headers=headers, content_type=content_type)


async def render_fragment(request: Any, template_name: str, **context: Any) -> Markup:
    """Render one HTML fragment (a modal body, a result panel) through the app's installed environment.

    `request` joins the context so partials can read the session, locale or CSRF token; the caller
    decides what to do with the markup (a JSON modal payload, a ReplaceHtml action, a 422 fragment).
    """
    context.setdefault("request", request)
    # 和兄弟函数走同一条路：装上框架自己的模板目录并注册组件 filter/global，
    # 否则只有已经装过 loader 的 app 能渲染框架自带的片段。
    environment = get_template_environment(SimpleNamespace(request=request))
    template = environment.get_template(template_name)
    if getattr(environment, "is_async", False):
        return Markup(await template.render_async(**context))
    return Markup(template.render(**context))


__all__ = [
    "FRAMEWORK_TEMPLATE_PREFIX",
    "I18nExtension",
    "add_framework_template_dir",
    "app_template_environment",
    "build_template_loader",
    "default_template_environment",
    "framework_template_dirs",
    "get_template_environment",
    "install_template_loaders",
    "register_component_filters",
    "render_template",
    "render_component_template",
    "render_fragment",
    "site_name",
    "template_globals",
]
