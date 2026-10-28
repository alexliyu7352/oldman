"""The action-protocol responses oldman adds: an API payload and a replace-html action, both as JSON."""

from __future__ import annotations

from markupsafe import Markup
from oldman_server.response import BaseHTTPResponse, json

from oldman.web.api import DefaultApiResponse, HtmlSwap, ReplaceHtmlAction


def api_response(payload: DefaultApiResponse, *, status: int = 200) -> BaseHTTPResponse:
    """Return a native JSON response for an Oldman API payload."""
    return json(payload.to_dict(), status=status)


def replace_html_response(
    html: str | Markup,
    *,
    target: str | None = None,
    swap: HtmlSwap | None = None,
    status: int = 200,
) -> BaseHTTPResponse:
    """Return one JSON replace-html action for a successful request."""
    if not 200 <= status < 300:
        raise ValueError("replace_html_response status must be between 200 and 299")
    return api_response(
        DefaultApiResponse(actions=[ReplaceHtmlAction(html=str(html), target=target, swap=swap)]),
        status=status,
    )


__all__ = ["api_response", "replace_html_response"]
