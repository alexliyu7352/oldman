"""Constraints a model leaves unnamed get a name in the migration, so a later migration can find and drop them."""

from __future__ import annotations

import unittest

from tests.migration_support import MigrationProjectTestCase


class ConstraintNameTests(MigrationProjectTestCase):
    """Generate and run the migrations on SQLite; what MySQL adds to a foreign key is in test_oldman_db_migration_mysql."""

    PLAIN = """
        class Owner(DatabaseModel):
            __tablename__ = "shop_owner"
            id: Mapped[int] = mapped_column(primary_key=True)
        class Shop(DatabaseModel):
            __tablename__ = "shop"
            id: Mapped[int] = mapped_column(primary_key=True)
            code: Mapped[str] = mapped_column(sa.String(20))
            owner_id: Mapped[int]
    """
    CONSTRAINED = PLAIN.replace("sa.String(20))", "sa.String(20), unique=True)").replace(
        "owner_id: Mapped[int]", 'owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id"))'
    )

    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.root / 'migration.db'}"

    def test_unnamed_constraints_can_be_added_and_dropped_in_both_directions(self) -> None:
        self.step(self.PLAIN, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.CONSTRAINED,
            """
            source = generate()
            assert "uq_shop_code" in source and "fk_shop_owner_id" in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.step(self.PLAIN, """generate(); migrate(project, Answers("all")); assert differences() == set(), differences()""")
        self.step(
            self.PLAIN,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )

    def test_a_database_whose_constraints_have_no_name_shows_no_differences(self) -> None:
        """Constraints are compared by their columns: names from an earlier version or another tool change nothing."""
        self.step(
            self.CONSTRAINED,
            """
            source = generate()
            path = next(Path("shop/migrations").glob("[!_]*.py"))
            path.write_text(source.replace(", name='uq_shop_code'", "").replace(", name='fk_shop_owner_id'", ""))
            assert "uq_" not in path.read_text() and "fk_" not in path.read_text(), path.read_text()
            migrate(project, Answers("first use", "all"))
            assert differences() == set(), differences()
            """,
        )

    def test_names_that_would_be_the_same_are_told_apart(self) -> None:
        """order.item_id and order_item.id both come out as fk_order_item_id; MySQL allows a name once in a database."""
        self.step(
            """
            class Item(DatabaseModel):
                __tablename__ = "item"
                id: Mapped[int] = mapped_column(primary_key=True)
            class Order(DatabaseModel):
                __tablename__ = "order"
                id: Mapped[int] = mapped_column(primary_key=True)
                item_id: Mapped[int] = mapped_column(sa.ForeignKey("item.id"))
                own_id: Mapped[int] = mapped_column(sa.ForeignKey("item.id", name="uq_order_Code"))
                code: Mapped[int] = mapped_column(unique=True)
            class OrderItem(DatabaseModel):
                __tablename__ = "order_item"
                id: Mapped[int] = mapped_column(sa.ForeignKey("item.id"), primary_key=True)
            """,
            """
            import re
            names = re.findall(r"name=(?:op.f\\()?'((?:uq|fk)_[^']*)'", generate().split("def downgrade")[0])
            assert len(names) == 4 == len({name.casefold() for name in names}), names
            assert {"fk_order_item_id", "uq_order_Code"} < set(names), names
            migrate(project, Answers("first use", "all"))
            assert differences() == set(), differences()
            """,
        )

    def test_a_name_stays_when_its_table_is_renamed(self) -> None:
        self.step(self.CONSTRAINED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.CONSTRAINED.replace('"shop"', '"store"'),
            """
            source = generate()
            assert "op.rename_table('shop', 'store')" in source, source
            assert "uq_" not in source and "fk_" not in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )

    def test_the_name_in_the_model_wins(self) -> None:
        self.step(
            self.CONSTRAINED.replace("unique=True)", "unique=False)").replace(
                '__tablename__ = "shop"\n', '__tablename__ = "shop"\n            __table_args__ = (sa.UniqueConstraint("code", name="only_code"),)\n'
            ),
            """
            source = generate()
            assert "'only_code'" in source and "uq_shop_code" not in source, source
            """,
        )

    def test_a_table_with_an_unnamed_unique_constraint_can_be_adopted(self) -> None:
        self.step(
            self.PLAIN.replace("sa.String(20))", "sa.String(20), unique=True)"),
            """
            with create_engine(project.database_url.replace("+aiosqlite", "")).begin() as connection:
                connection.exec_driver_sql("CREATE TABLE shop_owner (id INTEGER NOT NULL PRIMARY KEY)")
                connection.exec_driver_sql(
                    "CREATE TABLE shop (id INTEGER NOT NULL PRIMARY KEY, code VARCHAR(20) NOT NULL, owner_id INTEGER NOT NULL, UNIQUE (code))"
                )
            generate("adopt")
            migrate(project, Answers("first use", "all"))
            assert differences() == set(), differences()
            """,
        )


if __name__ == "__main__":
    unittest.main()
