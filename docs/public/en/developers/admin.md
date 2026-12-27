# Built-in Admin and extensions

Admin is the `oldman.apps.admin` App, depending on base Web, Auth, and Sessions. Its browser uses Dashboard, Form, Table, Modal, and Feedback from `oldman-web`. See [Run and understand the Admin demo](../users/admin.md) for a complete application example.

Agents: before writing code, read the [Admin guide (in Chinese)](https://github.com/alexliyu7352/oldman/blob/main/docs/public/zh/agents/admin.md) (`docs/public/zh/agents/admin.md`). It says which interface the task needs, how to wire it and what counts as done.

## Entry point and registration

```python
from oldman.apps.admin import AdminSite, AdminUserModelAdmin, ModelAdmin, install_admin, site
```

`site` is the package's default site. You can also create `AdminSite("project_admin")`, register models during one service initialization, and pass it to the installer. Do not create sites per request or reinstall routes.

| Method | Responsibility |
| --- | --- |
| `AdminSite(name="oldman_admin", *, app_registry=None)` | Holds model registrations for this management site |
| `site_title` | Admin name, default `"Oldman Admin"`, used by page titles, sidebar branding, sign-in pages, and password-reset mail. Assign it on the instance or override it in a subclass. For the mark, see [Replace the brand mark](web.md#replace-the-brand-mark); customize the rest of the appearance through templates |
| `register(model, admin_class=None)` | Returns ModelAdmin, using the base class by default; duplicate model registration raises an error |
| `unregister(model)` | Removes registration without database changes |
| `is_registered(model)` | Whether this site has registered the model |
| `get_model_admin(model)` | Returns the model's manager |
| `register_user_model(model)` | Retains a unique dedicated User manager; normally called by the installer |
| `await menu_items(request)` / `await menu_groups(request)` | Builds model menus/App groups from Registry display metadata (`menu_group`, defaulting to the model's App), including only models visible to this request. Links use the installed site prefix; calling before `install_admin()` raises an error |
| `admin_view(handler)` | Decorator: only those who can enter this Admin can open the project's own page, see [Put your own pages in the Admin](#put-your-own-pages-in-the-admin) |
| `await render(request, template_name, **context)` | Renders a template into the Admin shell; Admin's own pages use it too |

Registry loads models, views, and commands from installed Apps without automatically importing `admin.py`. Services must explicitly import/register business ModelAdmins. Menus omit inaccessible models, but routes still enforce access independently.

## Installer

Inspect signature types in your editor. Call it as follows:

```python
install_admin(
    app,
    db_manager=None,
    admin_site=None,
    dev_mode=False,
    dev_server_url="",
    extension_bundle_name=None,
    auth_settings=None,
    admin_settings=None,
    password_reset_rate_limiter=None,
    login_rate_limit=None,
)
```

The mount path comes from Admin `app_settings.admin.prefix` (default `/admin`, or the `prefix` from supplied `admin_settings`), not an installer argument. Trailing slashes are stripped; root `/` and external addresses are rejected during configuration loading. The stripped value (default `/admin`) is the canonical home URL. Oldman Web registers strict-slash routes, so Admin additionally redirects `/admin/` to `/admin` with 301, preserving the query. Applications without strict slashes already accept both forms and receive no duplicate registration.

All arguments except app are keyword-only. The result is the installed `AdminSite`. Defaults use framework database management and site; typed registered-App settings supply Auth/Admin configuration. Usually these three need no explicit arguments.

Prerequisites:

1. Service bootstrap is complete, Auth/Admin are explicitly installed, and Registry has loaded business models.
2. `WebApplication.init()` has created the server application (OldmanServer), the template environment, Sessions, and related objects.
3. Sessions are enabled with reachable Redis, and database migrations have been applied before normal use.
4. Collected Admin manifests/assets exist in production static storage, or Vite development mode is explicitly selected.

The installer reads global `conf.settings.web.static` and SSE settings, not `app.ctx.settings`. It binds the existing `app.ctx.app_registry` instead of creating another Registry. It registers the selected User, wires templates/CSRF, then adds routes. It creates no tables, migrations, or default administrator.

The Admin demo likewise writes no startup data. Its 25 projects live in `apps/demo/fixtures/demo.json` and are explicitly loaded by existing `web loaddata demo`. Fixed permission-test accounts are created only during isolated setup in `scripts/verify-admin-browser-with-servers.py`, not services/fixtures. Ordinary accounts use createsuperuser/changepassword. Restart neither resets passwords nor overwrites projects. Reimport/unique-constraint/transaction semantics remain owned by [JSON data import and export](fixtures.md), without Admin-specific seeding.

Default routes include `/admin`, sign-in/out, model lists/CRUD, `/admin/user-session`, and shared current-password/language endpoints. Model lists use `/admin/<model_path>`; ordinary edits use `/admin/<model_path>/<object_id>/edit`. Generate object URLs with `get_object_url()` rather than manually encoding special string keys.

With the notification App installed, Admin installs shared notification HTTP routes and the center page. SSE separately controls the user-events route. Without notifications, no persistent center/business endpoints are installed, but the shared topbar retains an activity dropdown. That does not enable database notifications. See [Page messages, feedback, and notifications](messages.md).

## ModelAdmin

`ModelAdmin(model, site=None)` generates shared Tables/Forms from SQLAlchemy mappings. Built-in CRUD requires single-column primary keys. Ordinary business models may use integer, string, or UUID keys; Auth User must retain its fixed integer-key contract.

Common class attributes:

| Attribute | Default and purpose |
| --- | --- |
| `list_display` | When empty, up to five primary-key/ordinary columns, skipping password_hash |
| `search_fields` | When empty, searchable text columns, skipping password_hash |
| `ordering` | Primary key when empty; supports `("-id",)` |
| `readonly_fields` | No editable fields generated |
| `exclude` | Columns excluded from generic field handling |
| `page_size` | 20 |
| `table_selectable` | false; does not automatically supply bulk-operation behavior |
| `require_superuser` | false; true restricts this model to superusers regardless of role permissions |
| `add_button_icon` | `ri-add-line`; custom icons must enter the application CSS build |
| `form_card_classes` | `max-w-3xl` |
| `show_form_card_header` | true |

Main extension points:

- `get_list_display()`, `get_search_fields()`, `get_ordering()`, `get_readonly_fields()`: return field sequences.
- `get_table_columns()`: returns shared Table column declarations, defaulting to list_display. See [Static, HTML, and JSON Tables](tables.md) for relationship paths/sorting; arbitrary strings do not become database columns.
- `get_form_class(*, create=True, dialect=None)`: returns a Form class, automatically using `TailwindModelForm`. Overrides retain this signature and can return business ModelForms.
- `build_form(request, *, instance=None, session=None)`: passes the request, instance, and current transaction to the form.
- `async get_object(session, object_id)`: parses the single-column key and loads the instance. Missing objects return None; invalid keys raise `InvalidAdminObjectId`, converted by the site to an appropriate error.
- `async save_model(session, instance)`: defaults to add + flush and returns the instance, without committing the outer transaction.
- `async delete_model(session, instance)`: defaults to delete + flush, also without committing itself.
- `async after_save(request, instance, *, created)`, `async after_delete(request, instance)`: called only **after commit** for creation/edit/deletion. User activation/deactivation/password changes also save the user row and call `after_save` with `created=False`. Defaults do nothing. Use them for work requiring committed changes, such as refreshing an external copy. Exceptions fail the response after saving/deletion has taken effect. If `after_save`, `after_delete`, or `delete_model` raises `ServiceUnavailable` for a required store, Admin Form/Modal requests receive framework `error_code` 1503 and show its translated message; ordinary page requests still receive error pages. `delete_model` runs inside the deletion transaction, so its exception rolls back without deleting anything.
- `await has_view_permission(request, obj=None)`, `await has_add_permission(request)`, `await has_change_permission(request, obj=None)`, `await has_delete_permission(request, obj=None)`: asynchronous booleans checking corresponding model-action permissions by default (see "Permissions and User"). Handlers check once without an object and again after loading it. Override for object-level rules, first calling `await super()...` before adding your conditions.
- `row_value(instance, field_name)`, `table_cell_value(instance, field_name, *, admin_prefix)`: customize display. Explicitly mark trusted HTML according to shared Table rules. Defaults render booleans as Yes/No badges, `datetime` as `YYYY-MM-DD HH:MM` with ISO 8601 raw values, and `date` as ISO dates. Other values retain their normalized original form.
- `table_action_html(instance, *, admin_prefix)`, `get_edit_extra_buttons(instance, admin_prefix)`: customize controls while reusing shared DOM/actions protocols.

Save hooks receive the current request transaction. Set business fields there, then call `await super().save_model(session, instance)`. Do not commit separately or assume flush means successful commit. File fields follow [the model-file lifecycle](storage.md); Admin does not delete attachments independently.

Display names default to model Meta and can be overridden by ModelAdmin `verbose_name` / `verbose_name_plural`. Top-level menus group Apps using App display_name/icon; second-level entries use model names. Models appear under their owning App by default. `menu_group = "<App-label>"` moves a ModelAdmin under that installed App's group, reusing its name/icon. Framework User/Role ModelAdmins both set `menu_group = "auth"`: project User belongs to its project App and Role to `oldman.apps.roles`, but both appear under Authentication. Unknown `menu_group` labels fail `install_admin` route installation. `model_path` defaults to the database table name; display-name changes affect neither URLs nor schemas.

## Permissions and User

Sign-in validates the actual password and active/staff flags, then requests use typed Session snapshots rather than rereading User on each render. staff permits Admin sign-in; [Permissions](permissions.md) determines which models/actions are accessible:

- Every registered model except User (below) has four permissions: `admin.<App-label>.<lowercase-class-name>.view`, `.add`, `.change`, and `.delete`, such as `admin.examples.exampleproject.view`. `AdminSite.register()` declares them, making them assignable to roles at service startup. Display names include the model name (for example, "View Articles", using `verbose_name_plural`) to distinguish entries on role forms. `ModelAdmin.permission(action)` returns one. Multiple AdminSites share one model's four permissions. Names use classes rather than table names because legacy names such as `LegacyOrders` or `2024_orders` may violate permission syntax; lowercase class names usually work. Classes starting with underscores or containing non-ASCII letters fail registration and must be renamed, without changing tables/Admin URLs. App labels distinguish same-named classes across Apps, as in Django `app_label.view_model`. Models outside App loading (tests/scripts) omit the App segment. Service model loading writes App labels onto tables, so register afterwards, after `super().init()` in service `init()`. Early registration declares names without App segments but later checks include them. `install_admin` detects that mismatch and fails rather than starting permanently inaccessible permissions. Colliding models fail at second registration rather than sharing permissions. Admin URLs still use table names (`model_path`).
- Superusers hold all permissions. Other staff need roles granting them: without view, menus disappear and lists return 403; without add, create buttons disappear and creation pages return 403; without delete, edit pages omit delete buttons. Row-action buttons are not hidden by permissions: opening/submitting change/delete without permission returns 403. Without `oldman.apps.roles`, only superusers can access models.
- Two switches require superusers: site-wide `app_settings.admin.require_superuser` (`AdminSettings`) and model `ModelAdmin.require_superuser`. The site switch applies to Admin sign-in, home, current-session pages (including self password changes), and every model page; model switches apply to their model pages. Staff sharing sign-in state from another service are still denied even without passing the Admin sign-in page, which also will not redirect them as authenticated. Language changes remain unrestricted, including anonymously. Role permissions do not override these switches. Model switches suppress declaration of the four permissions, so role forms omit them. Site settings are unknown during model registration; those permissions still appear but have no effect.

User management checks Auth's own `auth.users.view`, `.add`, `.change`, and `.delete` (see [Permissions](permissions.md#permissions-declared-by-the-auth-app)), rather than Admin model permissions. Project user-management pages check the same four, so role behavior is consistent everywhere. Additionally, ordinary staff can manage only ordinary accounts, neither staff nor superusers, regardless of role permissions. Selecting staff/superuser during creation/edit, or editing, deleting, activating/deactivating, or changing passwords for privileged accounts, yields "Permission denied". Only superusers may do those operations. Newly assigned roles may grant only permissions already held by the actor, except for superusers. Removing roles or retaining existing roles is unrestricted.

### Role management

With `oldman.apps.roles` installed, the installer registers `Role` in Admin, retaining an already-registered project ModelAdmin. Roles appears next to users under Authentication. Like user management, it checks App-declared `roles.view`, `.add`, `.change`, and `.delete`, not Admin model permissions (see [Permissions](permissions.md#roles-oldmanappsroles)). Project role-management pages check those same four.

- Creation/editing uses `oldman.apps.roles.forms.RoleForm`: unique name, description, and permissions. All service-declared permissions appear as checkbox groups by declaring App display name, sorted/deduplicated on save. Non-superusers may newly select only permissions they hold; removing/retaining permissions is unrestricted. Stored names not declared by this service (such as another service's `admin.*` sharing the role table) remain hidden and are preserved unchanged. Saving modifies only this service's declarations. Obsolete names no longer declared anywhere cannot be distinguished here and remain too.
- After save commits, `RoleModelAdmin` uses `after_save` to write permissions to the role cache key. Save/delete cache steps call shared `oldman.apps.roles.management` functions also used by project pages. Redis write failure returns 503 after the role is saved; save it again after Redis recovery to repair the cache. This uses framework `error_code` 1503, displaying translated "The permission store is unavailable" rather than generic "Request failed". Deletion removes the cache key inside the transaction before deleting the row, then repeats deletion in `after_delete` after commit (see [Permissions](permissions.md#roles-oldmanappsroles)). If Redis is unavailable, the first step fails with the same HTTP 503 response, `error_code` 1503, and translated message and deletes nothing; retry after recovery.
- Role editors can add only permissions they hold, but can add them to any role, including their own. Grant this capability only to trusted users.
- User creation/edit forms add Roles checkboxes when at least one role exists, preselecting current assignments. Saves write assignments in the same transaction as the user row. Changed roles end all user sign-ins after commit, like active/staff/superuser flag changes. The earlier rules still apply: only superusers edit staff/superusers and therefore assign their roles; staff allowed to edit ordinary users can assign any role to ordinary users.

Built-in permissions do not automatically filter tenant rows. For user-isolated data, complex workflows, or approvals, prefer a business dashboard with explicit queries rather than merely hiding Admin menus.

`AdminUserModelAdmin` supplies User-specific forms, passwords, and state operations. To extend the selected User's management UI, register a subclass of it rather than ordinary ModelAdmin; the installer retains an existing dedicated manager. See [Models and database sessions](database.md) for custom fields, real foreign keys, and migration ownership.

`createsuperuser` and `changepassword` are asynchronous Auth App (`oldman.auth`) commands, available without Admin. The service must install Auth, but no Web server starts. Scripts/gates use `createsuperuser --noinput`: username (explicit `--username` required) and email are arguments; passwords come from `OLDMAN_SUPERUSER_PASSWORD`, not command-line arguments exposed in process lists/history. Both modes fail if the username exists. `ensure_superuser` would overwrite passwords and promote to active+staff+superuser; repeated release scripts would silently undo administrator password changes, while ordinary usernames would be elevated. Explicitly add `--update` when update-if-present is intended. `change_user_password()` only updates the database password. After changing it, `changepassword` and `createsuperuser --update` call `end_user_logins(user_id)`, invalidating existing Sessions/access tokens. Admin deactivation/deletion and changed active/staff/superuser flags likewise end sign-ins. Profile-only changes (username, email, display name) do not.

## Put your own pages in the Admin

Besides model CRUD, a back office may need a few pages of its own (to-do items, reviews, reports). You can put them in Admin, where they share the sidebar, topbar, sign-in, and frontend, with nothing extra to build.
When a page needs frontend components you write yourself, or is meant for ordinary users, use a [dashboard](../users/tutorial-dashboard.md): the Admin frontend ships with the framework, and project components cannot be added to it.

Put the site in its own module, and import it from there in both views and the service:

```python
# apps/ops/site.py
from oldman.apps.admin import AdminSite
from oldman.i18n import gettext


class OpsAdminSite(AdminSite):
    async def menu_groups(self, request):
        pages = [{"url": f"{self.prefix}/today", "label": gettext("Today", request=request)}]
        own = {"app_label": "ops-pages", "label": gettext("Operations", request=request), "icon": "ri-inbox-2-line", "models": pages}
        return [own, *await super().menu_groups(request)]


site = OpsAdminSite("ops_admin")
```

```python
# apps/ops/views.py
from apps.ops.site import site
from oldman.web import router


@router.get("/admin/today", name="ops_today")
@site.admin_view
async def today(request):
    return await site.render(request, "ops/today.html", rows=await waiting_rows())
```

```html+jinja
{# templates/ops/today.html #}
{% extends "admin/base.html" %}
{% from "oldman/dashboard/components/page_head.html" import page_head with context %}

{% block title %}{{ _("Today") }} · {{ admin_site_title }}{% endblock %}

{% block content %}
  <div class="om-page-section">
    {{ page_head(_("Today")) }}
    <div class="om-card"><div class="om-card-body">{% for row in rows %}<p>{{ row.title }}</p>{% endfor %}</div></div>
  </div>
{% endblock %}
```

`waiting_rows()` is the project's own query. In the service, pass this `site` with `install_admin(app, admin_site=site)`.

- **Who can enter**: `admin_view` requires a signed-in staff account, or a superuser when `app_settings.admin.require_superuser` is on. A browser that is not signed in goes to the Admin sign-in page and returns to the original page after signing in.
  Someone without enough permission gets 403. It works on functions and on methods of class-based views. When the site is not installed in the current service (`admin_site=site` was forgotten, or the service has no Admin), these pages always fail and nobody gets in. When a page needs finer permissions, also `await require_perm(request, ...)` in the handler (see [Permissions](permissions.md)).
  `render` itself checks no permissions.
- **Submitting forms**: Admin's protection does not extend to project routes. Add `@add_csrf_token()` to the handler that shows the form and `@csrf_protect()` to the one that receives it, both written below `@site.admin_view`. See [Security](security.md).
- **Menu**: each group returned by `menu_groups` is `{"app_label", "label", "icon", "models": [{"url", "label"}, ...]}`, displayed in order. `app_label` must differ from that of every other group.
  An entry is marked as the current page when the address equals its `url` or is under it, so do not use the prefix itself as a `url`, or every page will mark that entry.
  `icon` can only be a Remix Icon that is already in the Admin CSS, such as `ri-inbox-2-line`, `ri-file-text-line`, or `ri-database-2-line`. Any other name shows up blank; to use one, put it in the CSS of the extension bundle.
  The sign-in and password-reset pages also call this method (its result is not shown), when nobody is signed in yet. The menu only decides what is listed and does not replace permission checks.
- **Home page**: put `admin/index.html` in the project template directory, inherit `admin/base.html`, and override the `content` block. The Admin home page checks sign-in and permissions. When it needs data, register a template global function
  (`template_globals(app_template_environment(app))["today_rows"] = today_rows`, both names from `oldman.web.template`, in the service's `init()`)
  and write `{% set rows = today_rows(request) %}` in the template. Async functions are called directly too. You cannot register another route at the prefix address: startup reports a duplicate.
- **Addresses**: under the prefix, avoid Admin's own `login`, `sign-out`, `password-reset`, `user-session`, `user-events`, `user-notifications`, `preferences`, and `i18n`,
  and each model's `model_path` (the table name by default, including models registered later). Route names must not start with the site's `name`.
- **Styles**: Admin's CSS is already built and contains only the Tailwind classes the framework uses. All component classes starting with `om-` are there, but other utility classes may not be. A missing one has no effect and raises no error.
  Put missing styles in the project's own CSS: either the extension bundle described below, or a plain file. For the latter, inherit `framework:admin/base.html` in the project's `admin/base.html`,
  override the `dashboard_head_assets` block, and add a `<link>` after `{{ super() }}`.

## Assets and templates

Project template loaders precede shared/Admin fallbacks. Supply matching `admin/login.html`, `admin/index.html`, or other actually used paths in project templates. Overrides must retain required layout, CSRF, Form messages, bundles, and page-entry contracts rather than copying appearance and losing the protocol.

Admin has two base templates. Sign-in/password reset inherit `admin/auth_base.html`, wrapping standalone shared `oldman/auth/base.html` without sidebar/topbar, with `data-om-page="login"`, Turbo, `csrf-token`, and theme head content. Other pages inherit shell `admin/base.html`. Override `admin/auth_base.html` or `admin/login.html` to restyle Admin sign-in without affecting dashboard authentication. The form itself is shared `oldman/auth/partials/login_form.html`; overriding it changes dashboard too.

To override one page block while inheriting the framework original, prefix the template name with `framework:`. Lookup then searches only framework-provided shared/installed Admin directories. For example, project `admin/login.html` can use `{% extends "framework:admin/login.html" %}` and replace selected blocks. Jinja caches by name; restart after adding overrides.

Overridden templates, and forms returned by `get_form_class`, can use any framework component (`data-om-component` takes a component name published by oldman-web), and the same applies to the sign-in and password-reset pages. The Admin frontend registers all oldman-web components (`createDashboardComponentLoaders()`) on both the shell pages and the authentication pages. The few components that the shell itself uses (feedback, history-back, back-to-top) are in the entry file, and the others are downloaded the first time a page uses them. Components written by your project cannot be added to Admin: the project does not rebuild the build files in the release package, and an extension bundle can only be CSS (see below).

Production normally uses Admin build files from the current release package and runs service `static collect`. `dev_mode=True` requires a valid HTTP(S) `dev_server_url` pointing to a running Admin Vite service. Production must not depend on development servers.

For CSS extensions, register an application `StaticBundle` with current `app.ctx.static_bundle_registry`, then pass `extension_bundle_name="app:admin-style"`. Its entry must be `.css` with an available build. Default Admin entry remains `oldman:admin`; do not replace shared interactions with another private JS runtime.

Static directories, global Settings, App Settings, bundles, and templates are distinct objects. Do not add another Settings to app.ctx to resolve missing configuration/builds.

<!-- source: zh/developers/admin.md @ 2b98893b -->
