"""Project migration execution, downgrade, and retirement tests."""

from __future__ import annotations

import unittest

from tests.migration_support import HELPERS
from tests.test_oldman_db_makemigrations import (
    _app,
    _joined,
    _project_source,
    _run_project,
)


def _revision(
    revision: str,
    down_revision: str | None,
    branch: str | None,
    upgrade: str,
    downgrade: str,
    *,
    depends_on: str | tuple[str, ...] | None = None,
) -> str:
    """Return one executable standard Alembic revision."""
    return f"""from alembic import op
import sqlalchemy as sa
revision = {revision!r}
down_revision = {down_revision!r}
branch_labels = {(branch,) if branch else None!r}
depends_on = {depends_on!r}
def upgrade() -> None:
{upgrade}
def downgrade() -> None:
{downgrade}
"""


class MigrationCommandTests(unittest.TestCase):
    """Execute standard Alembic branches through the Oldman command boundary."""

    def test_single_app_migrate_applies_its_real_foreign_key_dependency(self) -> None:
        completed = _run_project(
            {
                "accounts/__init__.py": "",
                "accounts/apps.py": _app("accounts"),
                "accounts/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Account(DatabaseModel):
                        __tablename__ = "account"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "accounts/migrations/__init__.py": "",
                "accounts/migrations/a1.py": _revision(
                    "a1",
                    None,
                    "accounts",
                    "    op.create_table('account', sa.Column('id', sa.Integer(), nullable=False), sa.PrimaryKeyConstraint('id'))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('account', 'accounts', TRUE, 'a1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='account'\")\n    op.drop_table('account')",
                ),
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy import ForeignKey
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                        account_id: Mapped[int] = mapped_column(ForeignKey("account.id"))
                """,
                "reports/migrations/__init__.py": "",
                "reports/migrations/r1.py": _revision(
                    "r1",
                    None,
                    "reports",
                    "    op.create_table('report', sa.Column('id', sa.Integer(), nullable=False), "
                    "sa.Column('account_id', sa.Integer(), nullable=False), sa.ForeignKeyConstraint(['account_id'], ['account.id']), "
                    "sa.PrimaryKeyConstraint('id'))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('report', 'reports', TRUE, 'r1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='report'\")\n    op.drop_table('report')",
                    depends_on="a1",
                ),
            },
            _joined(
                _project_source(("reports", "accounts")),
                """
                from sqlalchemy import create_engine, inspect
                from oldman.db.migrations.commands import migrate
                from oldman.db.migrations.state import MigrationState
                class Answers:
                    def choose(self, prompt, choices):
                        if "internal migration state" in prompt:
                            assert choices == ("first use", "state lost", "cancel")
                            return "first use"
                        assert "reports" in choices and "all" in choices
                        return "reports"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                result = migrate(project, Answers())
                assert result.target_app == "reports"
                assert set(result.applied_revisions) == {"a1", "r1"}
                engine = create_engine(f"sqlite:///{database_path}")
                assert {"account", "report"}.issubset(inspect(engine).get_table_names())
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                assert state.revisions == ("r1",), state.revisions
                assert set(state.schema_registry) == {"account", "report"}
                assert state.owner is not None and state.owner.project_id == project.project_id
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_migrate_applies_the_other_apps_first_so_makemigrations_can_create_a_new_apps_revision(self) -> None:
        """An App added before the database was migrated: makemigrations needs the database at the source heads,
        and migrate refused while any App lacked a revision, so each asked for the other first."""
        model = """
            from sqlalchemy.orm import Mapped, mapped_column
            from oldman.db import DatabaseModel
            class {name}(DatabaseModel):
                __tablename__ = "{table}"
                id: Mapped[int] = mapped_column(primary_key=True)
        """
        completed = _run_project(
            {
                "notes/__init__.py": "",
                "notes/apps.py": _app("notes"),
                "notes/models.py": model.format(name="Note", table="notes_note"),
                "notes/migrations/__init__.py": "",
                "customers/__init__.py": "",
                "customers/apps.py": _app("customers"),
                "customers/models.py": model.format(name="Customer", table="customers_customer"),
                "customers/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("notes", "customers")),
                """
                from sqlalchemy import create_engine, inspect
                from oldman.db.migrations.commands import MissingInitialMigrationError, makemigrations, migrate

                def tables():
                    return set(inspect(create_engine(f"sqlite:///{database_path}")).get_table_names())

                class Answers:
                    def __init__(self, *, app=None, interactive=True, apply_others=None):
                        self.app, self.is_interactive, self.apply_others, self.confirmations = app, interactive, apply_others, []
                    def choose(self, prompt, choices):
                        if "first use" in choices:
                            return "first use"
                        if "all" in choices:
                            return "all"
                        assert self.app in choices, (prompt, choices)
                        return self.app
                    def confirm(self, prompt, *, default=False):
                        self.confirmations.append(prompt)
                        if self.apply_others is None:
                            raise AssertionError(prompt)
                        return self.apply_others
                    def text(self, prompt, *, default):
                        return default

                # notes gets its first revision while the database is still empty; customers has none yet.
                assert makemigrations(project, Answers(app="notes")).app_label == "notes"

                # Without a terminal the way out cannot be offered: the refusal says to run migrate in one.
                try:
                    migrate(project, Answers(interactive=False))
                except MissingInitialMigrationError as exc:
                    assert "customers" in str(exc) and "terminal" in str(exc), str(exc)
                else:
                    raise AssertionError("migrate ran without a terminal while customers had no revision")

                # In a terminal, migrate offers to apply the other Apps first; cancelling changes nothing.
                declined = Answers(apply_others=False)
                result = migrate(project, declined)
                assert result.cancelled and result.applied_revisions == () and "customers" in declined.confirmations[0]
                assert "notes_note" not in tables()

                accepted = Answers(apply_others=True)
                result = migrate(project, accepted)
                assert result.apps_without_migrations == ("customers",), result
                assert len(accepted.confirmations) == 1
                assert "notes_note" in tables() and "customers_customer" not in tables()

                # The database is at the source heads now: makemigrations can run, so migrate asks nothing and refuses.
                try:
                    migrate(project, Answers())
                except MissingInitialMigrationError as exc:
                    assert "run makemigrations and select: customers" in str(exc), str(exc)
                else:
                    raise AssertionError("migrate ran while customers had no revision and nothing else was pending")

                assert makemigrations(project, Answers(app="customers")).app_label == "customers"
                result = migrate(project, Answers())
                assert result.apps_without_migrations == ()
                assert {"notes_note", "customers_customer"} <= tables()
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_migrate_rejects_managed_app_without_initial_revision_before_connecting(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                """
                from oldman.db.migrations.commands import MissingInitialMigrationError, migrate
                class Answers:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                try:
                    migrate(project, Answers())
                except MissingInitialMigrationError as exc:
                    assert "reports" in str(exc) and "makemigrations" in str(exc)
                else:
                    raise AssertionError("managed App without revisions was accepted")
                assert not database_path.exists()
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_a_failed_revision_leaves_nothing_behind(self) -> None:
        """The first migrate can simply run again, and so can a later one."""
        create = "    op.create_table('{0}', sa.Column('id', sa.Integer(), primary_key=True))"
        fail = "\n    op.execute('INSERT INTO table_that_does_not_exist VALUES (1)')"
        shop = _revision("a1", None, "shop", create.format("shop"), "    op.drop_table('shop')")
        stock = _revision("b1", None, "stock", create.format("stock"), "    op.drop_table('stock')")
        broken = _revision("b1", None, "stock", create.format("stock") + fail, "    op.drop_table('stock')" + fail)
        completed = _run_project(
            {
                **{f"{label}/{name}": "" for label in ("shop", "stock") for name in ("__init__.py", "migrations/__init__.py")},
                "shop/apps.py": _app("shop"),
                "shop/migrations/a1.py": shop,
                "stock/apps.py": _app("stock"),
                "stock/migrations/b1.py": broken,
            },
            _joined(
                _project_source(("shop", "stock")),
                HELPERS,
                f"""
                import sqlite3
                from sqlalchemy.exc import OperationalError

                WORKING, BROKEN = {stock!r}, {broken!r}

                def tables():
                    found = sqlite3.connect(database_path).execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                    return {{name for (name,) in found if not name.startswith(("oldman_", "sqlite_"))}}

                def fails(command, *answers, **replies):
                    try:
                        command(project, Answers(*answers, **replies))
                    except OperationalError as exc:
                        assert "table_that_does_not_exist" in str(exc)
                        assert not getattr(exc, "__notes__", ()), exc.__notes__
                    else:
                        raise AssertionError("failing revision succeeded")

                def use(source):
                    # Of another length than before, so that Python does not take the compiled file of the same second.
                    Path("stock/migrations/b1.py").write_text(source, encoding="utf-8")

                fails(migrate, "first use", "all")
                assert not sqlite3.connect(database_path).execute("SELECT name FROM sqlite_master").fetchall()
                use(WORKING)
                assert set(migrate(project, Answers("first use", "all")).applied_revisions) == {{"a1", "b1"}}
                assert tables() == {{"shop", "stock"}}, tables()

                use(BROKEN)
                fails(downgrade, "stock", "base", enter=("stock", "base"))
                assert tables() == {{"shop", "stock"}}, tables()
                use(WORKING)
                downgrade(project, Answers("stock", "base", enter=("stock", "base")))
                assert tables() == {{"shop"}}, tables()
                use(BROKEN)
                fails(migrate, "all")
                assert tables() == {{"shop"}}, tables()
                use(WORKING)
                assert migrate(project, Answers("all")).applied_revisions == ("b1",)
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_migrate_waits_for_a_connection_that_writes_to_the_same_file(self) -> None:
        """SQLite refuses at once to let a transaction write that has read before the other one committed."""
        completed = _run_project(
            {
                "shop/__init__.py": "",
                "shop/apps.py": _app("shop"),
                "shop/migrations/__init__.py": "",
                "shop/migrations/a1.py": _revision("a1", None, "shop", "    pass", "    pass"),
            },
            _joined(
                _project_source(("shop",)),
                HELPERS,
                """
                import sqlite3
                import threading

                from oldman.db.migrations.commands import MigrationStateChangedError

                service = sqlite3.connect(database_path, check_same_thread=False, isolation_level=None)
                service.execute("PRAGMA journal_mode=WAL")
                service.execute("CREATE TABLE traffic (id INTEGER PRIMARY KEY)")

                def write():
                    service.execute("BEGIN IMMEDIATE")
                    service.execute("INSERT INTO traffic DEFAULT VALUES")

                write()
                threading.Timer(0.5, service.execute, ("COMMIT",)).start()
                assert migrate(project, Answers("first use", "all")).applied_revisions == ("a1",)

                # Nobody commits this time: a migrate with nothing to do does not have to write.
                write()
                assert migrate(project, Answers()).applied_revisions == ()
                service.execute("COMMIT")

                # What the other connection commits may be the same migration: the state is compared once it is this command's turn.
                Path("shop/migrations/a2.py").write_text(Path("shop/migrations/a1.py").read_text().replace(
                    "revision = 'a1'\\ndown_revision = None", "revision = 'a2'\\ndown_revision = 'a1'").replace("('shop',)", "None"))
                write()
                service.execute("UPDATE oldman_alembic_version SET version_num = 'a2'")
                threading.Timer(0.5, service.execute, ("COMMIT",)).start()
                try:
                    migrate(project, Answers("all"))
                except MigrationStateChangedError:
                    pass
                else:
                    raise AssertionError("a plan for another state was executed")
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_nothing_is_done_when_the_database_changed_while_a_question_was_open(self) -> None:
        """The plan was made for another state: downgrade would drop a table nobody was asked about, retire would lose a version row."""
        create = "    op.create_table('{0}', sa.Column('id', sa.Integer(), primary_key=True))"
        files = {
            f"{label}/{name}": source
            for label in ("shop", "stock")
            for name, source in {"__init__.py": "", "apps.py": _app(label), "migrations/__init__.py": ""}.items()
        }
        completed = _run_project(
            {
                **files,
                "shop/migrations/a1.py": _revision("a1", None, "shop", create.format("shop"), "    op.drop_table('shop')"),
                "shop/migrations/a2.py": _revision("a2", "a1", None, create.format("price"), "    op.drop_table('price')"),
                "stock/migrations/b1.py": _revision("b1", None, "stock", create.format("stock"), "    op.drop_table('stock')"),
            },
            _joined(
                _project_source(("shop", "stock")),
                HELPERS,
                """
                import multiprocessing
                import sqlite3

                from oldman.db.migrations.commands import MigrationStateChangedError, retire

                def migrate_elsewhere(app):
                    other = multiprocessing.get_context("fork").Process(target=migrate, args=(project, Answers("first use", app)))
                    other.start()
                    other.join()
                    assert other.exitcode == 0

                class Interrupted(Answers):
                    # Another migrate runs to its end before the last question is answered.
                    def __init__(self, app, *choices, **replies):
                        super().__init__(*choices, **replies)
                        self.app = app
                    def choose(self, prompt, choices):
                        if "all" in choices:
                            migrate_elsewhere(self.app)
                        return super().choose(prompt, choices)
                    def enter(self, prompt):
                        if len(self.entered) == 1:
                            migrate_elsewhere(self.app)
                        return super().enter(prompt)

                def state():
                    database = sqlite3.connect(database_path)
                    tables = {name for (name,) in database.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'oldman_%'")}
                    return tables, sorted(row for (row,) in database.execute("SELECT version_num FROM oldman_alembic_version"))

                def refused(command, answers):
                    try:
                        command(project, answers)
                    except MigrationStateChangedError as exc:
                        assert "run the command again" in str(exc), exc
                    else:
                        raise AssertionError("a plan for another state was executed")

                refused(migrate, Interrupted("stock", "first use", "all"))
                assert state() == ({"stock"}, ["b1"]), state()
                downgrade(project, Answers("stock", "base", enter=("stock", "base")))

                revision = Path("shop/migrations/a2.py").read_text()
                Path("shop/migrations/a2.py").unlink()
                migrate(project, Answers("shop"))
                Path("shop/migrations/a2.py").write_text(revision)
                refused(downgrade, Interrupted("shop", "shop", "base", enter=("shop", "base")))
                assert state() == ({"shop", "price"}, ["a2"]), state()

                refused(retire, Interrupted("stock", "shop", enter=("shop",)))
                assert state() == ({"shop", "price", "stock"}, ["a2", "b1"]), state()
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_the_first_migrate_of_a_project_without_migrations_prepares_the_database(self) -> None:
        completed = _run_project(
            {"shop/__init__.py": "", "shop/apps.py": _app("shop"), "shop/migrations/__init__.py": ""},
            _joined(
                _project_source(("shop",)),
                HELPERS,
                """
                import sqlite3

                assert migrate(project, Answers("first use")).applied_revisions == ()
                tables = {name for (name,) in sqlite3.connect(database_path).execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                assert tables == {"oldman_migration_owner", "oldman_schema_registry", "oldman_alembic_version"}, tables
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_a_project_that_sets_up_its_own_sqlite_connections(self) -> None:
        """Foreign keys it turns on do not delete rows when a table is rebuilt, also when it begins transactions itself."""
        rebuild = "    with op.batch_alter_table('owner', recreate='always') as batch:\n        batch.add_column(sa.Column('{0}', sa.Integer()))"
        completed = _run_project(
            {
                "shop/__init__.py": "",
                "shop/apps.py": _app("shop"),
                "shop/migrations/__init__.py": "",
                "shop/migrations/a1.py": _revision(
                    "a1",
                    None,
                    "shop",
                    "    op.create_table('owner', sa.Column('id', sa.Integer(), primary_key=True))\n"
                    "    op.create_table('item', sa.Column('id', sa.Integer(), primary_key=True),\n"
                    "        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('owner.id', ondelete='CASCADE')))\n"
                    "    op.execute('INSERT INTO owner (id) VALUES (1)')\n"
                    "    op.execute('INSERT INTO item (id, owner_id) VALUES (1, 1)')",
                    "    pass",
                ),
                "shop/migrations/a2.py": _revision("a2", "a1", None, rebuild.format("size"), "    pass"),
            },
            _joined(
                _project_source(("shop",)),
                HELPERS,
                f"""
                import sqlite3
                from sqlalchemy import event
                from sqlalchemy.engine import Engine

                def items():
                    return sqlite3.connect(database_path).execute("SELECT count(*) FROM item JOIN owner ON owner.id = owner_id").fetchone()

                event.listen(Engine, "connect", lambda connection, record: connection.cursor().execute("PRAGMA foreign_keys=ON"))
                assert migrate(project, Answers("first use", "all")).applied_revisions == ("a1", "a2")
                assert items() == (1,), items()

                event.listen(Engine, "begin", lambda connection: connection.exec_driver_sql("BEGIN"))
                Path("shop/migrations/a3.py").write_text({_revision("a3", "a2", None, rebuild.format("weight"), "    pass")!r}, encoding="utf-8")
                assert migrate(project, Answers("all")).applied_revisions == ("a3",)
                assert items() == (1,), items()
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_downgrade_rejects_a_revision_required_by_an_applied_app(self) -> None:
        completed = _run_project(
            {
                "accounts/__init__.py": "",
                "accounts/apps.py": _app("accounts"),
                "accounts/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Account(DatabaseModel):
                        __tablename__ = "account"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "accounts/migrations/__init__.py": "",
                "accounts/migrations/a1.py": _revision(
                    "a1",
                    None,
                    "accounts",
                    "    op.create_table('account', sa.Column('id', sa.Integer(), primary_key=True))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('account', 'accounts', TRUE, 'a1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='account'\")\n    op.drop_table('account')",
                ),
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy import ForeignKey
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                        account_id: Mapped[int] = mapped_column(ForeignKey("account.id"))
                """,
                "reports/migrations/__init__.py": "",
                "reports/migrations/r1.py": _revision(
                    "r1",
                    None,
                    "reports",
                    "    op.create_table('report', sa.Column('id', sa.Integer(), primary_key=True), "
                    "sa.Column('account_id', sa.Integer(), sa.ForeignKey('account.id')))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('report', 'reports', TRUE, 'r1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='report'\")\n    op.drop_table('report')",
                    depends_on="a1",
                ),
            },
            _joined(
                _project_source(("accounts", "reports")),
                """
                from oldman.db.migrations.commands import (
                    MigrationDependencyBlockedError, downgrade, migrate,
                )
                class MigrateAnswers:
                    def choose(self, prompt, choices):
                        return "first use" if "internal migration state" in prompt else "all"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                migrate(project, MigrateAnswers())
                class DowngradeAnswers:
                    def choose(self, prompt, choices):
                        return "accounts" if "applied App" in prompt else "base"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                    def enter(self, prompt): raise AssertionError
                try:
                    downgrade(project, DowngradeAnswers())
                except MigrationDependencyBlockedError as exc:
                    assert "reports" in str(exc)
                else:
                    raise AssertionError("required dependency was downgraded")

                from sqlalchemy import create_engine
                from oldman.db.migrations.commands import retire
                from oldman.db.migrations.state import MigrationState
                class RetireAnswers:
                    def choose(self, prompt, choices): return "reports"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                    def enter(self, prompt): return "reports"
                retire(project, RetireAnswers())
                engine = create_engine(f"sqlite:///{database_path}")
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                    tables = set(connection.dialect.get_table_names(connection))
                assert state.revisions == ("a1",), state.revisions
                assert set(state.schema_registry) == {"account"}
                assert {"account", "report"}.issubset(tables)
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_migrate_adopts_an_existing_exact_table_without_running_create(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                """
                import sqlite3
                from sqlalchemy import create_engine
                from oldman.db.migrations.commands import migrate
                from oldman.db.migrations.revisions import make_migration
                from oldman.db.migrations.state import MigrationState
                with sqlite3.connect(database_path) as connection:
                    connection.execute("CREATE TABLE report (id INTEGER NOT NULL PRIMARY KEY)")
                class GenerateAnswers:
                    def choose(self, prompt, choices): return "adopt"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): return default
                generated = make_migration(project, GenerateAnswers())
                class MigrateAnswers:
                    def choose(self, prompt, choices):
                        return "first use" if "internal migration state" in prompt else "all"
                    def confirm(self, prompt, *, default=False):
                        assert "Skip CREATE" in prompt
                        return True
                    def text(self, prompt, *, default): raise AssertionError
                result = migrate(project, MigrateAnswers())
                assert result.applied_revisions == (generated.revision,)
                engine = create_engine(f"sqlite:///{database_path}")
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                    count = connection.exec_driver_sql("SELECT COUNT(*) FROM report").scalar_one()
                assert state.revisions == (generated.revision,)
                assert state.schema_registry["report"].ownership_revision == generated.revision
                assert count == 0
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_noninteractive_existing_database_migrates_all_pending_apps(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
                "reports/migrations/r1.py": _revision(
                    "r1",
                    None,
                    "reports",
                    "    op.create_table('report', sa.Column('id', sa.Integer(), primary_key=True))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('report', 'reports', TRUE, 'r1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='report'\")\n    op.drop_table('report')",
                ),
            },
            _joined(
                _project_source(("reports",)),
                """
                from sqlalchemy import create_engine
                from oldman.db.migrations.commands import migrate
                from oldman.db.migrations.state import INTERNAL_METADATA, MIGRATION_OWNER_TABLE, MigrationState
                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1, project_id=str(project.project_id), project_name=project.project_name,
                    ))
                class NoninteractiveAnswers:
                    is_interactive = False
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                result = migrate(project, NoninteractiveAnswers())
                assert result.target_app is None and result.applied_revisions == ("r1",)
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                assert state.revisions == ("r1",)
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_each_version_row_is_a_revision_nothing_applied_waits_for(self) -> None:
        """A revision may wait for others that wait for each other, or for the one before it; older versions left rows that overlap."""
        waits: dict[str, dict[str, tuple[str, ...]]] = {
            "shop": {"a1": (), "a2": ("b1", "c1")},
            "stock": {"b1": ("a1",)},
            "depot": {"c1": ()},
            "team": {"d1": (), "d2": ("a1",)},
        }
        files: dict[str, str] = {}
        for label, revisions in waits.items():
            files |= {f"{label}/__init__.py": "", f"{label}/apps.py": _app(label), f"{label}/migrations/__init__.py": ""}
            before = None
            for revision, depends_on in revisions.items():
                files[f"{label}/migrations/{revision}.py"] = _revision(
                    revision, before, None if before else label, "    pass", "    pass", depends_on=depends_on
                )
                before = revision
        completed = _run_project(
            files,
            _joined(
                _project_source(tuple(waits)),
                HELPERS,
                """
                import sqlite3

                def rows():
                    return sorted(row for (row,) in sqlite3.connect(database_path).execute("SELECT version_num FROM oldman_alembic_version"))

                def back(label, target):
                    downgrade(project, Answers(label, target, enter=(label, target)))
                    return rows()

                migrate(project, Answers("first use", "all"))
                assert rows() == ["a2", "d2"], rows()
                assert (left := back("team", "d1")) == ["a2", "d1"], left
                assert (left := back("shop", "a1")) == ["b1", "c1", "d1"], left
                assert (left := back("stock", "base")) == ["a1", "c1", "d1"], left
                assert migrate(project, Answers("team")).applied_revisions == ("d2",)
                assert rows() == ["c1", "d2"], rows()
                migrate(project, Answers("all"))
                assert rows() == ["a2", "d2"], rows()

                back("team", "d1")
                assert (left := back("shop", "a1")) == ["b1", "c1", "d1"], left
                with sqlite3.connect(database_path) as database:
                    database.execute("INSERT INTO oldman_alembic_version VALUES ('a1')")
                assert (left := back("stock", "base")) == ["a1", "c1", "d1"], left
                """,
            ),
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)

    def test_downgrade_to_base_runs_revision_and_registry_reverse(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
                "reports/migrations/r1.py": _revision(
                    "r1",
                    None,
                    "reports",
                    "    op.create_table('report', sa.Column('id', sa.Integer(), nullable=False), sa.PrimaryKeyConstraint('id'))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('report', 'reports', TRUE, 'r1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='report'\")\n    op.drop_table('report')",
                ),
            },
            _joined(
                _project_source(("reports",)),
                """
                from sqlalchemy import create_engine, inspect
                from oldman.db.migrations.commands import downgrade, migrate
                from oldman.db.migrations.state import MigrationState
                class MigrateAnswers:
                    def choose(self, prompt, choices):
                        return "first use" if "internal migration state" in prompt else "all"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                migrate(project, MigrateAnswers())
                class DowngradeAnswers:
                    entered = iter(("reports", "base"))
                    def choose(self, prompt, choices):
                        return "reports" if "applied App" in prompt else "base"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                    def enter(self, prompt): return next(self.entered)
                result = downgrade(project, DowngradeAnswers())
                assert result is not None and result.target_revision == "base"
                engine = create_engine(f"sqlite:///{database_path}")
                assert "report" not in inspect(engine).get_table_names()
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                assert state.revisions == ()
                assert state.schema_registry == {}
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_retire_removes_only_branch_state_and_returns_cleanup_locations(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
                "reports/migrations/r1.py": _revision(
                    "r1",
                    None,
                    "reports",
                    "    op.create_table('report', sa.Column('id', sa.Integer(), nullable=False), sa.PrimaryKeyConstraint('id'))\n"
                    "    op.execute(\"INSERT INTO oldman_schema_registry VALUES ('report', 'reports', TRUE, 'r1')\")",
                    "    op.execute(\"DELETE FROM oldman_schema_registry WHERE table_name='report'\")\n    op.drop_table('report')",
                ),
            },
            _joined(
                _project_source(("reports",)),
                """
                from sqlalchemy import create_engine, inspect
                from oldman.db.migrations.commands import migrate, retire
                from oldman.db.migrations.state import MigrationState
                class MigrateAnswers:
                    def choose(self, prompt, choices):
                        return "first use" if "internal migration state" in prompt else "all"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                migrate(project, MigrateAnswers())
                class RetireAnswers:
                    def choose(self, prompt, choices): return "reports"
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def text(self, prompt, *, default): raise AssertionError
                    def enter(self, prompt): return "reports"
                result = retire(project, RetireAnswers())
                assert result is not None
                assert result.app_label == "reports"
                assert result.retained_tables == ("report",)
                assert result.package == "reports"
                engine = create_engine(f"sqlite:///{database_path}")
                assert "report" in inspect(engine).get_table_names()
                with engine.connect() as connection:
                    state = MigrationState.inspect(connection)
                assert state.revisions == () and state.schema_registry == {}
                """,
            ),
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
