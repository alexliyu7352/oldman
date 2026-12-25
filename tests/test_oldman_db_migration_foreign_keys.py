"""Changes that touch both ends of a foreign key run up, down and up again, on SQLite and on MySQL."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from itertools import zip_longest
from typing import Any

import sqlalchemy as sa
from alembic.operations import ops

from oldman.db.migrations.autogenerate import _with_detached_foreign_keys
from tests.migration_support import MODEL_IMPORTS, MigrationProjectTestCase
from tests.mysql_support import MySQLProcess, require_mysql_server
from tests.test_oldman_db_makemigrations import _app, _joined, _write_project

CREATE_EVERYTHING = """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()"""


def table(name: str, *columns: str, args: str = "") -> str:
    """The source of one model with an integer primary key named id."""
    lines = [f"class {name.title().replace('_', '')}(DatabaseModel):", f'    __tablename__ = "{name}"']
    if args:
        lines.append(f"    __table_args__ = ({args},)")
    if not any(column.startswith("id:") for column in columns):
        lines.append("    id: Mapped[int] = mapped_column(primary_key=True)")
    return "\n".join([*lines, *(f"    {column}" for column in columns)]) + "\n"


def points_to(target: str, options: str = "", *, name: str = "owner_id", kind: str = "") -> str:
    """The source of one nullable column with a foreign key."""
    return f'{name}: Mapped[object] = mapped_column({kind}sa.ForeignKey("{target}"), nullable=True{options})'


def text_column(name: str, options: str = "") -> str:
    """The source of one short text column."""
    return f"{name}: Mapped[str] = mapped_column(sa.String(20){options})"


class ForeignKeyMigrationCases(MigrationProjectTestCase):
    """The same changes for every database; a subclass names the database."""

    __test__ = False

    def use_an_empty_database(self) -> None:
        """Let the steps that follow run against a database that holds nothing yet."""
        raise NotImplementedError

    def round_trip(self, before: str, after: str, *choices: str, check: str = "", enter: tuple[str, ...] = (), **project: Any) -> None:
        """Migrate from one set of models to the other, back, forth and back again; `check` sees the migration as `source`."""
        self.step(before, CREATE_EVERYTHING, **project)
        self.step(
            after,
            f"""
            source = generate(*{choices!r}, enter={enter!r})
            {check}
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            back = Answers("shop", first_revision(), enter=("shop", first_revision()) * 2)
            downgrade(project, back)
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            downgrade(project, back)
            """,
            **project,
        )
        self.step(before, """keep_first_revision(); assert differences() == set(), differences()""", **project)

    def step_back_to_nothing(self, models: str) -> None:
        """Take every migration of the App back."""
        self.step(models, """downgrade(project, Answers("shop", "base", enter=("shop", "base")))""")

    def in_order_and_from_nothing(self, *steps: tuple[str, ...], **project: Any) -> None:
        """Migrate one App after the other, then all at once; a step is the App and the models of `shop`, `stock` and `depot`."""
        for label in ("stock", "depot"):
            _write_project(self.root, {f"{label}/__init__.py": "", f"{label}/apps.py": _app(label), f"{label}/migrations/__init__.py": ""})
        project["framework_apps"] = (*project.get("framework_apps", ()), "stock", "depot")
        up = """migrate(project, Answers("first use", "all")); assert differences() == set(), differences()"""
        for label, shop, *others in steps:
            for other, source in zip_longest(("stock", "depot"), others, fillvalue=""):
                (self.root / other / "models.py").write_text(_joined(MODEL_IMPORTS, "import shop.models\n", source), encoding="utf-8")
            self.step(shop, f"""make_migration(project, Answers({label!r}, enter=("owner",))); {up}""", **project)
        self.use_an_empty_database()
        self.step(steps[-1][1], up, **project)

    def test_tables_go_away_together_with_the_foreign_keys_that_point_to_them(self) -> None:
        """Several tables with indexes at once also find out whether their order is the same every time."""
        kept = table("city")
        before = [
            table("owner", "note: Mapped[int]"),
            table("item", points_to("owner.id", ", index=True"), text_column("code", ", index=True")),
            table("line", points_to("item.id", ", index=True", name="item_id"), text_column("label", ", index=True")),
            table("tag", text_column("label", ", unique=True, index=True")),
        ]
        self.round_trip(
            "".join([kept, *before, table("visit", points_to("owner.id"), "count: Mapped[int]")]),
            kept + table("visit", "owner_id: Mapped[int | None]", "count: Mapped[int]"),
            enter=("line", "item", "owner", "tag"),
        )

    def test_tables_that_point_to_each_other_can_be_created_and_dropped(self) -> None:
        circular = table("team", points_to("member.id", name="leader_id")) + table("member", points_to("team.id", name="team_id"))
        spelled_out = table("room", points_to("guest.id", name="guest_id").replace('id")', 'id", use_alter=True, name="fk_room_guest")')) + table(
            "guest", points_to("room.id", name="room_id")
        )
        # use_alter keeps a foreign key out of CREATE TABLE even where nothing is circular.
        spelled_out += table("desk", points_to("city.id", name="city_id").replace('id")', 'id", use_alter=True)'))
        spelled_out += table("node", points_to("node.id", name="parent_id").replace('id")', 'id", use_alter=True)'), "depth: Mapped[int]")
        self.round_trip(table("city"), table("city") + circular + spelled_out)
        self.step(
            table("city") + circular + spelled_out, """generate(); migrate(project, Answers("all")); assert differences() == set(), differences()"""
        )
        self.step(
            table("city"),
            """
            generate(enter=("team", "member", "room", "guest", "desk", "node"))
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )

    def test_the_key_a_foreign_key_points_to_can_be_replaced(self) -> None:
        def models(indexed: str, named: str, pair: str) -> str:
            return "".join(
                [
                    table("brand", text_column("code", f", unique=True{indexed}")),
                    table("shoe", text_column("brand", ', sa.ForeignKey("brand.code", ondelete="CASCADE")')),
                    table("maker", text_column("code"), args=f'sa.UniqueConstraint("code"{named})'),
                    table("boot", text_column("maker", ', sa.ForeignKey("maker.code")')),
                    table("stock", text_column("code"), "city: Mapped[int]", args=f'sa.UniqueConstraint("code", "city"{pair})'),
                    table(
                        "line",
                        text_column("code"),
                        "city: Mapped[int]",
                        args='sa.ForeignKeyConstraint(["code", "city"], ["stock.code", "stock.city"])',
                    ),
                ]
            )

        self.round_trip(models("", "", ""), models(", index=True", ', name="uq_maker"', ', name="uq_stock"'))

    def test_the_type_of_a_column_a_foreign_key_uses_can_change(self) -> None:
        def models(kind: str, length: str) -> str:
            return "".join(
                [
                    table("owner", f"id: Mapped[int] = mapped_column({kind}, primary_key=True, autoincrement=False)"),
                    table("item", points_to("owner.id", ", unique=True", kind=f"{kind}, ")),
                    table("tree", f"id: Mapped[int] = mapped_column({kind}, primary_key=True)", points_to("tree.id", kind=f"{kind}, ")),
                    table("brand", text_column("code", ", unique=True").replace("20", length)),
                    table("shoe", text_column("brand", ', sa.ForeignKey("brand.code")').replace("20", length)),
                ]
            )

        self.round_trip(models("sa.Integer", "20"), models("sa.BigInteger", "40"))

    def test_related_tables_can_be_renamed_together(self) -> None:
        def models(prefix: str) -> str:
            return "".join(
                [
                    table(f"{prefix}_owner", text_column("code", ", unique=True, index=True")),
                    table(f"{prefix}_item", points_to(f"{prefix}_owner.id", ", index=True"), text_column("label", ", unique=True")),
                    table(f"{prefix}_line", points_to(f"{prefix}_item.id", name="item_id"), "count: Mapped[int]"),
                    table("visit", text_column("owner", f', sa.ForeignKey("{prefix}_owner.code")')),
                ]
            )

        self.round_trip(models("shop"), models("store"), check='assert source.count("op.rename_table(") == 6, source')

    def test_a_new_table_may_point_to_what_changes_in_the_same_migration(self) -> None:
        """The key gets another type, another name, becomes unique or is new; a table may also point to its own unique index."""
        before = [
            table("owner", "note: Mapped[int]"),
            table("brand", text_column("code", ", unique=True")),
            table("city", text_column("code")),
            table("team", "note: Mapped[int]"),
            table("plant", "note: Mapped[int]"),
        ]
        after = [
            table("owner", "id: Mapped[int] = mapped_column(sa.BigInteger, primary_key=True)", "note: Mapped[int]"),
            table("brand", text_column("label", ", unique=True")),
            table("city", text_column("code", ", unique=True, index=True")),
            table("team", "note: Mapped[int]", "code: Mapped[str | None] = mapped_column(sa.String(20), unique=True)"),
            table("plant", 'id: Mapped[int] = mapped_column("number", primary_key=True)', "note: Mapped[int]"),
            table("item", points_to("owner.id", kind="sa.BigInteger, ")),
            table("shoe", text_column("brand", ', sa.ForeignKey("brand.label")')),
            table("shop", text_column("city", ', sa.ForeignKey("city.code")')),
            table("member", text_column("team", ', sa.ForeignKey("team.code")')),
            table("leaf", points_to("plant.number", name="plant")),
            table("tree", text_column("code", ", unique=True, index=True"), points_to("tree.code", name="parent", kind="sa.String(20), ")),
        ]
        self.round_trip("".join(before), "".join(after))

    def test_a_new_table_comes_before_the_changes_that_nothing_in_it_needs(self) -> None:
        """A statement that moves the data of a column to the new table fits between the two."""
        before = table("shop", text_column("city"), "note: Mapped[int]")
        after = table("shop", "note: Mapped[int]") + table("city", text_column("name"), points_to("shop.id"))
        self.round_trip(
            before, after, enter=("shop.city",), check="""assert source.index("op.create_table(") < source.index("drop_column("), source"""
        )

    def test_a_table_that_points_to_its_own_unique_index_can_be_dropped(self) -> None:
        tree = table("tree", text_column("code", ", unique=True, index=True"), points_to("tree.code", name="parent", kind="sa.String(20), "))
        self.round_trip(table("city") + tree, table("city"), enter=("tree",))

    def test_a_table_that_points_to_its_own_primary_key_is_created_in_one_step(self) -> None:
        self.step(table("tree", points_to("tree.id")), """assert "create_foreign_key" not in generate()""")

    def test_a_table_another_app_points_to_can_be_renamed(self) -> None:
        """An empty database has to create the other table while this one still has its old name."""
        before, after = (table(name, "note: Mapped[int]") for name in ("owner", "holder"))
        self.in_order_and_from_nothing(
            ("shop", before, ""),
            ("stock", before, table("item", points_to("owner.id"))),
            ("shop", after, table("item", points_to("holder.id"))),
        )

    def test_a_table_another_app_pointed_to_can_be_dropped(self) -> None:
        """The foreign key is gone by then, but an empty database creates it first."""
        both, item = table("owner") + table("city"), table("item", points_to("owner.id"))
        without = table("item", "owner_id: Mapped[int | None]")
        self.in_order_and_from_nothing(("shop", both, ""), ("stock", both, item), ("stock", both, without), ("shop", table("city"), without))

    def test_a_table_two_apps_pointed_to_can_be_dropped(self) -> None:
        """The App that drops it waits for neither, so it can go back beside them, and they can still retire."""
        both, plain = table("owner") + table("city"), "owner_id: Mapped[int | None]"
        item, crate = (table(name, points_to("owner.id")) for name in ("item", "crate"))
        plain_item, plain_crate = table("item", plain), table("crate", plain)
        self.in_order_and_from_nothing(
            ("shop", both),
            ("stock", both, item),
            ("depot", both, item, crate),
            ("stock", both, plain_item, crate),
            ("depot", both, plain_item, plain_crate),
            ("shop", table("city"), plain_item, plain_crate),
        )
        for path in (self.root / "shop/migrations").glob("[!_]*.py"):
            self.assertIn("depends_on: str | Sequence[str] | None = None", path.read_text(encoding="utf-8"))
        self.step(
            table("city"),
            """
            from oldman.db.migrations.commands import retire
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            retire(project, Answers("stock", enter=("stock",)))
            """,
            framework_apps=("stock", "depot"),
        )

    def test_a_new_migration_is_dated_later_than_all_others(self) -> None:
        """An empty database runs them by date, and the other files may come from a clock that is ahead or another time zone."""
        self.step(table("owner"), CREATE_EVERYTHING)
        (path,) = (self.root / "shop/migrations").glob("[!_]*.py")
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join("Create Date: 2999-01-01 00:00:00\n" if line.startswith("Create Date") else line for line in lines), encoding="utf-8")
        self.step(table("owner", "note: Mapped[int]"), """source = generate(); assert "Create Date: 2999-01-01 00:00:01\\n" in source, source""")

    def test_the_type_of_a_key_another_app_points_to_changes_in_three_steps(self) -> None:
        """The other App takes its foreign key off, and adds it again after the change."""
        before, after = (table("owner", f"id: Mapped[int] = mapped_column({kind}, primary_key=True)") for kind in ("sa.Integer", "sa.BigInteger"))
        plain, item = "owner_id: Mapped[int | None] = mapped_column({0})", points_to("owner.id", kind="{0}, ")
        self.in_order_and_from_nothing(
            ("shop", before, ""),
            ("stock", before, table("item", item.format("sa.Integer"))),
            ("stock", before, table("item", plain.format("sa.BigInteger"))),
            ("shop", after, table("item", plain.format("sa.BigInteger"))),
            ("stock", after, table("item", item.format("sa.BigInteger"))),
        )

    def test_a_foreign_key_finds_a_column_whose_key_is_not_its_name(self) -> None:
        code = 'code_key: Mapped[str] = mapped_column("code", sa.String(20), key="code_key", unique=True)'
        models = "".join(
            [
                table("owner", code),
                table("item", text_column("owner", ', sa.ForeignKey("owner.code_key")')),
                table("team", code, points_to("member.id", name="leader_id")),
                table("member", text_column("team", ', sa.ForeignKey("team.code_key")')),
            ]
        )
        self.step(models, CREATE_EVERYTHING)
        self.step(models.replace("item", "thing").replace("Item", "Thing"), """assert "op.rename_table('item', 'thing')" in generate()""")
        self.step(models, """keep_first_revision()""")
        self.step_back_to_nothing(models)

    def test_a_table_that_points_to_a_renamed_one_can_be_dropped(self) -> None:
        self.round_trip(
            table("shop_owner", "note: Mapped[int]") + table("item", points_to("shop_owner.id"), "count: Mapped[int]"),
            table("store_owner", "note: Mapped[int]"),
            enter=("item",),
        )

    def test_renames_beside_other_changes_to_the_same_foreign_keys(self) -> None:
        def models(prefix: str, index: str, column: str) -> str:
            return "".join(
                [
                    # The name of the foreign key follows its table.
                    table(f"{prefix}_owner", "note: Mapped[int]"),
                    table(
                        f"{prefix}_item",
                        points_to(f"{prefix}_owner.id").replace('.id")', f'.id", name="fk_{prefix}_item_owner")'),
                        "count: Mapped[int]",
                    ),
                    # The parent is renamed while its child gets an index.
                    table("visit", points_to(f"{prefix}_owner.id", index), "length: Mapped[int]"),
                    # The table is renamed while the key it points to is replaced.
                    table("brand", text_column("code", f", unique=True{index}")),
                    table(f"{prefix}_shoe", text_column("brand", ', sa.ForeignKey("brand.code")'), "size: Mapped[int]"),
                    # Both ends of the foreign key are renamed columns.
                    table("maker", text_column(f"{column}code", ", unique=True")),
                    table("boot", text_column(f"{column}maker", f', sa.ForeignKey("maker.{column}code")'), "height: Mapped[int]"),
                ]
            )

        self.round_trip(models("shop", "", ""), models("store", ", index=True", "new_"))


class SQLiteForeignKeyMigrationTests(ForeignKeyMigrationCases):
    """SQLite rebuilds a table to change it."""

    __test__ = True

    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.root / 'migration.db'}"

    def use_an_empty_database(self) -> None:
        (self.root / "migration.db").unlink()


class MySQLForeignKeyMigrationTests(ForeignKeyMigrationCases):
    """MySQL runs each statement on its own and refuses whatever a foreign key still needs."""

    __test__ = True

    server: MySQLProcess

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = MySQLProcess(require_mysql_server())
        cls.addClassCleanup(cls.server.stop)

    def setUp(self) -> None:
        super().setUp()
        self.database = self.server.create_database()

    def database_url(self) -> str:
        return self.server.url(self.database)

    def use_an_empty_database(self) -> None:
        self.database = self.server.create_database()

    def test_the_index_mysql_makes_for_an_added_foreign_key_goes_with_it(self) -> None:
        """The column may be there already, get another name in the same migration, or be new beside one that is there."""
        kept = table("owner") + table("stock", "city: Mapped[int]", "zone: Mapped[int]", args='sa.UniqueConstraint("city", "zone")')
        pair = 'sa.ForeignKeyConstraint(["city", "zone"], ["stock.city", "stock.zone"])'
        self.round_trip(
            kept
            + table("item", "owner_id: Mapped[int | None]")
            + table("visit", "owner_id: Mapped[int | None]")
            + table("line", "city: Mapped[int]"),
            kept
            + table("item", points_to("owner.id"))
            + table("visit", points_to("owner.id", name="host_id"))
            + table("line", "city: Mapped[int]", "zone: Mapped[int | None]", args=pair),
        )

    def test_a_foreign_key_over_two_columns_beside_one_that_starts_with_the_same_column(self) -> None:
        """MySQL makes an index for the new one, which then serves the old one too and drops the index that did."""

        def models(args: str) -> str:
            return "".join(
                [
                    table("tenant"),
                    table("member", points_to("tenant.id", name="tenant_id"), args='sa.UniqueConstraint("tenant_id", "id")'),
                    table("post", points_to("tenant.id", name="tenant_id"), "member_id: Mapped[int | None]", args=args),
                ]
            )

        index = "sa.Index('ix_post_member', 'member_id')"
        both = f'{index}, sa.ForeignKeyConstraint(["tenant_id", "member_id"], ["member.tenant_id", "member.id"])'
        self.round_trip(models(index), models(both))

    def test_foreign_keys_that_start_with_the_same_column_are_added_together(self) -> None:
        """MySQL keeps one index for them, the longest or the last; an index the project adds may serve the old foreign key too."""
        pair = 'sa.ForeignKeyConstraint(["tenant_id", "member_id"], ["member.tenant_id", "member.id"])'
        plain = ("tenant_id: Mapped[int | None]", "member_id: Mapped[int | None]")
        linked = (points_to("tenant.id", name="tenant_id"), "member_id: Mapped[int | None]")
        two = 'sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], name="{0}"), sa.ForeignKeyConstraint(["tenant_id"], ["member.id"], name="{1}")'

        def models(*tables: str) -> str:
            member = table("member", points_to("tenant.id", name="tenant_id"), args='sa.UniqueConstraint("tenant_id", "id")')
            return "".join([table("tenant"), member, *tables])

        self.round_trip(
            models(
                table("post", *linked),
                table("page", *linked),
                table("note", *plain),
                table("mail", "team_id: Mapped[int | None]", plain[1]),
                table("card", *plain),
                table("sign", *plain, args='sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], name="fk_sign_b")'),
            ),
            models(
                table("post", points_to("tenant.id", ", index=True", name="tenant_id"), plain[1], args=pair),
                table("page", *linked, args=f'sa.UniqueConstraint("tenant_id", "id"), {pair}'),
                table("note", *linked, args=pair),
                table("mail", *linked, args=pair),
                table("card", *plain, args=two.format("fk_card_a", "fk_card_b")),
                table("sign", *plain, args=two.format("fk_sign_b", "fk_sign_a")),
            ),
        )

    def test_an_index_added_to_a_foreign_key_can_be_taken_back(self) -> None:
        """MySQL drops its own index once another one fits, so on the way back the new one is all the foreign key has."""

        def models(*changes: str) -> str:
            index, unique, pair, unique_pair = changes
            columns = ("city: Mapped[int]", points_to("owner.id"))
            return "".join(
                [
                    table("owner"),
                    table("indexed", points_to("owner.id", index)),
                    table("single", points_to("owner.id", unique)),
                    table("paired", *columns, args=pair or "sa.Index('ix_paired_city', 'city')"),
                    table("double", *columns, args=unique_pair or "sa.Index('ix_double_city', 'city')"),
                ]
            )

        self.round_trip(
            models("", "", "", ""),
            models(
                ", index=True",
                ", unique=True",
                "sa.Index('ix_paired_city', 'city'), sa.Index('ix_paired', 'owner_id', 'city')",
                "sa.Index('ix_double_city', 'city'), sa.UniqueConstraint('owner_id', 'city')",
            ),
            check='assert "foreignkey" not in source.split("def downgrade")[0], source',
        )

    def test_a_table_renamed_while_its_foreign_key_gets_an_index(self) -> None:
        """MySQL drops the index it made itself as soon as the new one is there, and needs the new one until the way back is done."""

        def models(prefix: str, index: str) -> str:
            item = table(f"{prefix}_item", points_to(f"{prefix}_owner.id", index), "count: Mapped[int]")
            return table(f"{prefix}_owner", "note: Mapped[int]") + item + table(f"{prefix}_visit", points_to("city.id", index)) + table("city")

        self.round_trip(models("shop", ""), models("store", ", index=True"))

    def test_an_adopted_table_with_an_indexed_foreign_key_can_be_given_back(self) -> None:
        models = table("owner") + table("item", points_to("owner.id", ", index=True"))
        self.server.query(self.database, "CREATE TABLE owner (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY)")
        self.server.query(
            self.database,
            "CREATE TABLE item (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY, owner_id INTEGER, INDEX ix_item_owner_id (owner_id), "
            "CONSTRAINT real_name FOREIGN KEY (owner_id) REFERENCES owner (id))",
        )
        self.step(models, """generate("adopt"); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step_back_to_nothing(models)
        self.database = self.server.create_database()
        self.step(models, """migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step_back_to_nothing(models)

    def test_adopted_tables_that_point_to_each_other_keep_the_names_in_the_database(self) -> None:
        models = table("team", points_to("member.id", name="leader_id")) + table("member", points_to("team.id", name="team_id"))
        column = "id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY"
        for statement in (
            f"CREATE TABLE team ({column}, leader_id INTEGER)",
            f"CREATE TABLE member ({column}, team_id INTEGER, CONSTRAINT real_team FOREIGN KEY (team_id) REFERENCES team (id))",
            "ALTER TABLE team ADD CONSTRAINT real_leader FOREIGN KEY (leader_id) REFERENCES member (id)",
        ):
            self.server.query(self.database, statement)
        self.step(models, """source = generate("adopt"); assert "'real_team'" in source and "'real_leader'" in source, source""")

    def test_only_the_foreign_keys_the_app_manages_are_taken_off(self) -> None:
        """An external table may be missing where the migration runs next, and another App's migrations run on their own."""
        _write_project(self.root, {"stock/__init__.py": "", "stock/apps.py": _app("stock"), "stock/migrations/__init__.py": ""})
        external = table("legacy", text_column("owner", ', sa.ForeignKey("owner.code")')) + "    class Meta:\n        managed = False\n"
        (self.root / "stock/models.py").write_text(
            _joined(MODEL_IMPORTS, "import shop.models\n", table("parcel", text_column("owner", ', sa.ForeignKey("owner.code")'))), encoding="utf-8"
        )
        self.step(table("owner", text_column("code", ", unique=True")) + external, CREATE_EVERYTHING)
        self.step(
            table("owner", text_column("code", ", unique=True")) + external,
            """make_migration(project, Answers("stock")); migrate(project, Answers("stock", "all")); assert differences() == set(), differences()""",
            framework_apps=("stock",),
        )
        self.server.query(
            self.database,
            "CREATE TABLE legacy (id INTEGER NOT NULL PRIMARY KEY, owner VARCHAR(20) NOT NULL, FOREIGN KEY (owner) REFERENCES owner (code))",
        )
        self.step(
            table("owner", text_column("code", ", unique=True, index=True")) + external,
            """source = generate(); assert "ix_owner_code" in source and "legacy" not in source and "parcel" not in source, source""",
            framework_apps=("stock",),
        )

    def test_a_column_an_app_adds_to_the_user_table_comes_before_what_points_to_it(self) -> None:
        """Auth creates the table, but the column is there only after the migration of the App that adds it."""
        member = "class Member(AbstractUser):\n    number: Mapped[str | None] = mapped_column(sa.String(20), unique=True)\n"
        card = table("card", text_column("member", ', sa.ForeignKey("oldman_user.number")'))
        self.step("", """migrate(project, Answers("first use", "all"))""", framework_apps=("oldman.auth",), user_model_path="oldman.auth.models.User")
        self.in_order_and_from_nothing(
            ("stock", "", member), ("shop", card, member), framework_apps=("oldman.auth",), user_model_path="stock.models.Member"
        )

    def test_an_app_with_migrations_points_to_a_column_another_app_added_to_the_user_table(self) -> None:
        """It waits for Auth and for that App, which waits for Auth itself; a third App must not get in the way."""
        bare = "class Member(AbstractUser):\n    pass\n"
        member = "class Member(AbstractUser):\n    number: Mapped[str | None] = mapped_column(sa.String(20), unique=True)\n"
        plain, card = (table("card", text_column("member", option)) for option in ("", ', sa.ForeignKey("oldman_user.number")'))
        crate = table("crate")
        self.step("", """migrate(project, Answers("first use", "all"))""", framework_apps=("oldman.auth",), user_model_path="oldman.auth.models.User")
        self.in_order_and_from_nothing(
            ("depot", "", bare, crate),
            ("shop", plain, bare, crate),
            ("stock", plain, member, crate),
            ("shop", card, member, crate),
            framework_apps=("oldman.auth",),
            user_model_path="stock.models.Member",
        )
        self.step(
            card,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
            framework_apps=("oldman.auth", "stock", "depot"),
            user_model_path="stock.models.Member",
        )

    def test_what_points_to_the_id_of_the_user_table_needs_auth_only(self) -> None:
        """The App with the user model may add nothing to the table, and then has no migration to wait for."""
        project: dict[str, Any] = {"framework_apps": ("oldman.auth", "stock"), "user_model_path": "stock.models.Member"}
        _write_project(self.root, {"stock/__init__.py": "", "stock/apps.py": _app("stock"), "stock/migrations/__init__.py": ""})
        (self.root / "stock/models.py").write_text(_joined(MODEL_IMPORTS, "class Member(AbstractUser):\n    pass\n"), encoding="utf-8")
        up = """migrate(project, Answers("first use", "all"))"""
        self.step(table("card", points_to("oldman_user.id")), f"{up}; generate(); {up}", **project)

    def test_a_foreign_key_on_the_user_model_of_another_app_is_left_alone(self) -> None:
        """Only the App with the user model can take it off, in a migration of its own."""
        _write_project(self.root, {"stock/__init__.py": "", "stock/apps.py": _app("stock"), "stock/migrations/__init__.py": ""})
        project: dict[str, Any] = {"framework_apps": ("oldman.auth", "stock"), "user_model_path": "shop.models.Member"}
        member = "import stock.models\n" + (
            'class Member(AbstractUser):\n    team: Mapped[str | None] = mapped_column(sa.String(20), sa.ForeignKey("team.code"))\n'
        )
        up = """migrate(project, Answers("first use", "all"))"""
        for index, source in (
            ("", f"""{up}; make_migration(project, Answers("stock")); {up}; make_migration(project, Answers("shop")); {up}"""),
            (", index=True", """source = make_migration(project, Answers("stock")).path.read_text(); assert "oldman_user" not in source, source"""),
        ):
            team = table("team", text_column("code", f", unique=True{index}"))
            (self.root / "stock/models.py").write_text(_joined(MODEL_IMPORTS, team), encoding="utf-8")
            self.step(member, source, **project)

    def test_foreign_keys_on_the_apps_own_user_model_are_taken_off_too(self) -> None:
        """Its table belongs to Auth, the columns the App adds belong to the App."""

        def models(kind: str, index: str) -> str:
            return table("team", f"id: Mapped[int] = mapped_column({kind}, primary_key=True)", text_column("code", f", unique=True{index}")) + (
                "class Member(AbstractUser):\n"
                f'    team_id: Mapped[int | None] = mapped_column({kind}, sa.ForeignKey("team.id"))\n'
                '    team_code: Mapped[str | None] = mapped_column(sa.String(20), sa.ForeignKey("team.code"))\n'
            )

        project: dict[str, Any] = {"framework_apps": ("oldman.auth",), "user_model_path": "shop.models.Member"}
        before, after = models("sa.Integer", ""), models("sa.BigInteger", ", index=True")
        self.step(before, """migrate(project, Answers("first use", "all"))""", **project)
        self.round_trip(before, after, **project)


class DetachedForeignKeyTests(unittest.TestCase):
    """What only PostgreSQL needs, checked without a server: which foreign keys are taken off and added again."""

    def detached(self, statements: Sequence[str], operations: Sequence[ops.MigrateOperation]) -> list[str]:
        """Describe the operations that were put beside the given ones."""
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.connect() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)
            tables = [*sa.inspect(connection).get_table_names(), "store_shoe"]
            added = _with_detached_foreign_keys(connection, operations, tables)[len(operations) :]
        described = []
        for operation in added:
            assert isinstance(operation, ops.ModifyTableOps)
            described.extend(f"{type(child).__name__} {operation.table_name}.{getattr(child, 'constraint_name', None)}" for child in operation.ops)
        return described

    BRAND = "CREATE TABLE brand (code INTEGER NOT NULL, CONSTRAINT uq_brand UNIQUE (code))"

    def shoe(self, name: str) -> str:
        return f"CREATE TABLE {name} (brand INTEGER, CONSTRAINT fk_brand FOREIGN KEY (brand) REFERENCES brand (code))"

    def dropped_key(self) -> ops.ModifyTableOps:
        unique = sa.UniqueConstraint("code", name="uq_brand")
        sa.Table("brand", sa.MetaData(), sa.Column("code", sa.Integer), unique)
        return ops.ModifyTableOps("brand", [ops.DropConstraintOp.from_constraint(unique)])

    def dropped_foreign_key(self, table_name: str) -> ops.ModifyTableOps:
        return ops.ModifyTableOps(table_name, [ops.DropConstraintOp("fk_brand", table_name, type_="foreignkey")])

    def test_two_tables_may_use_the_same_name_for_a_foreign_key(self) -> None:
        """Only MySQL wants a name once per database; that one of the two is dropped anyway says nothing about the other."""
        self.assertEqual(
            ["DropConstraintOp boot.fk_brand", "CreateForeignKeyOp boot.fk_brand"],
            self.detached([self.BRAND, self.shoe("shoe"), self.shoe("boot")], [self.dropped_key(), self.dropped_foreign_key("shoe")]),
        )

    def test_a_foreign_key_that_is_dropped_anyway_is_found_under_the_old_table_name(self) -> None:
        operations = [ops.RenameTableOp("shoe", "store_shoe"), self.dropped_key(), self.dropped_foreign_key("store_shoe")]
        self.assertEqual([], self.detached([self.BRAND, self.shoe("shoe")], operations))

    def test_only_a_type_of_another_kind_stands_in_the_way(self) -> None:
        """PostgreSQL keeps a foreign key from INTEGER to BIGINT; taking it off would only make it check the whole table again."""

        def retyped(kind: sa.types.TypeEngine[Any]) -> list[ops.MigrateOperation]:
            return [
                ops.ModifyTableOps(name, [ops.AlterColumnOp(name, column, existing_type=sa.Integer(), modify_type=kind)])
                for name, column in (("brand", "code"), ("shoe", "brand"))
            ]

        statements = [self.BRAND, self.shoe("shoe")]
        self.assertEqual([], self.detached(statements, retyped(sa.BigInteger())))
        self.assertEqual(["DropConstraintOp shoe.fk_brand", "CreateForeignKeyOp shoe.fk_brand"], self.detached(statements, retyped(sa.String(20))))


def load_tests(loader: unittest.TestLoader, _tests: unittest.TestSuite, _pattern: str | None) -> unittest.TestSuite:
    """Leave out the shared cases, which name no database themselves."""
    cases = (SQLiteForeignKeyMigrationTests, MySQLForeignKeyMigrationTests, DetachedForeignKeyTests)
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in cases)


if __name__ == "__main__":
    unittest.main()
