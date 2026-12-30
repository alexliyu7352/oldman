"""Template integration."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jinja2 import BaseLoader, ChoiceLoader, Environment, FileSystemLoader, PrefixLoader, Template, select_autoescape
from markupsafe import Markup
from oldman_server import Request
from oldman_server.response import HTTPResponse, raw

import oldman.conf as conf
from oldman.i18n import bind_translations, gettext, reset_translations
from oldman.i18n.translations import current_translations, translation_catalog
from oldman.web.html import html_attrs
from oldman.web.package_data import package_template_dir
from oldman.web.staticfiles import dev_mode_requested
from oldman.web.template._environment import TemplateEnvironment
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


def _templates_auto_reload() -> bool:
    """Whether a changed template file shows without a restart: `web.template.auto_reload`; unset, `core.debug` or the Vite development mode.

    打开时 Jinja 每次渲染都到磁盘上看一遍用到的每个模板（包括继承和引入的）有没有变。开发模式（`OLDMAN_DEV`）下 Vite 发现模板改动就刷新页面，
    那时要拿到新的内容，而它不打开 `core.debug`。没有载入设置时和设置的默认值一样，不看。
    """
    try:
        settings = conf.settings
        configured, debug = settings.web.template.auto_reload, settings.core.debug
    except RuntimeError:
        return False
    return debug or dev_mode_requested() if configured is None else configured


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
    """Install Oldman project/package template lookup on an existing environment.

    第一次调用建好查找链：传入的项目目录、环境原有的 loader、框架共享模板、`framework:` 前缀。已经装过时再传一个
    目录，就把它加在已有的项目目录之后、框架模板之前（同一个目录不重复加），并清掉模板缓存，让它覆盖的框架模板立即生效。
    """
    installed_loader = getattr(environment, _TEMPLATE_LOADERS_MARKER, None)
    if installed_loader is not None and installed_loader is environment.loader:
        # The installed chain is always the ChoiceLoader this function built.
        if project_dir is not None and isinstance(installed_loader, ChoiceLoader):
            _add_project_dir(environment, installed_loader, Path(project_dir))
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


def _add_project_dir(environment: Environment, chain: ChoiceLoader, directory: Path) -> None:
    """Put one more project directory into an installed chain, right before the framework's templates."""
    package_dir = str(package_template_dir())
    position = len(chain.loaders)
    project_paths: set[str] = set()
    for index, loader in enumerate(chain.loaders):
        if isinstance(loader, FileSystemLoader) and package_dir in loader.searchpath:
            position = index
            break
        project_paths.update(_file_search_paths(loader))
    if str(directory) in project_paths:
        return
    chain.loaders = [*chain.loaders[:position], FileSystemLoader(str(directory)), *chain.loaders[position:]]
    if environment.cache is not None:
        environment.cache.clear()


def _file_search_paths(loader: BaseLoader) -> list[str]:
    """The directories a project-side loader searches, through nested choice loaders."""
    if isinstance(loader, FileSystemLoader):
        return list(loader.searchpath)
    if isinstance(loader, ChoiceLoader):
        return [path for child in loader.loaders for path in _file_search_paths(child)]
    return []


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

    项目模板目录（`web.template.dir`）在前、框架模板在后；异步渲染，html、htm、xml 自动转义，`url_for` 是 app 的。
    `WebApplication.init()` 在加载视图之前就建好它，项目的 `init()` 往这同一个环境里登记自己的全局。
    """
    environment = getattr(app.ctx, "template_environment", None)
    if environment is None:
        # The answer depends on the name of the template alone, and every rendering with a macro asks again.
        autoescape = lru_cache(maxsize=None)(select_autoescape())
        environment = TemplateEnvironment(autoescape=autoescape, enable_async=True, auto_reload=_templates_auto_reload())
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
        return default_template_environment()
    environment = app_template_environment(app)
    installed = getattr(environment, _TEMPLATE_LOADERS_MARKER, None)
    if installed is None or installed is not environment.loader:
        install_template_loaders(environment)
    return environment


@lru_cache(maxsize=1)
def default_template_environment() -> Environment:
    """Create async component template environment for tests and no-app rendering."""
    environment = TemplateEnvironment(
        loader=build_template_loader(),
        autoescape=select_autoescape(["html", "xml"]),
        enable_async=True,
        auto_reload=_templates_auto_reload(),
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


async def render_to_string(template: Template, context: Mapping[str, Any]) -> str:
    """Render one loaded template in its environment's mode.

    异步环境用 `render_async`，同步环境用 `render`。框架里渲染模板的地方都经过这里：app 的环境总是异步的，
    项目或测试自己传进来的环境可能是同步的，两种都要能渲染。
    """
    # The language of a page is looked up once, not again for every message in it.
    catalog = translation_catalog() if current_translations.get() is None else None
    binding = None if catalog is None else bind_translations(catalog)
    try:
        if template.environment.is_async:
            return await template.render_async(**context)
        return template.render(**context)
    finally:
        if binding is not None:
            reset_translations(binding)


async def render_component_template(owner: Any, template_name: str, context: dict[str, Any]) -> Markup:
    """Render component template asynchronously when supported."""
    template = get_template_environment(owner).get_template(template_name)
    return Markup(await render_to_string(template, context))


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

    当前请求以 `request` 写进 `context`（直接写进传入的那个 dict），`{% csrf_token %}` 和壳层 partial 从这里读。
    `environment` 默认是 app 的环境，`app` 默认是当前请求的 app。
    """
    if bool(template_name) == bool(template_source):
        raise ValueError("render_template takes exactly one of template_name and template_source")
    request = Request.get_current()
    values = context if context else {}
    values["request"] = request
    if environment is None:
        environment = app_template_environment(app if app is not None else request.app)
    template = environment.get_template(template_name) if template_name else environment.from_string(template_source)
    content = await render_to_string(template, values)
    return raw(content, status, headers, content_type)  # an HTTPResponse, which the server makes in one step


async def render_fragment(request: Any, template_name: str, **context: Any) -> Markup:
    """Render one HTML fragment (a modal body, a result panel) through the app's installed environment.

    `request` joins the context so partials can read the session, locale or CSRF token; the caller
    decides what to do with the markup (a JSON modal payload, a ReplaceHtml action, a 422 fragment).
    """
    context.setdefault("request", request)
    # 和兄弟函数走同一条路：装上框架自己的模板目录并注册组件 filter/global，
    # 否则只有已经装过 loader 的 app 能渲染框架自带的片段。
    environment = get_template_environment(SimpleNamespace(request=request))
    return Markup(await render_to_string(environment.get_template(template_name), context))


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
    "render_to_string",
    "site_name",
    "template_globals",
]
