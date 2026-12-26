"""The shared account forms' own rules, which every host's password pages rely on."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from oldman.auth import AuthSettings
from oldman.auth.models import User
from oldman.web.auth import SessionPasswordForm, UserPasswordForm, user_create_form_class
from oldman.web.components.forms import PasswordField

RULES = "oldman.auth.password_validation"
CreateForm: Any = user_create_form_class(User)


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

    def test_the_current_password_has_no_length_limit(self) -> None:
        """It was accepted under whatever rules held then; a cut-off one could never be replaced."""
        form = SessionPasswordForm(user=User(username="mia"), auth_settings=AuthSettings())
        self.assertLessEqual({"required", "autocomplete"}, set(form.current_password.render_kw))
        self.assertFalse({"minlength", "maxlength", "pattern"} & set(form.current_password.render_kw))


class NewAccountFormTest(unittest.TestCase):
    """The rules get the account the form is about to create."""

    def errors(self, form_class: Any, username: str, password: str) -> dict[str, list[str]]:
        settings = AuthSettings.model_validate(
            {"password_validators": [{"validator": f"{RULES}.LengthValidator"}, {"validator": f"{RULES}.UserAttributeSimilarityValidator"}]}
        )
        form = form_class(data={"username": username, "password": password, "confirm_password": password}, auth_settings=settings)
        self.assertEqual(asyncio.run(form.validate()), not form.errors)
        return {name: [str(message) for message in messages] for name, messages in form.errors.items()}

    def test_the_password_is_compared_with_what_the_form_says(self) -> None:
        self.assertEqual(
            {"password": ["Password is too similar to the account's details: Username"]}, self.errors(CreateForm, "mia.keller", "mia.keller1")
        )
        self.assertEqual({}, self.errors(CreateForm, "mia.keller", "Str0ngPass2026"))

    def test_an_account_is_only_filled_in_once_the_other_fields_are_fine(self) -> None:
        """The User model may count on a username; the other rules still report their errors next to its own."""

        class NamesThemselves(CreateForm):
            def populate_obj(self, obj: Any) -> None:
                super().populate_obj(obj)
                obj.display_name = self.cleaned_data["username"].title()

        self.assertEqual(
            {"username": ["This field is required."], "password": ["Password must be 8-128 characters"]}, self.errors(NamesThemselves, "", "abc")
        )
        self.assertEqual({}, self.errors(NamesThemselves, "mia.keller", "Str0ngPass2026"))

    def test_a_password_input_declared_again_keeps_its_own_attributes(self) -> None:
        class Plain(UserPasswordForm):
            password = PasswordField("New password")

        class Styled(UserPasswordForm):
            password = PasswordField("New password", render_kw={"minlength": 4, "placeholder": "At least 12"})

        account = {"user": User(username="mia"), "auth_settings": AuthSettings()}
        self.assertEqual({"minlength", "maxlength", "pattern"}, set(Plain(**account).password.render_kw))
        styled = Styled(**account).password.render_kw
        self.assertEqual((4, 128, "At least 12"), (styled["minlength"], styled["maxlength"], styled["placeholder"]))

    def test_the_browser_checks_the_password_of_a_new_account_too(self) -> None:
        settings = AuthSettings.model_validate(
            {"password_validators": [{"validator": f"{RULES}.LengthValidator", "options": {"min_length": 12, "max_length": 64}}]}
        )
        form = CreateForm(auth_settings=settings)
        self.assertEqual((12, 64), (form.password.render_kw["minlength"], form.password.render_kw["maxlength"]))
        self.assertTrue(form.password.render_kw["required"], "what the form declares is still there")
        self.assertNotIn("minlength", form.confirm_password.render_kw)


if __name__ == "__main__":
    unittest.main()
