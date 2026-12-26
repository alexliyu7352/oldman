"""The shared account forms' own rules, which every host's password pages rely on."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from oldman.auth import AuthSettings, PasswordValidationError
from oldman.auth.models import User
from oldman.web.auth import SessionPasswordForm, UserPasswordForm, user_create_form_class, user_edit_form_class
from oldman.web.components.forms import PasswordField, StringField
from oldman.web.components.forms.validators import Optional

RULES = "oldman.auth.password_validation"
HERE = "tests.test_oldman_web_auth_forms"
CreateForm: Any = user_create_form_class(User)
EditForm: Any = user_edit_form_class(User)


class NotTheCurrentOne:
    """A project's rule that needs the account itself, not only what a form says about it."""

    async def validate(self, password: str, user: Any | None) -> None:
        if user is not None and user.check_password(password):
            raise PasswordValidationError("That is the current password")


def errors_of(form: Any) -> dict[str, list[str]]:
    """Validate one form and return its messages as text, checking that both agree on the outcome."""
    valid = asyncio.run(form.validate())
    assert valid == (not form.errors and form.error_message is None)
    return {name: [str(message) for message in messages] for name, messages in form.errors.items()}


def twice(password: str) -> dict[str, str]:
    return {"password": password, "confirm_password": password}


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


class ProjectSubclassTest(unittest.TestCase):
    """A project that changes a shared form keeps the configured rules."""

    def test_the_rules_hold_whatever_the_subclass_cleans_itself(self) -> None:
        class OwnClean(UserPasswordForm):
            async def clean(self) -> None:
                return None

        class OwnPasswordCleaner(UserPasswordForm):
            async def clean_password(self) -> str:
                return str(self.password.data)

        class OwnCreateClean(CreateForm):
            async def clean(self) -> None:
                return None

        weak = ["Password must be 8-128 characters", "Password must include letters and numbers"]
        for form_class, account in (
            (OwnClean, {"user": User(username="mia")}),
            (OwnPasswordCleaner, {"user": User(username="mia")}),
            (OwnCreateClean, {}),
        ):
            with self.subTest(form_class.__name__):
                form = form_class(data={"username": "bob", **twice("abc")}, auth_settings=AuthSettings(), **account)
                self.assertEqual({"password": weak}, errors_of(form))
                self.assertNotIn("password", form.cleaned_data)
                accepted = form_class(data={"username": "bob", **twice("Str0ngPass2026")}, auth_settings=AuthSettings(), **account)
                self.assertEqual({}, errors_of(accepted))

    def test_the_rules_see_the_whole_new_account_in_any_field_order(self) -> None:
        """A field declared again in a subclass comes last, after the password."""

        class OwnUsername(CreateForm):
            username = StringField("Login name")

        settings = AuthSettings.model_validate({"password_validators": [{"validator": f"{RULES}.UserAttributeSimilarityValidator"}]})
        form = OwnUsername(data={"username": "mia.keller", **twice("mia.keller1")}, auth_settings=settings)
        self.assertGreater(list(form._fields).index("username"), list(form._fields).index("password"))
        self.assertEqual({"password": ["Password is too similar to the account's details: Username"]}, errors_of(form))

    def test_other_errors_are_reported_whatever_the_subclass_fills_in(self) -> None:
        """``populate_obj()`` is written for a form that passed; checking the rules must not call it on one that did not."""

        class NamesThemselves(CreateForm):
            def populate_obj(self, obj: Any) -> None:
                super().populate_obj(obj)
                obj.display_name = self.cleaned_data["username"].title()

        form = NamesThemselves(data={"username": "", **twice("abc")}, auth_settings=AuthSettings())
        self.assertEqual({"username", "password"}, set(errors_of(form)))

        form = NamesThemselves(data={"username": "bob", **twice("Str0ngPass2026")}, auth_settings=AuthSettings())
        self.assertEqual({}, errors_of(form))
        self.assertEqual("Bob", asyncio.run(form.save()).display_name)

    def test_the_rules_see_the_account_an_edit_form_belongs_to(self) -> None:
        """A project may put a password input on the edit form; what the form says about the account comes first."""

        class EditWithPassword(EditForm):
            password = PasswordField("New password")

        settings = AuthSettings.model_validate(
            {"password_validators": [{"validator": f"{RULES}.UserAttributeSimilarityValidator"}, {"validator": f"{HERE}.NotTheCurrentOne"}]}
        )
        user = User(id=7, username="mia.keller", email="contact@riverbank.test", is_active=True)
        user.set_password("Str0ngPass2026")
        for data, reason in (
            ({"username": "mia.keller", "password": "Str0ngPass2026"}, "That is the current password"),
            ({"username": "mia.keller", "password": "mia.keller1"}, "Password is too similar to the account's details: Username"),
            ({"username": "rotterdam", "password": "rotterdam1"}, "Password is too similar to the account's details: Username"),
        ):
            with self.subTest(**data):
                form = EditWithPassword(data={"is_active": "y", **data}, instance=user, auth_settings=settings)
                self.assertEqual({"password": [reason]}, errors_of(form))
                self.assertEqual("mia.keller", user.username, "a refused form leaves the account alone")

        form = EditWithPassword(data={"is_active": "y", "username": "rotterdam", "password": "mia.keller1"}, instance=user, auth_settings=settings)
        self.assertEqual({}, errors_of(form))
        self.assertIs(user, asyncio.run(form.save()))
        self.assertEqual(("rotterdam", True), (user.username, user.check_password("mia.keller1")))

        class PasswordOnly(EditForm):
            Meta = type("Meta", (), {"model": User, "fields": ["display_name"]})
            password = PasswordField("New password")

        form = PasswordOnly(data={"display_name": "", "password": "riverbank99"}, instance=user, auth_settings=settings)
        self.assertEqual({"password": ["Password is too similar to the account's details: Email"]}, errors_of(form))

    def test_the_rules_check_the_value_that_is_stored(self) -> None:
        """What ``clean_password()`` returns is the password, also when that is not what was typed."""

        class Stripped(CreateForm):
            async def clean_password(self) -> str:
                return str(self.password.data).strip()

        padded = Stripped(data={"username": "bob", **twice("  abc123  ")}, auth_settings=AuthSettings())
        self.assertEqual({"password": ["Password must be 8-128 characters"]}, errors_of(padded))

        form = Stripped(data={"username": "bob", **twice(" Str0ngPass2026 ")}, auth_settings=AuthSettings())
        self.assertEqual({}, errors_of(form))
        self.assertTrue(asyncio.run(form.save()).check_password("Str0ngPass2026"))

    def test_a_cleaner_that_forgets_to_return_is_a_programming_error(self) -> None:
        """With no rule to refuse it, the text "None" would be stored as the password."""

        class Forgets(UserPasswordForm):
            async def clean_password(self) -> None:
                return None

        class CreateForgets(CreateForm):
            async def clean_password(self) -> None:
                return None

        for form_class, account in ((Forgets, {"user": User(username="mia")}), (CreateForgets, {})):
            for settings in (AuthSettings(), AuthSettings(password_validators=[])):
                with self.subTest(form_class.__name__, rules=len(settings.password_validators)):
                    form = form_class(data={"username": "bob", **twice("Str0ngPass2026")}, auth_settings=settings, **account)
                    with self.assertRaisesRegex(TypeError, "Forgets.*None"):
                        asyncio.run(form.validate())

    def test_an_optional_password_left_blank_keeps_or_locks_the_account(self) -> None:
        """An invitation creates the account first; an edit form changes the password only when one is entered."""

        class Invite(CreateForm):
            password = PasswordField("Password", validators=[Optional()])
            confirm_password = PasswordField("Again", validators=[Optional()])

        class EditWithPassword(EditForm):
            password = PasswordField("New password", validators=[Optional()])

        for settings in (AuthSettings(), AuthSettings(password_validators=[])):
            for blank in ({}, twice("")):
                with self.subTest(rules=len(settings.password_validators), **blank):
                    form = Invite(data={"username": "bob", **blank}, auth_settings=settings)
                    self.assertEqual({}, errors_of(form))
                    invited = asyncio.run(form.save())
                    self.assertTrue(invited.password_hash, "the column takes no NULL")
                    for guess in ("", "None"):
                        self.assertFalse(invited.check_password(guess))

                    user = User(id=7, username="mia", is_active=True, password_hash="kept")
                    form = EditWithPassword(data={"username": "mia", "is_active": "y", **blank}, instance=user, auth_settings=settings)
                    self.assertEqual({}, errors_of(form))
                    self.assertEqual("kept", asyncio.run(form.save()).password_hash)

        self.assertEqual({"password"}, set(errors_of(Invite(data={"username": "bob", **twice("abc")}, auth_settings=AuthSettings()))))

    def test_a_form_that_only_sets_a_password_never_takes_a_blank_one(self) -> None:
        """Its pages store what it returns, and a blank password would open the account."""

        class OptionalPassword(UserPasswordForm):
            password = PasswordField("New password", validators=[Optional()])
            confirm_password = PasswordField("Again", validators=[Optional()])

        for settings in (AuthSettings(), AuthSettings(password_validators=[])):
            for blank in ({"x": "1"}, twice("")):
                with self.subTest(rules=len(settings.password_validators), **blank):
                    form = OptionalPassword(data=blank, user=User(username="mia"), auth_settings=settings)
                    self.assertEqual({"password": ["This field is required."]}, errors_of(form))

    def test_the_confirmation_can_be_left_out(self) -> None:
        class OnlyOnce(UserPasswordForm):
            confirm_password: Any = None

        class CreateOnlyOnce(CreateForm):
            confirm_password: Any = None

        for form_class, account in ((OnlyOnce, {"user": User(username="mia")}), (CreateOnlyOnce, {})):
            with self.subTest(form_class.__name__):
                for password, expected in (("Str0ngPass2026", {}), ("abcdefgh", {"password": ["Password must include letters and numbers"]})):
                    form = form_class(data={"username": "bob", "password": password}, auth_settings=AuthSettings(), **account)
                    self.assertEqual(expected, errors_of(form))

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
