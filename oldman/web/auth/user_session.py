"""Shared current-user session views and response helpers."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from markupsafe import escape
from oldman_server import Unauthorized, json

import oldman.conf as conf
from oldman.auth import change_user_password, check_user_password, get_user_by_id
from oldman.auth.settings import AuthSettings
from oldman.db import DatabaseManager
from oldman.i18n import LanguageRegistry, gettext
from oldman.web.api import (
    ApiErrorCode,
    CloseModalAction,
    DefaultApiFormResponse,
    FeedbackAction,
    RedirectAction,
    ResponseAction,
    form_error_response,
    modal_not_found_response,
    modal_response,
)
from oldman.web.auth.forms import SessionPasswordForm
from oldman.web.auth.session import revoke_user_logins
from oldman.web.i18n.paths import localized_path
from oldman.web.session import SessionData
from oldman.web.template import render_component_template

# Long enough for the success toast to be read before the browser leaves for the login page.
SIGN_IN_AGAIN_DELAY_MS = 1500


@dataclass(frozen=True, slots=True)
class UserSessionProfile:
    """Template-safe projection of one strongly typed login snapshot."""

    username: str
    display_name: str
    login_ip: str
    login_time: str
    is_active: bool
    is_staff: bool
    is_superuser: bool


def session_profile(session_data: SessionData) -> UserSessionProfile:
    """Build the current-session page data without querying the User table."""
    login_time = "-"
    if session_data.login_time:
        try:
            login_time = dt.datetime.fromtimestamp(
                session_data.login_time,
                tz=dt.UTC,
            ).strftime("%Y-%m-%d %H:%M UTC")
        except (OverflowError, OSError, ValueError):
            login_time = "-"
    return UserSessionProfile(
        username=session_data.username or "-",
        display_name=session_data.display_name or session_data.username or "-",
        login_ip=session_data.login_ip or "-",
        login_time=login_time,
        is_active=session_data.is_active,
        is_staff=session_data.is_staff,
        is_superuser=session_data.is_superuser,
    )


async def render_session_password_modal(
    request: Any,
    *,
    action: str,
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
):
    """Render the password form for the User identified by this request Session."""
    session_data = authenticated_session(request)
    user_id = _authenticated_user_id(session_data)
    user = await get_user_by_id(
        user_id,
        auth_settings=auth_settings,
        db_manager=db_manager,
    )
    if user is None:
        return modal_not_found_response(
            gettext("Change Password", request=request),
            gettext("Current session user not found.", request=request),
        )

    form = SessionPasswordForm(request=request, user=user, auth_settings=auth_settings)
    modal_html = await render_component_template(
        form,
        "oldman/auth/partials/password_form.html",
        {"action": action, "form": form, "user": user},
    )
    username = escape(str(getattr(user, "username", session_data.username)))
    return modal_response(f"{gettext('Change Session Password', request=request)} · {username}", html=modal_html)


async def update_session_password(
    request: Any,
    *,
    login_url: str | None = None,
    success_actions: Sequence[ResponseAction] = (),
    auth_settings: AuthSettings | None = None,
    db_manager: DatabaseManager | None = None,
):
    """Change the current User password, then sign the user out everywhere.

    Two things separate this from an administrator setting someone else's password. The
    current password is required, so holding a session is not by itself enough to take the
    account over; and the change ends every session the user had, this browser included, so
    the new password is what gets them back in.

    Ending the current session too is what makes the outcome independent of session policy:
    whether the site runs exclusive logins or lets one user hold several, a password change
    leaves nothing behind for a stolen cookie to use, and the browser is simply asked to
    sign in again.

    `login_url` is where the browser goes afterwards; omitted, the site's `web.account.login_url`.
    """
    session_data = authenticated_session(request)
    user_id = _authenticated_user_id(session_data)
    current = await get_user_by_id(user_id, auth_settings=auth_settings, db_manager=db_manager)
    if current is None:
        return form_error_response(
            gettext("Current session user not found", request=request),
            status=404,
        )
    form = SessionPasswordForm.from_request(request, user=current, auth_settings=auth_settings)
    if not await form.validate():
        return json(form.to_api_response().to_dict())
    if not await check_user_password(current, str(form.cleaned_data["current_password"])):
        message = gettext("Current password is incorrect.", request=request)
        return form_error_response(message, errors={"current_password": message})

    user = await change_user_password(
        user_id,
        str(form.cleaned_data["password"]),
        auth_settings=auth_settings,
        db_manager=db_manager,
    )
    if user is None:
        return form_error_response(
            gettext("Current session user not found", request=request),
            status=404,
        )

    if login_url is None:
        login_url = conf.settings.web.account.login_url
    message = gettext("Session password changed", request=request)
    actions: list[ResponseAction] = [
        FeedbackAction(
            title=message,
            text=gettext("Your password was updated. Please sign in again.", request=request),
            icon="success",
        ),
        *success_actions,
        CloseModalAction(),
        RedirectAction(url=localized_path(request, login_url), delay_ms=SIGN_IN_AGAIN_DELAY_MS),
    ]
    payload = DefaultApiFormResponse(
        error_code=ApiErrorCode.OK,
        message=message,
        actions=actions,
    )
    # Every session this user held, this request's own included: nothing is left for a
    # stolen cookie to use, and the new password is what gets the browser back in.
    await revoke_user_logins(request, user_id)
    return json(payload.to_dict())


def save_language_preference(
    request: Any,
    *,
    registry: LanguageRegistry,
):
    """Normalize one browser language preference and remember it in the language cookie.

    The only writer of that cookie (`i18n.cookie_name`, lifetime `i18n.cookie_max_age`): the browser
    posts its choice here and then loads the page in the new language. Secure follows the session
    cookie; not HttpOnly, so a project's own script may still read the language.
    """
    payload = request.json if isinstance(request.json, Mapping) else {}
    language = registry.resolve(str(payload.get("language", "")))
    if not language:
        message = gettext("Unsupported language.", request=request)
        return form_error_response(
            message,
            errors={"language": message},
        )

    response = json(
        DefaultApiFormResponse(
            error_code=ApiErrorCode.OK,
            message=gettext("Language preference saved.", request=request),
            data={"language": language},
        ).to_dict()
    )
    config = conf.settings.i18n
    response.add_cookie(
        config.cookie_name,
        language,
        httponly=False,
        max_age=config.cookie_max_age,
        path="/",
        samesite="Lax",
        secure=conf.settings.web.session.cookie_secure,
    )
    return response


def _request_session(request: Any) -> SessionData:
    """Return the strongly typed request Session or report missing middleware."""
    session_data = getattr(getattr(request, "ctx", None), "session", None)
    if not isinstance(session_data, SessionData):
        raise RuntimeError("Current-user views require Session middleware")
    return session_data


def authenticated_session(request: Any) -> SessionData:
    """The request's signed-in browser session; a page about "this session" needs one.

    A missing Session middleware is a wiring error and raises RuntimeError. A caller with
    no signed-in session gets 401: one that authenticated some other way — a bearer
    token, an API key — may pass the permission check, but has no browser session to show
    or change.
    """
    session_data = _request_session(request)
    if not session_data.is_authenticated():
        raise Unauthorized(gettext("This needs a signed-in browser session", request=request))
    return session_data


def _authenticated_user_id(session_data: SessionData) -> int:
    """Return the integer identity required by current-user database operations."""
    if not session_data.is_authenticated() or session_data.user_id is None:
        raise RuntimeError("Current-user views require an authenticated Session")
    return session_data.user_id


__all__ = [
    "SIGN_IN_AGAIN_DELAY_MS",
    "UserSessionProfile",
    "authenticated_session",
    "render_session_password_modal",
    "save_language_preference",
    "session_profile",
    "update_session_password",
]
