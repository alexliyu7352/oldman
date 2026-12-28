# Agent guide: adding the built-in Admin

Use this guide when the user wants to manage registered database models, create administrators, extend the management
forms, or add a few project pages to the Admin. Do not use it for pages for ordinary users or pages that need your own
frontend components (build a dashboard), and do not assume the Admin isolates tenants. Look up every `oldman` import
in the [API index](../api/README.md).

## Choose by what the user needs

| Need | Do |
| --- | --- |
| only an administrator account | run the Auth App's `createsuperuser`; the Admin does not have to be installed |
| CRUD for models | a `ModelAdmin` and `install_admin` — below |
| a few own pages in the back office | [Put your own pages in the Admin](../developers/admin.md#put-your-own-pages-in-the-admin); do not call non-public functions of `oldman.apps.admin.site` |
| custom user management | subclass `AdminUserModelAdmin`; an ordinary `ModelAdmin` would expose `password_hash` |

Read [Run and understand the Admin demo](../users/admin.md) first: it uses the separate Admin Demo
(<https://github.com/alexliyu7352/oldman-admin-demo>: its models, `apps/demo/admin.py`, `services/web.py` and real
commands). Then, as needed, the [ModelAdmin reference](../developers/admin.md#modeladmin).

## Install it

Usually only these change: the service's `data/<service>_settings.yaml` (Apps, Session and Redis, templates, static;
never commit real secrets), the business App's `admin.py`, the existing `services/<service>.py`, and, only if an
override is really needed, `templates/admin/...` or an application CSS bundle. In an existing Dashboard service keep
its frontend and template wiring and add the Admin at the end; do not replace business logic with a tutorial's minimal
service.

`apps/notes/admin.py` (define only the `ModelAdmin`; do not redefine the model):

```python
from oldman.apps.admin import ModelAdmin


class NoteAdmin(ModelAdmin):
    list_display = ("id", "title", "created_at")
    search_fields = ("title",)
    readonly_fields = ("created_at",)
    ordering = ("-id",)
```

`services/web.py`:

```python
from oldman.apps.admin import AdminSite, install_admin
from oldman.runtime.web import WebApplication


class WebService(WebApplication):
    def init(self) -> None:
        super().init()
        app = self.runtime_app
        if app is None:
            raise RuntimeError("Web app was not initialized")

        # Imported here: the App Registry has loaded the models by now.
        from apps.notes.admin import NoteAdmin
        from apps.notes.models import Note

        admin_site = AdminSite("project_admin")
        admin_site.register(Note, NoteAdmin)
        install_admin(app, admin_site=admin_site)
```

Rules:

- Install both `oldman.auth` and `oldman.apps.admin` in this service's `apps`. Listing an App does not install
  `/admin`, and nothing imports `admin.py` for you.
- Enable Sessions with a Redis alias of this service. Do not invent an in-memory Session for production.
- `install_admin` already uses the configured User, the global database manager and the App settings. The mount path
  is `app_settings.admin.prefix`, not an argument. Read settings from the root object or the App's `app.settings`; do
  not set `app.ctx.settings`.
- Create tables with `db migrate` and static files with this service's `static collect`. Do not create tables or
  write default passwords at startup.
- Preset records are fixtures loaded explicitly (the demo's `apps/demo/fixtures/demo.json`, `web loaddata demo`).
  Reloading updates by primary key; a restart does not restore deleted rows or reset users. Do not copy a test
  script's fixed accounts into a service, and do not delete existing accounts or records on your own.
- `save_model` and `delete_model` receive the transaction's `AsyncSession`. The outer transaction commits: do not
  commit in the hook. Work that needs committed data goes in `after_save` / `after_delete`.
- Staff can sign in, but seeing and changing a model needs a role with its permissions (or a superuser); roles come
  from `oldman.apps.roles`. See [permissions](../developers/admin.md#permissions-and-user).

## Done means

1. The service's command help lists `createsuperuser` and `changepassword`; the configuration check and migration
   pass. Create a test account only in a database the user authorized, and do not change a real account's password
   to test.
2. In a browser at the real prefix: redirect when signed out, wrong and correct password, the App menu and model
   names, the list query, create, edit, delete, and one field validation failure that left no new row. Finding a
   string in a template is not a test.
3. Added CSS, icons or templates were built and collected, then looked at in the browser: a class in the source does
   not mean the built CSS has it.
4. Notifications are either left off (no fake ones to fill space) or wired as described in
   [notifications](../developers/messages.md#installing-persistent-notifications) and [SSE](../developers/sse.md).
5. You told the user which service and test address to use, what changed in the database, how they create their
   account, and whether to run `static collect` again. Deployment requirements:
   [Deployment and operation](../users/deployment.md).
