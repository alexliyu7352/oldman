"""One password hash takes tens of milliseconds; it runs in a worker thread, so the event loop keeps serving."""

from __future__ import annotations

import ast
import asyncio
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from oldman.auth import AbstractUser, authenticate_user
from oldman.auth.models import User
from oldman.auth.security import PASSWORD_ITERATIONS
from oldman.auth.services import check_user_password, set_user_password

PACKAGE = Path(__file__).resolve().parents[1] / "oldman"
HASHING_CALLS = {"check_password", "set_password", "change_password", "make_password", "run_dummy_verification"}
# The command line creates the superuser before any server runs.
COMMAND_LINE_ONLY = {("auth/services.py", "ensure_superuser")}


class OwnCalls(ast.NodeVisitor):
    """The hashing calls a coroutine makes itself, not those of functions defined inside it."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        del node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        del node

    def visit_Call(self, node: ast.Call) -> None:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name in HASHING_CALLS:
            self.names.append(name)
        self.generic_visit(node)


def hashing_coroutines(source: str) -> list[tuple[str, str]]:
    """The coroutines in one module that hash on the event loop, with the call they make."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.AsyncFunctionDef):
            calls = OwnCalls()
            for statement in node.body:
                calls.visit(statement)
            found.extend((node.name, name) for name in calls.names)
    return found


class RefusalTakesAsLongTest(unittest.TestCase):
    def test_an_account_without_a_password_costs_a_full_round_too(self) -> None:
        """Otherwise the quick answer would say that the account exists."""
        for record in ("", "!", "bcrypt$1$salt$digest", "oldman_pbkdf2_sha256$many$salt$digest"):
            with self.subTest(record=record), patch("oldman.auth.security.pbkdf2_sha256", return_value="digest") as hashed:
                self.assertFalse(User(id=7, username="mia", password_hash=record).check_password("pw"))
                self.assertEqual([PASSWORD_ITERATIONS], [call.args[2] for call in hashed.call_args_list])


class PasswordThreadTest(unittest.TestCase):
    def test_checking_and_setting_run_the_user_s_own_methods_in_another_thread(self) -> None:
        """A project may override the two methods, so they move as a whole, not only the algorithm."""
        threads: list[int] = []
        user = User(id=7, username="mia")

        def check_password(_user: AbstractUser, raw_password: str) -> bool:
            threads.append(threading.get_ident())
            return raw_password == "right"

        def set_password(changed: AbstractUser, raw_password: str) -> None:
            threads.append(threading.get_ident())
            changed.password_hash = f"stored {raw_password}"

        async def scenario() -> tuple[bool, bool]:
            await set_user_password(user, "right")
            return await check_user_password(user, "right"), await check_user_password(user, "wrong")

        with patch.object(AbstractUser, "check_password", check_password), patch.object(AbstractUser, "set_password", set_password):
            self.assertEqual((True, False), asyncio.run(scenario()))
        self.assertEqual("stored right", user.password_hash)
        self.assertEqual(3, len(threads))
        self.assertNotIn(threading.get_ident(), threads)

    def test_an_unknown_name_costs_the_same_hash_off_the_loop(self) -> None:
        threads: list[int] = []
        with (
            patch("oldman.auth.services.get_user_by_username", AsyncMock(return_value=None)),
            patch("oldman.auth.services.run_dummy_verification", side_effect=lambda _password: threads.append(threading.get_ident())),
        ):
            self.assertIsNone(asyncio.run(authenticate_user("nobody", "pw")))
        self.assertEqual(1, len(threads))
        self.assertNotEqual(threading.get_ident(), threads[0])

    def test_a_real_account_signs_in(self) -> None:
        user: AbstractUser = User(id=7, username="mia", is_active=True)
        user.set_password("right")
        with patch("oldman.auth.services.get_user_by_username", AsyncMock(return_value=user)):
            self.assertIs(user, asyncio.run(authenticate_user("mia", "right")))
            self.assertIsNone(asyncio.run(authenticate_user("mia", "wrong")))

    def test_no_coroutine_of_the_framework_hashes_on_the_event_loop(self) -> None:
        self.assertEqual([("view", "set_password")], hashing_coroutines("async def view(user):\n    user.set_password('x')\n"))
        found = {
            (path.relative_to(PACKAGE).as_posix(), function, call)
            for path in PACKAGE.rglob("*.py")
            for function, call in hashing_coroutines(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(set(), {item for item in found if item[:2] not in COMMAND_LINE_ONLY})


if __name__ == "__main__":
    unittest.main()
