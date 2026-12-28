# Agent guide: application development

This directory helps agents develop applications with the current Oldman without earlier conversations. It does not define another framework API or require reading the entire source repository first.

## Look at these three first

1. [What Oldman already has](features.md) lists the existing features by what you need, with their names and pages. Check it before you design or write anything, however small the need seems. If something fits, use it. Write your own only when its page shows that it does not fit, and tell the user why.
2. The guide for the task. Read it completely before writing code:
   - [Creating a service](create-service.md): a new project, service, App, or API endpoint.
   - [Dashboard CRUD guide](dashboard-crud.md): pages with a table and create, edit, and delete.
   - [Data and files guide](data-and-files.md): model changes, example data, and file uploads.
   - [Cache and network guide](cache-and-network.md): caching, Redis, locks, requests to other HTTP services, and messages between services.
   - [Background work guide](background-work.md): work that continues after the response, and external programs.
   - [Taskiq guide](distributed-tasks.md): persistent queues, job results, and schedules.
   - [Realtime guide](realtime.md): pages that update by themselves, and notifications.
   - [Admin guide](admin.md): the built-in Admin.
   - [MCP guide](mcp.md): tools, resources, and prompts for AI agents.
3. The [API index](../api/README.md). Look up every `oldman` import before using it. Do not guess module paths, class names, or attributes.

For deployment, read the [deployment guide](../users/deployment.md) and [Security boundaries and rate limiting](../developers/security.md). To maintain the framework itself, read [Source development, verification, and releases](../developers/maintenance.md); keep that separate from application development.

## The documentation is in the installed package

The English documentation is installed with the Python package, so it always matches the installed version and needs no separate download. `oldman agents docs` (in a project, `./run.sh agents docs` or `uv run oldman agents docs`) prints its directory, usually `.venv/lib/python3.*/site-packages/oldman/docs`.

## Make agents see it every time

At the start of every session, an agent reads `AGENTS.md` or `CLAUDE.md` in the project's root directory. It will rarely go looking for an entry point that is not written there. That is why the two tables belong directly in this file:

- A project created by `oldman startproject` already has them.
- In an existing project, the user runs this once:

  ```sh
  ./run.sh agents sync        # without run.sh: uv run oldman agents sync
  ```

The command writes only what stands between the lines `<!-- >>> oldman -->` and `<!-- <<< oldman -->`. Everything else belongs to the project and stays byte for byte. The first run adds the section at the end of the file; you can move the whole section elsewhere afterwards. When `AGENTS.md` and `CLAUDE.md` both exist independently, both get the section. When `CLAUDE.md` is a link to `AGENTS.md` or imports it with `@AGENTS.md`, only `AGENTS.md` is written. When neither exists, both are created. If the marker lines of a file are damaged, the command reports an error and leaves that file alone; a file it has already written is listed first.

After upgrading the framework, run it again to replace the section with the new version's. `startapp` and `db makemigrations` print one line when the section is missing or comes from another version; the framework never writes it by itself.

## Establish only the necessary facts before starting

Determine whether you are working in an application repository or the framework repository. Check Git status, the project's `pyproject.toml`, `services/`, and the service YAML. Do not write business code into the installed `oldman` package.

For existing applications, prefer existing services, Apps, tables, and public components. Check whether something already exists before creating it. Implement the capability the user requested, without changing other modules along the way.

When you need examples, check the [Demo page and source index](../users/demo-examples.md) first. Use real class names, routes, and DOM markers, and explain excerpt dependencies. Do not invent another teaching application. If the demo has no runnable scenario yet, report the gap first. Assembling code from reference interfaces alone does not establish that it has been verified in the demo.

Actual choices for the user include the service's purpose, whether access is public, the database, which Apps to install, and the data scope of interfaces. Users fill in passwords and connection details in runtime configuration; do not include them in example commits.

## Fixed facts that do not depend on past context

- The Python package is `oldman`; the browser package is `oldman-web`. Ordinary APIs and background services do not need a frontend build for this.
- The service name comes from `services/<name>.py`; its default configuration is `data/<name>_settings.yaml`.
- Each service process has one root Settings instance; the project defines one root Settings type.
- `settings.apps` is an explicit list of package paths. Each package's `apps.py` exports a single `app` object.
- App Settings are read from `app.settings`; they do not dynamically become attributes of the global Settings.
- `bootstrap_service()` handles unified configuration and model initialization. Do not add a second setup mechanism or start services automatically on module import.
- Models are declared during the Registry's model phase. Business views and commands can import loaded models, but must not declare tables in their own modules.
- Database structure is managed through project-level `oldman db ...` commands. Starting a service does not run migrations automatically.
- Server implementations of templates, forms, and Tables belong to `oldman.web`; browser interactions belong to `oldman-web`. Admin and dashboard do not maintain separate public implementations.

## Minimum delivery checklist

1. List added or changed application files. Helpers in code must either be defined in the example or use real public imports.
2. Explain App registration, configuration completion, and preparation of required data. Creating a subclass without a loading entry point is incomplete.
3. Run the commands or requests needed for the current task. Check real results and one representative failure path; do not run full-project gates for a small feature.
4. Explain when writes commit, who handles exceptions, and who closes connections or background tasks.
5. Use a real browser for frontend interactions. Source string assertions do not constitute visual acceptance.
6. Preserve user changes. Do not commit secrets, databases, virtual environments, dependency directories, or temporary files for this task.

These rules do not authorize deleting user data, resetting the workspace, or starting sub-agents. Changes in the framework repository must also follow that repository's contribution rules.

<!-- source: zh/agents/README.md @ 257e9ec2 -->
