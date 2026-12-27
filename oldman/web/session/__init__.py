"""Public Web session extension and typed request accessor."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, cast

from oldman_server import OldmanServer, Request
from oldman_server.middleware import MiddlewareLocation
from oldman_server.response import BaseHTTPResponse, HTTPResponse, empty
from redis.exceptions import RedisError

import oldman.conf as conf
from oldman.logging import logger
from oldman.web.context import on_first_read
from oldman.web.request import existing_context
from oldman.web.session.base import DefaultSessionInterface, SessionData

__all__ = (
    "DefaultSessionInterface",
    "Session",
    "SessionData",
    "get_session_data",
    "session",
)


#: request.ctx attribute: cookies to write with the session cookie's policy once the session is saved.
_POLICY_COOKIES = "_oldman_session_policy_cookies"


class Session:
    """Install typed Redis sessions and expose session-management operations."""

    def __init__(
        self,
        app: OldmanServer | None = None,
        interface: DefaultSessionInterface | type[DefaultSessionInterface] | None = None,
    ) -> None:
        """Optionally install the extension on an existing server application."""
        self.interface: DefaultSessionInterface | None = None
        if app is not None:
            self.init_app(app, interface)

    def init_app(
        self,
        app: OldmanServer,
        interface: DefaultSessionInterface | type[DefaultSessionInterface] | None = None,
        *,
        session_model: type[SessionData] = SessionData,
    ) -> None:
        """Install middleware and build the default interface from process settings."""
        selected = interface or self._configured_interface(session_model)
        self.interface = selected() if isinstance(selected, type) else selected
        app.ctx.session = self

        chosen = self.interface
        setattr(app.ctx, chosen.fetched_name, chosen)
        # Both put what they return on the context themselves.
        on_first_read(app, chosen.session_name, chosen.session_of, keep=False)
        on_first_read(app, chosen.state_name, chosen.state_of, keep=False)

        # Both are plain functions: a request without a session cookie has nothing to wait for, not even a coroutine.
        def add_session_to_request(request: Request) -> Coroutine[Any, Any, HTTPResponse | None] | None:
            """Read the stored session before handlers run, for a request that brings a session cookie."""
            sid = request.cookies.get(chosen.cookie_name)
            return read(request, sid) if sid else None

        def save_session(request: Request, response: BaseHTTPResponse) -> Coroutine[Any, Any, HTTPResponse | None] | None:
            """Persist a changed session after the handler returns, and write the cookies that go with it."""
            if chosen.is_settled(request) and not has_policy_cookies(request):
                return None
            return save(request, response)

        def has_policy_cookies(request: Request) -> bool:
            ctx = existing_context(request)
            return ctx is not None and _POLICY_COOKIES in vars(ctx)

        async def read(request: Request, sid: str) -> HTTPResponse | None:
            try:
                await chosen.fetch(request, sid)
            except asyncio.CancelledError:
                raise
            except RedisError:
                logger.exception("Session Redis read failed")
                return empty(status=503)
            return None

        async def save(request: Request, response: BaseHTTPResponse) -> HTTPResponse | None:
            try:
                await chosen.settle(request)
                if chosen.session_name in (written := vars(request.ctx)):
                    await chosen.save(request, response)
            except asyncio.CancelledError:
                raise
            except RedisError:
                logger.exception("Session Redis write failed")
                return empty(status=503)
            # Any other error goes to the error handler like a handler's own: the server does not send the original response.
            # After save(), not inside it: save() returns early when nothing changed, and these
            # cookies go out regardless.
            for name, (value, max_age) in written.get(_POLICY_COOKIES, {}).items():
                chosen.write_policy_cookie(response, name, value, max_age=max_age)
            return None

        app.register_middleware(add_session_to_request, MiddlewareLocation.REQUEST.name, priority=0)
        app.register_middleware(save_session, MiddlewareLocation.RESPONSE.name)

    @staticmethod
    def _configured_interface(
        session_model: type[SessionData],
    ) -> DefaultSessionInterface:
        """Map the active Session settings into one Redis-lazy interface."""
        config = conf.settings.web.session
        return DefaultSessionInterface(
            expiry=config.expiry,
            cookie_name=config.cookie_name,
            domain=config.cookie_domain,
            httponly=config.cookie_httponly,
            secure=config.cookie_secure,
            samesite=config.cookie_samesite,
            redis_alias=config.redis_alias,
            session_model=session_model,
        )

    async def login(self, session_data: SessionData) -> str:
        """Create an ordinary login that may coexist with other user sessions."""
        return await self._require_interface().login(session_data)

    async def exclusive_login(self, session_data: SessionData) -> str:
        """Create an exclusive login and revoke the user's other sessions."""
        return await self._require_interface().exclusive_login(session_data)

    async def validate_exclusive_session(self, session_id: str, user_id: int) -> bool:
        """Return whether the SID is the user's only active session."""
        return await self._require_interface().validate_exclusive_session(session_id, user_id)

    async def validate_session(self, session_id: str, user_id: int) -> bool:
        """Return whether an ordinary SID is still active for one user."""
        return await self._require_interface().validate_session(session_id, user_id)

    async def logout(self, session_id: str | None) -> None:
        """Resolve and idempotently delete one stored session."""
        await self._require_interface().logout(session_id)

    async def force_logout_user(self, user_id: int) -> tuple[str, ...]:
        """Delete and return all active session IDs for one user."""
        return await self._require_interface().force_logout_user(user_id)

    async def get_active_session_ids(self, user_id: int) -> tuple[str, ...]:
        """Return all active session IDs for one user."""
        return await self._require_interface().get_active_session_ids(user_id)

    async def is_user_online(self, user_id: int) -> bool:
        """Return whether one user has any active sessions."""
        return await self._require_interface().is_user_online(user_id)

    def update_session_id_to_cookie(
        self,
        response: BaseHTTPResponse,
        new_sid: str,
        session_data: SessionData,
    ) -> None:
        """Write a newly created login SID to a response cookie."""
        self._require_interface().update_session_id_to_cookie(response, new_sid, session_data)

    def get_session_id(self, request: Request) -> str:
        """Return the request SID captured by Session middleware."""
        return self._require_interface().get_session_id(request)

    def opened_session_id(self, request: Request) -> str | None:
        """The request SID, or None when this middleware did not open the request's session (a hand-built request)."""
        return self._require_interface().opened_session_id(request)

    def send_cookie(self, request: Request, name: str, value: str, *, max_age: int) -> None:
        """Have the response carry this cookie, written the way the session cookie is, once the session is saved.

        For a cookie that must reach exactly where the session cookie does - the CSRF manager's id
        for anonymous visitors. Its Domain, Secure and SameSite are the session cookie's; it is
        HttpOnly. Only a request this middleware opened has a response it writes to.
        """
        if self.opened_session_id(request) is None:
            raise RuntimeError("Session middleware has not initialized this request")
        vars(request.ctx).setdefault(_POLICY_COOKIES, {})[name] = (value, max_age)

    def _require_interface(self) -> DefaultSessionInterface:
        """Return the installed interface or report incorrect extension use."""
        if self.interface is None:
            raise RuntimeError("Session.init_app() must be called before using the session manager")
        return self.interface

    @staticmethod
    def get_session_manager(request: Request) -> Session:
        """Return the Session extension installed on the request application."""
        manager = getattr(request.app.ctx, "session", None)
        if not isinstance(manager, Session):
            raise RuntimeError("Session is not installed on this application")
        return manager

    @staticmethod
    async def logout_session(request: Request) -> None:
        """Log out the current request and schedule its cookie for deletion."""
        manager = Session.get_session_manager(request)
        await manager._require_interface()._logout_request(request)


def get_session_data[TSessionData: SessionData](request: Request, model: type[TSessionData]) -> TSessionData:
    """Return the request session with a statically precise application type."""
    if not isinstance(model, type) or not issubclass(model, SessionData):
        raise TypeError("model must be a SessionData subclass")
    manager = Session.get_session_manager(request)
    interface = manager._require_interface()
    value = getattr(request.ctx, interface.session_name, None)
    if value is None:
        raise RuntimeError("Session middleware has not initialized this request")
    if not isinstance(value, model):
        raise TypeError(f"Request session is {type(value).__qualname__}, not {model.__qualname__}")
    return cast(TSessionData, value)


# WebApplication installs this process-local extension only when Session is enabled.
session = Session()
