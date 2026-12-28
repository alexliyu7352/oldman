"""Authenticate a request by the browser session its cookie opened."""

from __future__ import annotations

from typing import Any

from oldman.web.authentication.base import ANONYMOUS_USER, SESSION_METHOD, Authentication, session_authentication
from oldman.web.session.base import attached_session


def forget_session_authentication(request: Any) -> None:
    """After this request's own session ended, it no longer authenticates by it.

    Only a session authentication is dropped: a request that proved itself some other way
    is still that caller after its browser signs out.
    """
    ctx: Any = getattr(request, "ctx", None)
    current = getattr(ctx, "auth", None)
    if isinstance(current, Authentication) and current.method == SESSION_METHOD:
        ctx.user = ANONYMOUS_USER
        ctx.auth = None


class SessionAuthentication:
    """The signed-in browser session, if the request has one.

    It reads what the Session middleware already attached.
    """

    name = SESSION_METHOD

    def authenticate(self, request: Any) -> Authentication | None:
        return session_authentication(attached_session(request))

    def _known_by_header(self) -> dict[str, dict[str, Authentication]] | None:
        """No header: the Session middleware read the cookie and left its find on ``request.ctx`` (``SESSION_NAMES``)."""
        return {}


__all__ = ["SessionAuthentication", "forget_session_authentication"]
