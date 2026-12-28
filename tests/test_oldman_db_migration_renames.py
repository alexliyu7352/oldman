"""Interactive table/column rename and deletion tests."""

from __future__ import annotations

import unittest

from tests.migration_support import MigrationProjectTestCase
from tests.test_oldman_db_makemigrations import (
    _app,
    _joined,
    _project_source,
    _run_project,
)

_STATE_IMPORTS = """
from oldman.db.migrations.state import (
    INTERNAL_METADATA,
    MIGRATION_OWNER_TABLE,
    SCHEMA_REGISTRY_TABLE,
)
"""


class MigrationRenameTests(unittest.TestCase):
    """Resolve destructive Alembic add/drop candidates before writing source."""

    def test_confirmed_table_rename_preserves_data_and_registry_in_both_directions(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy import String
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                        title: Mapped[str | None] = mapped_column(String(80))
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                _STATE_IMPORTS,
                """
                from alembic import command
                from sqlalchemy import create_engine
                from oldman.db.migrations.alembic import build_alembic_config
                from oldman.db.migrations.revisions import make_migration

                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE legacy_report (id INTEGER NOT NULL PRIMARY KEY, title VARCHAR(80))"
                    )
                    connection.exec_driver_sql(
                        "INSERT INTO legacy_report (id, title) VALUES (1, 'kept')"
                    )
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1,
                        project_id=str(project.project_id),
                        project_name=project.project_name,
                    ))
                    connection.execute(SCHEMA_REGISTRY_TABLE.insert().values(
                        table_name="legacy_report",
                        app_label="reports",
                        managed=True,
                        ownership_revision="legacy_revision",
                    ))

                class Answers:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False):
                        assert "legacy_report" in prompt and "report" in prompt
                        assert default is False
                        return True
                    def enter(self, prompt): raise AssertionError
                    def text(self, prompt, *, default): return "rename report table"

                generated = make_migration(project, Answers())
                assert generated is not None
                source = generated.path.read_text(encoding="utf-8")
                assert "op.rename_table('legacy_report', 'report')" in source
                assert "op.rename_table('report', 'legacy_report')" in source
                assert "op.create_table('report'" not in source
                assert "op.drop_table('legacy_report'" not in source

                config = build_alembic_config(project)
                with engine.begin() as connection:
                    config.attributes["connection"] = connection
                    command.upgrade(config, "heads")
                    assert connection.exec_driver_sql("SELECT id, title FROM report").fetchall() == [(1, "kept")]
                    assert connection.exec_driver_sql(
                        "SELECT table_name, ownership_revision FROM oldman_schema_registry"
                    ).fetchall() == [("report", generated.revision)]

                config = build_alembic_config(project)
                with engine.begin() as connection:
                    config.attributes["connection"] = connection
                    command.downgrade(config, "base")
                    assert connection.exec_driver_sql("SELECT id, title FROM legacy_report").fetchall() == [(1, "kept")]
                    assert connection.exec_driver_sql(
                        "SELECT table_name, ownership_revision FROM oldman_schema_registry"
                    ).fetchall() == [("legacy_report", "legacy_revision")]
                """,
            ),
        )

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_table_delete_requires_the_complete_managed_table_name(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class CurrentReport(DatabaseModel):
                        __tablename__ = "current_report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                _STATE_IMPORTS,
                """
                from sqlalchemy import create_engine
                from oldman.db.migrations.autogenerate import MigrationDeletionCancelled
                from oldman.db.migrations.revisions import make_migration

                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    connection.exec_driver_sql("CREATE TABLE retired_report (id INTEGER PRIMARY KEY)")
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1,
                        project_id=str(project.project_id),
                        project_name=project.project_name,
                    ))
                    connection.execute(SCHEMA_REGISTRY_TABLE.insert().values(
                        table_name="retired_report",
                        app_label="reports",
                        managed=True,
                        ownership_revision="old_revision",
                    ))

                class WrongAnswer:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False):
                        assert "retired_report" in prompt and "current_report" in prompt
                        return False
                    def enter(self, prompt): return "report"
                    def text(self, prompt, *, default): raise AssertionError

                try:
                    make_migration(project, WrongAnswer())
                except MigrationDeletionCancelled as exc:
                    assert "retired_report" in str(exc)
                else:
                    raise AssertionError("partial table name confirmed deletion")

                class CorrectAnswer:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False): return False
                    def enter(self, prompt): return "retired_report"
                    def text(self, prompt, *, default): return default

                generated = make_migration(project, CorrectAnswer())
                assert generated is not None
                source = generated.path.read_text(encoding="utf-8")
                assert "op.drop_table('retired_report')" in source
                assert "op.create_table('current_report'" in source
                assert "DELETE FROM oldman_schema_registry" in source
                """,
            ),
        )

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_confirmed_column_rename_preserves_sqlite_data_and_reverses_name(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy import String
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                        title: Mapped[str | None] = mapped_column(String(80), index=True)
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                _STATE_IMPORTS,
                """
                from alembic import command
                from sqlalchemy import create_engine
                from oldman.db.migrations.alembic import build_alembic_config
                from oldman.db.migrations.revisions import make_migration

                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE report (id INTEGER NOT NULL PRIMARY KEY, legacy_title VARCHAR(80))"
                    )
                    connection.exec_driver_sql("CREATE INDEX ix_report_legacy_title ON report (legacy_title)")
                    connection.exec_driver_sql(
                        "INSERT INTO report (id, legacy_title) VALUES (1, 'kept')"
                    )
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1,
                        project_id=str(project.project_id),
                        project_name=project.project_name,
                    ))
                    connection.execute(SCHEMA_REGISTRY_TABLE.insert().values(
                        table_name="report",
                        app_label="reports",
                        managed=True,
                        ownership_revision="initial_revision",
                    ))

                class Answers:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False):
                        assert "legacy_title" in prompt and "title" in prompt
                        return True
                    def enter(self, prompt): raise AssertionError
                    def text(self, prompt, *, default): return "rename report title"

                generated = make_migration(project, Answers())
                assert generated is not None
                source = generated.path.read_text(encoding="utf-8")
                assert "new_column_name='title'" in source
                assert "new_column_name='legacy_title'" in source
                assert "add_column" not in source
                assert "drop_column" not in source
                downgrade_source = source.split("def downgrade() -> None:", 1)[1]
                assert downgrade_source.index("ix_report_title") < downgrade_source.index("new_column_name='legacy_title'") < downgrade_source.index("ix_report_legacy_title"), source

                config = build_alembic_config(project)
                with engine.begin() as connection:
                    config.attributes["connection"] = connection
                    command.upgrade(config, "heads")
                    assert connection.exec_driver_sql("SELECT id, title FROM report").fetchall() == [(1, "kept")]

                config = build_alembic_config(project)
                with engine.begin() as connection:
                    config.attributes["connection"] = connection
                    command.downgrade(config, "base")
                    assert connection.exec_driver_sql("SELECT id, legacy_title FROM report").fetchall() == [(1, "kept")]
                """,
            ),
        )

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_column_delete_requires_full_name_and_noninteractive_input_stops(self) -> None:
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
                _STATE_IMPORTS,
                """
                import io
                import sys
                from sqlalchemy import create_engine
                from oldman.db.migrations.autogenerate import MigrationDeletionCancelled
                from oldman.db.migrations.interaction import ConsoleMigrationInteraction, MigrationInteractionRequired
                from oldman.db.migrations.revisions import make_migration

                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE report (id INTEGER NOT NULL PRIMARY KEY, obsolete TEXT)"
                    )
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1,
                        project_id=str(project.project_id),
                        project_name=project.project_name,
                    ))
                    connection.execute(SCHEMA_REGISTRY_TABLE.insert().values(
                        table_name="report",
                        app_label="reports",
                        managed=True,
                        ownership_revision="initial_revision",
                    ))

                class WrongAnswer:
                    def choose(self, prompt, choices): raise AssertionError
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def enter(self, prompt): return "obsolete"
                    def text(self, prompt, *, default): raise AssertionError

                try:
                    make_migration(project, WrongAnswer())
                except MigrationDeletionCancelled as exc:
                    assert "report.obsolete" in str(exc)
                else:
                    raise AssertionError("partial column name confirmed deletion")

                sys.stdin = io.StringIO()  # not a terminal
                console = ConsoleMigrationInteraction()
                try:
                    make_migration(project, console)
                except MigrationInteractionRequired:
                    pass
                else:
                    raise AssertionError("noninteractive deletion was accepted")
                """,
            ),
        )

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_multiple_column_renames_use_explicit_one_to_one_choices_and_keep_attribute_changes(self) -> None:
        completed = _run_project(
            {
                "reports/__init__.py": "",
                "reports/apps.py": _app("reports"),
                "reports/models.py": """
                    from sqlalchemy import String, text
                    from sqlalchemy.orm import Mapped, mapped_column
                    from oldman.db import DatabaseModel
                    class Report(DatabaseModel):
                        __tablename__ = "report"
                        id: Mapped[int] = mapped_column(primary_key=True)
                        title: Mapped[str | None] = mapped_column(String(80))
                        rating: Mapped[str] = mapped_column(
                            String(20), nullable=False, server_default=text("'0'")
                        )
                """,
                "reports/migrations/__init__.py": "",
            },
            _joined(
                _project_source(("reports",)),
                _STATE_IMPORTS,
                """
                from sqlalchemy import create_engine
                from oldman.db.migrations.revisions import make_migration

                engine = create_engine(f"sqlite:///{database_path}")
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE report ("
                        "id INTEGER NOT NULL PRIMARY KEY, legacy_title VARCHAR(80), score INTEGER)"
                    )
                    INTERNAL_METADATA.create_all(connection)
                    connection.execute(MIGRATION_OWNER_TABLE.insert().values(
                        singleton_id=1,
                        project_id=str(project.project_id),
                        project_name=project.project_name,
                    ))
                    connection.execute(SCHEMA_REGISTRY_TABLE.insert().values(
                        table_name="report",
                        app_label="reports",
                        managed=True,
                        ownership_revision="initial_revision",
                    ))

                class Answers:
                    def choose(self, prompt, choices):
                        if "legacy_title" in prompt:
                            assert "title" in choices
                            return "title"
                        if "score" in prompt:
                            assert "rating" in choices
                            return "rating"
                        raise AssertionError(prompt)
                    def confirm(self, prompt, *, default=False): raise AssertionError
                    def enter(self, prompt): raise AssertionError
                    def text(self, prompt, *, default): return default

                generated = make_migration(project, Answers())
                assert generated is not None
                source = generated.path.read_text(encoding="utf-8")
                assert "new_column_name='title'" in source
                assert "new_column_name='rating'" in source
                assert "type_=sa.String(length=20)" in source
                assert "nullable=False" in source
                assert "server_default=sa.text" in source
                assert "new_column_name='legacy_title'" in source
                assert "new_column_name='score'" in source
                assert "add_column" not in source
                assert "drop_column" not in source
                """,
            ),
        )

        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


class SteppedRenameTests(MigrationProjectTestCase):
    """Rename tables whose columns, indexes and constraints the database reports in other words."""

    MODELS = """
        class Shop(DatabaseModel):
            __tablename__ = "shop"
            __table_args__ = (
                sa.UniqueConstraint("code", name="uq_shop_code"),
                sa.CheckConstraint("stock >= 0", name="ck_shop_stock"),
                sa.Index("ix_shop_stock_made", "stock", "made_at"),
            )
            id: Mapped[int] = mapped_column(primary_key=True)
            code: Mapped[str] = mapped_column(sa.String(32))
            name: Mapped[str] = mapped_column(sa.String(80), index=True)
            slug: Mapped[str] = mapped_column(sa.String(80), index=True, unique=True)
            stock: Mapped[int] = mapped_column(server_default="0")
            active: Mapped[bool] = mapped_column(server_default=sa.true())
            made_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    """

    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.root / 'migration.db'}"

    def test_a_table_with_indexes_and_server_defaults_is_renamed_both_ways(self) -> None:
        """Its columns must compare equal to be offered as a rename, and each index moves exactly once."""
        self.step(
            self.MODELS,
            """
            generate()
            migrate(project, Answers("first use", "all"))
            with create_engine(project.database_url.replace("+aiosqlite", "")).begin() as connection:
                connection.exec_driver_sql("INSERT INTO shop (id, code, name, slug, active) VALUES (1, 'a', 'b', 'c', 0)")
            """,
        )
        self.step(
            self.MODELS.replace('"shop"', '"store"').replace("_shop_", "_store_"),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop', 'store')" in source, source
            assert "op.drop_table" not in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            with create_engine(project.database_url.replace("+aiosqlite", "")).begin() as connection:
                assert connection.exec_driver_sql("SELECT code, active FROM store").all() == [("a", 0)]
            """,
        )
        self.step(
            self.MODELS,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )

    def test_renaming_a_table_leaves_the_foreign_keys_that_point_to_it_alone(self) -> None:
        """The database lets them follow; replacing them failed on the way back, when the old name does not exist yet."""
        models = """
            class Owner(DatabaseModel):
                __tablename__ = "shop_owner"
                id: Mapped[int] = mapped_column(primary_key=True)
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id", ondelete="CASCADE"), index=True)
                note: Mapped[str] = mapped_column(sa.String(20))
        """
        self.step(models, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            models.replace("shop_owner", "owner").replace("sa.String(20)", "sa.String(40)"),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop_owner', 'owner')" in source, source
            assert "foreignkey" not in source and "foreign_key" not in source, source
            assert "sa.String(length=40)" in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.step(
            models,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )

    def test_a_foreign_key_changed_beside_the_rename_is_still_replaced(self) -> None:
        """Only the new name of the table is no reason to replace it; another delete rule is."""
        models = """
            class Owner(DatabaseModel):
                __tablename__ = "shop_owner"
                id: Mapped[int] = mapped_column(primary_key=True)
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id", ondelete="CASCADE"))
        """
        self.step(models, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            models.replace("shop_owner", "owner").replace("CASCADE", "RESTRICT"),
            """source = generate(confirm=True); assert "ondelete='RESTRICT'" in source, source""",
        )

    def test_a_table_with_a_computed_column_is_compared(self) -> None:
        """Alembic's own comparison knows computed columns; its hook for a custom one fails on them."""
        self.step(
            """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                stock: Mapped[int]
                total: Mapped[int | None] = mapped_column(sa.Computed("stock + 1"))
            """,
            """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""",
        )

    def test_removed_columns_are_asked_about_in_the_order_of_the_table(self) -> None:
        """Alembic keeps them in a set, so the questions and the file were in another order in every run."""
        names = ("size", "colour", "weight", "brand", "origin", "shelf")
        columns = "".join(f"\n                {name}: Mapped[int | None]" for name in names)
        models = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
        """
        self.step(models.rstrip() + columns, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            models,
            f"""
            import re
            asked = []
            class Asked(Answers):
                def enter(self, prompt):
                    asked.append(re.search("Enter ([^ ]+) to confirm", prompt)[1])
                    return asked[-1]
            source = make_migration(project, Asked("shop")).path.read_text(encoding="utf-8")
            wanted = {list(names)}
            assert asked == ["shop." + name for name in wanted], asked
            dropped = re.findall(r"drop_column[(]'([a-z]+)'", source.partition("def downgrade")[0])
            assert dropped == wanted, dropped
            """,
        )

    PRICED = """
        class Shop(DatabaseModel):
            __tablename__ = "shop"
            id: Mapped[int] = mapped_column(primary_key=True)
            price: Mapped[object] = mapped_column(sa.Numeric(10, 2))
    """

    def test_a_column_renamed_with_a_wider_type_gets_both(self) -> None:
        """Numeric(10, 2) and Numeric() are one type to Alembic; the rename used to keep the old one without a word."""
        self.step(self.PRICED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.PRICED.replace("price:", "cost:").replace("Numeric(10, 2)", "Numeric()"),
            """
            source = generate(confirm=True)
            assert "new_column_name='cost'" in source and "type_=sa.Numeric()" in source, source
            """,
        )

    def test_a_table_with_another_type_is_not_offered_as_the_renamed_one(self) -> None:
        """The rename moves the table as it is, so accepting it would drop the difference."""
        self.step(self.PRICED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.PRICED.replace('"shop"', '"store"').replace("Numeric(10, 2)", "Numeric()"),
            """
            try:
                generate(confirm=True)
            except AssertionError as error:
                assert "removes its data" in str(error), error
            else:
                raise AssertionError("the table was renamed")
            """,
        )

    def test_a_column_whose_key_is_not_its_name_can_be_renamed(self) -> None:
        models = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                note_key: Mapped[str] = mapped_column("note", sa.String(20), key="note_key")
        """
        self.step(models, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            models.replace('"note"', '"remark"'),
            """
            assert "new_column_name='remark'" in generate(confirm=True)
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )

    FAMILY = """
        class Owner(DatabaseModel):
            __tablename__ = "shop_owner"
            id: Mapped[int] = mapped_column(primary_key=True)
        class Shop(DatabaseModel):
            __tablename__ = "shop"
            id: Mapped[int] = mapped_column(primary_key=True)
            owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id"))
    """

    def test_a_table_renamed_without_the_one_it_points_to_is_refused(self) -> None:
        """Both are offered as renames; taking only one would leave its foreign key on a table that is deleted."""
        self.step(self.FAMILY, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.FAMILY.replace('"shop', '"store'),
            """
            from oldman.db.migrations.autogenerate import MigrationRenameConflict
            class OnlyTheShop(Answers):
                def confirm(self, prompt, *, default=False):
                    return "'shop_owner'" not in prompt
            try:
                make_migration(project, OnlyTheShop("shop", enter=("shop_owner",)))
            except MigrationRenameConflict as error:
                assert "is not renamed with it" in str(error), error
            else:
                raise AssertionError("the foreign key was left behind")
            """,
        )


if __name__ == "__main__":
    unittest.main()
