"""Programmatic Alembic environment and App revision graph."""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import RevisionStep
from alembic.script import Script, ScriptDirectory
from alembic.script.revision import Revision, RevisionError, RevisionMap
from alembic.util.exc import CommandError

from oldman.db.migrations.metadata import load_migration_metadata
from oldman.db.migrations.project import MigrationProject

VERSION_TABLE_NAME = "oldman_alembic_version"
TEMPLATE_DIRECTORY = Path(__file__).with_name("templates")


class MigrationGraphError(ValueError):
    """Raised when installed App revisions do not form valid independent branches."""


@dataclass(frozen=True, slots=True)
class AppMigrationLocation:
    """One registered App's conventional Alembic version location."""

    package: str
    label: str
    module_name: str
    path: Path
    exists: bool


@dataclass(frozen=True, slots=True)
class AppRevisionBranch:
    """Validated revisions and current heads belonging to one App label."""

    location: AppMigrationLocation
    revisions: tuple[Script, ...]
    heads: tuple[Script, ...]


@dataclass(frozen=True, slots=True)
class MigrationGraph:
    """Alembic's native ScriptDirectory plus App-scoped read-only views."""

    script_directory: ScriptDirectory
    branches: Mapping[str, AppRevisionBranch]

    @property
    def heads(self) -> tuple[Script, ...]:
        """Return Alembic's effective project heads after dependency resolution."""
        branch_heads = tuple(script for branch in self.branches.values() for script in branch.heads)
        return tuple(
            script
            for script in branch_heads
            if not any(script.revision in self.revision_closure((other.revision,)) for other in branch_heads if other is not script)
        )

    def revision_closure(self, revisions: tuple[str, ...]) -> frozenset[str]:
        """Expand version rows through standard down_revision and depends_on edges."""
        return _closure(self.script_directory.revision_map, revisions)

    def in_creation_order(self, scripts: Iterable[Script]) -> tuple[Script, ...]:
        """Put revisions in the order they were written; each one still comes after those it waits for.

        makemigrations 要求数据库已经执行完全部迁移，所以按生成的先后执行是走得通的；只看 down_revision 与 depends_on 的话，
        空数据库可能先把一张表删掉或改名，再去建当时指向它的那张表。`scripts` 要先排在它们依赖的迁移之后。
        """
        dates: dict[str, datetime] = {}
        ordered = tuple(scripts)
        for script in ordered:
            waits_for = _waits_for(self.script_directory.revision_map, script)
            dates[script.revision] = max([_creation_date(script), *(dates[revision] for revision in waits_for if revision in dates)])
        return tuple(sorted(ordered, key=lambda script: dates[script.revision]))

    def next_creation_date(self) -> datetime:
        """Return the date for a new revision: now, but later than every existing one whatever the clocks and time zones."""
        latest = max((_creation_date(script) for branch in self.branches.values() for script in branch.revisions), default=datetime.min)
        return max(datetime.now(), latest + timedelta(seconds=1))


class _Step(RevisionStep):
    """Alembic's step with the version rows worked out from what is applied.

    一行版本记录对应一个已执行、且没有别的已执行迁移依赖它的迁移。Alembic 只看这次的 down_revision 与 depends_on，
    其中一个又依赖另一个时，会去改并不存在的行（KeyError），或者留下互相包含的两行，之后的命令都不能用。
    """

    def merge_branch_idents(self, heads: set[str]) -> tuple[list[str], str, str]:
        rows = [revision for revision in self.from_revisions if revision in heads]
        return rows[:-1], rows[-1], self.revision.revision

    def should_delete_branch(self, heads: set[str]) -> bool:
        return self.is_downgrade and self.revision.revision in heads and not self._rows_left(heads)

    def unmerge_branch_idents(self, heads: set[str]) -> tuple[str, str, tuple[str, ...]]:
        rows = self._rows_left(heads)
        return self.revision.revision, rows[-1], rows[:-1]

    def _rows_left(self, heads: set[str]) -> tuple[str, ...]:
        """Return the revisions right before this one that nothing still applied waits for."""
        still_applied = heads - {self.revision.revision}
        return tuple(
            revision
            for revision in self.to_revisions
            if revision not in _closure(self.revision_map, still_applied.union(set(self.to_revisions) - {revision}))
        )


def upgrade_revisions(config: Config, scripts: tuple[Script, ...]) -> None:
    """Run these revisions in this order."""
    _run_steps(config, lambda directory, _current: [_Step(directory.revision_map, script, True) for script in scripts])


def downgrade_revisions(config: Config, target: str) -> None:
    """Take one App back to `target`, like `command.downgrade`."""
    _run_steps(
        config,
        lambda directory, current: [
            _Step(directory.revision_map, script, False) for script in directory.iterate_revisions(current, target, select_for_downgrade=True)
        ],
    )


def _run_steps(config: Config, steps: Any) -> None:
    directory = ScriptDirectory.from_config(config)
    with EnvironmentContext(config, directory, fn=lambda current, _context: steps(directory, current)):
        directory.run_env()


def _closure(revision_map: RevisionMap, revisions: Iterable[str]) -> frozenset[str]:
    seen: set[str] = set()
    pending = list(revisions)
    while pending:
        script = revision_map.get_revision(pending.pop())
        if script is not None and script.revision not in seen:
            seen.add(script.revision)
            pending.extend(_waits_for(revision_map, script))
    return frozenset(seen)


def _waits_for(revision_map: RevisionMap, script: Revision) -> tuple[str, ...]:
    """Return the revisions this one names; a depends_on written by hand may name a branch label or the start of an ID."""
    named = (*_revision_ids(script.down_revision), *_revision_ids(script.dependencies))
    return tuple(found.revision for name in named if (found := revision_map.get_revision(name)) is not None)


def _creation_date(script: Script) -> datetime:
    """Read the `Create Date` line Alembic writes; without one the revision runs as soon as it can."""
    match = re.search(r"^Create Date: (.+)$", script.module.__doc__ or "", re.MULTILINE)
    try:
        return datetime.fromisoformat(match[1].strip()).replace(tzinfo=None) if match else datetime.min
    except ValueError:
        return datetime.min


def collect_migration_locations(project: MigrationProject) -> tuple[AppMigrationLocation, ...]:
    """Resolve only registered App migration modules without scanning directories."""
    locations: list[AppMigrationLocation] = []
    for package, app in zip(project.apps.packages, project.apps.configs, strict=True):
        module_name = f"{package}.{app.migrations_module}"
        path = _module_directory(package, app.migrations_module)
        locations.append(
            AppMigrationLocation(
                package=package,
                label=app.label,
                module_name=module_name,
                path=path,
                exists=path.is_dir(),
            )
        )
    return tuple(locations)


def build_alembic_config(project: MigrationProject) -> Config:
    """Build Alembic Config entirely in memory for the complete project schema."""
    migration_metadata = load_migration_metadata(project)
    locations = collect_migration_locations(project)
    config = Config()
    config.set_main_option("script_location", _config_value(TEMPLATE_DIRECTORY))
    config.set_main_option("path_separator", "os")
    config.set_main_option(
        "version_locations",
        _config_value(os.pathsep.join(str(location.path) for location in locations if location.exists)),
    )
    config.set_main_option("sqlalchemy.url", _config_value(project.database_url))
    config.set_main_option("version_table", VERSION_TABLE_NAME)
    config.set_main_option("file_template", "%%(rev)s_%%(slug)s")
    config.set_main_option("output_encoding", "utf-8")
    config.set_main_option("revision_environment", "true")
    config.attributes["oldman_project"] = project
    config.attributes["oldman_metadata"] = migration_metadata
    config.attributes["oldman_locations"] = locations
    return config


def load_migration_graph(
    project: MigrationProject,
    *,
    config: Config | None = None,
) -> MigrationGraph:
    """Parse Alembic revisions and validate each App's independent branch contract."""
    resolved_config = config if config is not None else build_alembic_config(project)
    locations = _config_locations(resolved_config)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            script_directory = ScriptDirectory.from_config(resolved_config)
            revisions_descending = tuple(script_directory.walk_revisions(base="base", head="heads"))
    except (CommandError, RevisionError, UserWarning) as exc:
        raise MigrationGraphError(f"Invalid Alembic revision graph: {exc}") from None

    location_by_path = {location.path.resolve(): location for location in locations if location.exists}
    revision_locations: dict[str, AppMigrationLocation] = {}
    revisions_by_label: dict[str, list[Script]] = {location.label: [] for location in locations}
    for revision in revisions_descending:
        parent = Path(revision.path).resolve().parent
        location = location_by_path.get(parent)
        if location is None:
            raise MigrationGraphError(f"Revision {revision.revision!r} is outside every registered App migration location.")
        revision_locations[revision.revision] = location
        revisions_by_label[location.label].append(revision)

    branches: dict[str, AppRevisionBranch] = {}
    for location in locations:
        revisions = tuple(reversed(revisions_by_label[location.label]))
        _validate_app_branch(location, revisions, revision_locations)
        heads = tuple(
            sorted(
                (revision for revision in revisions if revision.is_head),
                key=lambda revision: revision.revision,
            )
        )
        branches[location.label] = AppRevisionBranch(
            location=location,
            revisions=revisions,
            heads=heads,
        )
    return MigrationGraph(
        script_directory=script_directory,
        branches=MappingProxyType(branches),
    )


def _validate_app_branch(
    location: AppMigrationLocation,
    revisions: tuple[Script, ...],
    revision_locations: Mapping[str, AppMigrationLocation],
) -> None:
    """Require one labeled base and App-local down_revision edges."""
    if not revisions:
        return
    bases = [revision for revision in revisions if revision.down_revision is None]
    if len(bases) != 1:
        raise MigrationGraphError(f"App {location.label!r} must contain exactly one base revision; found {len(bases)}.")
    base = bases[0]
    if _declared_branch_labels(base) != (location.label,):
        raise MigrationGraphError(f"App {location.label!r} base revision {base.revision!r} must declare branch_labels=({location.label!r},).")

    for revision in revisions:
        if revision is not base and _declared_branch_labels(revision):
            raise MigrationGraphError(
                f"App {location.label!r} revision {revision.revision!r} repeats branch_labels; only the base revision may declare it."
            )
        for down_revision in _revision_ids(revision.down_revision):
            down_location = revision_locations.get(down_revision)
            if down_location is None:
                raise MigrationGraphError(f"Revision {revision.revision!r} refers to unknown down_revision {down_revision!r}.")
            if down_location.label != location.label:
                raise MigrationGraphError(
                    f"Revision {revision.revision!r} in App {location.label!r} uses "
                    f"down_revision from App {down_location.label!r}; cross-App edges must use depends_on."
                )


def _config_locations(config: Config) -> tuple[AppMigrationLocation, ...]:
    """Read locations attached by build_alembic_config without reconstructing them."""
    value = config.attributes.get("oldman_locations")
    if not isinstance(value, tuple) or not all(isinstance(item, AppMigrationLocation) for item in value):
        raise TypeError("Alembic Config does not contain Oldman App migration locations.")
    return value


def _module_directory(package: str, relative_module: str) -> Path:
    """Resolve one conventional package-relative module directory, existing or not."""
    package_module = importlib.import_module(package)
    package_paths = tuple(Path(path).resolve() for path in getattr(package_module, "__path__", ()))
    if len(package_paths) != 1:
        raise MigrationGraphError(f"App package {package!r} must resolve to exactly one filesystem directory.")
    path = package_paths[0].joinpath(*relative_module.split("."))
    if path.exists() and not path.is_dir():
        raise MigrationGraphError(f"App migration module {package}.{relative_module} must be a package directory.")
    if path.is_dir():
        spec = importlib.util.find_spec(f"{package}.{relative_module}")
        if spec is None or spec.submodule_search_locations is None:
            raise MigrationGraphError(f"App migration module {package}.{relative_module} is not an importable package.")
    return path.resolve()


def _declared_branch_labels(revision: Script) -> tuple[str, ...]:
    """Read labels declared in this file rather than inherited graph labels."""
    value = getattr(revision.module, "branch_labels", None)
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _revision_ids(value: Any) -> tuple[str, ...]:
    """Normalize Alembic's scalar-or-tuple revision reference."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _config_value(value: str | Path) -> str:
    """Escape ConfigParser interpolation while preserving the logical value."""
    return str(value).replace("%", "%%")


__all__ = [
    "AppMigrationLocation",
    "AppRevisionBranch",
    "MigrationGraph",
    "MigrationGraphError",
    "VERSION_TABLE_NAME",
    "build_alembic_config",
    "collect_migration_locations",
    "downgrade_revisions",
    "load_migration_graph",
    "upgrade_revisions",
]
