#!/usr/bin/env python3
"""Verify every public scaffold/database combination from explicit release artifacts."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import pty
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from email.parser import Parser
from pathlib import Path

from ruamel.yaml import YAML

try:
    from scripts.release_artifacts import python_distribution_version
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    from release_artifacts import python_distribution_version

from oldman.testing import (
    BrowserResult,
    CDPClient,
    ChromePage,
    ProcessTreeError,
    ProcessTreeTracker,
    configure_viewport,
    navigate,
    owned_redis_server,
    save_screenshot,
    tracked_popen,
    use_owned_redis,
)

# A generated dashboard signs its users in: the gate creates this account the way the README tells a user to
# (`createsuperuser`, here with --noinput) and signs in with it before the browser probe.
MATRIX_ADMIN_USERNAME = "matrix_admin"
MATRIX_ADMIN_PASSWORD = "Matrix-Probe-2026!"
# The account changes its own password in the browser and signs in with this one afterwards.
MATRIX_ADMIN_NEW_PASSWORD = "Matrix-Probe-Changed-2026!"
# A dashboard case turns on a second language the way its README says, so the switcher shows and is used.
MATRIX_LANGUAGES = {
    "en": {"name": "English", "aliases": ["en-US"]},
    "zh-Hans": {"name": "简体中文", "aliases": ["zh-CN", "zh"]},
}
# Where the HTTP probe waits for the service: the probe App's page, or for a dashboard (whose pages need a
# signed-in user) its sign-in page.
HTTP_PROBE_PATHS = {"api": "/matrix_probe", "web": "/matrix_probe", "dashboard": "/login"}
# The probe page's menu entry, added to the one menu the way the generated README says.
MATRIX_SIDEBAR_LINK = '{{ sidebar_menu_link("/matrix_probe", "MatrixProbe", "ri-flask-line", active=request.path == "/matrix_probe") }}\n'
# Resource-timing initiators of a page's own calls to its server; see page_asset_urls.
DATA_REQUEST_INITIATORS = frozenset({"fetch", "xmlhttprequest"})
# What a generated service's output must not contain, from start to stop.
SERVER_ERROR_PATTERN = re.compile(r"(?im)(?:\[ERROR\]|\bERROR\b|Traceback \(most recent call last\)|Unhandled exception)")
# The generated background service's example loop logs this on its first round (services/service.py).
SERVICE_LOOP_MARKER = "Example loop, round 1"
# The API case also offers an MCP App the way developers/mcp.md tells a user to: startapp's mcp template,
# install_mcp(app) in the service's init(), and web.mcp turned on for the API key startproject generated.
MCP_APP = "matrix_mcp"
MCP_PATH = "/mcp"
MCP_HANDSHAKE_VERSION = "2025-11-25"
MCP_MODERN_VERSION = "2026-07-28"
# The generated API service has no init() of its own; this is the one developers/mcp.md shows.
MCP_SERVICE_IMPORT = "from oldman.mcp import install_mcp\n"
MCP_SERVICE_INIT = '''
    def init(self) -> None:
        """Offer the installed Apps' MCP tools."""
        super().init()
        app = self.runtime_app
        if app is None:
            raise RuntimeError("Web app was not initialized")
        install_mcp(app)
'''

# (project type, database, include the built-in Admin). The Admin needs a database the gate can migrate.
MATRIX_CASES = (
    ("cli", "none", False),
    ("service", "none", False),
    ("api", "postgres", False),
    ("web", "mysql", False),
    ("web", "sqlite", True),
    ("dashboard", "sqlite", False),
    ("dashboard", "sqlite", True),
)
PROJECT_SERVICE_NAMES = {
    "service": "service",
    "api": "api",
    "web": "web",
    "dashboard": "dashboard",
}
APP_TYPES = {
    "service": "service",
    "api": "api",
    "web": "web",
    "dashboard": "dashboard",
}
DB_URLS = {
    "none": "",
    "sqlite": "sqlite+aiosqlite:///data/app.db",
    "mysql": "mysql+aiomysql://user:password@127.0.0.1:3306/app",
    "postgres": "postgresql+asyncpg://user:password@127.0.0.1:5432/app",
}
DB_DRIVERS = {"none": None, "sqlite": None, "mysql": "aiomysql", "postgres": "asyncpg"}

INSTALLED_IMPORT_PROBE = (
    "import json,pathlib,sys,oldman; from importlib.metadata import version; "
    "print(json.dumps({'module':str(pathlib.Path(oldman.__file__).resolve()),"
    "'prefix':str(pathlib.Path(sys.prefix).resolve()),'version':version('oldman')}))"
)

DATABASE_PROBE = r"""from __future__ import annotations

import asyncio
import json
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

service_name, database, expected_url = sys.argv[1:]
if not service_name:
    url = ""
else:
    from oldman import bootstrap_service

    context = bootstrap_service(service_name)
    configured_url = context.settings.database.url
    url = "" if configured_url is None else str(configured_url)
    if url != expected_url:
        raise RuntimeError(f"database URL mismatch: expected {expected_url!r}, got {url!r}")


async def probe() -> None:
    if database == "none":
        return
    if database == "mysql":
        import aiomysql  # noqa: F401
    elif database == "postgres":
        import asyncpg  # noqa: F401

    engine = create_async_engine(url)
    try:
        if database == "sqlite":
            async with engine.connect() as connection:
                value = await connection.scalar(text("SELECT 1"))
                if value != 1:
                    raise RuntimeError(f"SQLite SELECT returned {value!r}")
    finally:
        await engine.dispose()


asyncio.run(probe())
print(json.dumps({"database": database, "service": service_name, "url": url}, sort_keys=True))
"""

DASHBOARD_COMPONENT_FIXTURE = """{% extends "base.html" %}

{% block content %}
  <header id="page-topbar" class="om-card mb-4 flex items-center justify-between p-3">
    <strong>Matrix Topbar</strong>
    <button type="button" class="om-button om-button-light light-dark-mode">Toggle theme</button>
  </header>
  <main class="om-page-section">
    <div class="om-page-header"><h1 class="om-page-title">MatrixProbe</h1></div>

    <section id="matrix-table" class="mt-4" data-om-component="table" data-om-table-page-size="1">
      <div class="om-table-shell">
        <div class="om-table-scroll">
          <table class="om-table min-w-full">
            <thead><tr><th data-om-column="name" data-om-column-searchable="true">Name</th></tr></thead>
            <tbody data-om-table-body>
              <tr data-om-table-row><td data-om-column="name">Alpha row</td></tr>
              <tr data-om-table-row><td data-om-column="name">Beta row</td></tr>
            </tbody>
          </table>
        </div>
        <div class="mt-3 flex items-center gap-3">
          <select data-om-table-page-size-control aria-label="Rows per page"><option value="1">1</option></select>
          <span data-om-table-summary></span>
          <nav data-om-table-pagination aria-label="Table pagination"></nav>
        </div>
      </div>
      <p data-om-table-empty hidden></p>
      <p data-om-table-loading hidden></p>
      <p data-om-table-error hidden></p>
    </section>

    <div id="matrix-select" class="mt-4" data-om-component="select" data-om-select-options='[{"label":"Alpha","value":"alpha"},{"label":"Beta","value":"beta"}]'>
      <label for="matrix-select-control">Matrix Select</label>
      <select id="matrix-select-control" data-om-select-control data-choices data-choices-search-false></select>
    </div>

    <button id="matrix-modal-open" type="button" class="om-button om-button-primary mt-4" data-om-modal-target="#matrix-modal">Open modal</button>
    <section id="matrix-modal" class="om-modal" data-om-component="modal" hidden aria-hidden="true">
      <div class="om-modal-dialog"><div class="om-modal-surface">
        <div class="om-modal-header"><h2 class="om-modal-title" data-om-modal-title>Matrix Modal</h2></div>
        <div class="om-modal-body" data-om-modal-content>Exact tarball modal fixture.</div>
        <div class="om-modal-footer"><button id="matrix-modal-close" type="button" class="om-button om-button-light" data-om-modal-close>Close</button></div>
      </div></div>
    </section>
  </main>
{% endblock %}
"""

DASHBOARD_BROWSER_CONTRACT = r"""(async () => {
  const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
  const deadline = Date.now() + 15000;
  while (document.documentElement.dataset.omReady !== "true" && Date.now() < deadline) {
    await sleep(50);
  }
  if (document.fonts?.ready) await document.fonts.ready;
  const loaded300 = await document.fonts.load('300 16px "DM Sans"');
  const loaded700 = await document.fonts.load('700 16px "DM Sans"');

  const topbar = document.querySelector("#page-topbar");
  const themeToggle = topbar?.querySelector(".light-dark-mode");
  const themeBefore = document.documentElement.dataset.theme;
  if (themeToggle) themeToggle.click();
  await sleep(50);
  const themeAfter = document.documentElement.dataset.theme;
  if (themeToggle) themeToggle.click();

  const table = document.querySelector("#matrix-table");
  const tableRows = Array.from(table?.querySelectorAll("[data-om-table-row]") ?? []);
  const tablePages = Array.from(table?.querySelectorAll("[data-om-table-page]") ?? []);
  const tableFirstPage = tableRows.length === 2 && !tableRows[0].hidden && tableRows[1].hidden;
  if (tablePages[1]) tablePages[1].click();
  await sleep(50);
  const tableSecondPage = tableRows.length === 2 && tableRows[0].hidden && !tableRows[1].hidden;

  const modal = document.querySelector("#matrix-modal");
  document.querySelector("#matrix-modal-open")?.click();
  await sleep(100);
  const modalOpened = Boolean(
    modal
    && modal.dataset.omState === "open"
    && modal.getAttribute("aria-hidden") === "false"
    && document.querySelector(".om-modal-backdrop")
  );
  document.querySelector("#matrix-modal-close")?.click();
  const modalDeadline = Date.now() + 2000;
  while (modal?.dataset.omState !== "closed" && Date.now() < modalDeadline) await sleep(25);
  const modalClosed = Boolean(
    modal
    && modal.dataset.omState === "closed"
    && modal.getAttribute("aria-hidden") === "true"
    && !document.querySelector(".om-modal-backdrop")
  );

  const selectRoot = document.querySelector("#matrix-select");
  const selectControl = selectRoot?.querySelector("select");
  let selectEventValues = [];
  let nativeSelectChangeCount = 0;
  let oldmanSelectChangeCount = 0;
  selectControl?.addEventListener("change", () => {
    nativeSelectChangeCount += 1;
  });
  selectRoot?.addEventListener("om:select:change", (event) => {
    oldmanSelectChangeCount += 1;
    selectEventValues = Array.from(event.detail?.values ?? []);
  }, { once: true });
  const choicesInner = selectRoot?.querySelector(".choices__inner");
  choicesInner?.click();
  await sleep(50);
  const betaChoice = selectRoot?.querySelector('.choices__item--choice[data-value="beta"]');
  betaChoice?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, button: 0 }));
  betaChoice?.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, button: 0 }));
  betaChoice?.click();
  await sleep(100);
  const selectChanged = (
    selectControl?.value === "beta"
    && nativeSelectChangeCount === 1
    && oldmanSelectChangeCount === 1
    && selectEventValues.includes("beta")
  );

  const sidebar = document.querySelector(".oldman-sidebar");
  const sidebarLink = sidebar?.querySelector('#navbar-nav a[href="/matrix_probe"]');

  const button = document.querySelector("#back-to-top");
  const spacer = document.createElement("div");
  spacer.dataset.matrixBrowserSpacer = "true";
  spacer.style.height = "3000px";
  document.body.append(spacer);
  window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "instant" });
  await sleep(250);
  const scrollBeforeClick = window.scrollY;
  const topbarShadowed = Boolean(topbar?.classList.contains("topbar-shadow"));
  const buttonVisible = Boolean(
    button
    && !button.hidden
    && getComputedStyle(button).display !== "none"
    && button.getBoundingClientRect().width > 0
  );
  if (button) button.click();
  const scrollDeadline = Date.now() + 3000;
  while (window.scrollY > 1 && Date.now() < scrollDeadline) {
    await sleep(25);
  }
  const scrollAfterClick = window.scrollY;
  spacer.remove();
  return {
    backToTop: {
      clickedToTop: scrollBeforeClick > 100 && scrollAfterClick <= 1,
      exists: Boolean(button),
      scrollAfterClick,
      scrollBeforeClick,
      visible: buttonVisible
    },
    bodyFontFamily: getComputedStyle(document.body).fontFamily,
    components: {
      modal: { closed: modalClosed, mounted: modal?.dataset.omComponentState === "mounted", opened: modalOpened },
      select: {
        changed: selectChanged,
        choiceExists: Boolean(betaChoice),
        choicesMounted: Boolean(selectRoot?.querySelector(".choices")),
        eventValues: selectEventValues,
        mounted: selectRoot?.dataset.omComponentState === "mounted",
        nativeChangeCount: nativeSelectChangeCount,
        oldmanChangeCount: oldmanSelectChangeCount,
        value: selectControl?.value ?? ""
      },
      sidebar: {
        active: Boolean(sidebarLink?.classList.contains("active")),
        exists: Boolean(sidebar),
        mounted: sidebar?.dataset.omComponentState === "mounted"
      },
      table: {
        firstPage: tableFirstPage,
        mounted: table?.dataset.omComponentState === "mounted",
        pageCount: tablePages.length,
        paginationShell: Boolean(table?.querySelector("[data-om-table-pagination]")),
        secondPage: tableSecondPage,
        summary: table?.querySelector("[data-om-table-summary]")?.textContent?.trim() ?? ""
      },
      topbar: {
        exists: Boolean(topbar),
        shadowed: topbarShadowed,
        themeToggled: Boolean(themeBefore && themeAfter && themeBefore !== themeAfter)
      }
    },
    dmSansLoaded: document.fonts.check('16px "DM Sans"'),
    dmSansWeightsLoaded: { "300": loaded300.length > 0, "700": loaded700.length > 0 },
    heading: document.querySelector("h1")?.textContent?.trim() ?? "",
    location: window.location.href,
    ready: document.documentElement.dataset.omReady ?? "",
    resourceEntries: performance.getEntriesByType("resource").map((entry) => ({ url: entry.name, initiator: entry.initiatorType })),
    scriptUrls: Array.from(document.querySelectorAll("script[src]"), (node) => node.src),
    styleUrls: Array.from(document.querySelectorAll('link[rel="stylesheet"][href]'), (node) => node.href)
  };
})()"""


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", required=True, help="Exact Oldman wheel path")
    parser.add_argument("--npm-tarball", required=True, help="Exact oldman-web npm tarball path")
    parser.add_argument("--evidence-dir", required=True, type=Path, help="Persistent, initially empty evidence directory")
    return parser.parse_args(argv)


def matrix_cases() -> tuple[tuple[str, str, bool], ...]:
    """Return the representative installed-consumer scenarios in execution order."""
    return MATRIX_CASES


def case_name(project_type: str, database: str, admin: bool) -> str:
    """One case's project and evidence directory name."""
    return f"{project_type}-{database}-admin" if admin else f"{project_type}-{database}"


def resolve_artifact(value: str, *, label: str, suffix: str) -> Path:
    """Resolve one explicit artifact path without latest-file or glob fallback."""
    if any(character in value for character in "*?[]"):
        raise RuntimeError(f"{label} must be an explicit path, not a glob: {value!r}")
    candidate = Path(value).expanduser()
    if candidate.is_symlink() or not candidate.is_file() or not candidate.name.endswith(suffix):
        raise RuntimeError(f"{label} is not a readable regular {suffix} file: {candidate}")
    return candidate.resolve()


def prepare_evidence_directory(requested: Path) -> Path:
    evidence_dir = requested.expanduser().resolve()
    if evidence_dir.exists() and not evidence_dir.is_dir():
        raise RuntimeError(f"Evidence path is not a directory: {evidence_dir}")
    if evidence_dir.exists() and any(evidence_dir.iterdir()):
        raise RuntimeError(f"Evidence directory is not empty: {evidence_dir}")
    evidence_dir.mkdir(parents=True, exist_ok=True)
    return evidence_dir


def clean_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Remove inherited Python and uv paths that could expose repository source, and preset answers."""
    environment = dict(os.environ if source is None else source)
    for name in ("PYTHONHOME", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"):
        environment.pop(name, None)
    # A preset answer left in the shell would answer the scaffold questions instead of the matrix.
    for name in [name for name in environment if name.startswith("OLDMAN_ANSWER_")]:
        del environment[name]
    environment["PYTHONNOUSERSITE"] = "1"
    environment["CI"] = "1"
    return environment


def environment_executable(environment_root: Path, name: str) -> Path:
    return environment_root / ("Scripts" if os.name == "nt" else "bin") / name


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def installed_npm_tree_evidence(package_root: Path, npm_tarball: Path) -> dict[str, object]:
    """Bind every installed oldman-web file to the exact selected tarball payload."""
    with tarfile.open(npm_tarball, "r:gz") as archive:
        members = archive.getmembers()
        if len({member.name for member in members}) != len(members) or any(
            member.type != tarfile.REGTYPE or not member.name.startswith("package/") for member in members
        ):
            raise RuntimeError("selected oldman-web tarball has duplicate, unsafe, or non-package members")
        expected = {
            member.name.removeprefix("package/"): {
                "mode": member.mode,
                "sha256": hashlib.sha256(extracted.read()).hexdigest(),
            }
            for member in members
            if (extracted := archive.extractfile(member)) is not None
        }
    invalid_archive_modes = sorted(name for name, record in expected.items() if record["mode"] not in {0o644, 0o755})
    if invalid_archive_modes:
        raise RuntimeError(f"selected oldman-web tarball contains unsafe modes: {invalid_archive_modes}")
    package_manager_root = package_root / "node_modules"
    if package_manager_root.exists() and (package_manager_root.is_symlink() or not package_manager_root.is_dir()):
        raise RuntimeError("installed oldman-web package-manager node_modules is not a regular directory")
    actual: dict[str, dict[str, object]] = {}
    for path in package_root.rglob("*"):
        relative = path.relative_to(package_root)
        if relative.parts and relative.parts[0] == "node_modules":
            continue
        if path.is_symlink():
            raise RuntimeError(f"installed oldman-web contains an unexpected symlink: {path}")
        if not path.is_file():
            continue
        actual[relative.as_posix()] = {
            "mode": stat.S_IMODE(path.stat().st_mode),
            "sha256": sha256_file(path),
        }
    mode_errors = sorted(
        name for name in set(actual) & set(expected) if actual[name]["mode"] not in ({0o644, 0o664} if expected[name]["mode"] == 0o644 else {0o755})
    )
    content_errors = sorted(name for name in set(actual) & set(expected) if actual[name]["sha256"] != expected[name]["sha256"])
    if set(actual) != set(expected) or mode_errors or content_errors:
        missing = sorted(set(expected) - set(actual))
        unexpected = sorted(set(actual) - set(expected))
        raise RuntimeError(
            "installed oldman-web tree differs from selected tarball "
            f"(missing={missing}, unexpected={unexpected}, content={content_errors}, mode={mode_errors})"
        )
    canonical = json.dumps(actual, sort_keys=True, separators=(",", ":")).encode()
    return {
        "excludedPackageManagerRoots": ["node_modules"],
        "fileCount": len(actual),
        "sha256": hashlib.sha256(canonical).hexdigest(),
    }


def pnpm_tarball_lock_evidence(lock_path: Path, npm_tarball: Path) -> dict[str, str]:
    """Bind one importer, package resolution, and snapshot to the same npm tarball."""
    try:
        lock = YAML(typ="safe").load(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"cannot parse generated pnpm lockfile: {exc}") from exc
    if not isinstance(lock, dict) or str(lock.get("lockfileVersion")) != "9.0":
        raise RuntimeError("generated pnpm lockfile must use the reviewed version 9.0 schema")

    relative_tarball = Path(os.path.relpath(npm_tarball, lock_path.parent)).as_posix()
    locked_tarball = f"file:{relative_tarball}"
    declared_tarball = f"file:{npm_tarball}"
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(npm_tarball.read_bytes()).digest()).decode("ascii")

    importers = lock.get("importers")
    importer = importers.get(".") if isinstance(importers, dict) else None
    dependencies = importer.get("dependencies") if isinstance(importer, dict) else None
    dependency = dependencies.get("oldman-web") if isinstance(dependencies, dict) else None
    version = dependency.get("version") if isinstance(dependency, dict) else None
    if (
        not isinstance(dependency, dict)
        or dependency.get("specifier") != declared_tarball
        or not isinstance(version, str)
        or not (version == locked_tarball or version.startswith(f"{locked_tarball}("))
    ):
        raise RuntimeError("pnpm importer does not bind oldman-web to the exact selected tarball")

    packages = lock.get("packages")
    package_matches = (
        {key: value for key, value in packages.items() if isinstance(packages, dict) and isinstance(key, str) and key.startswith("oldman-web@")}
        if isinstance(packages, dict)
        else {}
    )
    package_key = f"oldman-web@{locked_tarball}"
    if set(package_matches) != {package_key}:
        raise RuntimeError(f"pnpm lockfile has an ambiguous oldman-web package resolution: {sorted(package_matches)}")
    package_record = package_matches[package_key]
    if not isinstance(package_record, dict) or package_record.get("resolution") != {
        "integrity": integrity,
        "tarball": locked_tarball,
    }:
        raise RuntimeError("pnpm oldman-web resolution does not bind tarball and integrity together")

    snapshots = lock.get("snapshots")
    snapshot_matches = (
        [key for key in snapshots if isinstance(snapshots, dict) and isinstance(key, str) and key.startswith("oldman-web@")]
        if isinstance(snapshots, dict)
        else []
    )
    snapshot_key = f"oldman-web@{version}"
    if snapshot_matches != [snapshot_key]:
        raise RuntimeError(f"pnpm lockfile has an ambiguous oldman-web snapshot: {snapshot_matches}")
    return {
        "integrity": integrity,
        "packageKey": package_key,
        "snapshotKey": snapshot_key,
        "specifier": declared_tarball,
        "tarball": locked_tarball,
    }


def write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def update_service_settings(
    config_file: Path,
    *,
    install_app: str | None = None,
    listen_port: int | None = None,
    redis_url: str | None = None,
    languages: Mapping[str, object] | None = None,
    mcp_callers: Sequence[str] | None = None,
) -> None:
    """Apply gate-only App, listener, Redis, language or MCP values to one generated YAML file.

    `redis_url` points every Redis alias at the gate's own Redis, never the developer's `localhost:6379`.
    `mcp_callers` turns the MCP endpoint on for those API key names.
    """
    yaml = YAML()
    data = yaml.load(config_file.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise RuntimeError(f"Generated settings are not a YAML mapping: {config_file}")
    if install_app is not None:
        apps = data.setdefault("apps", [])
        if not isinstance(apps, list):
            raise RuntimeError(f"Generated settings.apps is not a list: {config_file}")
        if install_app not in apps:
            apps.append(install_app)
    if listen_port is not None:
        web = data.setdefault("web", {})
        if not isinstance(web, dict):
            raise RuntimeError(f"Generated settings.web is not a mapping: {config_file}")
        core = data.setdefault("core", {})
        if not isinstance(core, dict):
            raise RuntimeError(f"Generated settings.core is not a mapping: {config_file}")
        core["debug"] = False
        web.update(
            {
                "access_log": False,
                "auto_reload": False,
                "listen_host": "127.0.0.1",
                "listen_port": listen_port,
                "workers": 1,
            }
        )
    if redis_url is not None:
        use_owned_redis(data, redis_url)
    if languages is not None:
        i18n = data.setdefault("i18n", {})
        if not isinstance(i18n, dict):
            raise RuntimeError(f"Generated settings.i18n is not a mapping: {config_file}")
        i18n.update({"use_i18n": True, "default_language": next(iter(languages)), "languages": dict(languages)})
    if mcp_callers is not None:
        web = data.setdefault("web", {})
        if not isinstance(web, dict):
            raise RuntimeError(f"Generated settings.web is not a mapping: {config_file}")
        mcp = web.setdefault("mcp", {})
        if not isinstance(mcp, dict):
            raise RuntimeError(f"Generated settings.web.mcp is not a mapping: {config_file}")
        mcp.update({"enabled": True, "callers": list(mcp_callers)})
    with config_file.open("w", encoding="utf-8") as stream:
        yaml.dump(data, stream)


def preserve_evidence_file(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise RuntimeError(f"Cannot preserve missing evidence file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())


def prepare_wheel_index(root: Path, wheel: Path) -> Path:
    """Expose only the selected Oldman wheel through a highest-priority local index."""
    index_root = root / "wheel-index"
    package_root = index_root / "oldman"
    package_root.mkdir(parents=True)
    indexed_wheel = package_root / wheel.name
    try:
        os.link(wheel, indexed_wheel)
    except OSError:
        shutil.copy2(wheel, indexed_wheel)
    digest = sha256_file(indexed_wheel)
    package_root.joinpath("index.html").write_text(
        f'<a href="{urllib.parse.quote(indexed_wheel.name)}#sha256={digest}">{indexed_wheel.name}</a>\n',
        encoding="utf-8",
    )
    return index_root.resolve()


def run(
    command: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    log_path: Path,
    timeout: int = 300,
) -> str:
    """Run one probe command and persist its exact cwd, return code and output.

    stdin is closed: a question without a preset answer fails at once, naming its variable.
    """
    try:
        completed = subprocess.run(
            list(command),
            cwd=cwd,
            env=dict(environment),
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
        )
        output = "\n".join(part.strip() for part in (completed.stdout, completed.stderr) if part.strip())
        returncode = completed.returncode
        stdout = completed.stdout
    except subprocess.TimeoutExpired as exc:
        output = "\n".join(part.decode(errors="replace") if isinstance(part, bytes) else part or "" for part in (exc.stdout, exc.stderr)).strip()
        returncode = -1
        stdout = ""  # unused: a timed-out command raises below
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"cwd={cwd.resolve()}\ncommand={' '.join(command)}\nreturncode={returncode}\n{output}\n",
        encoding="utf-8",
    )
    if returncode:
        if returncode == -1:
            raise RuntimeError(f"Command timed out after {timeout}s: {' '.join(command)}\n{output[-6000:]}")
        raise RuntimeError(f"Command failed ({returncode}): {' '.join(command)}\n{output[-6000:]}")
    return stdout


def run_tty(
    command: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    log_path: Path,
    input_text: str,
    timeout: int = 300,
) -> str:
    """Run one intentionally interactive migration command in a real POSIX TTY."""
    master, slave = pty.openpty()
    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=dict(environment),
        stdin=slave,
        stdout=slave,
        stderr=slave,
        start_new_session=True,
    )
    os.close(slave)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        os.write(master, input_text.encode())
        while process.poll() is None or select.select((master,), (), (), 0)[0]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                process.wait()
                raise RuntimeError(f"Command timed out after {timeout}s: {' '.join(command)}")
            readable, _, _ = select.select((master,), (), (), min(0.1, remaining))
            if not readable:
                continue
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
    finally:
        os.close(master)
    returncode = process.wait()
    rendered_output = output.decode(errors="replace")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"cwd={cwd.resolve()}\ncommand={' '.join(command)}\nreturncode={returncode}\n{rendered_output}\n",
        encoding="utf-8",
    )
    if returncode:
        raise RuntimeError(f"Command failed ({returncode}): {' '.join(command)}\n{rendered_output[-6000:]}")
    return rendered_output


def installed_import_provenance(
    python: Path,
    environment_root: Path,
    *,
    expected_version: str,
    cwd: Path,
    environment: Mapping[str, str],
    log_path: Path,
) -> dict[str, str]:
    """Prove a project-cwd import still resolves to the exact installed wheel environment."""
    imported = run(
        (str(python), "-c", INSTALLED_IMPORT_PROBE),
        cwd=cwd,
        environment=environment,
        log_path=log_path,
    ).strip()
    return validate_import_provenance(imported, environment_root, expected_version=expected_version)


def validate_import_provenance(imported: str, environment_root: Path, *, expected_version: str) -> dict[str, str]:
    try:
        raw = json.loads(imported)
        provenance = {name: raw[name] for name in ("module", "prefix", "version")}
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Installed Oldman import evidence is malformed: {exc}") from exc
    if not all(isinstance(value, str) for value in provenance.values()):
        raise RuntimeError(f"Installed Oldman import evidence has non-string fields: {provenance}")
    prefix = Path(provenance["prefix"]).resolve()
    module = Path(provenance["module"]).resolve()
    if prefix != environment_root.resolve() or not module.is_relative_to(prefix):
        raise RuntimeError(f"Installed Oldman import escaped the isolated environment: {provenance}")
    if provenance["version"] != expected_version:
        raise RuntimeError(f"Installed Oldman version changed inside the scaffold environment: {provenance}")
    return provenance


def uv_run_import_provenance(
    project: Path,
    environment_root: Path,
    *,
    wheel_index: Path,
    expected_version: str,
    environment: Mapping[str, str],
    log_path: Path,
) -> dict[str, str]:
    """Exercise plain ``uv run`` against the generated project's local environment."""
    run_environment = dict(environment)
    run_environment.pop("VIRTUAL_ENV", None)
    run_environment.pop("UV_PROJECT_ENVIRONMENT", None)
    inherited_indexes = run_environment.get("UV_INDEX", "").strip()
    run_environment["UV_INDEX"] = " ".join(filter(None, (str(wheel_index.resolve()), inherited_indexes)))
    imported = run(
        ("uv", "run", "python", "-c", INSTALLED_IMPORT_PROBE),
        cwd=project,
        environment=run_environment,
        log_path=log_path,
    ).strip()
    return validate_import_provenance(imported, environment_root, expected_version=expected_version)


def environment_package_state(
    python: Path,
    *,
    database: str,
    expected_version: str,
    cwd: Path,
    environment: Mapping[str, str],
    log_path: Path,
) -> dict[str, str | None]:
    """Require one case-local environment to contain only its declared runtime packages."""
    output = run(
        (
            str(python),
            "-c",
            "import json; from importlib.metadata import PackageNotFoundError,version; "
            "names=('oldman','aiosqlite','aiomysql','asyncpg','pyright'); values={}; "
            'exec("for name in names:\\n try: values[name]=version(name)\\n except PackageNotFoundError: values[name]=None"); '
            "print(json.dumps(values,sort_keys=True))",
        ),
        cwd=cwd,
        environment=environment,
        log_path=log_path,
    ).strip()
    try:
        packages = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Database environment package evidence is malformed: {exc}") from exc
    if packages.get("oldman") != expected_version:
        raise RuntimeError(f"database={database} environment does not contain the exact Oldman wheel: {packages}")
    if not packages.get("aiosqlite"):
        raise RuntimeError(f"database={database} environment is missing the default SQLite driver: {packages}")
    if packages.get("pyright") is not None:
        raise RuntimeError(f"database={database} plain uv sync retained an undeclared Pyright package: {packages}")
    expected_driver = DB_DRIVERS[database]
    for driver in ("aiomysql", "asyncpg"):
        expected = driver == expected_driver
        if bool(packages.get(driver)) is not expected:
            raise RuntimeError(f"database={database} optional driver isolation failed: {packages}")
    return {
        "aiomysql": packages.get("aiomysql"),
        "aiosqlite": packages.get("aiosqlite"),
        "asyncpg": packages.get("asyncpg"),
        "oldman": packages.get("oldman"),
        "pyright": packages.get("pyright"),
    }


def sync_generated_project(
    project: Path,
    *,
    wheel_index: Path,
    expected_version: str,
    environment: Mapping[str, str],
    log_path: Path,
) -> dict[str, object]:
    """Run plain project-local ``uv sync`` and validate the IDE-standard ``.venv``."""
    sync_environment = dict(environment)
    sync_environment.pop("VIRTUAL_ENV", None)
    sync_environment.pop("UV_PROJECT_ENVIRONMENT", None)
    sync_environment["UV_PYTHON"] = sys.executable
    inherited_indexes = sync_environment.get("UV_INDEX", "").strip()
    sync_environment["UV_INDEX"] = " ".join(filter(None, (str(wheel_index.resolve()), inherited_indexes)))
    run(
        ("uv", "sync"),
        cwd=project,
        environment=sync_environment,
        log_path=log_path,
        timeout=600,
    )
    environment_root = project / ".venv"
    python = environment_executable(environment_root, "python")
    if environment_root.is_symlink() or not environment_root.is_dir():
        raise RuntimeError(f"uv sync did not create a project-local .venv for {project.name}")
    if not (environment_root / "pyvenv.cfg").is_file() or not python.is_file():
        raise RuntimeError(f"uv sync created an incomplete IDE environment for {project.name}: {environment_root}")
    lock_path = project / "uv.lock"
    if not lock_path.is_file():
        raise RuntimeError(f"uv sync did not create a lockfile for {project.name}")
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    locked_oldman = [package for package in lock.get("package", []) if package.get("name") == "oldman"]
    if len(locked_oldman) != 1 or locked_oldman[0].get("version") != expected_version:
        raise RuntimeError(f"uv sync did not resolve the selected Oldman release for {project.name}: {locked_oldman}")
    indexed_wheels = sorted((wheel_index / "oldman").glob("*.whl"))
    if len(indexed_wheels) != 1:
        raise RuntimeError(f"local Oldman wheel index is not closed: {indexed_wheels}")
    indexed_wheel = indexed_wheels[0]
    expected_registry = Path(os.path.relpath(wheel_index, project)).as_posix()
    expected_wheels = [
        {
            "path": f"oldman/{indexed_wheel.name}",
            "hash": f"sha256:{sha256_file(indexed_wheel)}",
        }
    ]
    if locked_oldman[0].get("source") != {"registry": expected_registry}:
        raise RuntimeError(f"uv.lock Oldman source is not the explicit local wheel index: {locked_oldman[0].get('source')}")
    if locked_oldman[0].get("wheels") != expected_wheels or "sdist" in locked_oldman[0]:
        raise RuntimeError(f"uv.lock Oldman artifact is not the exact selected wheel: {locked_oldman[0].get('wheels')}")
    evidence_lock = log_path.parent / "uv.lock"
    evidence_lock.parent.mkdir(parents=True, exist_ok=True)
    evidence_lock.write_bytes(lock_path.read_bytes())
    ide_python = environment_executable(environment_root.resolve(), "python")
    return {
        "environment": str(environment_root.resolve()),
        "interpreter": str(ide_python),
        "path": str(evidence_lock.resolve()),
        "projectLocal": True,
        "registry": expected_registry,
        "sha256": sha256_file(lock_path),
        "version": expected_version,
        "wheel": expected_wheels[0],
    }


def install_dashboard_component_fixture(project: Path) -> Path:
    """Turn the generated app page into an exact-tarball browser component fixture."""
    template = project / "templates" / "matrix_probe" / "index.html"
    if not template.is_file():
        raise RuntimeError(f"Generated Dashboard app template is missing: {template}")
    template.write_text(DASHBOARD_COMPONENT_FIXTURE, encoding="utf-8")
    return template


def add_matrix_probe_menu_entry(project: Path) -> Path:
    """Give the probe page its link in the generated menu, after the home link, as the README tells a user to."""
    sidebar = project / "templates" / "partials" / "sidebar.html"
    if not sidebar.is_file():
        raise RuntimeError(f"Generated Dashboard menu is missing: {sidebar}")
    lines = sidebar.read_text(encoding="utf-8").splitlines(keepends=True)
    home = next((index for index, line in enumerate(lines) if '_("Home")' in line), None)
    if home is None:
        raise RuntimeError(f"Generated Dashboard menu has no home link to place the probe entry after: {sidebar}")
    lines.insert(home + 1, MATRIX_SIDEBAR_LINK)
    sidebar.write_text("".join(lines), encoding="utf-8")
    return sidebar


def offers_mcp(project_type: str) -> bool:
    """The API project is the one that also offers an MCP App: programs call both with its generated API key."""
    return project_type == "api"


def install_mcp_in_service(service_file: Path) -> Path:
    """Give the generated service the init() that calls install_mcp(app), as developers/mcp.md tells a user to.

    The generated API service is one class with no init() of its own and nothing after it; any other shape
    fails here instead of being edited by guess.
    """
    source = service_file.read_text(encoding="utf-8")
    anchor = "from oldman.runtime import WebApplication\n"
    if source.count(anchor) != 1 or "def init(" in source or not source.rstrip().endswith('"""'):
        raise RuntimeError(f"Generated service is not the one-class shape the MCP step edits: {service_file}")
    service_file.write_text(source.replace(anchor, MCP_SERVICE_IMPORT + anchor).rstrip() + "\n" + MCP_SERVICE_INIT, encoding="utf-8")
    return service_file


def reserve_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def tcp_port_is_open(host: str, port: int) -> bool:
    """Return whether a TCP listener currently owns the selected address."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(0.2)
        return client.connect_ex((host, port)) == 0


def process_group_exists(process_group: int) -> bool:
    """Return whether any process remains in an owned POSIX process group."""
    if os.name != "posix":  # pragma: no cover - current release scope is Linux
        return False
    try:
        os.killpg(process_group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def http_response_contract_errors(
    project_type: str,
    *,
    status: int,
    body: bytes,
    content_type: str,
) -> list[str]:
    """Validate the generated route's status, media type, and semantic payload."""
    errors: list[str] = []
    normalized_content_type = content_type.partition(";")[0].strip().lower()
    if status != 200:
        errors.append(f"server returned HTTP {status}")
    if not body:
        errors.append("server returned an empty response body")
        return errors
    if project_type == "api":
        if normalized_content_type != "application/json":
            errors.append(f"API response has unexpected Content-Type {content_type!r}")
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"API response is not valid JSON: {exc}")
        else:
            if payload != {"name": "matrix_probe", "status": "ok"}:
                errors.append(f"API response payload does not match the generated route: {payload!r}")
        return errors
    if normalized_content_type != "text/html":
        errors.append(f"{project_type} response has unexpected Content-Type {content_type!r}")
    try:
        html = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{project_type} response is not UTF-8 HTML: {exc}")
        return errors
    expected_tokens = {
        "web": ("<h1>MatrixProbe</h1>",),
        # The dashboard's pages need a signed-in user; its sign-in page is what an anonymous request gets.
        # The probe page's components are checked in Chrome after signing in.
        "dashboard": (
            'data-om-page="login"',
            'name="username"',
            'name="password"',
            'name="csrfmiddlewaretoken"',
        ),
    }.get(project_type)
    if expected_tokens is None:
        errors.append(f"HTTP response contract is undefined for project type {project_type!r}")
    else:
        missing = [token for token in expected_tokens if token not in html]
        if missing:
            errors.append(f"{project_type} response is missing generated-route markers: {missing}")
    return errors


def read_http_probe_response(
    opener: urllib.request.OpenerDirector,
    url: str,
    project_type: str,
) -> tuple[int, bytes, str, list[str]]:
    """Read a complete response before publishing its HTTP status as readiness."""
    with opener.open(url, timeout=1) as response:
        body = response.read()
        status = int(response.status)
        content_type = str(response.headers.get("Content-Type", ""))
    errors = http_response_contract_errors(
        project_type,
        status=status,
        body=body,
        content_type=content_type,
    )
    return status, body, content_type, errors


def settle_http_probe_process(
    process: subprocess.Popen[str],
    *,
    timeout: float = 0.25,
) -> str:
    """Wait through the server's post-readiness worker-ACK window without hiding an early exit."""
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return ""
    return f"server exited during the post-readiness settle window with code {returncode}"


def stop_http_probe_process(
    process: subprocess.Popen[str],
    *,
    host: str,
    port: int,
    process_tree: ProcessTreeTracker | None = None,
) -> tuple[str, str, list[str], bool]:
    """Stop the server through its leader, then prove its group and port are gone."""
    cleanup_errors: list[str] = []
    process_group = process.pid
    shutdown_initiated = False
    leader_running = process.poll() is None
    if process_tree is not None:
        if not leader_running:
            cleanup_errors.append(f"server leader exited before gate-initiated shutdown with code {process.returncode}")
        try:
            process_tree.terminate(
                process,
                require_live_leader=leader_running,
                term_timeout=15,
                kill_timeout=5,
            )
        except ProcessTreeError as exc:
            cleanup_errors.append(str(exc))
        else:
            shutdown_initiated = leader_running
    elif leader_running:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        else:
            shutdown_initiated = True
    try:
        stdout, stderr = process.communicate(timeout=1 if process_tree is not None else 15)
    except subprocess.TimeoutExpired:
        cleanup_errors.append("server leader did not stop gracefully after SIGTERM")
        if os.name == "posix":
            try:
                os.killpg(process_group, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:  # pragma: no cover - current release scope is Linux
            process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cleanup_errors.append("server process group required SIGKILL")
            if os.name == "posix":
                try:
                    os.killpg(process_group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:  # pragma: no cover - current release scope is Linux
                process.kill()
            stdout, stderr = process.communicate(timeout=5)

    group_deadline = time.monotonic() + 2
    while process_group_exists(process_group) and time.monotonic() < group_deadline:
        time.sleep(0.05)
    if process_group_exists(process_group):
        cleanup_errors.append(f"owned server process group {process_group} remains after shutdown")
        try:
            os.killpg(process_group, signal.SIGKILL)
        except ProcessLookupError:
            pass
        kill_deadline = time.monotonic() + 2
        while process_group_exists(process_group) and time.monotonic() < kill_deadline:
            time.sleep(0.05)
        if process_group_exists(process_group):
            cleanup_errors.append(f"owned server process group {process_group} survived SIGKILL")
    deadline = time.monotonic() + 2
    while tcp_port_is_open(host, port) and time.monotonic() < deadline:
        time.sleep(0.05)
    if tcp_port_is_open(host, port):
        cleanup_errors.append(f"owned server port {host}:{port} remains open after shutdown")
    return stdout, stderr, cleanup_errors, shutdown_initiated


def http_probe_outcome_errors(
    *,
    status: int | None,
    returncode: int | None,
    stdout: str,
    stderr: str,
    response_errors: Sequence[str],
    shutdown_initiated: bool,
    cleanup_errors: Sequence[str],
) -> list[str]:
    """Turn readiness, lifecycle, and output evidence into fail-closed errors."""
    errors = list(cleanup_errors)
    if status != 200:
        errors.append(f"server never returned HTTP 200 (status={status!r})")
    errors.extend(response_errors)
    if status == 200 and not shutdown_initiated:
        errors.append("server exited after HTTP 200 before the gate initiated shutdown")
    if returncode != 0:
        errors.append(f"server exited with non-zero return code {returncode!r}")
    combined = f"{stdout}\n{stderr}"
    if SERVER_ERROR_PATTERN.search(combined):
        errors.append("server output contains an ERROR, traceback, or unhandled exception")
    return errors


def page_asset_urls(base_url: str, entries: object) -> list[str]:
    """The browser-observed resources that must be build output.

    The page's own fetch/XHR calls to its server outside `/static/` (the topbar's notification list) are data,
    not assets, and are left out. Anything else stays in, so a script, stylesheet or font from anywhere but
    the generated static/dist, or a request to another origin, still fails the check.
    """
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise RuntimeError(f"Dashboard browser did not expose valid resource entries: {entries!r}")
    origin = urllib.parse.urlsplit(base_url)
    urls: list[str] = []
    for entry in entries:
        url = entry.get("url")
        parsed = urllib.parse.urlsplit(str(url))
        own_data_request = (
            entry.get("initiator") in DATA_REQUEST_INITIATORS
            and (parsed.scheme, parsed.netloc) == (origin.scheme, origin.netloc)
            and not parsed.path.startswith("/static/")
        )
        if not own_data_request:
            urls.append(url)
    return urls


def browser_asset_evidence(project: Path, base_url: str, urls: object, *, label: str) -> list[dict[str, str]]:
    """Map every browser-observed bundle URL back to a generated static/dist file."""
    if not isinstance(urls, list) or not urls or any(not isinstance(url, str) for url in urls):
        raise RuntimeError(f"Dashboard browser did not expose any valid {label} URLs: {urls!r}")
    expected_origin = urllib.parse.urlsplit(base_url)
    static_root = (project / "static" / "dist").resolve()
    evidence: list[dict[str, str]] = []
    for url in urls:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme, parsed.netloc) != (expected_origin.scheme, expected_origin.netloc):
            raise RuntimeError(f"Dashboard {label} escaped the generated server origin: {url}")
        prefix = "/static/dist/"
        if not parsed.path.startswith(prefix):
            raise RuntimeError(f"Dashboard {label} did not come from generated static/dist: {url}")
        relative = Path(urllib.parse.unquote(parsed.path.removeprefix(prefix)))
        artifact = (static_root / relative).resolve()
        if not artifact.is_relative_to(static_root) or not artifact.is_file():
            raise RuntimeError(f"Dashboard {label} URL has no generated build artifact: {url} -> {artifact}")
        evidence.append({"path": str(artifact), "sha256": sha256_file(artifact), "url": url})
    return evidence


def run_dashboard_browser_probe(
    project: Path,
    url: str,
    *,
    login_url: str,
    evidence_dir: Path,
    package_provenance: Mapping[str, object],
    admin: bool,
) -> dict[str, object]:
    """Sign in, require the exact-tarball Dashboard to initialize in Chrome, then walk the skeleton's own pages."""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    screenshot = evidence_dir / "matrix-probe.png"
    browser_result = BrowserResult()
    dom_state: dict[str, object] = {}
    account_flows: dict[str, object] = {}
    browser_failure = ""
    base_url = url.removesuffix(urllib.parse.urlsplit(url).path)
    try:
        # English first, whatever the machine's locale: the flows switch to Chinese themselves, and a browser that
        # already asked for Chinese would make that switch prove nothing.
        with ChromePage(browser_result, accept_language="en") as client:
            configure_viewport(client, 1440, 1000, mobile=False)
            navigate(client, f"{base_url}/")
            wait_for_page(client, "location.pathname === '/login'", step="an anonymous visit to / goes to sign-in")
            sign_in(client, login_url)
            navigate(client, url)
            evaluated = client.evaluate(DASHBOARD_BROWSER_CONTRACT, timeout=25.0)
            if not isinstance(evaluated, dict):
                raise RuntimeError(f"Dashboard browser contract returned malformed state: {evaluated!r}")
            dom_state = dict(evaluated)
            client.pump(0.5)
            save_screenshot(client, str(screenshot), capture_beyond_viewport=False)
            account_flows = run_dashboard_account_flows(client, base_url, admin=admin)
    except (OSError, RuntimeError) as exc:
        browser_failure = str(exc)

    contract_failures: list[str] = []
    fonts: list[dict[str, str]] = []
    resources: list[dict[str, str]] = []
    scripts: list[dict[str, str]] = []
    styles: list[dict[str, str]] = []
    if dom_state:
        if dom_state.get("ready") != "true":
            contract_failures.append("html[data-om-ready=true] was not reached")
        if dom_state.get("heading") != "MatrixProbe":
            contract_failures.append(f"expected MatrixProbe heading, found {dom_state.get('heading')!r}")
        back_to_top = dom_state.get("backToTop")
        if not isinstance(back_to_top, dict) or not all(back_to_top.get(field) is True for field in ("exists", "visible", "clickedToTop")):
            contract_failures.append(f"shared #back-to-top visibility/click contract failed: {back_to_top!r}")
        if dom_state.get("dmSansLoaded") is not True or "DM Sans" not in str(dom_state.get("bodyFontFamily", "")):
            contract_failures.append(
                f"DM Sans did not load as the Dashboard body font: "
                f"loaded={dom_state.get('dmSansLoaded')!r}, family={dom_state.get('bodyFontFamily')!r}"
            )
        weights = dom_state.get("dmSansWeightsLoaded")
        if not isinstance(weights, dict) or weights.get("300") is not True or weights.get("700") is not True:
            contract_failures.append(f"DM Sans 300/700 document.fonts.load contract failed: {weights!r}")
        components = dom_state.get("components")
        expected_component_state = {
            "modal": ("mounted", "opened", "closed"),
            "select": ("mounted", "choicesMounted", "changed"),
            "sidebar": ("exists", "mounted", "active"),
            "table": ("mounted", "paginationShell", "firstPage", "secondPage"),
            "topbar": ("exists", "themeToggled", "shadowed"),
        }
        if not isinstance(components, dict):
            contract_failures.append(f"Dashboard browser component state is missing: {components!r}")
        else:
            for component_name, fields in expected_component_state.items():
                state = components.get(component_name)
                if not isinstance(state, dict) or any(state.get(field) is not True for field in fields):
                    contract_failures.append(f"Dashboard {component_name} interaction contract failed: {state!r}")
            table_state = components.get("table")
            if not isinstance(table_state, dict) or table_state.get("pageCount") != 2 or not table_state.get("summary"):
                contract_failures.append(f"Dashboard Table pagination DOM contract failed: {table_state!r}")
        try:
            scripts = browser_asset_evidence(project, url, dom_state.get("scriptUrls"), label="JavaScript")
            styles = browser_asset_evidence(project, url, dom_state.get("styleUrls"), label="CSS")
            resources = browser_asset_evidence(project, url, page_asset_urls(url, dom_state.get("resourceEntries")), label="resource")
            fonts = [item for item in resources if "dm-sans-latin-" in Path(item["path"]).name]
            # 这条断言要证的是"生成出来的 Dashboard 在真实浏览器里确实把自己的网页字体取下来了",
            # 也就是 CSS → @font-face → 网络这条链路经过脚手架和打包之后还活着。
            #
            # 不能按字重写死:浏览器只会去取**真的有文字用到**的那个字重。框架自己的标记只用了
            # `font-medium`(500),脚手架模板一个字重类都没有,所以 300 和 700 永远不会被取——
            # 原先写死这两个数的断言,要求的是任何标记都产生不出来的东西,和 `.bg-red-600` 是同一种过期。
            # 400 是 body 默认字重,只要页面渲染出文字就必然产生,所以它不会随标记变化而失效。
            #
            # 「包里有没有带齐五个字重」是另一回事,由 verify-oldman-web-package.py 对构建产物断言,
            # 那条是资源是否存在,不是浏览器有没有取。
            fetched_weights = {name.split("-")[3] for name in (Path(item["path"]).name for item in fonts) if name.startswith("dm-sans-latin-")}
            if not fetched_weights:
                contract_failures.append("Dashboard did not fetch any DM Sans font resource")
            elif "400" not in fetched_weights:
                contract_failures.append(f"Dashboard did not fetch its DM Sans latin 400 font resource; fetched {sorted(fetched_weights)}")
        except RuntimeError as exc:
            contract_failures.append(str(exc))
    payload: dict[str, object] = {
        "accountFlows": account_flows,
        "browserFailure": browser_failure,
        "consoleErrors": browser_result.console_errors,
        "contractFailures": contract_failures,
        "dom": dom_state,
        "fonts": fonts,
        "javascript": scripts,
        "npmPackage": dict(package_provenance),
        "pageErrors": browser_result.page_errors,
        "resourceErrors": browser_result.bad_responses,
        "resources": resources,
        "screenshot": str(screenshot) if screenshot.is_file() else None,
        "screenshotSha256": sha256_file(screenshot) if screenshot.is_file() else None,
        "stylesheets": styles,
        "url": url,
    }
    write_json(evidence_dir / "result.json", payload)
    if browser_failure or contract_failures or not browser_result.ok:
        raise RuntimeError("Generated Dashboard failed its real-Chrome contract:\n" + json.dumps(payload, indent=2))
    return payload


def sign_in(client: CDPClient, login_url: str, *, password: str = MATRIX_ADMIN_PASSWORD) -> None:
    """Sign in through the generated sign-in page with the gate's account; fail when the page does not let it in."""
    navigate(client, login_url)
    client.load_seen = False
    client.evaluate(
        "(() => { const form = document.querySelector('form');"
        f" form.querySelector('[name=username]').value = {json.dumps(MATRIX_ADMIN_USERNAME)};"
        f" form.querySelector('[name=password]').value = {json.dumps(password)};"
        " form.requestSubmit(); return true; })()"
    )
    client.wait_for_load(timeout=15.0)
    path = client.evaluate("location.pathname", timeout=5.0)
    if path == urllib.parse.urlsplit(login_url).path:
        raise RuntimeError(f"Signing in to the generated Dashboard as {MATRIX_ADMIN_USERNAME} failed; still at {path}")


# --- The generated skeletons' own pages and endpoints -------------------------------------------------


def signs_users_in(project_type: str, admin: bool) -> bool:
    """A dashboard signs its users in; a web project does when it includes the Admin (sessions, Redis, an account)."""
    return project_type == "dashboard" or admin


def api_credentials(project: Path, service_name: str) -> tuple[str, str]:
    """The API key and the HTTP Basic password `startproject` generated into the service's settings."""
    data = YAML(typ="safe", pure=True).load((project / "data" / f"{service_name}_settings.yaml").read_text(encoding="utf-8"))
    auth = data["web"]["auth"]
    return str(auth["api_keys"]["example"]["secret"]), str(auth["http_basic"]["accounts"]["ops"])


# fetch(path, headers) -> (status, body, response headers); an HTTP error status is an answer, not an exception.
SkeletonFetch = Callable[[str, Mapping[str, str]], tuple[int, bytes, Mapping[str, str]]]


def http_fetcher(opener: urllib.request.OpenerDirector, base_url: str) -> SkeletonFetch:
    """GET paths of the running service through the gate's proxy-free opener."""

    def fetch(path: str, headers: Mapping[str, str]) -> tuple[int, bytes, Mapping[str, str]]:
        request = urllib.request.Request(f"{base_url}{path}", headers=dict(headers))
        try:
            with opener.open(request, timeout=5) as response:
                return int(response.status), response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    return fetch


def json_answer(fetch: SkeletonFetch, path: str, headers: Mapping[str, str], *, status: int, payload: object) -> list[str]:
    """One request that must answer `status` with exactly `payload`."""
    answered, body, _headers = fetch(path, headers)
    if answered != status:
        return [f"GET {path} answered {answered}, expected {status}"]
    try:
        received = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [f"GET {path} did not answer JSON: {body[:200]!r}"]
    return [] if received == payload else [f"GET {path} answered {received!r}, expected {payload!r}"]


def skeleton_http_errors(
    project_type: str,
    *,
    fetch: SkeletonFetch,
    admin: bool,
    project_name: str,
    service_name: str,
    framework_version: str,
    api_credentials: tuple[str, str] | None,
) -> list[str]:
    """What the generated skeleton itself serves: the API's three endpoints, the web welcome page and its Admin."""
    errors: list[str] = []
    if project_type == "api":
        if api_credentials is None:
            return ["the API skeleton's credentials were not read from its settings"]
        key, password = api_credentials
        basic = "Basic " + base64.b64encode(f"ops:{password}".encode()).decode("ascii")
        errors += json_answer(fetch, "/", {}, status=200, payload={"service": service_name, "framework": framework_version, "status": "ok"})
        errors += json_answer(fetch, "/api/caller", {"X-API-Key": key}, status=200, payload={"method": "api_key", "caller": "example"})
        errors += json_answer(fetch, "/api/ops", {"Authorization": basic}, status=200, payload={"method": "http_basic", "caller": "ops"})
        for path, headers, expected in (
            ("/api/caller", {}, 401),
            ("/api/caller", {"X-API-Key": "not-the-key"}, 401),
            # Signed in, but not by the one method this endpoint takes.
            ("/api/caller", {"Authorization": basic}, 403),
            ("/api/ops", {}, 401),
        ):
            answered, _body, response_headers = fetch(path, headers)
            if answered != expected:
                errors.append(f"GET {path} with {sorted(headers)} answered {answered}, expected {expected}")
            elif path == "/api/ops" and not str(response_headers.get("WWW-Authenticate", "")).startswith("Basic "):
                errors.append("GET /api/ops without credentials has no Basic challenge")
    elif project_type == "web":
        status, body, _headers = fetch("/", {})
        page = body.decode("utf-8", errors="replace")
        if status != 200:
            errors.append(f"the welcome page answered {status}")
        for marker in ('<html lang="en">', f"<h1>{project_name}</h1>"):
            if marker not in page:
                errors.append(f"the welcome page is missing {marker!r}")
        if admin != ('href="/admin"' in page):
            errors.append(f"the welcome page's Admin link is {'missing' if admin else 'present without the Admin'}")
        if admin:
            status, body, _headers = fetch("/admin/login", {})
            if status != 200 or b'name="password"' not in body:
                errors.append(f"the Admin sign-in page answered {status} without a password field")
    return errors


# post(body, headers) -> (status, decoded JSON answer, or the raw start of a body that is not JSON).
McpPost = Callable[[Mapping[str, object], Mapping[str, str]], tuple[int, object]]


def mcp_poster(opener: urllib.request.OpenerDirector, url: str) -> McpPost:
    """POST JSON-RPC to the running service's MCP endpoint through the gate's proxy-free opener."""

    def post(body: Mapping[str, object], headers: Mapping[str, str]) -> tuple[int, object]:
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers},
            method="POST",
        )
        try:
            with opener.open(request, timeout=5) as response:
                status, raw = int(response.status), response.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        try:
            return status, json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return status, raw[:200]

    return post


def mcp_http_errors(*, post: McpPost, key: str) -> list[str]:
    """The generated MCP App, called with the generated API key in both protocol eras, as a client would.

    The key is a caller, not a user, so it must be offered only the tool that needs no permission.
    """
    errors: list[str] = []
    status, answer = post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {})
    if status != 401:
        errors.append(f"MCP without credentials answered {status} {answer!r}, expected 401")

    def result(label: str, method: str, params: Mapping[str, object], headers: Mapping[str, str]) -> dict[str, object]:
        status, answer = post({"jsonrpc": "2.0", "id": 1, "method": method, "params": dict(params)}, {"X-API-Key": key, **headers})
        found = answer.get("result") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(found, dict):
            errors.append(f"MCP {label} answered {status} {answer!r}, expected 200 with a result")
            return {}
        return found

    status_tool = f"{MCP_APP}_status"
    expected = {"app": MCP_APP, "status": "ok"}
    client = {"name": "oldman-scaffold-matrix", "version": "1"}
    initialized = result("initialize", "initialize", {"protocolVersion": MCP_HANDSHAKE_VERSION, "capabilities": {}, "clientInfo": client}, {})
    if initialized and initialized.get("protocolVersion") != MCP_HANDSHAKE_VERSION:
        errors.append(f"MCP initialize agreed on {initialized.get('protocolVersion')!r}, expected {MCP_HANDSHAKE_VERSION}")
    handshake = {"MCP-Protocol-Version": MCP_HANDSHAKE_VERSION}
    listed = result(f"tools/list ({MCP_HANDSHAKE_VERSION})", "tools/list", {}, handshake)
    if listed:
        tools = listed.get("tools")
        names = [tool.get("name") for tool in tools if isinstance(tool, dict)] if isinstance(tools, list) else tools
        if names != [status_tool]:
            errors.append(f"MCP tools/list offered the API key {names!r}, expected only {status_tool!r}")
    meta = {"io.modelcontextprotocol/protocolVersion": MCP_MODERN_VERSION, "io.modelcontextprotocol/clientCapabilities": {}}
    modern = {"MCP-Protocol-Version": MCP_MODERN_VERSION, "Mcp-Method": "tools/call", "Mcp-Name": status_tool}
    for version, headers, extra in ((MCP_HANDSHAKE_VERSION, handshake, {}), (MCP_MODERN_VERSION, modern, {"_meta": meta})):
        called = result(f"tools/call ({version})", "tools/call", {"name": status_tool, "arguments": {}, **extra}, headers)
        if called and (called.get("isError") or called.get("structuredContent") != expected):
            errors.append(f"MCP tools/call ({version}) answered {called!r}, expected the structured result {expected!r}")
    return errors


# A response's feedback is a toast at the top right (oldman-web Feedback.toast), toned by its icon. Matched by
# tone, not text: the text follows the page's language.
SUCCESS_TOAST_SHOWN = "document.querySelector('.toastify.om-toast.om-toast-success')"

USER_LIST_ROW = r"""
(async () => {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const username = __USERNAME__;
  const form = document.querySelector("form[data-om-table-target='#users-table']");
  const table = document.querySelector("#users-table");
  if (!form || !table) return { error: "no user filter or table" };
  form.querySelector("[name='q']").value = username;
  for (const name of ["is_active", "is_superuser", "is_staff"]) {
    const field = form.querySelector(`[name='${name}']`);
    if (field) field.value = "";
  }
  form.requestSubmit();
  await sleep(300);
  for (let index = 0; index < 80 && table.dataset.omStatus !== "success"; index += 1) await sleep(100);
  const row = Array.from(table.querySelectorAll("[data-om-table-row]")).find((item) => item.textContent.includes(username));
  return { row: row ? row.innerText.replace(/\s+/g, " ").trim() : null };
})()
"""

USER_ROW_ACTION = r"""
(async () => {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const username = __USERNAME__;
  const modalId = __MODAL__;
  const row = Array.from(document.querySelectorAll("#users-table [data-om-table-row]")).find((item) => item.textContent.includes(username));
  if (!row) return { error: "row not found" };
  row.querySelector("[data-om-dropdown-toggle]")?.click();
  await sleep(150);
  const action = row.querySelector(`[data-om-modal-target='${modalId}'][data-om-modal-url]`);
  if (!action) return { error: `no ${modalId} action in the row` };
  action.click();
  for (let index = 0; index < 60 && !document.querySelector(`${modalId}.is-open form[data-om-form]`); index += 1) await sleep(100);
  const form = document.querySelector(`${modalId}.is-open form[data-om-form]`);
  if (!form) return { error: `${modalId} did not open with a form` };
  const submitted = new URL(form.getAttribute("action") || "", location.href).pathname;
  form.requestSubmit();
  for (let index = 0; index < 60 && document.querySelector(`${modalId}.is-open`); index += 1) await sleep(100);
  if (document.querySelector(`${modalId}.is-open`)) return { error: `${modalId} did not close after submitting` };
  return { action: submitted };
})()
"""

FILL_FORM = r"""
(() => {
  const form = document.querySelector(__SELECTOR__);
  if (!form) return false;
  for (const [name, value] of Object.entries(__VALUES__)) {
    const field = form.querySelector(`[name='${name}']`);
    if (!field) return `no ${name} field`;
    if (field.type === "checkbox") field.checked = Boolean(value); else field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }
  form.requestSubmit();
  return true;
})()
"""


def wait_for_page(client: CDPClient, condition: str, *, step: str, timeout: float = 15.0) -> None:
    """Poll a JavaScript condition until it holds, across navigations; fail the step when it never does."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if client.evaluate(f"Boolean({condition})", timeout=5.0) is True:
                return
        except RuntimeError:
            pass  # the page is navigating
        client.pump(0.1)
    raise RuntimeError(f"{step}: {condition} never held")


def submit_form(client: CDPClient, selector: str, values: Mapping[str, object], *, step: str) -> None:
    """Fill a mounted framework form and submit it through its component (JSON), not the browser's native post."""
    mounted = f"{selector}[data-om-component-state='mounted']"
    wait_for_page(client, f"document.querySelector({json.dumps(mounted)})", step=step)
    filled = client.evaluate(FILL_FORM.replace("__SELECTOR__", json.dumps(mounted)).replace("__VALUES__", json.dumps(dict(values))))
    if filled is not True:
        raise RuntimeError(f"{step}: {filled!r}")


def user_list_row(client: CDPClient, username: str) -> str | None:
    result = client.evaluate(USER_LIST_ROW.replace("__USERNAME__", json.dumps(username)), timeout=15.0)
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError(f"filtering the user list failed: {result!r}")
    row = result.get("row")
    return row if isinstance(row, str) else None


def user_row_action(client: CDPClient, username: str, modal_id: str) -> str:
    script = USER_ROW_ACTION.replace("__USERNAME__", json.dumps(username)).replace("__MODAL__", json.dumps(modal_id))
    result = client.evaluate(script, timeout=15.0)
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError(f"{modal_id} on {username}: {result!r}")
    return str(result["action"])


def manage_a_user(client: CDPClient, base_url: str) -> dict[str, object]:
    """Create, edit, disable, enable and delete one account through the generated user-management pages."""
    username = f"matrix_flow_{int(time.time())}"
    password = "Matrix-Flow-User-2026!"
    navigate(client, f"{base_url}/users/new")
    submit_form(
        client,
        "form[data-om-form][action='/users/new']",
        {
            "username": username,
            "email": f"{username}@example.test",
            "display_name": "Matrix Flow User",
            "password": password,
            "confirm_password": password,
            "is_active": True,
        },
        step="new user form",
    )
    wait_for_page(client, SUCCESS_TOAST_SHOWN, step="created toast")
    wait_for_page(client, "/^\\/users\\/\\d+\\/edit$/.test(location.pathname)", step="the new user's edit page", timeout=20.0)
    edit_path = str(client.evaluate("location.pathname"))
    submit_form(client, f"form[data-om-form][action='{edit_path}']", {"display_name": "Matrix Flow User Edited"}, step="edit form")
    wait_for_page(client, SUCCESS_TOAST_SHOWN, step="saved toast")
    navigate(client, f"{base_url}/users")
    wait_for_page(client, "document.querySelector('#users-table')?.dataset.omStatus === 'success'", step="user list")
    edited = user_list_row(client, username)
    if edited is None or "Matrix Flow User Edited" not in edited:
        raise RuntimeError(f"the edited user is not listed under its new name: {edited!r}")
    user_row_action(client, username, "#user-status-modal")
    disabled = user_list_row(client, username)
    user_row_action(client, username, "#user-status-modal")
    enabled = user_list_row(client, username)
    if disabled is None or disabled == enabled or enabled != edited:
        raise RuntimeError(f"disabling then enabling did not show in the list: {disabled!r} then {enabled!r}")
    deleted = user_row_action(client, username, "#user-delete-modal")
    if user_list_row(client, username) is not None:
        raise RuntimeError("the deleted user is still listed")
    return {"created": edit_path, "edited": edited, "disabled": disabled, "enabled": enabled, "deleted": deleted}


def admin_entry(client: CDPClient, base_url: str, *, admin: bool) -> dict[str, object]:
    """With the Admin, a staff user's menu links to it and it opens in the same session; without, there is no entry."""
    navigate(client, f"{base_url}/")
    wait_for_page(client, "document.querySelector('#navbar-nav')", step="menu")
    # Found by where it goes (the Admin's default prefix), not by its label, which follows the page's language.
    href = client.evaluate("document.querySelector('#navbar-nav a[href=\"/admin\"]')?.getAttribute('href') ?? null")
    if not admin:
        if href is not None:
            raise RuntimeError(f"the menu links to an Admin that was not included: {href!r}")
        return {"entry": None}
    if not isinstance(href, str):
        raise RuntimeError("the menu has no Admin entry for a staff user")
    navigate(client, urllib.parse.urljoin(f"{base_url}/", href))
    wait_for_page(client, f"location.pathname === {json.dumps(href)}", step="the Admin opens without signing in again")
    return {"entry": href, "title": client.evaluate("document.title")}


def switch_to_simplified_chinese(client: CDPClient, base_url: str) -> dict[str, object]:
    """The topbar's switcher (two languages configured) reloads the page in Chinese, framework text included."""
    navigate(client, f"{base_url}/users")
    wait_for_page(client, "document.querySelector('[data-om-language-current]')", step="language switcher")
    client.evaluate("document.querySelector('[data-om-language-current]').click(); true")
    wait_for_page(client, "document.querySelector('[data-lang=\"zh-Hans\"]')?.offsetParent !== null", step="language menu")
    client.evaluate("document.querySelector('[data-lang=\"zh-Hans\"]').click(); true")
    wait_for_page(client, "document.documentElement.lang === 'zh-Hans'", step="the page in Simplified Chinese")
    # "Users" is the framework's text (users/index.html), translated by the framework's own catalog.
    wait_for_page(client, "document.querySelector('h1')?.textContent.trim() === '用户'", step="framework text in Chinese")
    return {"lang": client.evaluate("document.documentElement.lang"), "heading": client.evaluate("document.querySelector('h1').textContent.trim()")}


def change_own_password(client: CDPClient, base_url: str, *, current: str, new: str) -> dict[str, object]:
    navigate(client, f"{base_url}/user-session")
    button = "[data-om-modal-target='#user-session-password-modal']"
    wait_for_page(client, f"document.querySelector({json.dumps(button)})", step="own password button")
    client.evaluate(f"document.querySelector({json.dumps(button)}).click(); true")
    submit_form(
        client,
        "#user-session-password-modal.is-open form[data-om-form]",
        {"current_password": current, "password": new, "confirm_password": new},
        step="own password form",
    )
    wait_for_page(client, "!document.querySelector('#user-session-password-modal.is-open')", step="own password saved")
    return {"changed": True}


def sign_out(client: CDPClient, base_url: str) -> dict[str, object]:
    navigate(client, f"{base_url}/logout")
    wait_for_page(client, "location.pathname === '/login'", step="signed out")
    navigate(client, f"{base_url}/")
    wait_for_page(client, "location.pathname === '/login'", step="home asks to sign in again")
    return {"signedOut": True}


def run_dashboard_account_flows(client: CDPClient, base_url: str, *, admin: bool) -> dict[str, object]:
    """The skeleton's own pages, signed in as the gate's account: home, users, the Admin, language, password, sign-out."""
    flows: dict[str, object] = {}
    navigate(client, f"{base_url}/")
    wait_for_page(client, f"document.querySelector('h1')?.textContent.includes({json.dumps(MATRIX_ADMIN_USERNAME)})", step="home page")
    flows["home"] = client.evaluate("document.querySelector('h1').textContent.trim()")
    flows["users"] = manage_a_user(client, base_url)
    flows["admin"] = admin_entry(client, base_url, admin=admin)
    flows["language"] = switch_to_simplified_chinese(client, base_url)
    flows["password"] = change_own_password(client, base_url, current=MATRIX_ADMIN_PASSWORD, new=MATRIX_ADMIN_NEW_PASSWORD)
    flows["signOut"] = sign_out(client, base_url)
    login_url = f"{base_url}/login"
    try:
        sign_in(client, login_url)
    except RuntimeError:
        flows["oldPasswordRefused"] = True
    else:
        raise RuntimeError("the password from before the change still signs in")
    sign_in(client, login_url, password=MATRIX_ADMIN_NEW_PASSWORD)
    flows["newPasswordSignsIn"] = True
    return flows


def run_http_probe(
    project: Path,
    *,
    project_type: str,
    service_name: str,
    launcher: Path,
    environment: Mapping[str, str],
    log_path: Path,
    admin: bool,
    framework_version: str,
    browser_evidence_dir: Path | None = None,
    browser_package_provenance: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Start the generated Web service on a dynamic port and require a real HTTP 200 response."""
    port = reserve_tcp_port()
    url = f"http://127.0.0.1:{port}{HTTP_PROBE_PATHS[project_type]}"
    update_service_settings(
        project / "data" / f"{service_name}_settings.yaml",
        listen_port=port,
    )
    command = (str(launcher), service_name, "start")
    status: int | None = None
    body = b""
    content_type = ""
    error = ""
    response_errors: list[str] = []
    browser: dict[str, object] | None = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 30
    with tracked_popen(
        command,
        cwd=project,
        env=dict(environment),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as (process, process_tree):
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    error = f"server exited before readiness with code {process.returncode}"
                    break
                try:
                    candidate_status, candidate_body, candidate_content_type, candidate_errors = read_http_probe_response(
                        opener,
                        url,
                        project_type,
                    )
                    status = candidate_status
                    body = candidate_body
                    content_type = candidate_content_type
                    response_errors = candidate_errors
                    if not response_errors:
                        error = ""
                        break
                    error = "; ".join(response_errors)
                except (OSError, http.client.HTTPException, urllib.error.URLError) as exc:
                    status = None
                    body = b""
                    content_type = ""
                    error = str(exc)
                    response_errors = [f"HTTP response read failed: {type(exc).__name__}: {exc}"]
                time.sleep(0.1)
            response_ready = status == 200 and not response_errors
            if response_ready:
                settle_error = settle_http_probe_process(process, timeout=1.0)
                if settle_error:
                    error = settle_error
                    response_errors.append(settle_error)
                    response_ready = False
            if response_ready:
                try:
                    stable_status, _stable_body, stable_content_type, stable_errors = read_http_probe_response(
                        opener,
                        url,
                        project_type,
                    )
                except (OSError, http.client.HTTPException, urllib.error.URLError) as exc:
                    stable_errors = [f"stable HTTP response read failed: {type(exc).__name__}: {exc}"]
                else:
                    if (stable_status, stable_content_type) != (status, content_type):
                        stable_errors.append("stable HTTP status or content type differs from the readiness response")
                if stable_errors:
                    response_errors.extend(stable_errors)
                    error = "; ".join(stable_errors)
                    response_ready = False
            credentials: tuple[str, str] | None = None
            if response_ready:
                credentials = api_credentials(project, service_name) if project_type == "api" else None
                skeleton_errors = skeleton_http_errors(
                    project_type,
                    fetch=http_fetcher(opener, f"http://127.0.0.1:{port}"),
                    admin=admin,
                    project_name=project.name,
                    service_name=service_name,
                    framework_version=framework_version,
                    api_credentials=credentials,
                )
                if skeleton_errors:
                    response_errors.extend(skeleton_errors)
                    error = "; ".join(skeleton_errors)
                    response_ready = False
            if response_ready and offers_mcp(project_type):
                if credentials is None:
                    mcp_errors = [f"the MCP check needs the API key of an API project, not a {project_type} one"]
                else:
                    mcp_errors = mcp_http_errors(post=mcp_poster(opener, f"http://127.0.0.1:{port}{MCP_PATH}"), key=credentials[0])
                if mcp_errors:
                    response_errors.extend(mcp_errors)
                    error = "; ".join(mcp_errors)
                    response_ready = False
            if response_ready and project_type == "dashboard":
                if browser_evidence_dir is None or browser_package_provenance is None:
                    raise RuntimeError("Dashboard HTTP probe requires explicit browser and npm-package evidence")
                browser = run_dashboard_browser_probe(
                    project,
                    f"http://127.0.0.1:{port}/matrix_probe",
                    login_url=url,
                    evidence_dir=browser_evidence_dir,
                    package_provenance=browser_package_provenance,
                    admin=admin,
                )
        finally:
            stdout, stderr, cleanup_errors, shutdown_initiated = stop_http_probe_process(
                process,
                host="127.0.0.1",
                port=port,
                process_tree=process_tree,
            )
    outcome_errors = http_probe_outcome_errors(
        status=status,
        returncode=process.returncode,
        stdout=stdout,
        stderr=stderr,
        response_errors=response_errors,
        shutdown_initiated=shutdown_initiated,
        cleanup_errors=cleanup_errors,
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"cwd={project.resolve()}\ncommand={' '.join(command)}\nurl={url}\nstatus={status}\n"
        f"contentType={content_type}\nbodySha256={hashlib.sha256(body).hexdigest() if body else ''}\n"
        f"returncode={process.returncode}\nerror={error}\nshutdownInitiated={shutdown_initiated}\n"
        f"responseErrors={json.dumps(response_errors)}\n"
        f"cleanupErrors={json.dumps(cleanup_errors)}\n{stdout}\n{stderr}\n",
        encoding="utf-8",
    )
    if outcome_errors:
        raise RuntimeError(
            f"{project_type} generated service failed its HTTP/process lifecycle gate at {url}: {'; '.join(outcome_errors)}\n{stderr[-4000:]}"
        )
    result: dict[str, object] = {
        "bodySha256": hashlib.sha256(body).hexdigest(),
        "contentType": content_type,
        "port": port,
        "status": status,
        "url": url,
    }
    if browser is not None:
        result["browser"] = browser
    return result


def wait_for_service_loop(process: subprocess.Popen[str], process_tree: ProcessTreeTracker, log_path: Path, *, timeout: float) -> str:
    """Wait until the service's output shows its example loop running; return why not, or "" once it does."""
    deadline = time.monotonic() + timeout
    while SERVICE_LOOP_MARKER not in log_path.read_text(encoding="utf-8"):
        process_tree.remember()
        if process.poll() is not None:
            return f"service exited before its example loop ran, with code {process.returncode}"
        if time.monotonic() >= deadline:
            return f"service did not log {SERVICE_LOOP_MARKER!r} within {timeout:g} seconds"
        time.sleep(0.1)
    return ""


def run_service_probe(
    project: Path,
    *,
    service_name: str,
    launcher: Path,
    environment: Mapping[str, str],
    log_path: Path,
) -> dict[str, object]:
    """Start the generated background service, wait for its example loop, stop it the way its README says, require a clean exit."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    stop_output = ""
    with (
        log_path.open("w", encoding="utf-8") as output,
        tracked_popen(
            (str(launcher), service_name, "start"),
            cwd=project,
            env=dict(environment),
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        ) as (process, process_tree),
    ):
        try:
            not_running = wait_for_service_loop(process, process_tree, log_path, timeout=30)
            if not_running:
                errors.append(not_running)
            else:
                stop = subprocess.run(
                    (str(launcher), service_name, "stop"),
                    cwd=project,
                    env=dict(environment),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                stop_output = stop.stdout + stop.stderr
                if stop.returncode != 0:
                    errors.append(f"`{service_name} stop` exited with code {stop.returncode}")
                survivors = process_tree.wait_for_exit(process, 30)
                if survivors:
                    errors.append(f"service processes outlived `{service_name} stop`: {survivors}")
                elif process.returncode != 0:
                    errors.append(f"service exited with code {process.returncode} after `{service_name} stop`")
        finally:
            if process.poll() is None or process_tree.live():
                try:
                    process_tree.terminate(process, require_live_leader=False, term_timeout=15, kill_timeout=5)
                except ProcessTreeError as exc:
                    errors.append(str(exc))
    service_output = log_path.read_text(encoding="utf-8")
    if SERVER_ERROR_PATTERN.search(f"{service_output}\n{stop_output}"):
        errors.append("service output contains an ERROR, traceback, or unhandled exception")
    with log_path.open("a", encoding="utf-8") as output:
        output.write(f"\n--- {service_name} stop ---\n{stop_output}")
    if errors:
        raise RuntimeError(f"Generated service failed its start/stop gate: {'; '.join(errors)}\n{service_output[-4000:]}")
    return {"returncode": process.returncode, "stoppedBy": f"{service_name} stop"}


def wheel_identity(path: Path) -> dict[str, str]:
    try:
        with zipfile.ZipFile(path) as archive:
            metadata_names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
            if len(metadata_names) != 1:
                raise RuntimeError(f"Expected one wheel METADATA file in {path}, found {len(metadata_names)}")
            metadata = Parser().parsestr(archive.read(metadata_names[0]).decode("utf-8"))
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        raise RuntimeError(f"Cannot read Oldman wheel metadata from {path}: {exc}") from exc
    name = metadata.get("Name")
    version = metadata.get("Version")
    if not isinstance(name, str) or name.lower().replace("_", "-") != "oldman":
        raise RuntimeError(f"Selected wheel is not the Oldman distribution: {name!r}")
    if not isinstance(version, str) or not version:
        raise RuntimeError("Selected Oldman wheel has no distribution version")
    return {"name": name, "version": version}


def npm_tarball_identity(path: Path) -> dict[str, str]:
    try:
        with tarfile.open(path, "r:gz") as archive:
            member = archive.extractfile("package/package.json")
            if member is None:
                raise RuntimeError(f"npm tarball has no package/package.json: {path}")
            metadata = json.loads(member.read().decode("utf-8"))
    except (KeyError, OSError, UnicodeDecodeError, json.JSONDecodeError, tarfile.TarError) as exc:
        raise RuntimeError(f"Cannot read oldman-web metadata from {path}: {exc}") from exc
    name = metadata.get("name")
    version = metadata.get("version")
    if name != "oldman-web":
        raise RuntimeError(f"Selected npm tarball is not oldman-web: {name!r}")
    if not isinstance(version, str) or not version:
        raise RuntimeError("Selected oldman-web tarball has no version")
    return {"name": name, "version": version}


def require_matching_artifact_versions(wheel_version: str, npm_version: str) -> None:
    """Match npm's source SemVer to the normalized Python distribution version."""
    try:
        expected_wheel_version = python_distribution_version(npm_version)
    except RuntimeError as exc:
        raise RuntimeError(f"oldman-web artifact has no Python/npm-compatible release version: {npm_version}") from exc
    if wheel_version != expected_wheel_version:
        raise RuntimeError(f"Artifact version mismatch: Oldman {wheel_version} != oldman-web {npm_version}")


def validate_generated_project(project: Path, project_type: str, database: str, *, admin: bool, framework_version: str) -> dict[str, object]:
    """Validate generated metadata and database configuration without importing repository code."""
    pyproject = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = pyproject.get("project", {}).get("dependencies", [])
    if not isinstance(dependencies, list) or f"oldman>={framework_version}" not in dependencies:
        raise RuntimeError(f"{project.name} does not depend on the installed Oldman release")
    if pyproject.get("tool", {}).get("uv", {}).get("package") is not False:
        raise RuntimeError(f"{project.name} must declare [tool.uv] package = false")

    driver = DB_DRIVERS[database]
    dependency_names = {item.split(">=", 1)[0] for item in dependencies if isinstance(item, str)}
    if driver is not None and driver not in dependency_names:
        raise RuntimeError(f"{project.name} is missing the {driver} dependency for database={database}")
    for unrelated_driver in {"aiomysql", "asyncpg"} - ({driver} if driver is not None else set()):
        if unrelated_driver in dependency_names:
            raise RuntimeError(f"{project.name} unexpectedly depends on {unrelated_driver} for database={database}")

    readme = (project / "README.md").read_text(encoding="utf-8")
    documented_commands = ("uv sync", "uv run") if project_type == "cli" else ("uv sync", "./run.sh")
    for command in documented_commands:
        if command not in readme:
            raise RuntimeError(f"{project.name} README does not document {command!r}")

    schema_path = project / "config" / "schemas.py"
    if project_type == "cli":
        if schema_path.exists():
            raise RuntimeError(f"{project.name} CLI unexpectedly contains framework settings")
        service_name = ""
    else:
        run_script = project / "run.sh"
        if not run_script.is_file() or run_script.is_symlink():
            raise RuntimeError(f"{project.name} is missing its run.sh launcher")
        if not run_script.stat().st_mode & stat.S_IXUSR:
            raise RuntimeError(f"{project.name} run.sh is not executable")
        if (project / "main.py").exists():
            raise RuntimeError(f"{project.name} still contains the obsolete main.py launcher")
        if not schema_path.is_file():
            raise RuntimeError(f"{project.name} is missing config/schemas.py")
        schema = schema_path.read_text(encoding="utf-8")
        if "class Settings(DefaultSettings):" not in schema:
            raise RuntimeError(f"{project.name} does not define the single project Settings type")
        if DB_URLS[database] and DB_URLS[database] in schema:
            raise RuntimeError(f"{project.name} embeds a service database value in config/schemas.py")

        service_name = PROJECT_SERVICE_NAMES[project_type]
        config_file = project / "data" / f"{service_name}_settings.yaml"
        yaml = YAML(typ="safe", pure=True)
        settings_data = yaml.load(config_file.read_text(encoding="utf-8"))
        if not isinstance(settings_data, Mapping):
            raise RuntimeError(f"{project.name} generated invalid service settings")
        apps = settings_data.get("apps")
        # Users come with their roles; the Admin, when included, sits before the project's own accounts and
        # home page. A dashboard also has notifications; a web project without the Admin only its welcome page.
        user_apps = ["oldman.auth", "oldman.apps.roles"]
        admin_apps = ["oldman.apps.admin"] if admin else []
        expected_apps = {
            "dashboard": [*user_apps, "oldman.web.messages.notifications", *admin_apps, "apps.accounts", "apps.home"],
            "web": [*user_apps, *admin_apps, "apps.accounts", "apps.home"] if admin else ["apps.home"],
            "api": ["apps.home"],
        }.get(project_type, [])
        if apps != expected_apps:
            raise RuntimeError(f"{project.name} generated unexpected settings.apps: {apps!r}")
        database_config = settings_data.get("database")
        if not isinstance(database_config, Mapping) or database_config.get("url") != (DB_URLS[database] or None):
            raise RuntimeError(f"{project.name} generated an unexpected database.url")
    return {
        "admin": admin,
        "database": database,
        "dependencies": dependencies,
        "project": project.name,
        "projectType": project_type,
        "serviceName": service_name,
        "uvPackage": False,
    }


def install_gate_tool_environment(
    root: Path,
    wheel: Path,
    *,
    wheel_version: str,
    evidence_dir: Path,
    environment: Mapping[str, str],
) -> tuple[Path, Path]:
    """Install the generator and Pyright once; case runtimes remain project-local."""
    environment_root = root / ".gate-tools"
    environment_evidence = evidence_dir / "tool-environment"
    run(
        ("uv", "venv", str(environment_root), "--python", sys.executable),
        cwd=root,
        environment=environment,
        log_path=environment_evidence / "venv.log",
    )
    python = environment_executable(environment_root, "python")
    oldman = environment_executable(environment_root, "oldman")
    pyright = environment_executable(environment_root, "pyright")
    run(
        (
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--strict",
            str(wheel),
            "pyright[nodejs]>=1.1",
        ),
        cwd=root,
        environment=environment,
        log_path=environment_evidence / "install.log",
        timeout=600,
    )
    provenance = installed_import_provenance(
        python,
        environment_root,
        expected_version=wheel_version,
        cwd=root,
        environment=environment,
        log_path=environment_evidence / "import.log",
    )
    pyright_version = run(
        (str(pyright), "--version"),
        cwd=root,
        environment=environment,
        log_path=environment_evidence / "pyright-version.log",
    ).strip()
    write_json(
        environment_evidence / "installed.json",
        {
            "environment": str(environment_root.resolve()),
            "pyright": str(pyright.resolve()),
            "pyrightVersion": pyright_version,
            "provenance": provenance,
        },
    )
    return oldman, pyright


def generate_case(
    root: Path,
    *,
    project_type: str,
    database: str,
    generator_oldman: Path,
    pyright: Path,
    wheel_index: Path,
    wheel_version: str,
    npm_tarball: Path,
    npm_version: str,
    evidence_dir: Path,
    environment: Mapping[str, str],
    admin: bool,
) -> dict[str, object]:
    name = case_name(project_type, database, admin)
    case_evidence = evidence_dir / "cases" / name
    project = root / name
    run(
        (str(generator_oldman), "startproject", name),
        cwd=root,
        # Preset answers: the questions do not read piped stdin (see the tui docs).
        environment={
            **environment,
            "OLDMAN_ANSWER_STARTPROJECT_TYPE": project_type,
            "OLDMAN_ANSWER_STARTPROJECT_DATABASE": database,
            # Asked only of web projects with a database and of dashboards; ignored elsewhere.
            "OLDMAN_ANSWER_STARTPROJECT_ADMIN": "yes" if admin else "no",
        },
        log_path=case_evidence / "startproject.log",
    )
    metadata = validate_generated_project(project, project_type, database, admin=admin, framework_version=npm_version)
    preserve_evidence_file(project / "pyproject.toml", case_evidence / "generated" / "pyproject.toml")
    preserve_evidence_file(project / "README.md", case_evidence / "generated" / "README.md")
    if project_type != "cli":
        preserve_evidence_file(project / "run.sh", case_evidence / "generated" / "run.sh")
        preserve_evidence_file(project / "config" / "schemas.py", case_evidence / "generated" / "config-schemas.py")
    uv_lock = sync_generated_project(
        project,
        wheel_index=wheel_index,
        expected_version=wheel_version,
        environment=environment,
        log_path=case_evidence / "uv-sync.log",
    )
    environment_root = project / ".venv"
    python = environment_executable(environment_root, "python")
    oldman = environment_executable(environment_root, "oldman")
    if not oldman.is_file():
        raise RuntimeError(f"plain uv sync did not install the project-local Oldman CLI for {name}")
    provenance = installed_import_provenance(
        python,
        environment_root,
        expected_version=wheel_version,
        cwd=project,
        environment=environment,
        log_path=case_evidence / "installed-import.log",
    )
    uv_run_provenance = uv_run_import_provenance(
        project,
        environment_root,
        wheel_index=wheel_index,
        expected_version=wheel_version,
        environment=environment,
        log_path=case_evidence / "uv-run-import.log",
    )
    packages = environment_package_state(
        python,
        database=database,
        expected_version=wheel_version,
        cwd=project,
        environment=environment,
        log_path=case_evidence / "environment-packages.log",
    )
    write_json(case_evidence / "installed-import.json", provenance)
    write_json(case_evidence / "uv-run-import.json", uv_run_provenance)
    write_json(case_evidence / "environment-packages.json", packages)
    metadata["environment"] = str(environment_root.resolve())
    metadata["ide"] = {
        "environment": str(environment_root.resolve()),
        "interpreter": str(environment_executable(environment_root.resolve(), "python")),
        "projectLocal": True,
        "pyright": str(pyright.resolve()),
    }
    metadata["installedOldman"] = provenance
    metadata["uvRunOldman"] = uv_run_provenance
    metadata["packages"] = packages
    metadata["uvLock"] = uv_lock
    browser_package_provenance: dict[str, object] | None = None
    service_name = PROJECT_SERVICE_NAMES.get(project_type, "")

    if project_type != "cli":
        run(
            (str(oldman), "startapp", "matrix_probe"),
            cwd=project,
            environment={**environment, "OLDMAN_ANSWER_STARTAPP_TEMPLATE": APP_TYPES[project_type]},
            log_path=case_evidence / "startapp.log",
        )
        run(
            (str(oldman), "startservice", "matrix_worker"),
            cwd=project,
            environment={**environment, "OLDMAN_ANSWER_STARTSERVICE_TYPE": "simple" if project_type == "service" else "web"},
            log_path=case_evidence / "startservice.log",
        )
        preserve_evidence_file(
            project / "apps" / "matrix_probe" / "apps.py",
            case_evidence / "generated" / "apps-matrix-probe.py",
        )
        preserve_evidence_file(
            project / "services" / "matrix_worker.py",
            case_evidence / "generated" / "services-matrix-worker.py",
        )
        if project_type == "dashboard":
            fixture = install_dashboard_component_fixture(project)
            preserve_evidence_file(fixture, case_evidence / "generated" / "templates-matrix_probe-index.html")
            menu = add_matrix_probe_menu_entry(project)
            preserve_evidence_file(menu, case_evidence / "generated" / "templates-partials-sidebar.html")
        if offers_mcp(project_type):
            run(
                (str(oldman), "startapp", MCP_APP),
                cwd=project,
                environment={**environment, "OLDMAN_ANSWER_STARTAPP_TEMPLATE": "mcp"},
                log_path=case_evidence / "startapp-mcp.log",
            )
            service_file = install_mcp_in_service(project / "services" / f"{service_name}.py")
            preserve_evidence_file(project / "apps" / MCP_APP / "mcp.py", case_evidence / "generated" / "apps-matrix-mcp-mcp.py")
            preserve_evidence_file(service_file, case_evidence / "generated" / f"services-{service_name}.py")
        run(
            (str(oldman), "matrix_worker", "settings", "init"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "matrix-worker-settings-init.log",
        )
        update_service_settings(
            project / "data" / f"{service_name}_settings.yaml",
            install_app="apps.matrix_probe",
        )
        if offers_mcp(project_type):
            # The caller is the API key startproject generated (see api_credentials).
            update_service_settings(
                project / "data" / f"{service_name}_settings.yaml",
                install_app=f"apps.{MCP_APP}",
                mcp_callers=("example",),
            )
        run(
            (str(oldman), service_name, "settings", "sync"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "settings-sync.log",
        )
        run(
            (str(oldman), service_name, "settings", "check"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "settings-check.log",
        )
        run(
            (str(oldman), "matrix_worker", "settings", "check"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "matrix-worker-settings-check.log",
        )
        run(
            (str(project / "run.sh"), "--help"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "service-list.log",
        )
        run(
            (str(project / "run.sh"), service_name, "--help"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "service-help.log",
        )
        if database != "none":
            run(
                (str(oldman), "db", "history"),
                cwd=project,
                environment=environment,
                log_path=case_evidence / "db-history.log",
            )
        if database == "sqlite":
            run_tty(
                (str(oldman), "db", "migrate"),
                cwd=project,
                environment=environment,
                log_path=case_evidence / "db-migrate.log",
                input_text="1\n1\n",
            )
            run(
                (str(oldman), "db", "status"),
                cwd=project,
                environment=environment,
                log_path=case_evidence / "db-status.log",
            )
            if signs_users_in(project_type, admin):
                run(
                    (
                        str(oldman),
                        service_name,
                        "createsuperuser",
                        "--noinput",
                        "--username",
                        MATRIX_ADMIN_USERNAME,
                        "--email",
                        "matrix@example.test",
                    ),
                    cwd=project,
                    environment={**environment, "OLDMAN_SUPERUSER_PASSWORD": MATRIX_ADMIN_PASSWORD},
                    log_path=case_evidence / "createsuperuser.log",
                )
    else:
        run(
            (str(python), "main.py"),
            cwd=project,
            environment=environment,
            log_path=case_evidence / "cli-main.log",
        )

    run(
        (
            str(python),
            "-c",
            DATABASE_PROBE,
            PROJECT_SERVICE_NAMES.get(project_type, ""),
            database,
            DB_URLS[database],
        ),
        cwd=project,
        environment=environment,
        log_path=case_evidence / "database.log",
    )
    run(
        (str(python), "-m", "compileall", "-q", "."),
        cwd=project,
        environment=environment,
        log_path=case_evidence / "compileall.log",
    )
    run(
        (str(pyright), "--pythonpath", str(python), "."),
        cwd=project,
        environment=environment,
        log_path=case_evidence / "pyright.log",
        timeout=600,
    )

    if project_type == "service":
        metadata["service"] = run_service_probe(
            project,
            service_name=service_name,
            launcher=project / "run.sh",
            environment=environment,
            log_path=case_evidence / "service-start.log",
        )
    elif project_type in {"api", "web", "dashboard"}:
        if project_type == "dashboard":
            frontend = project / "frontend"
            package_path = frontend / "package.json"
            package = json.loads(package_path.read_text(encoding="utf-8"))
            package["dependencies"]["oldman-web"] = f"file:{npm_tarball}"
            package_path.write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
            preserve_evidence_file(package_path, case_evidence / "generated" / "frontend-package.json")
            run(
                ("pnpm", "install", "--prefer-offline"),
                cwd=frontend,
                environment=environment,
                log_path=case_evidence / "frontend-install.log",
                timeout=600,
            )
            # A second language the way the README adds one (after the frontend install: extraction reads the
            # frontend's messages too); the build then publishes both catalogs.
            update_service_settings(project / "data" / f"{service_name}_settings.yaml", languages=MATRIX_LANGUAGES)
            for step in (("extract",), ("init", "zh-Hans"), ("update",), ("compile",)):
                run((str(oldman), "i18n", *step), cwd=project, environment=environment, log_path=case_evidence / f"i18n-{step[0]}.log")
            for command, log_name in ((("pnpm", "typecheck"), "frontend-typecheck.log"), (("pnpm", "build"), "frontend-build.log")):
                run(command, cwd=frontend, environment=environment, log_path=case_evidence / log_name, timeout=600)
            preserve_evidence_file(frontend / "pnpm-lock.yaml", case_evidence / "generated" / "pnpm-lock.yaml")
            installed_package_json = frontend / "node_modules" / "oldman-web" / "package.json"
            if not installed_package_json.is_file():
                raise RuntimeError(f"{name} did not install oldman-web from the explicit tarball")
            resolved_package_json = installed_package_json.resolve()
            node_modules = (frontend / "node_modules").resolve()
            if not resolved_package_json.is_relative_to(node_modules):
                raise RuntimeError(f"{name} oldman-web resolved outside the generated consumer: {resolved_package_json}")
            installed_package = json.loads(installed_package_json.read_text(encoding="utf-8"))
            if installed_package.get("name") != "oldman-web" or installed_package.get("version") != npm_version:
                raise RuntimeError(f"{name} installed the wrong oldman-web package: {installed_package}")
            installed_dist_entry = resolved_package_json.parent / "dist" / "index.js"
            if not installed_dist_entry.is_file():
                raise RuntimeError(f"{name} installed oldman-web tarball has no built dist/index.js")
            pnpm_lock = frontend / "pnpm-lock.yaml"
            lock_evidence = pnpm_tarball_lock_evidence(pnpm_lock, npm_tarball)
            installed_tree = installed_npm_tree_evidence(resolved_package_json.parent, npm_tarball)
            browser_package_provenance = {
                "dependency": package["dependencies"]["oldman-web"],
                "name": installed_package["name"],
                "npmTarball": str(npm_tarball),
                "npmTarballSha256": sha256_file(npm_tarball),
                "packageJson": str(resolved_package_json),
                "packageEntry": str(installed_dist_entry),
                "installedTree": installed_tree,
                "pnpmLock": lock_evidence,
                "version": installed_package["version"],
            }
            write_json(case_evidence / "frontend-package.json", browser_package_provenance)
            manifest_path = project / "static" / "dist" / ".vite" / "manifest.json"
            if not manifest_path.is_file() or "src/main.ts" not in json.loads(manifest_path.read_text(encoding="utf-8")):
                raise RuntimeError(f"{name} Dashboard build did not expose src/main.ts in the Vite manifest")
            preserve_evidence_file(manifest_path, case_evidence / "generated" / "vite-manifest.json")
            metadata["viteManifestSha256"] = sha256_file(manifest_path)
        if signs_users_in(project_type, admin):
            # The README's step before starting: the framework's and the Admin's static files.
            run(
                (str(oldman), service_name, "static", "collect"),
                cwd=project,
                environment=environment,
                log_path=case_evidence / "static-collect.log",
            )
        probe = {
            "project_type": project_type,
            "service_name": service_name,
            "launcher": project / "run.sh",
            "environment": environment,
            "log_path": case_evidence / "web-http.log",
            "admin": admin,
            "framework_version": npm_version,
            "browser_evidence_dir": case_evidence / "browser" if project_type == "dashboard" else None,
            "browser_package_provenance": browser_package_provenance,
        }
        if signs_users_in(project_type, admin) or offers_mcp(project_type):
            # Sessions keep the sign-in, and MCP counts each caller's tool calls, in Redis: the gate's own, never the developer's.
            with owned_redis_server(case_evidence / "redis", environment=environment) as redis_url:
                update_service_settings(project / "data" / f"{service_name}_settings.yaml", redis_url=redis_url)
                metadata["http"] = run_http_probe(project, **probe)
        else:
            metadata["http"] = run_http_probe(project, **probe)

    write_json(case_evidence / "result.json", {**metadata, "ok": True})
    return {**metadata, "ok": True}


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    started_at = datetime.now(UTC).isoformat()
    try:
        wheel = resolve_artifact(args.wheel, label="Oldman wheel", suffix=".whl")
        npm_tarball = resolve_artifact(args.npm_tarball, label="oldman-web npm tarball", suffix=".tgz")
        evidence_dir = prepare_evidence_directory(args.evidence_dir)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    results: list[dict[str, object]] = []
    errors: list[str] = []
    try:
        wheel_metadata = wheel_identity(wheel)
        npm_metadata = npm_tarball_identity(npm_tarball)
        require_matching_artifact_versions(wheel_metadata["version"], npm_metadata["version"])
        write_json(
            evidence_dir / "inputs.json",
            {
                "matrix": [{"admin": admin, "database": database, "projectType": project_type} for project_type, database, admin in matrix_cases()],
                "npmTarball": str(npm_tarball),
                "npmTarballMetadata": npm_metadata,
                "npmTarballSha256": sha256_file(npm_tarball),
                "oldmanWheel": str(wheel),
                "oldmanWheelMetadata": wheel_metadata,
                "oldmanWheelSha256": sha256_file(wheel),
                "startedAt": started_at,
            },
        )
        with tempfile.TemporaryDirectory(prefix="oldman-installed-scaffold-matrix-") as temporary_directory:
            root = Path(temporary_directory)
            environment = clean_environment()
            tool_versions = {
                name: run(
                    command,
                    cwd=root,
                    environment=environment,
                    log_path=evidence_dir / "tools" / f"{name}.log",
                ).strip()
                for name, command in (
                    ("node", ("node", "--version")),
                    ("pnpm", ("pnpm", "--version")),
                    ("python", (sys.executable, "--version")),
                    ("uv", ("uv", "--version")),
                )
            }
            write_json(evidence_dir / "tools.json", tool_versions)
            wheel_index = prepare_wheel_index(root, wheel)
            generator_oldman, pyright = install_gate_tool_environment(
                root,
                wheel,
                wheel_version=wheel_metadata["version"],
                evidence_dir=evidence_dir,
                environment=environment,
            )
            matrix_root = root / "matrix"
            matrix_root.mkdir()
            case_environments: set[Path] = set()
            for project_type, database, admin in matrix_cases():
                case_project = matrix_root / case_name(project_type, database, admin)
                try:
                    result = generate_case(
                        matrix_root,
                        project_type=project_type,
                        database=database,
                        generator_oldman=generator_oldman,
                        pyright=pyright,
                        wheel_index=wheel_index,
                        wheel_version=wheel_metadata["version"],
                        npm_tarball=npm_tarball,
                        npm_version=npm_metadata["version"],
                        evidence_dir=evidence_dir,
                        environment=environment,
                        admin=admin,
                    )
                    case_environment = Path(str(result["environment"])).resolve()
                    if case_environment in case_environments:
                        raise RuntimeError(f"matrix cases reused a project environment: {case_environment}")
                    case_environments.add(case_environment)
                    results.append(result)
                except (OSError, RuntimeError, ValueError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
                    error = f"{case_name(project_type, database, admin)}: {exc}"
                    errors.append(error)
                    write_json(
                        evidence_dir / "cases" / case_name(project_type, database, admin) / "result.json",
                        {"admin": admin, "database": database, "error": str(exc), "ok": False, "projectType": project_type},
                    )
                finally:
                    if case_project.exists():
                        shutil.rmtree(case_project)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, zipfile.BadZipFile, tarfile.TarError) as exc:
        errors.append(str(exc))

    write_json(
        evidence_dir / "result.json",
        {
            "errors": errors,
            "finishedAt": datetime.now(UTC).isoformat(),
            "ok": not errors and len(results) == len(matrix_cases()),
            "passed": results,
            "startedAt": started_at,
        },
    )
    if errors or len(results) != len(matrix_cases()):
        print("\n".join((*errors, f"Evidence: {evidence_dir}")), file=sys.stderr)
        return 1
    print(f"Installed scaffold matrix passed: {len(results)} combinations. Evidence: {evidence_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
