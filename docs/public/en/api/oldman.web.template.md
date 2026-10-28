# `oldman.web.template`

Generated from the source by `scripts/api_index.py`; do not edit by hand. [All packages](README.md)

Template integration.

Import with `from oldman.web.template import <name>`.

## `add_framework_template_dir`

function · defined in `oldman.web.template`

```python
def add_framework_template_dir(environment: Environment, directory: str | Path) -> None
```

Add an installed framework App's template directory (the Admin's) to the `framework:` names.

## `app_template_environment`

function · defined in `oldman.web.template`

```python
def app_template_environment(app: Any) -> Environment
```

The template environment of one app, created on first use at `app.ctx.template_environment`.

## `build_template_loader`

function · defined in `oldman.web.template`

```python
def build_template_loader(project_dir: str | Path | None=None) -> ChoiceLoader
```

Build loader with project templates taking priority over package templates.

## `default_template_environment`

function · defined in `oldman.web.template`

```python
def default_template_environment() -> Environment
```

Create async component template environment for tests and no-app rendering.

## `framework_template_dirs`

function · defined in `oldman.web.template`

```python
def framework_template_dirs(environment: Environment) -> tuple[Path, ...]
```

The directories `framework:` names resolve in, in lookup order: the shared templates, then installed framework Apps.

## `FRAMEWORK_TEMPLATE_PREFIX`

value · defined in `oldman.web.template`

```python
FRAMEWORK_TEMPLATE_PREFIX = 'framework'
```

Names starting with this and a colon (``framework:oldman/...``) are looked up only in the framework's own template directories. A project that overrides a page can still extend the framework's original of that page and change one block.

## `get_template_environment`

function · defined in `oldman.web.template`

```python
def get_template_environment(owner: Any=None) -> Environment
```

Return a template environment usable by server-rendered components.

## `I18nExtension`

class · defined in `oldman.web.template.i18n_extension`

```python
class I18nExtension(Extension)
```

Render language-aware URL metadata through the configured Web service.

Members:

- `def parse(parser: Any) -> nodes.Node` — Parse an alternate-URL or language-switcher tag.

## `install_template_loaders`

function · defined in `oldman.web.template`

```python
def install_template_loaders(environment: Environment, project_dir: str | Path | None=None) -> Environment
```

Install Oldman project/package template lookup on an existing environment.

## `register_component_filters`

function · defined in `oldman.web.template`

```python
def register_component_filters(environment: Environment) -> None
```

Register globals and filters required by component templates.

## `render_component_template`

function · defined in `oldman.web.template`

```python
async def render_component_template(owner: Any, template_name: str, context: dict[str, Any]) -> Markup
```

Render component template asynchronously when supported.

## `render_fragment`

function · defined in `oldman.web.template`

```python
async def render_fragment(request: Any, template_name: str, **context: Any) -> Markup
```

Render one HTML fragment (a modal body, a result panel) through the app's installed environment.

## `render_template`

function · defined in `oldman.web.template`

```python
async def render_template(template_name: str='', status: int=200, headers: dict[str, str] | None=None, content_type: str='text/html; charset=utf-8', app: Any=None, environment: Environment | None=None, context: dict[str, Any] | None=None, *, template_source: str='') -> HTTPResponse
```

Render a template, or `template_source`, into an HTML response for the current request.

## `render_to_string`

function · defined in `oldman.web.template`

```python
async def render_to_string(template: Template, context: Mapping[str, Any]) -> str
```

Render one loaded template in its environment's mode.

## `site_name`

function · defined in `oldman.web.template`

```python
def site_name() -> str
```

The site's name for templates (brand, error pages): `core.site_name`, or `core.app_name` when unset.

## `template_globals`

function · defined in `oldman.web.template_globals`

```python
def template_globals(environment: Environment) -> MutableMapping[str, Any]
```

``environment.globals``, typed as the mapping of anything it is.
