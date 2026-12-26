"""The shared account forms' own rules, which every host's password pages rely on."""

from __future__ import annotations

import asyncio
import unittest

from oldman.auth import AuthSettings
from oldman.auth.models import User
from oldman.web.auth import UserPasswordForm


class UserPasswordFormTest(unittest.TestCase):
    def errors(self, password: str, confirm_password: str) -> dict[str, list[str]]:
        form = UserPasswordForm(
            data={"password": password, "confirm_password": confirm_password}, user=User(username="mia"), auth_settings=AuthSettings()
        )
        valid = asyncio.run(form.validate())
        self.assertEqual(valid, not form.errors)
        return {name: [str(message) for message in messages] for name, messages in form.errors.items()}

    def test_a_new_password_needs_its_confirmation_and_letters_with_numbers(self) -> None:
        self.assertEqual({"confirm_password": ["Passwords do not match"]}, self.errors("Str0ngPass!2026", "different1"))
        self.assertEqual({"password": ["Password must include letters and numbers"]}, self.errors("abcdefgh", "abcdefgh"))
        self.assertEqual({}, self.errors("Str0ngPass2026", "Str0ngPass2026"))

    def test_an_empty_password_is_reported_as_missing_not_as_weak(self) -> None:
        self.assertEqual(["This field is required."], self.errors("", "")["password"])


if __name__ == "__main__":
    unittest.main()
