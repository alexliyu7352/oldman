"""A small project whose migrations a test generates and runs step by step."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_oldman_db_makemigrations import _app, _joined, _project_source, _run_in_project, _write_project

# What every step can use. Answers takes the replies it was given and refuses any other question.
HELPERS = """
from pathlib import Path

from sqlalchemy import create_engine

from oldman.db.migrations.autogenerate import collect_schema_changes
from oldman.db.migrations.commands import downgrade, migrate
from oldman.db.migrations.revisions import make_migration

class Answers:
    is_interactive = True
    def __init__(self, *choices, confirm=True, enter=()):
        self.choices, self.confirmed, self.entered = choices, confirm, list(enter)
    def choose(self, prompt, choices):
        wanted = next((item for item in self.choices if item in choices), None)
        assert wanted is not None, f"unexpected choice: {prompt} {choices}"
        return wanted
    def confirm(self, prompt, *, default=False):
        return self.confirmed
    def text(self, prompt, *, default):
        return default
    def enter(self, prompt):
        assert self.entered, f"unexpected exact confirmation: {prompt}"
        # Several deletions are asked about in no fixed order; each answer goes to the question that names it.
        answer = next((item for item in self.entered if f"Enter {item} to confirm" in prompt), self.entered[0])
        self.entered.remove(answer)
        return answer

def differences():
    engine = create_engine(project.database_url.replace("+aiomysql", "+pymysql").replace("+aiosqlite", ""))
    try:
        with engine.connect() as connection:
            changes = collect_schema_changes(project, connection)
    finally:
        engine.dispose()
    return {
        (label, type(child).__name__, getattr(child, "column_name", None))
        for label, app in changes.by_app.items()
        for operation in app.upgrade_ops.ops
        for child in getattr(operation, "ops", [operation])
    }

def generate(*choices, **replies):
    generated = make_migration(project, Answers("shop", *choices, **replies))
    assert generated is not None
    return generated.path.read_text(encoding="utf-8")

def first_revision():
    return next(path.name.split("_")[0] for path in Path("shop/migrations").glob("[!_]*.py") if "down_revision: str | Sequence[str] | None = None" in path.read_text())

def keep_first_revision():
    for path in Path("shop/migrations").glob("[!_]*.py"):
        if not path.name.startswith(first_revision()):
            path.unlink()
"""

MODEL_IMPORTS = """
import datetime as dt

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from oldman.auth.base import AbstractUser
from oldman.db import DatabaseModel
"""


class MigrationProjectTestCase(unittest.TestCase):
    """One project with an App named `shop`; each step may change its models and runs in a new interpreter."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        _write_project(self.root, {"shop/__init__.py": "", "shop/apps.py": _app("shop"), "shop/migrations/__init__.py": ""})

    def database_url(self) -> str:
        """The async URL of the database this test migrates."""
        raise NotImplementedError

    def step(self, models: str, source: str, *, framework_apps: tuple[str, ...] = (), user_model_path: str | None = None) -> None:
        """Give the project these models, then run one source, which sees the helpers above, against its database."""
        (self.root / "shop/models.py").write_text(_joined(MODEL_IMPORTS, models), encoding="utf-8")
        project = _project_source((*framework_apps, "shop"), database_url=self.database_url(), user_model_path=user_model_path)
        completed = _run_in_project(self.root, _joined(project, HELPERS, source))
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
