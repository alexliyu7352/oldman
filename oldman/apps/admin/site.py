"""Admin site registry."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

from babel.support import Translations
from markupsafe import escape
from oldman_server import NotFound, OldmanServer, Request, html, json
from oldman_server.exceptions import ServiceUnavailable
from oldman_server.response import HTTPResponse, redirect

import oldman.conf as conf
from oldman.apps import AppNotInstalledError
from oldman.apps.admin.model_admin import (
    AdminUserModelAdmin,
    InvalidAdminObjectId,
    ModelAdmin,
    request_user_id,
)
from oldman.apps.admin.permissions import has_admin_permission
from oldman.apps.admin.settings import AdminSettings
from oldman.apps.admin.table import AdminModelTable, _AdminUserModelTable
from oldman.auth import (
    AuthSettings,
    UserManagementError,
    has_staff_access,
    user_access_flags,
    user_identity,
)
from oldman.db import DatabaseManager
from oldman.db import db_manager as default_db_manager
from oldman.i18n.frontend import frontend_catalog_payload
from oldman.i18n.translations import gettext
from oldman.utils.decorators import method_adaptor
from oldman.web.api import (
    ApiErrorCode,
    DefaultApiResponse,
    accepts_html_form_response,
    accepts_json_form_response,
    form_error_response,
    form_saved_response,
    form_success_response,
    modal_not_found_response,
    modal_response,
    modal_success_response,
)
from oldman.web.auth import (
    AccountFlow,
    PasswordResetFlow,
    user_delete_modal_response,
    user_status_modal_response,
)
from oldman.web.auth.login import LoginFlow, LoginRateLimit, form_value
from oldman.web.auth.password_reset import RateLimiter
from oldman.web.auth.permissions import can_manage_user
from oldman.web.auth.user_management import finish_user_change, user_change_text
from oldman.web.authentication import authenticate_request
from oldman.web.http import access_denied_response, resolve_response_mode
from oldman.web.i18n import current_language, language_menu_items, language_registry
from oldman.web.messages.actions import DashboardActivityAction
from oldman.web.messages.notifications import NotificationRoutes
from oldman.web.security.csrf import add_csrf_token, csrf_protect
from oldman.web.template import render_fragment, render_template

if TYPE_CHECKING:
    from oldman.apps import AppRegistry
    from oldman.db import ModelMetadata


@dataclass(frozen=True)
class RegisteredModelAdmin:
    """Registered Admin model metadata."""

    model: type[Any]
    admin: ModelAdmin


def _admin_table_class(model_admin: ModelAdmin) -> type[AdminModelTable]:
    """Select the dedicated user Table without leaking its filters to generic models."""
    return _AdminUserModelTable if isinstance(model_admin, AdminUserModelAdmin) else AdminModelTable


class AdminSite:
    """Registry and route installer for the built-in Admin site.

    `site_title` is the Admin's name: page titles, the sidebar brand, the sign-in page and the
    password reset mail. Set it on the site (or in a subclass) to rename the Admin; override the
    templates to change how it looks.
    """

    site_title = "Oldman Admin"

    def __init__(
        self,
        name: str = "oldman_admin",
        *,
        app_registry: AppRegistry | None = None,
    ) -> None:
        self.name = name
        self._registry: OrderedDict[type[Any], ModelAdmin] = OrderedDict()
        self._app_registry = app_registry
        # Set from AdminSettings when the routes are installed; model pages honour it as well as the login.
        self.require_superuser = False
        # The path the routes are installed under (AdminSettings.prefix); None until then.
        self.prefix: str | None = None
        # The database the routes are installed on: roles missing from the permission cache are read there.
        self.db_manager: DatabaseManager | None = None

    def _installed_prefix(self) -> str:
        if self.prefix is None:
            raise RuntimeError("The Admin site has no URLs until install_admin() installs its routes")
        return self.prefix

    def _admits(self, request: Request) -> bool:
        """Whether the request may use the Admin at all; model pages add their own permission on top."""
        return has_admin_permission(request, require_superuser=self.require_superuser)

    def admin_view[**P](self, handler: Callable[P, Awaitable[Any]]) -> Callable[P, Awaitable[Any]]:
        """Admit to a page of the project's own whoever may enter this Admin, and send the others where its own pages do.

        要求登录的员工账号；整个后台设为只限超级用户时要求超级用户。没登录的浏览器去这个 Admin 的登录页，登录后回到原页，
        权限不够的得到 403。只管能不能进后台：更细的权限在 handler 里另外检查，提交表单的路由照样要 ``csrf_protect``。
        装饰时站点不必已经安装，函数和类视图的方法都可以用。
        """
        return method_adaptor(lambda: self._admitted_only)(handler)

    def _admitted_only(self, handler: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @wraps(handler)
        async def wrapper(view: Any, request: Request, *args: Any, **kwargs: Any) -> Any:
            await authenticate_request(request)
            if not self._admits(request):
                return await access_denied_response(request, login_url=admin_login_path(self._installed_prefix()))
            return await (handler(request, *args, **kwargs) if view is None else handler(view, request, *args, **kwargs))

        return wrapper

    async def render(self, request: Request, template_name: str, /, **context: Any) -> HTTPResponse:
        """Render one page inside this Admin: a template of the project's own that extends ``admin/base.html``, or a built-in one.

        侧栏、顶栏、语言、资源和站点名都由这里给出，``context`` 是页面自己的数据；同名时以 ``context`` 为准。
        不检查权限，见 ``admin_view``。需要别的状态码时改返回值的 ``status``。
        """
        ctx = request.app.ctx
        routes = getattr(ctx, "admin_notification_routes", None)
        i18n_bootstrap = admin_i18n_bootstrap(request, self._installed_prefix())
        shell = {
            "request": request,
            "site": self,
            "admin_bundle_name": "oldman:admin",
            "admin_extension_bundle_name": getattr(ctx, "admin_extension_bundle_name", None),
            "admin_site_title": self.site_title,
            "admin_prefix": self.prefix,
            "menu_groups": await self.menu_groups(request),
            "admin_i18n": i18n_bootstrap,
            "locale": i18n_bootstrap["currentLanguage"],
            "page_entry": "admin",
            "admin_user_notification_urls": None if routes is None else {"center": routes.center_url, "topbar": routes.topbar_url},
            "admin_user_events_url": getattr(ctx, "admin_user_events_url", None),
        }
        return await render_template(template_name, context=shell | context)

    def bind_app_registry(self, registry: AppRegistry) -> None:
        """Bind the current service Registry without rebuilding registered Admins."""
        if self._app_registry is not None and self._app_registry is not registry:
            raise RuntimeError("AdminSite is already bound to another App Registry.")
        self._app_registry = registry

    def get_model_metadata(self, model: type[Any]) -> ModelMetadata | None:
        """Return current service metadata, or None for standalone AdminSite use."""
        if self._app_registry is None:
            return None
        return self._app_registry.get_model_metadata(model)

    def register(self, model: type[Any], admin_class: type[ModelAdmin] | None = None) -> ModelAdmin:
        """Register a model with an optional ModelAdmin class."""
        if model in self._registry:
            raise ValueError(f"{model.__name__} is already registered")
        resolved_admin_class = admin_class or ModelAdmin
        admin = resolved_admin_class(model, self)
        # Declared now, not on the first check, so a role can be given them before anyone opens the model.
        # A superuser-only model declares none: no role could make them take effect.
        if not admin.require_superuser:
            admin._declare_permissions()
        self._registry[model] = admin
        return admin

    def is_registered(self, model: type[Any]) -> bool:
        """Whether the model has a ModelAdmin on this site."""
        return model in self._registry

    def unregister(self, model: type[Any]) -> None:
        """Unregister a model."""
        self._registry.pop(model)

    def register_user_model(self, model: type[Any]) -> ModelAdmin:
        """Register the configured Admin user model as the sole user manager."""
        current = self._registry.get(model)
        if isinstance(current, AdminUserModelAdmin):
            return current

        for registered_model, registered_admin in list(self._registry.items()):
            if isinstance(registered_admin, AdminUserModelAdmin):
                self.unregister(registered_model)
        if model in self._registry:
            self.unregister(model)
        return self.register(model, AdminUserModelAdmin)

    def get_model_admin(self, model: type[Any]) -> ModelAdmin:
        """Return admin for model."""
        return self._registry[model]

    def each_model_admin(self) -> list[RegisteredModelAdmin]:
        """Return registered admins in menu order."""
        return [RegisteredModelAdmin(model=model, admin=admin) for model, admin in self._registry.items()]

    async def menu_items(self, request: Any) -> list[dict[str, Any]]:
        """Return neutral menu metadata for the models this request may view, under the installed prefix.

        `app_label`, `app_display_name` and `icon` describe the App whose group lists the model: the
        ModelAdmin's `menu_group`, by default the App that owns the model.
        """
        resolved_prefix = self._installed_prefix()
        items: list[dict[str, Any]] = []
        for registered in self.each_model_admin():
            if not await registered.admin.has_view_permission(request):
                continue
            group_label = self._menu_group_label(registered.admin)
            app_config = self._app_registry.get_by_label(group_label) if self._app_registry is not None and group_label else None
            items.append(
                {
                    "label": registered.admin.verbose_name_plural,
                    "path": registered.admin.model_path,
                    "url": f"{resolved_prefix}/{registered.admin.model_path}",
                    "app_label": group_label,
                    "app_display_name": app_config.display_name if app_config is not None else "",
                    "icon": app_config.icon if app_config is not None else "ri-database-2-line",
                }
            )
        return items

    @staticmethod
    def _menu_group_label(admin: ModelAdmin) -> str:
        """The App label of the sidebar group listing this admin's model; empty for a model outside any App."""
        if admin.menu_group:
            return admin.menu_group
        metadata = admin.get_model_metadata()
        return metadata.app_label if metadata is not None else ""

    def _check_menu_group(self, admin: ModelAdmin) -> None:
        """Refuse a menu group that names no installed App: the sidebar would fail on every page."""
        if not admin.menu_group or self._app_registry is None:
            return
        try:
            self._app_registry.get_by_label(admin.menu_group)
        except AppNotInstalledError as exc:
            raise RuntimeError(
                f"{type(admin).__qualname__} lists {admin.model.__qualname__} under the menu group {admin.menu_group!r}, "
                "but no installed App has that label"
            ) from exc

    async def menu_groups(self, request: Any) -> list[dict[str, Any]]:
        """Group the models this request may view under their menu group's App for sidebar rendering."""
        groups: dict[str, dict[str, Any]] = {}
        for item in await self.menu_items(request):
            app_label = str(item["app_label"] or "models")
            group = groups.setdefault(
                app_label,
                {
                    "app_label": app_label,
                    "label": item["app_display_name"],
                    "icon": item["icon"],
                    "models": [],
                },
            )
            group["models"].append(item)
        return list(groups.values())

    def register_routes(
        self,
        app: OldmanServer,
        *,
        db_manager: DatabaseManager | None = None,
        auth_settings: AuthSettings | None = None,
        admin_settings: AdminSettings | None = None,
        notification_routes: NotificationRoutes | None = None,
        password_reset_rate_limiter: RateLimiter | None = None,
        login_rate_limit: LoginRateLimit | None = None,
    ) -> str | None:
        """Install neutral Admin CRUD routes into an OldmanServer app, under `admin_settings.prefix`."""
        for registered in self.each_model_admin():
            registered.admin._check_permission_names()
            self._check_menu_group(registered.admin)
        manager = db_manager if db_manager is not None else default_db_manager
        self.db_manager = manager
        if auth_settings is None:
            from oldman.auth.apps import app as auth_app

            auth_settings = auth_app.settings
        for registered in self.each_model_admin():
            if isinstance(registered.admin, AdminUserModelAdmin):
                registered.admin.auth_settings = auth_settings
        if admin_settings is None:
            from oldman.apps.admin.apps import app as admin_app

            admin_settings = admin_app.settings
        prefix = admin_settings.prefix
        self.prefix = prefix
        login_path = admin_login_path(prefix)
        self.require_superuser = admin_settings.require_superuser

        def store_unavailable(request: Request, exc: ServiceUnavailable) -> Any:
            """The framework's 503 envelope when a store a model hook needs is down; None for a page request.

            Raised, the 503 reaches the browser as the server's own error body, which has no error_code,
            so the Admin could only say "Request failed" (a role saved or deleted while the
            permission store was down, say). The envelope carries the translated message instead.
            A page request keeps the server's error page: on None the caller raises again.
            """
            if resolve_response_mode(request) != "json":
                return None
            return form_error_response(str(exc), error_code=ApiErrorCode.SERVICE_UNAVAILABLE, status=503)

        async def run_after_save(current_admin: ModelAdmin, request: Request, instance: Any, *, created: bool) -> Any:
            """The project's hook once the save committed; a store it needs being down is answered, not raised.

            The save stands either way.
            """
            try:
                await current_admin.after_save(request, instance, created=created)
            except ServiceUnavailable as exc:
                answer = store_unavailable(request, exc)
                if answer is None:
                    raise
                return answer
            return None

        reset_flow = PasswordResetFlow(
            base_path=f"{prefix}/password-reset",
            login_path=login_path,
            home_path=prefix,
            site_name=self.site_title,
            auth_settings=auth_settings,
            db_manager=manager,
            rate_limiter=password_reset_rate_limiter,
        )

        login_flow = LoginFlow(
            login_path=login_path,
            logout_path=f"{prefix}/sign-out",
            home_path=prefix,
            password_reset_path=reset_flow.request_path,
            # Every login requires an active account; the Admin adds staff (or superuser) on top.
            accept_user=lambda user: has_staff_access(user, require_superuser=admin_settings.require_superuser),
            rate_limit=login_rate_limit,
            auth_settings=auth_settings,
            db_manager=manager,
        )

        async def render_login(request: Request, page: str, /, **context: Any):
            return await self.render(request, f"admin/{page}.html", **context)

        async def render_password_reset(request: Request, page: str, /, **context: Any):
            return await self.render(request, f"admin/password_reset/{page}.html", **context)

        async def language_catalog(request: Request, language: str, ext: str):
            del ext
            bootstrap = admin_i18n_bootstrap(request, prefix)
            resolved_language = language_registry(request).resolve(language)
            definition = next(
                (item for item in bootstrap["languages"] if item["code"] == resolved_language),
                None,
            )
            if definition is None:
                return json(
                    DefaultApiResponse(
                        error_code=ApiErrorCode.NOT_FOUND,
                        message=gettext("Unsupported language.", request=request),
                    ).to_dict(),
                    status=404,
                )

            catalog = admin_translation_catalog(
                request,
                str(definition["code"]),
                bootstrap["currentLanguage"],
            )
            return json(
                frontend_catalog_payload(
                    catalog,
                    str(definition["locale"]),
                )
            )

        account_flow = AccountFlow(
            profile_path=f"{prefix}/user-session",
            login_path=login_path,
            logout_path=f"{prefix}/sign-out",
            language_path=f"{prefix}/preferences/language",
            notification_routes=notification_routes,
            user_events_path=f"{prefix}/user-events",
            auth_settings=auth_settings,
            db_manager=manager,
        )

        async def render_account_page(request: Request, page: str, /, **context: Any):
            return await self.render(request, f"admin/{page}.html", **context)

        @self.admin_view
        async def index(request: Request):
            return await self.render(
                request,
                "admin/index.html",
                menu_items=await self.menu_items(request),
            )

        app.add_route(cast(Any, index), prefix, methods=["GET"], name=f"{self.name}_index")

        if getattr(app, "strict_slashes", False):
            # The Oldman Web runtime registers routes with strict slashes, so the
            # prefix typed with a trailing slash would 404; send it to the index.
            async def index_with_trailing_slash(request: Request):
                target = f"{prefix}?{request.query_string}" if request.query_string else prefix
                return redirect(target, status=301)

            app.add_route(
                cast(Any, index_with_trailing_slash),
                f"{prefix}/",
                methods=["GET"],
                name=f"{self.name}_index_trailing_slash",
                strict_slashes=True,
            )

        for registered in self.each_model_admin():
            admin = registered.admin
            model_prefix = f"{prefix}/{admin.model_path}"

            async def list_view(request: Request, current_admin: ModelAdmin = admin):
                if not await current_admin.has_view_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                table = _admin_table_class(current_admin)(request, model_admin=current_admin, db_manager=manager, admin_prefix=prefix)
                table_id = f"admin-{current_admin.model_path}-table"
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                filter_form = user_admin.build_filter_form(request) if user_admin is not None else None
                filter_form_html = ""
                if filter_form is not None:
                    filter_form_html = await filter_form.render(
                        method="get",
                        submit_label=gettext("Filter", request=request),
                        table_target=f"#{table_id}",
                    )
                return await self.render(
                    request,
                    "admin/model/list.html",
                    menu_items=await self.menu_items(request),
                    model_admin=current_admin,
                    can_add=await current_admin.has_add_permission(request),
                    admin_user_management=user_admin is not None,
                    filter_form_html=filter_form_html,
                    table_html=await table.render_shell(html_id=table_id, show_search=filter_form is None),
                )

            async def table_view(request: Request, current_admin: ModelAdmin = admin):
                table = _admin_table_class(current_admin)(
                    request,
                    model_admin=current_admin,
                    db_manager=manager,
                    admin_prefix=prefix,
                    permission_denied_response=lambda current_request: access_denied_response(current_request, login_url=login_path),
                )
                # Through dispatch, as as_view() would: the sign-in check and check_permission run before get().
                return await table.dispatch_request(request)

            @add_csrf_token()
            async def create_form(request: Request, current_admin: ModelAdmin = admin):
                if not await current_admin.has_add_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                cancel_url = f"{prefix}/{current_admin.model_path}"
                feedback_target = f"#admin-{current_admin.model_path}-form-feedback"
                async with manager.get_read_session() as session:
                    form = current_admin.build_form(request, session=session)
                    form_html = await form.render(
                        action=cancel_url + "/new",
                        method="post",
                        form_mode="json",
                        submit_label=current_admin.get_form_submit_label(None),
                        cancel_url=cancel_url,
                        component_name="form",
                        validate=user_admin is not None,
                        feedback_target=feedback_target if user_admin is not None else None,
                    )
                return await self.render(
                    request,
                    "admin/model/form.html",
                    menu_items=await self.menu_items(request),
                    model_admin=current_admin,
                    admin_user_management=user_admin is not None,
                    form_html=form_html,
                    object=None,
                )

            @csrf_protect()
            @add_csrf_token()
            async def create_submit(request: Request, current_admin: ModelAdmin = admin):
                if not await current_admin.has_add_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                async with manager.get_session() as session:
                    form = current_admin.build_form(request, session=session)
                    if not await form.validate():
                        if resolve_response_mode(request) == "json" if user_admin is not None else accepts_json_form_response(request):
                            return json(form.to_api_response().to_dict())
                        form_html = await form.render(
                            action=f"{prefix}/{current_admin.model_path}/new",
                            method="post",
                            form_mode="json",
                            submit_label=current_admin.get_form_submit_label(None),
                            cancel_url=f"{prefix}/{current_admin.model_path}",
                            component_name="form",
                            validate=user_admin is not None,
                            feedback_target=f"#admin-{current_admin.model_path}-form-feedback" if user_admin is not None else None,
                        )
                        if user_admin is None and accepts_html_form_response(request):
                            return html(str(form_html), status=422)
                        response = await self.render(
                            request,
                            "admin/model/form.html",
                            menu_items=await self.menu_items(request),
                            model_admin=current_admin,
                            admin_user_management=user_admin is not None,
                            form_html=form_html,
                            object=None,
                        )
                        response.status = 422
                        return response
                    instance = await form.save()
                    await current_admin.save_model(session, instance)
                    if user_admin is not None:
                        # A new user has an id only now; the roles go in with it.
                        await form.save_roles(session, instance)
                failed = await run_after_save(current_admin, request, instance, created=True)
                if failed is not None:
                    return failed
                if user_admin is not None:
                    success = user_admin.get_form_success_payload(instance, created=True, admin_prefix=prefix)
                    if resolve_response_mode(request) == "json":
                        return admin_form_success_response(success)
                    return redirect(str(success["url"]), status=303)
                return form_success_response(request, f"{prefix}/{current_admin.model_path}")

            @add_csrf_token()
            async def edit_form(request: Request, object_id: str, current_admin: ModelAdmin = admin):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                async with manager.get_read_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        if user_admin is not None:
                            return redirect(f"{prefix}/{current_admin.model_path}")
                        raise NotFound(gettext("%(name)s %(id)s was not found", request=request, name=current_admin.verbose_name, id=object_id))
                    if not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    form = current_admin.build_form(request, instance=instance, session=session)
                    action = current_admin.get_object_url(instance, admin_prefix=prefix, action="edit")
                    form_html = await form.render(
                        action=action,
                        method="post",
                        form_mode="json",
                        submit_label=current_admin.get_form_submit_label(instance),
                        cancel_url=f"{prefix}/{current_admin.model_path}",
                        extra_buttons=current_admin.get_edit_extra_buttons(instance, prefix),
                        component_name="form",
                        validate=user_admin is not None,
                        feedback_target=f"#admin-{current_admin.model_path}-form-feedback" if user_admin is not None else None,
                    )
                return await self.render(
                    request,
                    "admin/model/form.html",
                    menu_items=await self.menu_items(request),
                    model_admin=current_admin,
                    admin_user_management=user_admin is not None,
                    form_html=form_html,
                    object=instance,
                    can_delete=await current_admin.has_delete_permission(request, instance),
                    show_delete_action=user_admin is None,
                )

            @csrf_protect()
            @add_csrf_token()
            async def edit_submit(request: Request, object_id: str, current_admin: ModelAdmin = admin):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                async with manager.get_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        if user_admin is not None and resolve_response_mode(request) == "json":
                            return form_error_response(
                                gettext("User not found", request=request),
                                status=404,
                            )
                        raise NotFound(gettext("%(name)s %(id)s was not found", request=request, name=current_admin.verbose_name, id=object_id))
                    if not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    form = current_admin.build_form(request, instance=instance, session=session)
                    if not await form.validate():
                        if resolve_response_mode(request) == "json" if user_admin is not None else accepts_json_form_response(request):
                            return json(form.to_api_response().to_dict())
                        form_html = await form.render(
                            action=current_admin.get_object_url(instance, admin_prefix=prefix, action="edit"),
                            method="post",
                            form_mode="json",
                            submit_label=current_admin.get_form_submit_label(instance),
                            cancel_url=f"{prefix}/{current_admin.model_path}",
                            extra_buttons=current_admin.get_edit_extra_buttons(instance, prefix),
                            component_name="form",
                            validate=user_admin is not None,
                            feedback_target=f"#admin-{current_admin.model_path}-form-feedback" if user_admin is not None else None,
                        )
                        if user_admin is None and accepts_html_form_response(request):
                            return html(str(form_html), status=422)
                        response = await self.render(
                            request,
                            "admin/model/form.html",
                            menu_items=await self.menu_items(request),
                            model_admin=current_admin,
                            admin_user_management=user_admin is not None,
                            form_html=form_html,
                            object=instance,
                            can_delete=await current_admin.has_delete_permission(request, instance),
                            show_delete_action=user_admin is None,
                        )
                        response.status = 422
                        return response
                    access_before = user_access_flags(instance) if user_admin is not None else None
                    # 统一经过 ModelForm.save()，保留 User 等专用表单的
                    # 归一化与安全边界；instance 已在 build_form 时绑定。
                    instance = await form.save()
                    await current_admin.save_model(session, instance)
                    roles_changed = await form.save_roles(session, instance) if user_admin is not None else False
                    access_changed = user_admin is not None and (user_access_flags(instance) != access_before or roles_changed)
                if user_admin is not None and access_changed:
                    # Sessions and access tokens carry the flags and role ids they were opened with. The
                    # operator's own row can only gain access here (the form refuses taking
                    # it away); that ends the operator's session too, and the redirect below
                    # then lands on the login page. It runs before the project's hook, which may fail.
                    # The edit answers with a redirect, which then lands on the login page by itself.
                    await finish_user_change(request, user_identity(instance), login_url=login_path)
                failed = await run_after_save(current_admin, request, instance, created=False)
                if failed is not None:
                    return failed
                if user_admin is not None:
                    success = user_admin.get_form_success_payload(instance, created=False, admin_prefix=prefix)
                    if resolve_response_mode(request) == "json":
                        return admin_form_success_response(success)
                    return redirect(str(success["url"]), status=303)
                return form_success_response(request, f"{prefix}/{current_admin.model_path}")

            @add_csrf_token()
            async def delete_modal(
                request: Request,
                object_id: str,
                current_admin: AdminUserModelAdmin = cast(AdminUserModelAdmin, admin),
            ):
                if not await current_admin.has_delete_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_read_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is not None and not await current_admin.has_delete_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    return await user_delete_modal_response(
                        request,
                        instance,
                        action=current_admin.get_object_url(instance, admin_prefix=prefix, action="delete") if instance is not None else "",
                    )

            @add_csrf_token()
            async def delete_form(request: Request, object_id: str, current_admin: ModelAdmin = admin):
                if not await current_admin.has_delete_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_read_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        raise NotFound(gettext("%(name)s %(id)s was not found", request=request, name=current_admin.verbose_name, id=object_id))
                    if not await current_admin.has_delete_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                return await self.render(
                    request,
                    "admin/model/confirm_delete.html",
                    menu_items=await self.menu_items(request),
                    model_admin=current_admin,
                    object=instance,
                )

            @csrf_protect()
            @add_csrf_token()
            async def delete_submit(request: Request, object_id: str, current_admin: ModelAdmin = admin):
                if not await current_admin.has_delete_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                user_admin = current_admin if isinstance(current_admin, AdminUserModelAdmin) else None
                username: str | None = None
                target_user_id: int | None = None
                try:
                    async with manager.get_session() as session:
                        instance = await load_admin_object(current_admin, session, object_id)
                        if instance is None:
                            if user_admin is not None:
                                return form_error_response(
                                    gettext("User not found", request=request),
                                    status=404,
                                )
                            raise NotFound(gettext("%(name)s %(id)s was not found", request=request, name=current_admin.verbose_name, id=object_id))
                        if not await current_admin.has_delete_permission(request, instance):
                            return await access_denied_response(request, login_url=login_path)
                        if user_admin is not None:
                            # Staff and superuser accounts are managed by superusers only.
                            if not can_manage_user(request, instance):
                                return form_error_response(gettext("Permission denied", request=request))
                            try:
                                user_admin.validate_delete(instance, current_user_id=request_user_id(request))
                            except UserManagementError as exc:
                                message = gettext(str(exc), request=request)
                                return form_error_response(message)
                            username = str(getattr(instance, "username", current_admin.verbose_name))
                            target_user_id = user_identity(instance)
                        await current_admin.delete_model(session, instance)
                except ServiceUnavailable as exc:
                    # Raised inside the transaction, which rolled back: nothing was deleted.
                    answer = store_unavailable(request, exc)
                    if answer is None:
                        raise
                    return answer
                if user_admin is not None:
                    # The deleted user's logins end before the project's hook, which may fail.
                    assert target_user_id is not None
                    await finish_user_change(request, target_user_id, login_url=login_path)
                try:
                    await current_admin.after_delete(request, instance)
                except ServiceUnavailable as exc:
                    # The delete stands; the answer says why the follow-up failed.
                    answer = store_unavailable(request, exc)
                    if answer is None:
                        raise
                    return answer
                if user_admin is not None:
                    assert username is not None
                    return admin_modal_success_response(
                        gettext("User deleted", request=request),
                        table_target=f"#admin-{current_admin.model_path}-table",
                        notification={
                            "title": gettext("User deleted", request=request),
                            "description": user_change_text("deleted", username=username, request=request),
                            "tone": "danger",
                            "icon": "ri-delete-bin-line",
                            "href": f"{prefix}/{current_admin.model_path}",
                            "time": gettext("Just now", request=request),
                        },
                    )
                return redirect(f"{prefix}/{current_admin.model_path}")

            @add_csrf_token()
            async def password_modal(
                request: Request,
                object_id: str,
                current_admin: AdminUserModelAdmin = cast(AdminUserModelAdmin, admin),
            ):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_read_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        return modal_not_found_response(
                            gettext("Change Password", request=request),
                            gettext("User not found.", request=request),
                        )
                    if not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    form = current_admin.build_password_form(request, instance=instance, session=session)
                    modal_html = await render_fragment(
                        request,
                        "oldman/auth/partials/password_form.html",
                        action=current_admin.get_object_url(instance, admin_prefix=prefix, action="password"),
                        form=form,
                        user=instance,
                    )
                    username = str(getattr(instance, "username", current_admin.verbose_name))
                    return modal_response(f"{gettext('Change Password', request=request)} · {escape(username)}", html=modal_html)

            @csrf_protect()
            @add_csrf_token()
            async def password_submit(
                request: Request,
                object_id: str,
                current_admin: AdminUserModelAdmin = cast(AdminUserModelAdmin, admin),
            ):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        return form_error_response(
                            gettext("User not found", request=request),
                            status=404,
                        )
                    if not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    if not can_manage_user(request, instance):
                        return form_error_response(gettext("Permission denied", request=request))
                    form = current_admin.build_password_form(request, instance=instance, session=session)
                    if not await form.validate():
                        return json(form.to_api_response().to_dict())
                    # A hash takes tens of milliseconds; in a worker thread it keeps no other request waiting.
                    await asyncio.to_thread(current_admin.change_password, instance, str(form.cleaned_data["password"]))
                    await current_admin.save_model(session, instance)
                    username = str(getattr(instance, "username", current_admin.verbose_name))
                    target_user_id = user_identity(instance)
                # The same rule as every other password path: the sessions opened under the old
                # password end with it. An operator who changed their own row ends their own.
                signed_out = await finish_user_change(request, target_user_id, login_url=login_path)
                await current_admin.after_save(request, instance, created=False)
                if signed_out is not None:
                    return signed_out
                return admin_modal_success_response(
                    gettext("Password changed", request=request),
                    table_target=f"#admin-{current_admin.model_path}-table",
                    notification={
                        "title": gettext("Password changed", request=request),
                        "description": user_change_text("password", username=username, request=request),
                        "tone": "success",
                        "icon": "ri-lock-password-line",
                        "href": f"{prefix}/{current_admin.model_path}",
                        "time": gettext("Just now", request=request),
                    },
                )

            @add_csrf_token()
            async def status_modal(
                request: Request,
                object_id: str,
                current_admin: AdminUserModelAdmin = cast(AdminUserModelAdmin, admin),
            ):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_read_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is not None and not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                return await user_status_modal_response(
                    request,
                    instance,
                    action=current_admin.get_object_url(instance, admin_prefix=prefix, action="status") if instance is not None else "",
                )

            @csrf_protect()
            @add_csrf_token()
            async def status_submit(
                request: Request,
                object_id: str,
                current_admin: AdminUserModelAdmin = cast(AdminUserModelAdmin, admin),
            ):
                if not await current_admin.has_change_permission(request):
                    return await access_denied_response(request, login_url=login_path)
                async with manager.get_session() as session:
                    instance = await load_admin_object(current_admin, session, object_id)
                    if instance is None:
                        return form_error_response(
                            gettext("User not found", request=request),
                            status=404,
                        )
                    if not await current_admin.has_change_permission(request, instance):
                        return await access_denied_response(request, login_url=login_path)
                    if not can_manage_user(request, instance):
                        return form_error_response(gettext("Permission denied", request=request))
                    target_active = form_value(request, "is_active").strip().lower() in {"1", "true", "yes", "on"}
                    try:
                        current_admin.set_active(instance, target_active, current_user_id=request_user_id(request))
                    except UserManagementError as exc:
                        message = gettext(str(exc), request=request)
                        return form_error_response(message)
                    await current_admin.save_model(session, instance)
                    username = str(getattr(instance, "username", current_admin.verbose_name))
                    target_user_id = user_identity(instance)
                if not target_active:
                    # Also when the user was disabled already: one disabled before disabling
                    # ended logins may still hold some.
                    await finish_user_change(request, target_user_id, login_url=login_path)
                await current_admin.after_save(request, instance, created=False)
                return admin_modal_success_response(
                    gettext("User status updated", request=request),
                    table_target=f"#admin-{current_admin.model_path}-table",
                    notification={
                        "title": gettext("User status updated", request=request),
                        "description": user_change_text("enabled" if target_active else "disabled", username=username, request=request),
                        "tone": "warning",
                        "icon": "ri-toggle-line",
                        "href": f"{prefix}/{current_admin.model_path}",
                        "time": gettext("Just now", request=request),
                    },
                )

            app.add_route(cast(Any, list_view), model_prefix, methods=["GET"], name=f"{self.name}_{admin.model_path}_list")
            app.add_route(cast(Any, table_view), f"{model_prefix}/table", methods=["GET"], name=f"{self.name}_{admin.model_path}_table")
            app.add_route(cast(Any, create_form), f"{model_prefix}/new", methods=["GET"], name=f"{self.name}_{admin.model_path}_new")
            app.add_route(cast(Any, create_submit), f"{model_prefix}/new", methods=["POST"], name=f"{self.name}_{admin.model_path}_create")
            app.add_route(cast(Any, edit_form), f"{model_prefix}/<object_id>/edit", methods=["GET"], name=f"{self.name}_{admin.model_path}_edit")
            app.add_route(cast(Any, edit_submit), f"{model_prefix}/<object_id>/edit", methods=["POST"], name=f"{self.name}_{admin.model_path}_update")
            if not isinstance(admin, AdminUserModelAdmin):
                app.add_route(
                    cast(Any, delete_form),
                    f"{model_prefix}/<object_id>/delete",
                    methods=["GET"],
                    name=f"{self.name}_{admin.model_path}_delete",
                )
            app.add_route(
                cast(Any, delete_submit), f"{model_prefix}/<object_id>/delete", methods=["POST"], name=f"{self.name}_{admin.model_path}_delete_submit"
            )
            if isinstance(admin, AdminUserModelAdmin):
                app.add_route(
                    cast(Any, delete_modal),
                    f"{model_prefix}/<object_id>/delete-modal",
                    methods=["GET"],
                    name=f"{self.name}_{admin.model_path}_delete_modal",
                )
                app.add_route(
                    cast(Any, password_submit),
                    f"{model_prefix}/<object_id>/password",
                    methods=["POST"],
                    name=f"{self.name}_{admin.model_path}_password_submit",
                )
                app.add_route(
                    cast(Any, password_modal),
                    f"{model_prefix}/<object_id>/password-modal",
                    methods=["GET"],
                    name=f"{self.name}_{admin.model_path}_password_modal",
                )
                app.add_route(
                    cast(Any, status_submit),
                    f"{model_prefix}/<object_id>/status",
                    methods=["POST"],
                    name=f"{self.name}_{admin.model_path}_status_submit",
                )
                app.add_route(
                    cast(Any, status_modal),
                    f"{model_prefix}/<object_id>/status-modal",
                    methods=["GET"],
                    name=f"{self.name}_{admin.model_path}_status_modal",
                )

        login_flow.register_routes(app, render=render_login, is_authenticated=self._admits, name_prefix=f"{self.name}_")
        reset_flow.register_routes(app, render=render_password_reset, is_authenticated=self._admits, name_prefix=f"{self.name}_")
        app.add_route(
            cast(Any, language_catalog),
            f"{prefix}/i18n/<language:ext=json>",
            methods=["GET"],
            name=f"{self.name}_language_catalog",
        )

        # The Admin's own pages for the signed-in user; the floor (staff) is the same for them.
        return account_flow.register_routes(app, render=render_account_page, allow=self._admits, name_prefix=f"{self.name}_")


async def load_admin_object(model_admin: ModelAdmin, session: Any, object_id: Any) -> Any | None:
    """Load a routed object and convert malformed typed keys into route-level 404s."""
    try:
        return await model_admin.get_object(session, object_id)
    except InvalidAdminObjectId:
        raise NotFound(gettext("%(name)s %(id)s was not found", name=model_admin.verbose_name, id=object_id)) from None


def admin_form_success_response(success: dict[str, Any]):
    """Redirect after a user save, with the Admin activity entry ahead of it."""
    return form_saved_response(
        str(success["message"]),
        url=str(success["url"]),
        delay_ms=1200,
        actions=[DashboardActivityAction(**success["notification"])],
    )


def admin_modal_success_response(message: str, *, table_target: str, notification: dict[str, str]):
    """Close-and-reload after a row-action modal, with the Admin activity entry."""
    return modal_success_response(
        message,
        table_target=table_target,
        text=str(notification.get("description", "")) or None,
        actions=[DashboardActivityAction(**notification)],
    )


def admin_login_path(prefix: str) -> str:
    """The Admin's own login page under its prefix; the notification routes it installs send signed-out browsers there too."""
    return f"{prefix}/login"


def admin_i18n_bootstrap(request: Request, prefix: str) -> dict[str, Any]:
    """Build settings-driven language metadata for the packaged Admin runtime."""
    registry = language_registry(request)
    default_language = registry.resolve(conf.settings.i18n.default_language) or registry.codes[0]
    current = current_language(request)
    languages = language_menu_items(request)
    for definition in languages:
        definition["catalogPath"] = f"{prefix}/i18n/{quote(str(definition['code']), safe='')}.json"
    current_definition = next(item for item in languages if item["code"] == current)
    catalog = admin_translation_catalog(request, str(current_definition["code"]), current)
    return {
        "catalog": frontend_catalog_payload(catalog, str(current_definition["locale"])),
        "currentLanguage": current,
        "defaultLanguage": default_language,
        "languages": languages,
        "preferencePath": f"{prefix}/preferences/language",
    }


def admin_translation_catalog(
    request: Request,
    language_code: str,
    current_language: str,
) -> Any:
    """Resolve the current request catalog or a canonical catalog for another language."""
    if language_code == current_language:
        catalog = getattr(request.ctx, "translations", None)
        if catalog is not None:
            return catalog

    from oldman.web.i18n.translation import translation

    if not translation.is_initialized:
        return Translations()
    return translation.get_translations(language_code)


site = AdminSite()
