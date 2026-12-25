"""Alembic schema comparison and App ownership grouping."""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, cast

from alembic.autogenerate import produce_migrations
from alembic.migration import MigrationContext
from alembic.operations import ops
from sqlalchemy import (
    CheckConstraint,
    Column,
    Constraint,
    ForeignKeyConstraint,
    Index,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    UniqueConstraint,
)
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import Connection

from oldman.auth.base import USER_TABLE_OWNER_LABEL
from oldman.db.migrations.alembic import build_alembic_config, load_migration_graph
from oldman.db.migrations.comparison import (
    column_default_changed,
    column_type_changed,
    is_mysql,
    normalized_check,
    stored_defaults_differ,
    stored_form,
)
from oldman.db.migrations.interaction import (
    ExactMigrationInteraction,
    MigrationInteraction,
    MigrationInteractionRequired,
)
from oldman.db.migrations.metadata import INTERNAL_TABLE_NAMES, MigrationMetadata, load_migration_metadata
from oldman.db.migrations.project import MigrationProject
from oldman.db.migrations.state import (
    MigrationState,
    MigrationStateRecoveryRequired,
    SchemaOwnership,
)
from oldman.i18n import gettext

# PostgreSQL keeps 63 characters of a name, MySQL 64.
_MAX_NAME_LENGTH = 60


class MigrationSchemaDriftError(RuntimeError):
    """Raised when physical schema state contradicts persisted ownership."""


class MigrationRevisionStateError(RuntimeError):
    """Raised when the database is not at the registered source heads."""


class MigrationAdoptionConflict(RuntimeError):
    """Raised when an existing table does not exactly match its managed model."""


class MigrationModelChangeRequired(RuntimeError):
    """Raised when the selected ownership intent requires changing Model.Meta."""


class MigrationDeletionCancelled(RuntimeError):
    """Raised when exact destructive confirmation was not supplied."""


class MigrationRenameConflict(RuntimeError):
    """Raised when a possible rename cannot be represented safely."""


class MigrationDependencyError(RuntimeError):
    """Raised when a real cross-App foreign key has no safe revision target."""


OwnershipChangeKind = Literal[
    "create",
    "adopt",
    "release",
    "reacquire",
    "drop",
    "rename",
]


@dataclass(frozen=True, slots=True)
class OwnershipChange:
    """One revision-time Schema Registry transition."""

    table_name: str
    app_label: str
    kind: OwnershipChangeKind
    before: SchemaOwnership | None
    after_managed: bool | None
    previous_table_name: str | None = None


@dataclass(frozen=True, slots=True)
class OperationSummary:
    """One standard Alembic operation with a compact user-facing description."""

    operation: ops.MigrateOperation | None
    kind: str
    table_names: tuple[str, ...]
    description: str


@dataclass(frozen=True, slots=True)
class AppSchemaChanges:
    """Standard upgrade operations assigned to one App revision branch."""

    app_label: str
    upgrade_ops: ops.UpgradeOps
    summaries: tuple[OperationSummary, ...]
    ownership_changes: tuple[OwnershipChange, ...] = ()
    adoption_tables: tuple[str, ...] = ()
    downgrade_ops: ops.DowngradeOps | None = None
    depends_on: tuple[str, ...] = ()

    @property
    def table_names(self) -> tuple[str, ...]:
        """Return touched tables once, preserving global Alembic order."""
        return _ordered_unique(table_name for summary in self.summaries for table_name in summary.table_names)


@dataclass(frozen=True, slots=True)
class SchemaChanges:
    """Full-database comparison with App-scoped revision candidates."""

    by_app: Mapping[str, AppSchemaChanges]
    summaries: tuple[OperationSummary, ...]

    @property
    def table_names(self) -> tuple[str, ...]:
        """Return every touched table once in full comparison order."""
        return _ordered_unique(table_name for summary in self.summaries for table_name in summary.table_names)


def collect_schema_changes(
    project: MigrationProject,
    connection: Connection,
) -> SchemaChanges:
    """Compare the complete managed metadata, then group standard ops by owner."""
    metadata = load_migration_metadata(project)
    state = MigrationState.inspect(connection)
    _validate_state(project, state)
    physical_tables = frozenset(sqlalchemy_inspect(connection).get_table_names())
    missing_managed = sorted(
        table_name for table_name, ownership in state.schema_registry.items() if ownership.managed and table_name not in physical_tables
    )
    if missing_managed:
        raise MigrationSchemaDriftError(
            f"Schema Registry marks table(s) as managed, but they are missing from the database: {', '.join(missing_managed)}."
        )

    current_by_name = {item.table.name: item for item in metadata.tables.values()}

    def include_name(
        name: str | None,
        type_: str,
        parent_names: Mapping[str, str | None],
    ) -> bool:
        del parent_names
        if type_ != "table" or name is None:
            return True
        return _include_table(name, current_by_name, state)

    def include_object(
        object_: Any,
        name: str | None,
        type_: str,
        reflected: bool,
        compare_to: Any,
    ) -> bool:
        del object_, reflected, compare_to
        if type_ != "table" or name is None:
            return True
        return _include_table(name, current_by_name, state)

    context = MigrationContext.configure(
        connection,
        opts={
            "target_metadata": metadata.metadata,
            "compare_type": True,
            "compare_server_default": True,
            "render_as_batch": connection.dialect.name == "sqlite",
            "include_name": include_name,
            "include_object": include_object,
        },
    )
    script = produce_migrations(context, metadata.metadata)
    upgrade_ops = script.upgrade_ops
    if upgrade_ops is None:
        raise RuntimeError("Alembic did not produce an upgrade operation tree.")
    ordered_operations = _order_table_operations(
        connection,
        metadata,
        state,
        _without_rewritten_defaults(connection, metadata.metadata, upgrade_ops.ops),
    )
    if is_mysql(connection.dialect):
        ordered_operations = _free_foreign_key_indexes(connection, ordered_operations)
    grouped = _group_operations(project, metadata, state, ordered_operations)
    return _add_ownership_changes(
        connection,
        metadata,
        state,
        physical_tables,
        grouped,
    )


def _add_ownership_changes(
    connection: Connection,
    metadata: MigrationMetadata,
    state: MigrationState,
    physical_tables: frozenset[str],
    changes: SchemaChanges,
) -> SchemaChanges:
    """Add table ownership transitions that Alembic schema diff cannot express."""
    by_app = dict(changes.by_app)
    all_summaries = list(changes.summaries)
    current_by_name = {item.table.name: item for item in metadata.tables.values()}
    operation_tables = {table_name for app_changes in by_app.values() for table_name in app_changes.table_names}
    managed_order = [table.name for table in metadata.managed_tables]
    current_order = [
        *managed_order,
        *sorted(set(current_by_name) - set(managed_order)),
    ]

    for table_name in current_order:
        current = current_by_name[table_name]
        ownership = state.schema_registry.get(table_name)
        exists = table_name in physical_tables
        if current.managed:
            if ownership is None and not exists:
                _append_ownership_change(
                    by_app,
                    current.app_label,
                    OwnershipChange(
                        table_name=table_name,
                        app_label=current.app_label,
                        kind="create",
                        before=None,
                        after_managed=True,
                    ),
                )
            elif ownership is None:
                _require_exact_existing_table(
                    connection_errors=_ownership_structure_errors(
                        connection,
                        current.table,
                        table_name in operation_tables,
                    ),
                    table_name=table_name,
                )
                _append_adoption(by_app, current, table_name, all_summaries)
            elif ownership.managed:
                if ownership.app_label != current.app_label:
                    raise MigrationAdoptionConflict(
                        f"Managed table {table_name!r} belongs to App {ownership.app_label!r}, not {current.app_label!r}."
                    )
            else:
                if not exists:
                    raise MigrationSchemaDriftError(
                        f"Released table {table_name!r} is missing; restore and align it before restoring Oldman management."
                    )
                _require_exact_existing_table(
                    connection_errors=_ownership_structure_errors(
                        connection,
                        current.table,
                        table_name in operation_tables,
                    ),
                    table_name=table_name,
                )
                _append_ownership_change(
                    by_app,
                    ownership.app_label,
                    OwnershipChange(
                        table_name=table_name,
                        app_label=ownership.app_label,
                        kind="reacquire",
                        before=ownership,
                        after_managed=True,
                    ),
                    summary=OperationSummary(
                        operation=None,
                        kind="reacquire_ownership",
                        table_names=(table_name,),
                        description=f"restore {table_name} ownership",
                    ),
                    all_summaries=all_summaries,
                )
        elif ownership is not None and ownership.managed:
            if ownership.app_label != current.app_label:
                raise MigrationAdoptionConflict(
                    f"Table {table_name!r} must be released from App {ownership.app_label!r} before moving its model to {current.app_label!r}."
                )
            _append_ownership_change(
                by_app,
                ownership.app_label,
                OwnershipChange(
                    table_name=table_name,
                    app_label=ownership.app_label,
                    kind="release",
                    before=ownership,
                    after_managed=False,
                ),
                summary=OperationSummary(
                    operation=None,
                    kind="release_ownership",
                    table_names=(table_name,),
                    description=f"release {table_name} ownership",
                ),
                all_summaries=all_summaries,
            )

    for table_name, ownership in state.schema_registry.items():
        if table_name in current_by_name or not ownership.managed:
            continue
        _append_ownership_change(
            by_app,
            ownership.app_label,
            OwnershipChange(
                table_name=table_name,
                app_label=ownership.app_label,
                kind="drop",
                before=ownership,
                after_managed=None,
            ),
        )

    return SchemaChanges(
        by_app=MappingProxyType(dict(sorted(by_app.items()))),
        summaries=tuple(all_summaries),
    )


def _ownership_structure_errors(
    connection: Connection,
    table: Any,
    alembic_has_differences: bool,
) -> tuple[str, ...]:
    """Add PK/check comparisons that Alembic autogenerate does not promise."""
    errors: list[str] = []
    if alembic_has_differences:
        errors.append("Alembic detected column, index, constraint, default or foreign-key differences")
    inspector = sqlalchemy_inspect(connection)
    actual_primary_key = tuple(
        inspector.get_pk_constraint(table.name, schema=table.schema).get(
            "constrained_columns",
            (),
        )
        or ()
    )
    expected_primary_key = tuple(column.name for column in table.primary_key.columns)
    if actual_primary_key != expected_primary_key:
        errors.append(f"primary key is {actual_primary_key!r}, expected {expected_primary_key!r}")

    actual_checks = {normalized_check(check.get("sqltext", "")) for check in inspector.get_check_constraints(table.name, schema=table.schema)}
    expected_checks = set(stored_form(connection, table, existing=table.name).checks.values())
    if actual_checks != expected_checks:
        errors.append("check constraints differ")
    return tuple(errors)


def _require_exact_existing_table(
    *,
    connection_errors: tuple[str, ...],
    table_name: str,
) -> None:
    """Reject ownership changes when ordinary comparison found any structural drift."""
    if connection_errors:
        raise MigrationAdoptionConflict(f"Existing table {table_name!r} does not exactly match its managed model: {'; '.join(connection_errors)}.")


def table_structure_errors(
    project: MigrationProject,
    connection: Connection,
    table_names: Sequence[str],
) -> Mapping[str, tuple[str, ...]]:
    """Compare selected current models for guarded adoption execution."""
    metadata = load_migration_metadata(project)
    names = frozenset(table_names)
    current_by_name = {item.table.name: item for item in metadata.tables.values()}
    unknown = sorted(names - current_by_name.keys())
    if unknown:
        raise MigrationAdoptionConflict(f"Adoption revision refers to table(s) absent from current models: {', '.join(unknown)}.")

    def include_name(
        name: str | None,
        type_: str,
        parent_names: Mapping[str, str | None],
    ) -> bool:
        del parent_names
        return type_ != "table" or name in names

    def include_object(
        object_: Any,
        name: str | None,
        type_: str,
        reflected: bool,
        compare_to: Any,
    ) -> bool:
        del object_, reflected, compare_to
        return type_ != "table" or name in names

    context = MigrationContext.configure(
        connection,
        opts={
            "target_metadata": metadata.metadata,
            "compare_type": True,
            "compare_server_default": True,
            "render_as_batch": connection.dialect.name == "sqlite",
            "include_name": include_name,
            "include_object": include_object,
        },
    )
    script = produce_migrations(context, metadata.metadata)
    upgrade_ops = script.upgrade_ops
    if upgrade_ops is None:
        raise RuntimeError("Alembic did not produce an upgrade operation tree.")
    operations = _without_rewritten_defaults(connection, metadata.metadata, upgrade_ops.ops)
    changed_names = {table_name for operation in operations if (table_name := _operation_table_name(operation)) is not None}
    return MappingProxyType(
        {
            name: _ownership_structure_errors(
                connection,
                current_by_name[name].table,
                name in changed_names,
            )
            for name in table_names
        }
    )


def _without_rewritten_defaults(
    connection: Connection,
    metadata: MetaData,
    operations: Sequence[ops.MigrateOperation],
) -> list[ops.MigrateOperation]:
    """On MySQL, leave out default changes that are only MySQL's own way of writing the model's default.

    ``0`` 在小数列上读回来是 ``0.00``，``true`` 读回来是 ``1``，Alembic 会当成改了，于是永远得不到「没有变化」。不用 Alembic 的
    ``compare_server_default`` 回调：它碰到计算列会报错。
    """
    if not is_mysql(connection.dialect):
        return list(operations)
    kept: list[ops.MigrateOperation] = []
    for operation in operations:
        changed = [
            child
            for child in (operation.ops if isinstance(operation, ops.ModifyTableOps) else ())
            if isinstance(child, ops.AlterColumnOp) and child.modify_server_default is not False
        ]
        if not changed or not isinstance(operation, ops.ModifyTableOps):
            kept.append(operation)
            continue
        stored = stored_form(connection, metadata.tables[operation.table_name], existing=operation.table_name)
        for child in changed:
            if not stored_defaults_differ(child.existing_server_default, stored.columns[child.column_name].server_default):
                child.modify_server_default = False
        children = [child for child in operation.ops if not isinstance(child, ops.AlterColumnOp) or child.has_changes()]
        if children:
            kept.append(ops.ModifyTableOps(operation.table_name, children, schema=operation.schema))
    return kept


def _append_adoption(
    by_app: dict[str, AppSchemaChanges],
    current: Any,
    table_name: str,
    all_summaries: list[OperationSummary],
) -> None:
    """Synthesize the standard CREATE path needed when replaying on an empty DB."""
    create = ops.CreateTableOp.from_table(current.table)
    operations: list[ops.MigrateOperation] = [create]
    if current.table.indexes:
        operations.append(
            ops.ModifyTableOps(
                table_name,
                [
                    ops.CreateIndexOp.from_index(index)
                    for index in sorted(
                        current.table.indexes,
                        key=lambda item: str(item.name),
                    )
                ],
                schema=current.table.schema,
            )
        )
    summaries = tuple(_summarize(operation) for operation in operations)
    existing = by_app.get(current.app_label)
    existing_operations = list(existing.upgrade_ops.ops) if existing is not None else []
    existing_summaries = list(existing.summaries) if existing is not None else []
    existing_changes = list(existing.ownership_changes) if existing is not None else []
    existing_adoptions = list(existing.adoption_tables) if existing is not None else []
    existing_operations.extend(operations)
    existing_summaries.extend(summaries)
    existing_changes.append(
        OwnershipChange(
            table_name=table_name,
            app_label=current.app_label,
            kind="adopt",
            before=None,
            after_managed=True,
        )
    )
    existing_adoptions.append(table_name)
    by_app[current.app_label] = AppSchemaChanges(
        app_label=current.app_label,
        upgrade_ops=ops.UpgradeOps(ops=existing_operations),
        summaries=tuple(existing_summaries),
        ownership_changes=tuple(existing_changes),
        adoption_tables=tuple(existing_adoptions),
        downgrade_ops=existing.downgrade_ops if existing is not None else None,
        depends_on=existing.depends_on if existing is not None else (),
    )
    all_summaries.extend(summaries)


def _append_ownership_change(
    by_app: dict[str, AppSchemaChanges],
    app_label: str,
    ownership_change: OwnershipChange,
    *,
    summary: OperationSummary | None = None,
    all_summaries: list[OperationSummary] | None = None,
) -> None:
    """Append one Registry transition without mutating an existing frozen view."""
    existing = by_app.get(app_label)
    summaries = list(existing.summaries) if existing is not None else []
    if summary is not None:
        summaries.append(summary)
        if all_summaries is not None:
            all_summaries.append(summary)
    by_app[app_label] = AppSchemaChanges(
        app_label=app_label,
        upgrade_ops=existing.upgrade_ops if existing is not None else ops.UpgradeOps(ops=[]),
        summaries=tuple(summaries),
        ownership_changes=(
            *(existing.ownership_changes if existing is not None else ()),
            ownership_change,
        ),
        adoption_tables=existing.adoption_tables if existing is not None else (),
        downgrade_ops=existing.downgrade_ops if existing is not None else None,
        depends_on=existing.depends_on if existing is not None else (),
    )


def resolve_schema_intent(
    project: MigrationProject,
    connection: Connection,
    changes: AppSchemaChanges,
    interaction: MigrationInteraction,
) -> AppSchemaChanges:
    """Resolve rename candidates and require exact confirmation for real deletion."""
    metadata = load_migration_metadata(project)
    operations, ownership_changes, summaries = _resolve_table_intent(
        connection,
        metadata,
        list(changes.upgrade_ops.ops),
        list(changes.ownership_changes),
        list(changes.summaries),
        interaction,
    )
    operations = _resolve_column_intent(
        connection,
        operations,
        interaction,
    )
    if connection.dialect.supports_alter:
        own_tables = {item.table.name for item in metadata.tables.values() if item.managed and item.app_label == changes.app_label}
        if metadata.user is not None and metadata.user.app_label == changes.app_label:
            own_tables.add(metadata.user.table.name)
        operations = _with_detached_foreign_keys(connection, _with_separate_circular_foreign_keys(operations), own_tables)
    operations = _with_constraint_names(connection, metadata.metadata, _ordered_around_other_tables(operations))
    upgrade_ops = ops.UpgradeOps(ops=operations)
    downgrade_ops = _reverse_upgrade_ops(upgrade_ops)
    if is_mysql(connection.dialect):
        downgrade_ops = _downgrade_for_mysql(connection, upgrade_ops, downgrade_ops)
    return AppSchemaChanges(
        app_label=changes.app_label,
        upgrade_ops=upgrade_ops,
        downgrade_ops=downgrade_ops,
        summaries=tuple(summaries),
        ownership_changes=tuple(ownership_changes),
        adoption_tables=changes.adoption_tables,
        depends_on=changes.depends_on,
    )


def attach_cross_app_dependencies(
    project: MigrationProject,
    connection: Connection,
    changes: AppSchemaChanges,
) -> AppSchemaChanges:
    """Make the migration wait for the other Apps whose tables it points to, or whose tables point to what it changes.

    现有数据库按生成的顺序执行，不写也能过；空数据库重放只看 depends_on，少了它可能先把表改名或删掉，再去建指向它的那张表。
    """
    metadata = load_migration_metadata(project)
    tables_by_name = {item.table.name: item for item in metadata.tables.values()}
    referenced_apps: set[str] = set()
    for operation in changes.upgrade_ops.ops:
        if metadata.user is not None and isinstance(operation, ops.ModifyTableOps) and operation.table_name == metadata.user.table.name:
            referenced_apps.add(USER_TABLE_OWNER_LABEL)
        for table_name, column_name in _introduced_foreign_key_targets(operation):
            referenced = tables_by_name.get(table_name)
            if referenced is not None and referenced.managed:
                referenced_apps.add(referenced.app_label)
            if metadata.user is not None and table_name == metadata.user.table.name and column_name not in metadata.user.core.column_names:
                referenced_apps.add(metadata.user.app_label)

    graph = load_migration_graph(
        project,
        config=build_alembic_config(project),
    )
    if _changes_what_foreign_keys_point_to(connection, changes.upgrade_ops.ops):
        # A foreign key that is gone by now still counts: an empty database creates it first and removes it later.
        referenced_apps.update(graph.dependent_apps(changes.app_label))
    referenced_apps.discard(changes.app_label)
    if not referenced_apps:
        return changes

    state = MigrationState.inspect(connection)
    applied_revisions = graph.revision_closure(state.revisions)
    dependencies: list[str] = []
    for app_label in sorted(referenced_apps):
        branch = graph.branches[app_label]
        if len(branch.heads) != 1:
            raise MigrationDependencyError(
                f"Cross-App foreign key references App {app_label!r}, which must have "
                "exactly one migration head before this migration can be generated."
            )
        revision = branch.heads[0].revision
        if revision not in applied_revisions:
            raise MigrationDependencyError(f"Cross-App foreign key references unapplied App {app_label!r} head {revision!r}; run migrate first.")
        dependencies.append(revision)

    return AppSchemaChanges(
        app_label=changes.app_label,
        upgrade_ops=changes.upgrade_ops,
        summaries=changes.summaries,
        ownership_changes=changes.ownership_changes,
        adoption_tables=changes.adoption_tables,
        downgrade_ops=changes.downgrade_ops,
        depends_on=tuple(dependencies),
    )


def _introduced_foreign_key_targets(operation: ops.MigrateOperation) -> tuple[tuple[str, str], ...]:
    """Return the table and column of each foreign key this operation creates."""
    if isinstance(operation, ops.ModifyTableOps):
        return tuple(target for child in operation.ops for target in _introduced_foreign_key_targets(child))
    if isinstance(operation, ops.CreateForeignKeyOp):
        return tuple((operation.referent_table, column) for column in operation.remote_cols)
    columns = [operation.column] if isinstance(operation, ops.AddColumnOp) else operation.columns if isinstance(operation, ops.CreateTableOp) else []
    foreign_keys = [foreign_key for item in columns if isinstance(item, Column) for foreign_key in item.foreign_keys]
    return tuple((foreign_key.column.table.name, foreign_key.column.name) for foreign_key in foreign_keys)


def _changes_what_foreign_keys_point_to(connection: Connection, operations: Sequence[ops.MigrateOperation]) -> bool:
    """Whether a table goes away or gets another name, or a key that a foreign key can point to changes."""
    if any(isinstance(operation, ops.DropTableOp | ops.RenameTableOp) for operation in operations):
        return True
    inspector = sqlalchemy_inspect(connection)
    existing = set(inspector.get_table_names())
    for operation in operations:
        if not isinstance(operation, ops.ModifyTableOps) or operation.table_name not in existing:
            continue
        primary, unique = inspector.get_pk_constraint(operation.table_name), inspector.get_unique_constraints(operation.table_name)
        keys = {*primary["constrained_columns"], *(column for item in unique for column in item["column_names"])}
        keys.update(str(column) for item in inspector.get_indexes(operation.table_name) if item["unique"] for column in item["column_names"])
        for child in operation.ops:
            if isinstance(child, ops.DropIndexOp):
                changed = bool(child.to_index().unique)
            elif isinstance(child, ops.DropConstraintOp):
                changed = child.constraint_type == "unique"
            elif isinstance(child, ops.AlterColumnOp):
                changed = child.column_name in keys and (child.modify_name is not None or child.modify_type is not None)
            else:
                changed = isinstance(child, ops.DropColumnOp) and child.column_name in keys
            if changed:
                return True
    return False


def _resolve_table_intent(
    connection: Connection,
    metadata: MigrationMetadata,
    operations: list[ops.MigrateOperation],
    ownership_changes: list[OwnershipChange],
    summaries: list[OperationSummary],
    interaction: MigrationInteraction,
) -> tuple[
    list[ops.MigrateOperation],
    list[OwnershipChange],
    list[OperationSummary],
]:
    """Replace confirmed create/drop pairs with standard table rename operations."""
    creates = {operation.table_name: operation for operation in operations if isinstance(operation, ops.CreateTableOp)}
    drops = {operation.table_name: operation for operation in operations if isinstance(operation, ops.DropTableOp)}
    if not drops:
        return operations, ownership_changes, summaries

    current_tables = {item.table.name: item.table for item in metadata.tables.values()}
    reflected = MetaData()
    reflected.reflect(connection, only=tuple(drops))
    candidates = {
        old_name: tuple(
            new_name
            for new_name in creates
            if new_name in current_tables
            and _table_shapes_match(
                reflected.tables[old_name],
                current_tables[new_name],
                connection,
                disappearing=drops,
                appearing=creates,
            )
        )
        for old_name in drops
    }
    reverse_candidates: dict[str, list[str]] = {}
    for old_name, new_names in candidates.items():
        for new_name in new_names:
            reverse_candidates.setdefault(new_name, []).append(old_name)

    rename_pairs: dict[str, str] = {}
    used_new_names: set[str] = set()
    for old_name in drops:
        available = tuple(new_name for new_name in candidates[old_name] if new_name not in used_new_names)
        new_name: str | None = None
        if len(available) == 1 and len(reverse_candidates.get(available[0], ())) == 1:
            candidate = available[0]
            if interaction.confirm(
                gettext("Treat managed table %(old)s as renamed to %(new)s?", old=repr(old_name), new=repr(candidate)),
                default=False,
            ):
                new_name = candidate
        elif available:
            choice = interaction.choose(
                gettext("Choose the new model table for managed table %(table)s.", table=repr(old_name)),
                (*available, "not a rename"),
            )
            if choice != "not a rename":
                if choice not in available:
                    raise ValueError(f"Unknown table rename selection: {choice!r}.")
                new_name = choice
        if new_name is not None:
            rename_pairs[old_name] = new_name
            used_new_names.add(new_name)

    for old_name in drops:
        if old_name in rename_pairs:
            continue
        answer = _enter_exact(
            interaction,
            gettext(
                "Deleting managed table %(table)s removes its data. Enter %(name)s to confirm",
                table=repr(old_name),
                name=old_name,
            ),
        )
        if answer != old_name:
            raise MigrationDeletionCancelled(f"Deletion of managed table {old_name!r} was not confirmed.")

    if not rename_pairs:
        return operations, ownership_changes, summaries

    renamed_new_names = frozenset(rename_pairs.values())
    for old_name, new_name in rename_pairs.items():
        followed = {
            _constraint_shape(item, reflected.tables[old_name], new_name, renamed=rename_pairs)
            for item in reflected.tables[old_name].foreign_key_constraints
        }
        if followed != {_constraint_shape(item, current_tables[new_name], new_name) for item in current_tables[new_name].foreign_key_constraints}:
            raise MigrationRenameConflict(
                f"Table {old_name!r} is renamed to {new_name!r}, but a table it points to is not renamed with it; "
                "split rename and structure changes into separate migrations."
            )
    object_operations = {
        old_name: _table_object_reconciliation(
            reflected.tables[old_name],
            current_tables[new_name],
            connection,
            rename_pairs,
        )
        for old_name, new_name in rename_pairs.items()
    }
    rewritten: list[ops.MigrateOperation] = []
    inserted_renames: set[str] = set()
    for operation in operations:
        if isinstance(operation, ops.DropTableOp) and operation.table_name in rename_pairs:
            new_name = rename_pairs[operation.table_name]
            rewritten.append(
                ops.RenameTableOp(
                    operation.table_name,
                    new_name,
                    schema=operation.schema,
                )
            )
            if object_operations[operation.table_name]:
                rewritten.append(
                    ops.ModifyTableOps(
                        new_name,
                        object_operations[operation.table_name],
                        schema=operation.schema,
                    )
                )
            inserted_renames.add(operation.table_name)
            continue
        if isinstance(operation, ops.CreateTableOp) and operation.table_name in renamed_new_names:
            continue
        if isinstance(operation, ops.ModifyTableOps) and operation.table_name in renamed_new_names:
            if not all(isinstance(child, ops.CreateIndexOp) for child in operation.ops):
                raise MigrationRenameConflict(
                    f"Table {operation.table_name!r} changes structure while being renamed; split rename and structure changes into separate migrations."
                )
            continue
        if isinstance(operation, ops.ModifyTableOps) and operation.table_name in rename_pairs:
            # Alembic drops the indexes of a table before the table; this one stays, and its indexes with it.
            if not all(isinstance(child, ops.DropIndexOp) for child in operation.ops):
                raise RuntimeError(f"Dropped table {operation.table_name!r} has operations other than dropping its indexes.")
            continue
        if isinstance(operation, ops.ModifyTableOps):
            children = _without_followed_foreign_keys(operation.ops, rename_pairs)
            if len(children) != len(operation.ops):
                summaries = [summary for summary in summaries if summary.operation is not operation]
                if not children:
                    continue
                operation = ops.ModifyTableOps(operation.table_name, children, schema=operation.schema)
                summaries.append(_summarize(operation))
        rewritten.append(operation)
    if set(rename_pairs) != inserted_renames:
        raise RuntimeError("Every confirmed table rename must replace one DROP TABLE operation.")

    change_by_table_kind = {(change.table_name, change.kind): change for change in ownership_changes}
    new_ownership: list[OwnershipChange] = []
    consumed: set[tuple[str, str]] = set()
    for old_name, new_name in rename_pairs.items():
        old_change = change_by_table_kind.get((old_name, "drop"))
        new_change = change_by_table_kind.get((new_name, "create"))
        if old_change is None or old_change.before is None or new_change is None:
            raise RuntimeError(f"Table rename {old_name!r} -> {new_name!r} has incomplete ownership state.")
        new_ownership.append(
            OwnershipChange(
                table_name=new_name,
                previous_table_name=old_name,
                app_label=old_change.app_label,
                kind="rename",
                before=old_change.before,
                after_managed=True,
            )
        )
        consumed.update({(old_name, "drop"), (new_name, "create")})
    new_ownership.extend(change for change in ownership_changes if (change.table_name, change.kind) not in consumed)

    renamed_tables = frozenset((*rename_pairs, *rename_pairs.values()))
    new_summaries = [summary for summary in summaries if not set(summary.table_names) & renamed_tables]
    new_summaries.extend(
        OperationSummary(
            operation=next(operation for operation in rewritten if isinstance(operation, ops.RenameTableOp) and operation.table_name == old_name),
            kind="rename_table",
            table_names=(old_name, new_name),
            description=f"rename {old_name} to {new_name}",
        )
        for old_name, new_name in rename_pairs.items()
    )
    return rewritten, new_ownership, new_summaries


def _without_followed_foreign_keys(children: Sequence[ops.MigrateOperation], renamed: Mapping[str, str]) -> list[ops.MigrateOperation]:
    """Leave out replacing a foreign key only because the table it points to is renamed.

    改表名时数据库自己让外键跟着指过去，不用「删掉再建」。同时还要换索引的除外：MySQL 换外键的索引时要先拿掉外键。
    """
    if any(
        isinstance(child, ops.DropIndexOp) or (isinstance(child, ops.DropConstraintOp) and child.constraint_type == "unique") for child in children
    ):
        return list(children)

    def shape(constraint: ForeignKeyConstraint) -> tuple[Any, ...]:
        return (
            tuple(constraint.column_keys),
            tuple((renamed.get(table, table), column) for table, column in _remote_columns(constraint)),
            constraint.ondelete,
            constraint.onupdate,
        )

    kept = list(children)
    for drop in [child for child in children if isinstance(child, ops.DropConstraintOp) and child.constraint_type == "foreignkey"]:
        old = cast(ForeignKeyConstraint, drop.to_constraint())
        for create in [child for child in kept if isinstance(child, ops.CreateForeignKeyOp)]:
            new = cast(ForeignKeyConstraint, create.to_constraint())
            points_to_renamed = not _referenced_tables(old).isdisjoint(renamed)
            if points_to_renamed and shape(old) == shape(new) and new.name in {None, old.name}:
                kept.remove(drop)
                kept.remove(create)
                break
    return kept


def _with_separate_circular_foreign_keys(operations: Sequence[ops.MigrateOperation]) -> list[ops.MigrateOperation]:
    """Take the foreign keys of tables that point to each other out of CREATE TABLE and DROP TABLE.

    两张表互相指向时，先建的那张指向的表还不存在，先删的那张还被另一张指着。`use_alter=True` 的外键也一样：
    SQLAlchemy 不把它写进 CREATE TABLE，要单独加。表指向自己的唯一索引时，索引要等表建好才有，外键也只能后加。
    """
    created = [operation.table_name for operation in operations if isinstance(operation, ops.CreateTableOp)]
    dropped = [operation.table_name for operation in operations if isinstance(operation, ops.DropTableOp)]
    result: list[ops.MigrateOperation] = []
    for operation in operations:
        if not isinstance(operation, ops.CreateTableOp | ops.DropTableOp):
            result.append(operation)
            continue
        creates = isinstance(operation, ops.CreateTableOp)
        order = set(created[created.index(operation.table_name) + 1 :] if creates else dropped[: dropped.index(operation.table_name)])
        # A copy made by to_table() knows the other tables by name only, so a column whose key differs from its name gets lost.
        items = operation.columns if creates else list(operation.to_table().constraints)
        keys = [{column.name for column in item.columns} for item in items if isinstance(item, PrimaryKeyConstraint | UniqueConstraint)]
        separate = sorted(
            (
                item
                for item in items
                if isinstance(item, ForeignKeyConstraint)
                and (
                    item.use_alter
                    or not _referenced_tables(item).isdisjoint(order)
                    or (_referenced_tables(item) == {operation.table_name} and {column for _, column in _remote_columns(item)} not in keys)
                )
            ),
            key=lambda constraint: tuple(constraint.column_keys),
        )
        if not separate:
            result.append(operation)
            continue
        if creates:
            children = [ops.CreateForeignKeyOp.from_constraint(constraint) for constraint in separate]
            remaining = copy.copy(operation)
            remaining.columns = [item for item in operation.columns if not any(item is constraint for constraint in separate)]
        else:
            children = [ops.DropConstraintOp.from_constraint(constraint) for constraint in separate]
            table = operation.to_table()
            names = {constraint.name for constraint in separate}
            table.constraints.difference_update([item for item in table.foreign_key_constraints if item.name in names])
            remaining = ops.DropTableOp.from_table(table)
        result.append(ops.ModifyTableOps(operation.table_name, children, schema=operation.schema))
        result.append(remaining)
    return result


def _remote_columns(constraint: ForeignKeyConstraint) -> list[tuple[str, str]]:
    """The table and column each part of a foreign key points to, by name; a model may refer to a column by its key."""
    tables = constraint.parent.metadata.tables if constraint.parent is not None else {}
    result = []
    for table_name, _, column in (element.target_fullname.rpartition(".") for element in constraint.elements):
        table = tables.get(table_name)
        result.append((table_name, table.columns[column].name if table is not None and column in table.columns else column))
    return result


def _referenced_tables(constraint: ForeignKeyConstraint) -> set[str]:
    """The tables a foreign key points to, by name."""
    return {table_name for table_name, _ in _remote_columns(constraint)}


def _with_detached_foreign_keys(
    connection: Connection,
    operations: Sequence[ops.MigrateOperation],
    own_tables: Collection[str],
) -> list[ops.MigrateOperation]:
    """Take a foreign key off while the key it points to is replaced or a column at either end changes type.

    数据库不允许删掉外键指向的唯一约束或索引，也不允许外键两端的类型有一刻不相容。所以先拿掉外键，改完再原样加回。
    加回时要检查全表数据：MySQL 连 INTEGER 换 BIGINT 都要拿掉，PostgreSQL 只有换成另一种类型（数字换文字）才要。
    别的 App 的表上的外键管不到：两个 App 的迁移各自执行，没有办法夹在中间。
    """
    old_names = {operation.new_table_name: operation.table_name for operation in operations if isinstance(operation, ops.RenameTableOp)}
    new_names = {old: new for new, old in old_names.items()}
    retyped: set[tuple[str, str]] = set()
    replaced: set[tuple[str, frozenset[str]]] = set()
    handled: set[tuple[str, str]] = set()
    for operation in operations:
        if not isinstance(operation, ops.ModifyTableOps):
            continue
        table_name = old_names.get(operation.table_name, operation.table_name)
        for child in operation.ops:
            if isinstance(child, ops.AlterColumnOp) and child.modify_type is not None:
                if is_mysql(connection.dialect) or not _same_kind(child.existing_type, child.modify_type):
                    retyped.add((table_name, child.column_name))
            elif isinstance(child, ops.DropIndexOp) and child.to_index().unique:
                replaced.add((table_name, frozenset(column.name for column in child.to_index().columns)))
            elif isinstance(child, ops.DropConstraintOp) and child.constraint_type == "unique":
                replaced.add((table_name, frozenset(column.name for column in cast(UniqueConstraint, child.to_constraint()).columns)))
            elif isinstance(child, ops.DropConstraintOp):
                handled.add((table_name, str(child.constraint_name)))
    if not retyped and not replaced:
        return list(operations)

    dropped = {operation.table_name for operation in operations if isinstance(operation, ops.DropTableOp)}
    result = list(operations)
    for table_name in sorted(
        name for name in sqlalchemy_inspect(connection).get_table_names() if new_names.get(name, name) in own_tables and name not in dropped
    ):
        table = Table(table_name, MetaData(), autoload_with=connection)
        for constraint in sorted(table.foreign_key_constraints, key=lambda item: str(item.name)):
            remote = _remote_columns(constraint)
            referenced = remote[0][0]
            columns = {(table_name, column) for column in constraint.column_keys} | {(referenced, column) for _, column in remote}
            if (table_name, constraint.name) in handled or (
                retyped.isdisjoint(columns) and (referenced, frozenset(column for _, column in remote)) not in replaced
            ):
                continue
            restored = ops.CreateForeignKeyOp.from_constraint(constraint)
            restored.source_table = new_names.get(table_name, table_name)
            restored.referent_table = new_names.get(referenced, referenced)
            result.append(ops.ModifyTableOps(table_name, [ops.DropConstraintOp.from_constraint(constraint)]))
            result.append(ops.ModifyTableOps(restored.source_table, [restored]))
    return result


def _same_kind(old: Any, new: Any) -> bool:
    """Whether two column types only differ in size, such as INTEGER and BIGINT."""
    return getattr(old, "_type_affinity", None) is getattr(new, "_type_affinity", None)


def _ordered_around_other_tables(operations: Sequence[ops.MigrateOperation]) -> list[ops.MigrateOperation]:
    """Remove foreign keys first, then drop, rename, change and create tables, and add foreign keys to existing tables last.

    降级是同一串操作倒过来，所以这个顺序两个方向都成立：外键总是最先拿掉、最后加回，中间怎么改都不会被它挡住。
    新表的外键写在 CREATE TABLE 里，它指向的列可能是这次才加、才改名或才变成唯一的，所以新表排在已有的表改完之后。
    """
    created = {operation.table_name for operation in operations if isinstance(operation, ops.CreateTableOp)}
    dropped = {operation.table_name for operation in operations if isinstance(operation, ops.DropTableOp)}
    old_names = {operation.new_table_name: operation.table_name for operation in operations if isinstance(operation, ops.RenameTableOp)}
    detached: list[ops.MigrateOperation] = []
    drops: list[ops.MigrateOperation] = []
    renames: list[ops.MigrateOperation] = []
    rest: list[ops.MigrateOperation] = []
    creations: list[ops.MigrateOperation] = []
    attached: list[ops.MigrateOperation] = []
    indexes: dict[str, list[ops.MigrateOperation]] = {name: [] for name in dropped}
    for operation in operations:
        if isinstance(operation, ops.ModifyTableOps):
            leaving = [child for child in operation.ops if isinstance(child, ops.DropConstraintOp) and child.constraint_type == "foreignkey"]
            coming = [child for child in operation.ops if isinstance(child, ops.CreateForeignKeyOp)]
            others = [child for child in operation.ops if child not in leaving and child not in coming]
            # This happens before the table is renamed.
            old_name = old_names.get(operation.table_name, operation.table_name)
            for child in leaving:
                child.table_name = old_name
            for target, table_name, children in (
                (detached, old_name, leaving),
                (creations if operation.table_name in created else indexes.get(operation.table_name, rest), operation.table_name, others),
                (attached, operation.table_name, coming),
            ):
                if children:
                    target.append(ops.ModifyTableOps(table_name, children, schema=operation.schema))
        elif isinstance(operation, ops.DropTableOp):
            drops.append(operation)
        else:
            target = renames if isinstance(operation, ops.RenameTableOp) else creations if isinstance(operation, ops.CreateTableOp) else rest
            target.append(operation)
    # The indexes of a table go right before it, so a downgrade creates them right after the table.
    dropping = [item for drop in drops for item in (*indexes[cast(ops.DropTableOp, drop).table_name], drop)]
    return [*detached, *dropping, *renames, *rest, *creations, *attached]


def _with_constraint_names(connection: Connection, metadata: MetaData, operations: Sequence[ops.MigrateOperation]) -> list[ops.MigrateOperation]:
    """Name the unique constraints and foreign keys that the model leaves unnamed, in the migration only.

    名字写进迁移文件就固定了：每个数据库都一样，以后改名也不跟着变，所以比较模型和数据库时只看列，不看名字。
    没有名字的约束，SQLite 上删不掉，其他数据库上不能降级。接管已有的表时照抄数据库里的名字，空库重放才会得到同一个。
    """
    inspector = sqlalchemy_inspect(connection)
    taken = {name.casefold() for name in (*inspector.get_table_names(), *_declared_names(metadata))}
    taken.update(str(item["name"]).casefold() for items in inspector.get_multi_indexes().values() for item in items)
    unique, foreign = inspector.get_multi_unique_constraints(), inspector.get_multi_foreign_keys()
    existing = {
        **{("uq", table, tuple(item["column_names"])): item["name"] for (_, table), items in unique.items() for item in items if item["name"]},
        **{
            ("fk", table, tuple(item["constrained_columns"])): item["name"] for (_, table), items in foreign.items() for item in items if item["name"]
        },
    }
    taken.update(name.casefold() for name in existing.values())
    adopted = {operation.table_name for operation in operations if isinstance(operation, ops.CreateTableOp)}

    def named(prefix: str, table: str, columns: Sequence[str]) -> str:
        name = f"{prefix}_{table}_{'_'.join(columns)}"
        attempt = 0
        while (attempt == 0 and len(name) > _MAX_NAME_LENGTH) or name.casefold() in taken:
            digest = hashlib.sha256(f"{prefix}.{table}.{','.join(columns)}.{attempt}".encode()).hexdigest()[:8]
            name = f"{prefix}_{table}_{'_'.join(columns)}"[: _MAX_NAME_LENGTH - 9] + f"_{digest}"
            attempt += 1
        taken.add(name.casefold())
        return name

    def with_names(operation: ops.MigrateOperation) -> ops.MigrateOperation:
        if isinstance(operation, ops.ModifyTableOps):
            return ops.ModifyTableOps(operation.table_name, [with_names(child) for child in operation.ops], schema=operation.schema)
        if isinstance(operation, ops.DropConstraintOp):
            taken.discard(str(operation.constraint_name).casefold())
        elif isinstance(operation, ops.CreateUniqueConstraintOp) and operation.constraint_name is None:
            operation.constraint_name = named("uq", operation.table_name, operation.columns)
        elif isinstance(operation, ops.CreateForeignKeyOp) and operation.constraint_name is None:
            present = existing.get(("fk", operation.source_table, tuple(operation.local_cols))) if operation.source_table in adopted else None
            operation.constraint_name = present or named("fk", operation.source_table, operation.local_cols)
        elif isinstance(operation, ops.CreateTableOp):
            table = operation.to_table()
            for constraint in sorted(table.constraints, key=lambda item: ",".join(column.name for column in getattr(item, "columns", ()))):
                if constraint.name is None and isinstance(constraint, UniqueConstraint | ForeignKeyConstraint):
                    prefix = "uq" if isinstance(constraint, UniqueConstraint) else "fk"
                    columns = tuple(column.name for column in constraint.columns)
                    constraint.name = existing.get((prefix, table.name, columns)) or named(prefix, table.name, columns)
            return ops.CreateTableOp.from_table(table, _namespace_metadata=operation._namespace_metadata)
        return operation

    return [with_names(operation) for operation in operations]


def _declared_names(metadata: MetaData) -> list[str]:
    """Every constraint and index name the models state themselves."""
    return [str(item.name) for table in metadata.tables.values() for item in (*table.constraints, *table.indexes) if item.name is not None]


def _table_shapes_match(
    old_table: Table,
    new_table: Table,
    connection: Connection,
    *,
    disappearing: Collection[str],
    appearing: Collection[str],
) -> bool:
    """Compare logical table structure while ignoring the table identity itself.

    外键指向的表也可能在同一次改名：旧表指向一张要消失的表、新表指向一张新出现的表，就当作可能相同，由使用者确认。
    """
    context = MigrationContext.configure(connection)
    stored = stored_form(connection, new_table, existing=old_table.name)
    old_columns, new_columns = tuple(old_table.columns), tuple(stored.columns.values())
    if tuple((column.name, column.nullable) for column in old_columns) != tuple((column.name, column.nullable) for column in new_columns):
        return False
    if any(
        column_type_changed(old, new, connection.dialect) or column_default_changed(context, old, new)
        for old, new in zip(old_columns, new_columns, strict=True)
    ):
        return False
    if tuple(column.name for column in old_table.primary_key.columns) != tuple(column.name for column in new_table.primary_key.columns):
        return False
    if not _keys_match(old_table, new_table, connection):
        return False

    def foreign_key_shapes(table: Table, moving: Collection[str]) -> set[tuple[Any, ...]]:
        return {
            (
                tuple(column.name for column in constraint.columns),
                tuple(("" if name in moving else name, column) for name, column in _remote_columns(constraint)),
                constraint.ondelete,
                constraint.onupdate,
            )
            for constraint in table.foreign_key_constraints
        }

    if foreign_key_shapes(old_table, disappearing) != foreign_key_shapes(new_table, appearing):
        return False

    old_checks = {
        normalized_check(constraint.sqltext).replace(old_table.name.casefold(), new_table.name.casefold())
        for constraint in old_table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    return old_checks == set(stored.checks.values())


def _keys_match(old_table: Table, new_table: Table, connection: Connection) -> bool:
    """Compare the indexes and unique constraints of a reflected table with a model's, by their columns."""

    def index_columns(table: Table, *, unique: bool) -> set[tuple[str, ...]]:
        return {tuple(column.name for column in index.columns) for index in table.indexes if bool(index.unique) is unique}

    def constraint_columns(table: Table) -> set[tuple[str, ...]]:
        return {tuple(column.name for column in constraint.columns) for constraint in table.constraints if isinstance(constraint, UniqueConstraint)}

    old_indexes, new_indexes = index_columns(old_table, unique=False), index_columns(new_table, unique=False)
    old_unique, new_unique = index_columns(old_table, unique=True), index_columns(new_table, unique=True)
    old_constraints, new_constraints = constraint_columns(old_table), constraint_columns(new_table)
    if not is_mysql(connection.dialect):
        return (old_indexes, old_unique, old_constraints) == (new_indexes, new_unique, new_constraints)
    # MySQL reports a unique constraint as a unique index, and adds an index for a foreign key that has none.
    implicit = {tuple(column.name for column in constraint.columns) for constraint in old_table.foreign_key_constraints}
    same_unique = (old_unique | old_constraints) == (new_unique | new_constraints)
    return same_unique and new_indexes <= old_indexes <= (new_indexes | implicit)


def _table_object_reconciliation(
    old_table: Table,
    new_table: Table,
    connection: Connection,
    renamed: Mapping[str, str],
) -> list[ops.MigrateOperation]:
    """Recreate named indexes/constraints whose name followed the old table."""
    dialect = connection.dialect
    operations: list[ops.MigrateOperation] = []
    old_indexes = {(tuple(column.name for column in index.columns), bool(index.unique)): index for index in old_table.indexes}
    new_indexes = {(tuple(column.name for column in index.columns), bool(index.unique)): index for index in new_table.indexes}
    new_unique = {tuple(column.name for column in item.columns): item for item in new_table.constraints if isinstance(item, UniqueConstraint)}
    foreign_keys = {constraint.name for constraint in old_table.foreign_key_constraints}
    for key, old_index in old_indexes.items():
        # On MySQL a unique constraint is reflected as an index, and a foreign key's own index is not in the model.
        new_item = new_indexes.get(key) or (new_unique.get(key[0]) if key[1] else None)
        if new_item is None and is_mysql(dialect):
            continue
        if new_item is None:
            raise RuntimeError(f"Index {old_index.name!r} of renamed table {old_table.name!r} has no counterpart in the model.")
        if old_index.name == new_item.name:
            continue
        if isinstance(new_item, UniqueConstraint) and new_item.name is None:
            continue
        if old_index.name is None or new_item.name is None:
            raise MigrationRenameConflict(f"Cannot safely reconcile an unnamed index while renaming {old_table.name!r}.")
        replacement = ops.CreateIndexOp.from_index(new_item) if isinstance(new_item, Index) else ops.AddConstraintOp.from_constraint(new_item)
        if is_mysql(dialect) and old_index.name in foreign_keys:
            # The index MySQL made for a foreign key carries its name, and goes away by itself once another one fits.
            operations.append(replacement)
            continue
        drop = ops.DropIndexOp.from_index(old_index)
        drop.table_name = new_table.name
        # MySQL refuses to drop the only index a foreign key can use, so there the new one comes first.
        operations.extend((replacement, drop) if is_mysql(dialect) else (drop, replacement))

    stored_checks = stored_form(connection, new_table, existing=old_table.name).checks
    old_constraints = {
        _constraint_shape(constraint, old_table, new_table.name, renamed=renamed): constraint
        for constraint in old_table.constraints
        if not isinstance(constraint, PrimaryKeyConstraint)
    }
    new_constraints = {
        _constraint_shape(constraint, new_table, new_table.name, stored_checks): constraint
        for constraint in new_table.constraints
        if not isinstance(constraint, PrimaryKeyConstraint)
    }
    for key, old_constraint in old_constraints.items():
        new_constraint = new_constraints[key]
        if old_constraint.name == new_constraint.name:
            continue
        if old_constraint.name is None or new_constraint.name is None:
            continue
        operations.extend(
            (
                ops.DropConstraintOp(
                    str(old_constraint.name),
                    new_table.name,
                    type_=_constraint_type(old_constraint),
                    schema=new_table.schema,
                    _reverse=ops.AddConstraintOp.from_constraint(old_constraint),
                ),
                ops.AddConstraintOp.from_constraint(new_constraint),
            )
        )

    if old_table.primary_key.name != new_table.primary_key.name and all(
        name is not None for name in (old_table.primary_key.name, new_table.primary_key.name)
    ):
        raise MigrationRenameConflict(f"Named primary key changes while renaming {old_table.name!r}; split the operations manually.")
    return operations


def _constraint_shape(
    constraint: Constraint,
    table: Table,
    normalized_table_name: str,
    stored_checks: Mapping[CheckConstraint, str] = MappingProxyType({}),
    renamed: Mapping[str, str] = MappingProxyType({}),
) -> tuple[Any, ...]:
    """Describe a non-PK constraint without its generated name."""
    columns = tuple(column.name for column in getattr(constraint, "columns", ()))
    if isinstance(constraint, UniqueConstraint):
        return ("unique", columns)
    if isinstance(constraint, CheckConstraint):
        expression = stored_checks.get(constraint, normalized_check(constraint.sqltext)).replace(
            table.name.casefold(),
            normalized_table_name.casefold(),
        )
        return ("check", expression)
    if isinstance(constraint, ForeignKeyConstraint):
        remote = tuple((renamed.get(name, name), column) for name, column in _remote_columns(constraint))
        return (
            "foreignkey",
            columns,
            remote,
            constraint.ondelete,
            constraint.onupdate,
        )
    return (type(constraint).__name__, columns)


def _constraint_type(constraint: Constraint) -> str:
    """Return Alembic's standard DROP CONSTRAINT type name."""
    if isinstance(constraint, UniqueConstraint):
        return "unique"
    if isinstance(constraint, CheckConstraint):
        return "check"
    if isinstance(constraint, ForeignKeyConstraint):
        return "foreignkey"
    raise MigrationRenameConflict(f"Unsupported named constraint type during table rename: {type(constraint).__name__}.")


def _resolve_column_intent(
    connection: Connection,
    operations: list[ops.MigrateOperation],
    interaction: MigrationInteraction,
) -> list[ops.MigrateOperation]:
    """Replace confirmed add/drop column pairs and confirm unmatched deletion."""
    operations = _merge_modify_table_operations(operations)
    resolved: list[ops.MigrateOperation] = []
    for operation in operations:
        if not isinstance(operation, ops.ModifyTableOps):
            resolved.append(operation)
            continue
        adds = [child for child in operation.ops if isinstance(child, ops.AddColumnOp)]
        drops = [child for child in operation.ops if isinstance(child, ops.DropColumnOp)]
        if not drops:
            resolved.append(operation)
            continue

        mappings: dict[str, ops.AddColumnOp] = {}
        available_adds = list(adds)
        for drop in drops:
            selected: ops.AddColumnOp | None = None
            if len(drops) == 1 and len(available_adds) == 1:
                candidate = available_adds[0]
                if interaction.confirm(
                    gettext(
                        "Treat column %(column)s as renamed to %(new)s?",
                        column=f"{operation.table_name}.{drop.column_name}",
                        new=candidate.column.name,
                    ),
                    default=False,
                ):
                    selected = candidate
            elif available_adds:
                choices = (
                    *(str(candidate.column.name) for candidate in available_adds),
                    "not a rename",
                )
                choice = interaction.choose(
                    gettext("Choose the new column for %(column)s.", column=f"{operation.table_name}.{drop.column_name}"),
                    choices,
                )
                if choice != "not a rename":
                    selected = next(
                        (candidate for candidate in available_adds if candidate.column.name == choice),
                        None,
                    )
                    if selected is None:
                        raise ValueError(f"Unknown column rename selection: {choice!r}.")
            if selected is not None:
                mappings[drop.column_name] = selected
                available_adds.remove(selected)

        for drop in drops:
            if drop.column_name in mappings:
                continue
            full_name = f"{operation.table_name}.{drop.column_name}"
            answer = _enter_exact(
                interaction,
                gettext(
                    "Deleting column %(column)s removes its data. Enter %(name)s to confirm",
                    column=repr(full_name),
                    name=full_name,
                ),
            )
            if answer != full_name:
                raise MigrationDeletionCancelled(f"Deletion of column {full_name!r} was not confirmed.")

        if not mappings:
            resolved.append(operation)
            continue
        rewritten_children: list[ops.MigrateOperation] = []
        inserted: set[str] = set()
        mapped_add_ids = {id(add) for add in mappings.values()}
        old_name_by_add_id = {id(add): old_name for old_name, add in mappings.items()}
        for child in operation.ops:
            if isinstance(child, ops.DropColumnOp) and child.column_name in mappings:
                if child.column_name not in inserted:
                    rewritten_children.append(
                        _rename_column_operation(
                            connection,
                            operation.table_name,
                            operation.schema,
                            child,
                            mappings[child.column_name],
                        )
                    )
                    inserted.add(child.column_name)
                continue
            if isinstance(child, ops.AddColumnOp) and id(child) in mapped_add_ids:
                old_name = old_name_by_add_id[id(child)]
                if old_name not in inserted:
                    dropped = next(item for item in drops if item.column_name == old_name)
                    rewritten_children.append(
                        _rename_column_operation(
                            connection,
                            operation.table_name,
                            operation.schema,
                            dropped,
                            child,
                        )
                    )
                    inserted.add(old_name)
                continue
            rewritten_children.append(child)
        dependency_drops = [child for child in rewritten_children if isinstance(child, (ops.DropIndexOp, ops.DropConstraintOp))]
        column_renames = [child for child in rewritten_children if isinstance(child, ops.AlterColumnOp) and child.modify_name is not None]
        remaining_children = [child for child in rewritten_children if child not in dependency_drops and child not in column_renames]
        _append_modify_segments(
            resolved,
            operation.table_name,
            operation.schema,
            [*dependency_drops, *column_renames, *remaining_children],
        )
    return resolved


def _enter_exact(
    interaction: MigrationInteraction,
    prompt: str,
) -> str:
    """Require exact-entry support only when a destructive path is selected."""
    if not isinstance(interaction, ExactMigrationInteraction):
        raise MigrationInteractionRequired("This deletion requires an interactive terminal with exact text confirmation.")
    return interaction.enter(prompt)


def _merge_modify_table_operations(
    operations: list[ops.MigrateOperation],
) -> list[ops.MigrateOperation]:
    """Join Alembic's separate column/index containers before rename ordering."""
    children_by_table: dict[
        tuple[str | None, str],
        list[ops.MigrateOperation],
    ] = {}
    for operation in operations:
        if isinstance(operation, ops.ModifyTableOps):
            children_by_table.setdefault(
                (operation.schema, operation.table_name),
                [],
            ).extend(operation.ops)

    merged: list[ops.MigrateOperation] = []
    emitted: set[tuple[str | None, str]] = set()
    for operation in operations:
        if not isinstance(operation, ops.ModifyTableOps):
            merged.append(operation)
            continue
        key = (operation.schema, operation.table_name)
        if key in emitted:
            continue
        merged.append(
            ops.ModifyTableOps(
                operation.table_name,
                children_by_table[key],
                schema=operation.schema,
            )
        )
        emitted.add(key)
    return merged


def _append_modify_segments(
    operations: list[ops.MigrateOperation],
    table_name: str,
    schema: str | None,
    children: list[ops.MigrateOperation],
) -> None:
    """Keep index/constraint work outside the batch that renames a column."""
    buffered: list[ops.MigrateOperation] = []

    def flush() -> None:
        if not buffered:
            return
        operations.append(
            ops.ModifyTableOps(
                table_name,
                tuple(buffered),
                schema=schema,
            )
        )
        buffered.clear()

    for child in children:
        if isinstance(child, ops.AlterColumnOp) and child.modify_name is not None:
            flush()
            operations.append(
                ops.ModifyTableOps(
                    table_name,
                    (child,),
                    schema=schema,
                )
            )
        else:
            buffered.append(child)
    flush()


def _rename_column_operation(
    connection: Connection,
    table_name: str,
    schema: str | None,
    dropped: ops.DropColumnOp,
    added: ops.AddColumnOp,
) -> ops.AlterColumnOp:
    """Build one standard ALTER COLUMN using reflected old and current new values."""
    old_column = dropped.to_column()
    new_column = added.column
    context = MigrationContext.configure(connection)
    old_default = old_column.server_default
    new_default = new_column.server_default
    stored_column = stored_form(connection, new_column.table, existing=table_name).columns[str(new_column.name)]
    return ops.AlterColumnOp(
        table_name,
        dropped.column_name,
        schema=schema,
        existing_type=old_column.type,
        existing_nullable=old_column.nullable,
        existing_server_default=old_default,
        existing_comment=old_column.comment,
        modify_name=str(new_column.name),
        modify_type=new_column.type if column_type_changed(old_column, stored_column, connection.dialect) else None,
        modify_nullable=(new_column.nullable if old_column.nullable != new_column.nullable else None),
        modify_server_default=new_default if column_default_changed(context, old_column, stored_column) else False,
        modify_comment=(new_column.comment if old_column.comment != new_column.comment else False),
    )


def _reverse_upgrade_ops(upgrade_ops: ops.UpgradeOps) -> ops.DowngradeOps:
    """Build explicit reverse operations, including Alembic's non-reversible rename."""
    return ops.DowngradeOps(ops=[_reverse_operation(operation) for operation in reversed(upgrade_ops.ops)])


def _reverse_operation(operation: ops.MigrateOperation) -> ops.MigrateOperation:
    """Reverse standard operations while preserving table and column names."""
    if isinstance(operation, ops.RenameTableOp):
        return ops.RenameTableOp(
            operation.new_table_name,
            operation.table_name,
            schema=operation.schema,
        )
    if isinstance(operation, ops.ModifyTableOps):
        return ops.ModifyTableOps(
            operation.table_name,
            [_reverse_operation(child) for child in reversed(operation.ops)],
            schema=operation.schema,
        )
    if isinstance(operation, ops.AlterColumnOp) and operation.modify_name is not None:
        return _reverse_column_rename(operation)
    return operation.reverse()


def _reverse_column_rename(operation: ops.AlterColumnOp) -> ops.AlterColumnOp:
    """Reverse Alembic's column rename while restoring every prior attribute."""
    new_name = operation.modify_name
    if new_name is None:
        raise RuntimeError("Column rename reverse requires the modified name.")
    return ops.AlterColumnOp(
        operation.table_name,
        new_name,
        schema=operation.schema,
        existing_type=operation.modify_type or operation.existing_type,
        existing_nullable=(operation.modify_nullable if operation.modify_nullable is not None else operation.existing_nullable),
        existing_server_default=cast(
            Any,
            operation.modify_server_default if operation.modify_server_default is not False else operation.existing_server_default,
        ),
        existing_comment=cast(
            str | None,
            operation.modify_comment if operation.modify_comment is not False else operation.existing_comment,
        ),
        modify_name=operation.column_name,
        modify_type=(operation.existing_type if operation.modify_type is not None else None),
        modify_nullable=(operation.existing_nullable if operation.modify_nullable is not None else None),
        modify_server_default=(operation.existing_server_default if operation.modify_server_default is not False else False),
        modify_comment=(operation.existing_comment if operation.modify_comment is not False else False),
    )


def _order_table_operations(
    connection: Connection,
    metadata: MigrationMetadata,
    state: MigrationState,
    operations: Sequence[ops.MigrateOperation],
) -> tuple[ops.MigrateOperation, ...]:
    """Stabilize Alembic's set-based create/drop output with real FK order."""
    create_order = {table.name: index for index, table in enumerate(metadata.managed_tables)}
    create_operations = sorted(
        (operation for operation in operations if isinstance(operation, ops.CreateTableOp)),
        key=lambda operation: create_order[operation.table_name],
    )

    reflected = MetaData()
    reflected.reflect(
        connection,
        only=[table_name for table_name, ownership in state.schema_registry.items() if ownership.managed],
    )
    drop_order = {table.name: index for index, table in enumerate(reversed(reflected.sorted_tables))}
    drop_operations = sorted(
        (operation for operation in operations if isinstance(operation, ops.DropTableOp)),
        key=lambda operation: drop_order[operation.table_name],
    )
    create_iterator = iter(create_operations)
    drop_iterator = iter(drop_operations)
    return tuple(
        next(create_iterator)
        if isinstance(operation, ops.CreateTableOp)
        else next(drop_iterator)
        if isinstance(operation, ops.DropTableOp)
        else operation
        for operation in operations
    )


def _free_foreign_key_indexes(connection: Connection, operations: Sequence[ops.MigrateOperation]) -> tuple[ops.MigrateOperation, ...]:
    """On MySQL, take a foreign key off its table while the index it uses is dropped or replaced.

    MySQL 不允许删掉外键正在用的索引（错误 1553），而 Alembic 总是先删索引。要删的外键提到最前面；要保留的外键先拿掉，
    等索引换好再加回来，没有别的索引可用时 MySQL 会自己补一个。

    MySQL 自己补的索引与外键同名，外键删掉后它还在，下次生成迁移会当成多余的索引，所以跟外键一起删。
    """
    dropped_tables = {operation.table_name for operation in operations if isinstance(operation, ops.DropTableOp)}
    result: list[ops.MigrateOperation] = []
    for operation in _merge_modify_table_operations(list(operations)):
        if (
            not isinstance(operation, ops.ModifyTableOps)
            or operation.table_name in dropped_tables
            or not any(isinstance(child, ops.DropIndexOp | ops.DropConstraintOp) for child in operation.ops)
        ):
            result.append(operation)
            continue
        table = Table(operation.table_name, MetaData(), schema=operation.schema, autoload_with=connection)
        foreign_drops = [child for child in operation.ops if isinstance(child, ops.DropConstraintOp) and child.constraint_type == "foreignkey"]
        dropped_names = {child.constraint_name for child in foreign_drops}
        others = [*_drop_left_over_indexes(table, operation.ops, dropped_names), *(child for child in operation.ops if child not in foreign_drops)]
        dropped_indexes = {
            str(child.index_name if isinstance(child, ops.DropIndexOp) else child.constraint_name)
            for child in others
            if isinstance(child, ops.DropIndexOp) or (isinstance(child, ops.DropConstraintOp) and child.constraint_type == "unique")
        }
        if not dropped_indexes:
            result.append(operation)
            continue
        kept_keys = [tuple(column.name for column in table.primary_key.columns)]
        kept_keys.extend(tuple(column.name for column in index.columns) for index in table.indexes if index.name not in dropped_indexes)
        affected = [
            constraint
            for constraint in table.foreign_key_constraints
            if constraint.name not in dropped_names
            and not any(key[: len(constraint.column_keys)] == tuple(constraint.column_keys) for key in kept_keys)
        ]
        affected.sort(key=lambda constraint: str(constraint.name))
        result.append(
            ops.ModifyTableOps(
                operation.table_name,
                [
                    *foreign_drops,
                    *(ops.DropConstraintOp.from_constraint(constraint) for constraint in affected),
                    *others,
                    *(ops.AddConstraintOp.from_constraint(constraint) for constraint in affected),
                ],
                schema=operation.schema,
            )
        )
    return tuple(result)


def _downgrade_for_mysql(connection: Connection, upgrade: ops.UpgradeOps, downgrade: ops.DowngradeOps) -> ops.DowngradeOps:
    """Handle the indexes MySQL makes and drops for foreign keys on its own, which the upgrade does not mention.

    升级加了索引，MySQL 会删掉它为外键自己补的那个，新索引就成了外键唯一能用的，降级直接删会报错误 1553：先拿掉外键，最后再加回。
    升级给已有的列加了外键，MySQL 会补一个同名索引，拿掉外键后它还在：降级时一起删。
    """
    old_names = {operation.new_table_name: operation.table_name for operation in upgrade.ops if isinstance(operation, ops.RenameTableOp)}

    def stored_name(name: str) -> str:
        """The name the table has in the database, where the upgrade has not run yet."""
        return old_names.get(name, name)

    changes = [
        (stored_name(operation.table_name), child)
        for operation in upgrade.ops
        if isinstance(operation, ops.ModifyTableOps)
        for child in operation.ops
    ]
    handled = {child.constraint_name for _, child in changes if isinstance(child, ops.DropConstraintOp)}
    created = {operation.table_name for operation in upgrade.ops if isinstance(operation, ops.CreateTableOp)}
    existing = set(sqlalchemy_inspect(connection).get_table_names()) - created
    result: list[ops.MigrateOperation] = []
    # The table a foreign key points to may get its old name back only at the end.
    restored: list[ops.MigrateOperation] = []
    # One table may change in several steps; a foreign key that is off for one of them is off for the others.
    off: set[tuple[str, object]] = set()
    for forward, backward in zip(reversed(upgrade.ops), downgrade.ops, strict=True):
        if (
            not isinstance(forward, ops.ModifyTableOps)
            or not isinstance(backward, ops.ModifyTableOps)
            or stored_name(forward.table_name) not in existing
        ):
            result.append(backward)
            continue
        table = Table(stored_name(forward.table_name), MetaData(), autoload_with=connection)
        own_changes = [child for name, child in changes if name == table.name]
        foreign_names = {constraint.name for constraint in table.foreign_key_constraints}
        lasting = [tuple(column.name for column in table.primary_key.columns), *map(_added_key_columns, own_changes)]
        # MySQL replaces an index it made itself, by one it makes for a foreign key over the same or more columns too.
        replaceable = [tuple(child.local_cols) for child in own_changes if isinstance(child, ops.CreateForeignKeyOp)]
        for index in table.indexes:
            (replaceable if index.name in foreign_names else lasting).append(tuple(column.name for column in index.columns))
        columns = {*table.columns.keys(), *(child.modify_name for child in own_changes if isinstance(child, ops.AlterColumnOp))}
        last_with = {tuple(child.local_cols): child for child in own_changes if isinstance(child, ops.CreateForeignKeyOp)}
        made = [
            child
            for local, child in last_with.items()
            if child in forward.ops
            and not columns.isdisjoint(local)
            and not any(key[: len(local)] == local for key in lasting)
            and not any(key[: len(local)] == local and key != local for key in replaceable)
        ]
        added = [*filter(None, map(_added_key_columns, forward.ops)), *(tuple(child.local_cols) for child in made)]
        affected = sorted(
            (
                constraint
                for constraint in table.foreign_key_constraints
                if constraint.name not in handled
                and (table.name, constraint.name) not in off
                and any(key[: len(constraint.column_keys)] == tuple(constraint.column_keys) for key in added)
            ),
            key=lambda constraint: str(constraint.name),
        )
        off.update((table.name, constraint.name) for constraint in affected)
        left_over = [ops.DropIndexOp(str(child.constraint_name), forward.table_name, schema=forward.schema) for child in made]
        taken_off = [ops.DropConstraintOp(str(constraint.name), backward.table_name, type_="foreignkey") for constraint in affected]
        children = [*taken_off, *backward.ops, *left_over]
        result.append(ops.ModifyTableOps(backward.table_name, children, schema=backward.schema))
        if affected:
            additions = [ops.AddConstraintOp.from_constraint(constraint) for constraint in affected]
            restored.append(ops.ModifyTableOps(table.name, additions, schema=backward.schema))
    return ops.DowngradeOps(ops=[*result, *restored])


def _added_key_columns(operation: ops.MigrateOperation) -> tuple[str, ...]:
    """The columns of the index or unique constraint an operation adds; empty for any other operation."""
    if isinstance(operation, ops.CreateIndexOp):
        return tuple(column.name for column in operation.to_index().columns)
    return tuple(operation.columns) if isinstance(operation, ops.CreateUniqueConstraintOp) else ()


def _drop_left_over_indexes(table: Table, children: Sequence[ops.MigrateOperation], dropped_keys: Collection[object]) -> list[ops.DropIndexOp]:
    """Drop the index MySQL made for a foreign key that goes away while its columns stay.

    同样的列上换一个外键时不用管，MySQL 会换掉自己补的索引；列也一起删掉时，索引跟着列走。
    列在同一次改名时，这里还只看得到旧的列被删掉，所以索引会留下来，下一次生成迁移才删；不影响使用。
    """
    created_keys = {tuple(child.local_cols) for child in children if isinstance(child, ops.CreateForeignKeyOp)}
    dropped_columns = {child.column_name for child in children if isinstance(child, ops.DropColumnOp)}
    already_dropped = {child.index_name for child in children if isinstance(child, ops.DropIndexOp)}
    columns = {constraint.name: tuple(constraint.column_keys) for constraint in table.foreign_key_constraints if constraint.name in dropped_keys}
    return [
        ops.DropIndexOp.from_index(index)
        for index in table.indexes
        if index.name in columns
        and index.name not in already_dropped
        and columns[index.name] not in created_keys
        and not dropped_columns.issuperset(columns[index.name])
    ]


def _validate_state(project: MigrationProject, state: MigrationState) -> None:
    """Require a coherent owner and source revision before autogenerate."""
    if state.is_partial:
        raise MigrationStateRecoveryRequired("Oldman migration state is only partially present; run the controlled migrate recovery flow.")

    graph = load_migration_graph(project, config=build_alembic_config(project))
    source_heads = frozenset(revision.revision for revision in graph.heads)
    if state.is_complete:
        state.require_current_owner(project)
        if frozenset(state.revisions) != source_heads:
            raise MigrationRevisionStateError("The database is not at the current project migration heads; run oldman db migrate first.")
    elif source_heads:
        raise MigrationRevisionStateError("The database has no Oldman migration state but the project has revisions; run oldman db migrate first.")


def _include_table(
    table_name: str,
    current_by_name: Mapping[str, Any],
    state: MigrationState,
) -> bool:
    """Include current managed models and formerly managed Registry tables only."""
    if table_name in INTERNAL_TABLE_NAMES:
        return False
    current = current_by_name.get(table_name)
    if current is not None:
        return bool(current.managed)
    ownership = state.schema_registry.get(table_name)
    return ownership is not None and ownership.managed


def _group_operations(
    project: MigrationProject,
    metadata: MigrationMetadata,
    state: MigrationState,
    operations: Sequence[ops.MigrateOperation],
) -> SchemaChanges:
    """Assign full-tree operations without changing their dependency order."""
    known_labels = frozenset(project.apps.labels)
    grouped: dict[str, list[ops.MigrateOperation]] = {}
    summaries: list[OperationSummary] = []
    for operation in operations:
        for app_label, owned_operation in _owned_operations(operation, metadata, state):
            if app_label not in known_labels:
                raise RuntimeError(f"Schema operation belongs to unregistered App {app_label!r}.")
            grouped.setdefault(app_label, []).append(owned_operation)
            summaries.append(_summarize(owned_operation))

    by_app: dict[str, AppSchemaChanges] = {}
    for app_label in sorted(grouped):
        app_operations = grouped[app_label]
        app_summaries = tuple(summary for summary in summaries if summary.operation in app_operations)
        by_app[app_label] = AppSchemaChanges(
            app_label=app_label,
            upgrade_ops=ops.UpgradeOps(ops=app_operations),
            summaries=app_summaries,
        )
    return SchemaChanges(
        by_app=MappingProxyType(by_app),
        summaries=tuple(summaries),
    )


def _owned_operations(
    operation: ops.MigrateOperation,
    metadata: MigrationMetadata,
    state: MigrationState,
) -> tuple[tuple[str, ops.MigrateOperation], ...]:
    """Split the one shared User table where needed; assign ordinary tables directly."""
    table_name = _operation_table_name(operation)
    if table_name is None:
        raise RuntimeError(f"Cannot determine an App owner for Alembic operation {type(operation).__name__}.")
    if metadata.user is not None and table_name == metadata.user.table.name:
        return _owned_user_operations(operation, metadata)

    current = next(
        (item for item in metadata.tables.values() if item.table.name == table_name),
        None,
    )
    if current is not None:
        return ((current.app_label, operation),)
    ownership = state.schema_registry.get(table_name)
    if ownership is not None and ownership.managed:
        return ((ownership.app_label, operation),)
    raise RuntimeError(f"Table {table_name!r} has no managed App owner.")


def _owned_user_operations(
    operation: ops.MigrateOperation,
    metadata: MigrationMetadata,
) -> tuple[tuple[str, ops.MigrateOperation], ...]:
    """Keep Auth core structure separate from the configured User App extension."""
    user = metadata.user
    if user is None:
        raise RuntimeError("User migration metadata is unavailable.")
    if isinstance(operation, ops.CreateTableOp):
        core_items: list[Any] = []
        extension_operations: list[ops.MigrateOperation] = []
        for item in operation.columns:
            if isinstance(item, Column):
                if item.name in user.core.column_names:
                    core_items.append(item)
                else:
                    extension_operations.append(ops.AddColumnOp(operation.table_name, item, schema=operation.schema))
            elif isinstance(item, Constraint):
                if _is_user_core_constraint(item, user.core):
                    core_items.append(item)
                elif not isinstance(item, PrimaryKeyConstraint):
                    extension_operations.append(ops.AddConstraintOp.from_constraint(item))

        core_create = copy.copy(operation)
        core_create.columns = core_items
        result: list[tuple[str, ops.MigrateOperation]] = [(USER_TABLE_OWNER_LABEL, core_create)]
        if extension_operations:
            result.append(
                (
                    user.app_label,
                    ops.ModifyTableOps(
                        operation.table_name,
                        extension_operations,
                        schema=operation.schema,
                    ),
                )
            )
        return tuple(result)

    if isinstance(operation, ops.ModifyTableOps):
        by_owner: dict[str, list[ops.MigrateOperation]] = {}
        for child in operation.ops:
            owner = _user_child_owner(child, metadata)
            by_owner.setdefault(owner, []).append(child)
        return tuple(
            (
                owner,
                ops.ModifyTableOps(
                    operation.table_name,
                    children,
                    schema=operation.schema,
                ),
            )
            for owner, children in by_owner.items()
        )

    return ((USER_TABLE_OWNER_LABEL, operation),)


def _user_child_owner(
    operation: ops.MigrateOperation,
    metadata: MigrationMetadata,
) -> str:
    """Classify a change inside oldman_user by the frozen core contract."""
    user = metadata.user
    if user is None:
        raise RuntimeError("User migration metadata is unavailable.")
    column_name = getattr(operation, "column_name", None)
    if isinstance(operation, ops.AddColumnOp):
        column_name = operation.column.name
    if isinstance(column_name, str):
        return USER_TABLE_OWNER_LABEL if column_name in user.core.column_names else user.app_label

    index_name = getattr(operation, "index_name", None)
    if index_name is not None:
        return USER_TABLE_OWNER_LABEL if str(index_name) in user.core.index_names else user.app_label

    constraint_name = getattr(operation, "constraint_name", None)
    if constraint_name is not None and str(constraint_name) in user.core.check_constraint_names:
        return USER_TABLE_OWNER_LABEL
    reverse = getattr(operation, "_reverse", None)
    columns = tuple(getattr(operation, "columns", ()) or getattr(reverse, "columns", ()))
    normalized_columns = tuple(column if isinstance(column, str) else getattr(column, "name", None) for column in columns)
    if normalized_columns in user.core.unique_column_sets:
        return USER_TABLE_OWNER_LABEL
    return user.app_label


def _is_user_core_constraint(constraint: Constraint, core: Any) -> bool:
    """Recognize only constraints fixed by the Auth table contract."""
    if isinstance(constraint, PrimaryKeyConstraint):
        return tuple(column.name for column in constraint.columns) == core.primary_key_column_names
    if isinstance(constraint, CheckConstraint):
        return constraint.name in core.check_constraint_names
    if isinstance(constraint, UniqueConstraint):
        return tuple(column.name for column in constraint.columns) in core.unique_column_sets
    return False


def _operation_table_name(operation: ops.MigrateOperation) -> str | None:
    """Read the source table carried by standard schema operations."""
    table_name = getattr(operation, "table_name", None)
    if isinstance(table_name, str):
        return table_name
    source_table = getattr(operation, "source_table", None)
    return source_table if isinstance(source_table, str) else None


def _summarize(operation: ops.MigrateOperation) -> OperationSummary:
    """Convert one top-level operation to concise, stable text."""
    table_name = _operation_table_name(operation)
    table_names = (table_name,) if table_name is not None else ()
    if isinstance(operation, ops.CreateTableOp):
        kind = "create_table"
        description = f"create {table_name}"
    elif isinstance(operation, ops.DropTableOp):
        kind = "drop_table"
        description = f"drop {table_name}"
    elif isinstance(operation, ops.ModifyTableOps):
        kind = "alter_table"
        description = f"alter {table_name}"
    else:
        kind = type(operation).__name__
        description = f"update {table_name or 'schema'}"
    return OperationSummary(
        operation=operation,
        kind=kind,
        table_names=table_names,
        description=description,
    )


def _ordered_unique(values: Any) -> tuple[str, ...]:
    """Return unique strings without replacing meaningful operation order."""
    return tuple(dict.fromkeys(values))


__all__ = [
    "AppSchemaChanges",
    "MigrationAdoptionConflict",
    "MigrationDeletionCancelled",
    "MigrationModelChangeRequired",
    "MigrationRenameConflict",
    "MigrationRevisionStateError",
    "MigrationSchemaDriftError",
    "OperationSummary",
    "OwnershipChange",
    "SchemaChanges",
    "collect_schema_changes",
    "resolve_schema_intent",
    "table_structure_errors",
]
