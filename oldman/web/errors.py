"""HTML fallback pages for Oldman Web applications."""

from __future__ import annotations

from functools import lru_cache
from types import SimpleNamespace
from typing import Any

from jinja2 import Environment, Template
from oldman_server.errorpages import RENDERERS_BY_CONTENT_TYPE, HTMLRenderer, exception_response, guess_mime
from oldman_server.exceptions import OldmanServerException
from oldman_server.handlers import ErrorHandler
from oldman_server.response import html

from oldman.logging import logger
from oldman.web.template import get_template_environment, render_to_string


def _http_error(exception: Exception) -> tuple[int, dict[str, str] | None]:
    """The status and headers of the answer: only the server's own exceptions say what the visitor gets.

    别的例外也有叫这两个名字的属性，说的是别处的事：连不上的 Redis 是 None，上游答 404 是上游的 404。它们都是本站的 500，与服务器自己的规则相同。
    """
    return (exception.status_code, exception.headers) if isinstance(exception, OldmanServerException) else (500, None)


def _find_error_template(environment: Environment, status: int) -> Template:
    """The page for this status, or the one for all of them; the project's own comes before the framework's."""
    return environment.select_template((f"errors/{status}.html", f"oldman/errors/{status}.html", "errors/default.html", "oldman/errors/default.html"))


#: The same, looked for once: Jinja remembers the templates it found, and asks the disk again for those that are not there.
_error_template = lru_cache(maxsize=64)(_find_error_template)


async def render_html_error_response(request: Any, exception: Exception):
    """Render an explicitly selected HTML error, including project overrides."""
    status, headers = _http_error(exception)
    try:
        environment = get_template_environment(SimpleNamespace(request=request))
        find = _find_error_template if environment.auto_reload else _error_template
        template = find(environment, status)
        # Only an exception that opts in by carrying page_description puts text on the page;
        # other messages may hold internal detail and never reach production HTML.
        context = {
            "request": request,
            "status_code": status,
            "description": getattr(exception, "page_description", None),
        }
        content = await render_to_string(template, context)
        return html(content, status=status, headers=headers)
    except Exception:
        logger.exception("Failed to render Oldman %s error page", status)
        handler = request.app.error_handler
        return exception_response(
            request,
            exception,
            debug=handler.debug,
            fallback="html",
            base=handler.base,
            renderer=HTMLRenderer,
        )


class ErrorPageHandler(ErrorHandler):
    """Render project-overridable HTML pages without changing API errors."""

    # Asynchronous where the server's is synchronous: the server awaits whatever the error handler returns.
    async def default(self, request: Any, exception: Exception):  # pyrefly: ignore[bad-override]
        """Use project-overridable templates for production HTML errors."""
        status, _ = _http_error(exception)
        fallback = request.app.config.FALLBACK_ERROR_FORMAT
        mime = guess_mime(request, fallback)
        self.log(request, exception)
        if status < 400 or mime != "text/html" or (status >= 500 and self.debug):
            # What the server's own handler does, without working out the format a second time.
            renderer = RENDERERS_BY_CONTENT_TYPE.get(mime, self.base)
            return exception_response(request, exception, debug=self.debug, base=self.base, fallback=fallback, renderer=renderer)
        return await render_html_error_response(request, exception)


__all__ = ["ErrorPageHandler", "render_html_error_response"]
