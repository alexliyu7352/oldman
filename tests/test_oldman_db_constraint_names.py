"""Constraints a model leaves unnamed get a fixed name, so a later migration can find and drop them."""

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
            for path in Path("shop/migrations").glob("*.py"):
                if not path.name.startswith(("_", first_revision())):
                    path.unlink()
            assert differences() == set(), differences()
            """,
        )

    def test_the_names_follow_the_table_and_its_columns(self) -> None:
        """A primary key and a check keep what the model says; a foreign key does not name the table it points to."""
        self.step(
            """
            class Owner(DatabaseModel):
                __tablename__ = "shop_owner"
                id: Mapped[int] = mapped_column(primary_key=True)
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                __table_args__ = (
                    sa.UniqueConstraint("code", "area"),
                    sa.UniqueConstraint("area", name="only_area"),
                    sa.CheckConstraint("code > 0", name="positive"),
                )
                id: Mapped[int] = mapped_column(primary_key=True)
                code: Mapped[int] = mapped_column(index=True)
                area: Mapped[int]
                owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id"))
            """,
            """
            from shop.models import Shop
            names = {str(item.name) for item in (*Shop.__table__.constraints, *Shop.__table__.indexes)}
            assert names == {"None", "uq_shop_code_area", "only_area", "positive", "ix_shop_code", "fk_shop_owner_id"}, names
            """,
        )


if __name__ == "__main__":
    unittest.main()
