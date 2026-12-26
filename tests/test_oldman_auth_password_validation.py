"""The Auth setting ``password_validators``: the built-in rules, its errors, and every page that takes a new password."""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import ANY, AsyncMock, Mock, patch

from pydantic import ValidationError as SettingsError

import oldman.conf as conf
from oldman.apps.admin import AdminSite
from oldman.auth import (
    AuthSettings,
    PasswordResetTokenGenerator,
    PasswordValidationError,
    encode_user_id,
    password_input_attributes,
    validate_password,
)
from oldman.auth.models import User
from oldman.auth.password_validation import CommonPasswordValidator, LengthValidator, UserAttributeSimilarityValidator
from oldman.web.auth import UserManagementFlow, UserPasswordForm
from oldman.web.security.csrf import StatelessCSRFManager
from oldman.web.session import Session
from tests.test_oldman_admin_runtime import (
    ExistingObjectDatabaseManager,
    FakeApp,
    FakeSession,
    install_admin,
    make_admin_user,
    make_post_request,
    render_with_request_environment,
    runtime_settings,
)

RULES = "oldman.auth.password_validation"
HERE = "tests.test_oldman_auth_password_validation"


class NotTheEmail:
    """A project's rule: it reads the account, waits for something, and lets the browser know nothing."""

    def __init__(self, reason: str = "That is your email address") -> None:
        self.reason = reason

    async def validate(self, password: str, user: Any | None) -> None:
        await asyncio.sleep(0)
        if user is not None and password == user.email:
            raise PasswordValidationError(self.reason)


class NoReason:
    """A project's rule that refuses without saying why."""

    async def validate(self, password: str, user: Any | None) -> None:
        del password, user
        raise PasswordValidationError  # type: ignore[call-arg]


class DjangoStyle:
    """What a rule copied from a Django project looks like."""

    def validate(self, password: str, user: Any = None) -> None:
        del password, user


def rules(*entries: tuple[str, dict[str, Any]]) -> AuthSettings:
    return AuthSettings.model_validate({"password_validators": [{"validator": path, "options": options} for path, options in entries]})


def problems(settings: AuthSettings, password: str, user: Any | None = None) -> list[str]:
    try:
        asyncio.run(validate_password(password, user, auth_settings=settings))
    except PasswordValidationError as error:
        return [str(message) for message in error.messages]
    return []


class BuiltInRulesTest(unittest.TestCase):
    def test_the_default_list_accepts_what_the_fixed_rule_before_it_accepted(self) -> None:
        """8-128 characters with a letter and a digit: the setting must not change a project that leaves it out."""
        before = re.compile(r"^(?=.*[A-Za-z])(?=.*\d).{8,128}$")
        settings = AuthSettings()
        for password in (
            "Str0ngPass2026",
            "a1" * 4,
            "a1" * 64,
            "a1b2c3d",
            "a1" * 64 + "x",
            "abcdefgh",
            "12345678",
            "密码密码密码密码1",
            "密码a1!!!!",
            " a1     ",
        ):
            with self.subTest(password):
                self.assertEqual(before.match(password) is not None, problems(settings, password) == [])
        self.assertEqual(["Password must be 8-128 characters", "Password must include letters and numbers"], problems(settings, "abc"))

    def test_length_follows_its_options(self) -> None:
        self.assertEqual(
            ["Password must be 12-64 characters"], problems(rules((f"{RULES}.LengthValidator", {"min_length": 12, "max_length": 64})), "x" * 11)
        )
        no_maximum = rules((f"{RULES}.LengthValidator", {"min_length": 12, "max_length": None}))
        self.assertEqual(["Password must be at least 12 characters"], problems(no_maximum, "x" * 11))
        self.assertEqual([], problems(no_maximum, "x" * 1000))
        for options in ((0, 8), (9, 8)):
            with self.subTest(options), self.assertRaises(ValueError):
                LengthValidator(*options)

    def test_common_passwords_are_refused_in_any_case_and_from_a_project_s_own_list(self) -> None:
        shipped = rules((f"{RULES}.CommonPasswordValidator", {}))
        self.assertEqual(["This password is too common"], problems(shipped, "Password123"))
        self.assertEqual([], problems(shipped, "Str0ngPass2026-qv"))
        with tempfile.TemporaryDirectory() as directory:
            plain, packed = Path(directory, "own.txt"), Path(directory, "own.txt.gz")
            plain.write_text("companyname1\n", encoding="utf-8")
            packed.write_bytes(gzip.compress(b"companyname1\n"))
            for path in (plain, packed):
                with self.subTest(path.name):
                    own = rules((f"{RULES}.CommonPasswordValidator", {"password_list_path": str(path)}))
                    self.assertEqual(["This password is too common"], problems(own, "CompanyName1"))
                    self.assertEqual([], problems(own, "password123"))

    def test_a_password_like_the_account_s_details_is_refused(self) -> None:
        settings = rules((f"{RULES}.UserAttributeSimilarityValidator", {}))
        user = User(username="mia.keller", email="contact@riverbank.test", display_name=None)
        for password, field in (
            ("mia.keller1", "Username"),
            ("Keller2026", "Username"),
            ("riverbank99", "Email"),
            ("contact@riverbank.test", "Email"),
        ):
            with self.subTest(password):
                self.assertEqual([f"Password is too similar to the account's details: {field}"], problems(settings, password, user))
        self.assertEqual([], problems(settings, "Str0ngPass2026", user))
        self.assertEqual([], problems(settings, "mia.keller1", None))

        own_fields = rules((f"{RULES}.UserAttributeSimilarityValidator", {"user_attributes": ["home_town", "missing"]}))
        resident = SimpleNamespace(home_town="Rotterdam", username="mia.keller")
        self.assertEqual(["Password is too similar to the account's details: home town"], problems(own_fields, "rotterdam1", resident))
        self.assertEqual([], problems(own_fields, "mia.keller1", resident))
        with self.assertRaises(ValueError):
            UserAttributeSimilarityValidator(max_similarity=0)

    def test_a_very_long_input_is_not_compared_character_by_character(self) -> None:
        rule = UserAttributeSimilarityValidator()
        with patch(f"{RULES}.SequenceMatcher") as matcher:
            asyncio.run(rule.validate("x" * 1_000_000, User(username="mia", email="mia@example.test")))
        matcher.assert_not_called()


class SettingTest(unittest.TestCase):
    def test_the_list_replaces_the_default_and_every_reason_is_reported_in_its_order(self) -> None:
        settings = rules((f"{HERE}.NotTheEmail", {"reason": "own rule"}), (f"{RULES}.LengthValidator", {"min_length": 30}))
        user = User(username="mia", email="mia@example.test")
        self.assertEqual(["own rule", "Password must be 30-128 characters"], problems(settings, "mia@example.test", user))
        self.assertEqual([], problems(rules(), "x"), "an empty list has no rules")

    def test_a_rule_that_cannot_work_is_named_when_the_list_is_built(self) -> None:
        for path, options, error in (
            ("no.such.module.Rule", {}, ValueError),
            (f"{RULES}.NoSuchRule", {}, ValueError),
            (f"{RULES}.LengthValidator", {"minimum": 8}, ValueError),
            (f"{RULES}.UserAttributeSimilarityValidator", {"user_attributes": "email"}, ValueError),
            (f"{HERE}.DjangoStyle", {}, TypeError),
        ):
            with self.subTest(path, options=options), self.assertRaisesRegex(error, re.escape(repr(path))):
                _ = rules((path, options)).built_password_validators
        with self.assertRaisesRegex(SettingsError, "dotted import path"):
            rules(("LengthValidator", {}))

    def test_a_refusal_without_a_reason_is_a_programming_error_not_a_pass(self) -> None:
        """There would be nothing to show on the form, and the password must not go through."""
        with self.assertRaisesRegex(TypeError, "message"):
            problems(rules((f"{HERE}.NoReason", {})), "Str0ngPass2026")

    def test_rules_are_built_once_per_settings(self) -> None:
        settings = rules((f"{RULES}.CommonPasswordValidator", {}))
        self.assertIs(settings.built_password_validators, settings.built_password_validators)
        self.assertIs(CommonPasswordValidator().passwords, CommonPasswordValidator().passwords, "the list is read once")

    def test_the_browser_gets_the_attributes_of_the_configured_rules_only(self) -> None:
        self.assertEqual({"minlength": 8, "maxlength": 128, "pattern": ANY}, password_input_attributes(auth_settings=AuthSettings()))
        settings = rules(
            (f"{RULES}.LengthValidator", {"min_length": 12}), (f"{RULES}.LengthValidator", {"min_length": 10}), (f"{HERE}.NotTheEmail", {})
        )
        self.assertEqual({"minlength": 12, "maxlength": 128}, password_input_attributes(auth_settings=settings), "the first in the list wins")

        user = User(username="mia")
        configured = UserPasswordForm(user=user, auth_settings=settings)
        default = UserPasswordForm(user=user, auth_settings=AuthSettings())
        self.assertEqual(12, configured.password.render_kw["minlength"])
        self.assertNotIn("pattern", configured.password.render_kw)
        self.assertEqual(8, default.password.render_kw["minlength"], "one form's attributes do not leak into the next")
        self.assertNotIn("minlength", default.confirm_password.render_kw)


class EveryPageThatTakesANewPasswordTest(unittest.TestCase):
    """No page may be the way around a project's own rule: here a password equal to the account's email address."""

    def setUp(self) -> None:
        self.settings = runtime_settings()
        self.enterContext(patch.dict(conf.__dict__, {"settings": self.settings}))
        self.enterContext(patch("oldman.apps.admin.site.render_template", side_effect=render_with_request_environment))
        self.enterContext(patch("oldman.web.auth.session._revoke_tokens", AsyncMock()))  # needs Redis
        self.auth_settings = rules((f"{HERE}.NotTheEmail", {}))
        self.user = make_admin_user()
        self.manager = ExistingObjectDatabaseManager(self.user)
        self.app = FakeApp()
        session_manager = Session()
        session_manager.interface = cast(
            Any,
            SimpleNamespace(force_logout_user=AsyncMock(return_value=()), _logout_request=AsyncMock(), opened_session_id=Mock(return_value=None)),
        )
        self.app.ctx.session = session_manager
        install_admin(self.app, db_manager=self.manager, admin_site=AdminSite("password_rules_admin"), auth_settings=self.auth_settings)
        StatelessCSRFManager(cast(Any, self.app))
        UserManagementFlow(
            base_path="/people", login_path="/signin", user_model=User, auth_settings=self.auth_settings, db_manager=cast(Any, self.manager)
        ).register_routes(cast(Any, self.app), template_prefix="account", name_prefix="site_")

    def submit(self, route: str, form: dict[str, str], *, signed_in_as: int = 99, **kwargs: Any) -> Any:
        session = FakeSession(user_id=signed_in_as, username="op", is_active=True, is_staff=True, is_superuser=True)
        request = make_post_request(self.app, path=route, session=session, accept="application/json", form=form)
        request.client_ip = "203.0.113.9"
        handler = cast(Any, self.app.route_handlers[(route, ("POST",))])
        return asyncio.run(handler(request, **kwargs))

    def password(self, value: str) -> dict[str, str]:
        return {"password": value, "confirm_password": value}

    def assert_refused(self, response: Any) -> None:
        self.assertEqual({"password": "That is your email address"}, json.loads(response.body)["errors"])

    def test_a_signed_in_user_changing_their_own(self) -> None:
        route = "/control/user-session/password"
        own = {"current_password": "OldPass!2026", **self.password("alice@example.test")}
        self.assert_refused(self.submit(route, own, signed_in_as=12))
        self.assertTrue(self.user.check_password("OldPass!2026"))

        accepted = self.submit(route, {"current_password": "OldPass!2026", **self.password("anything")}, signed_in_as=12)
        self.assertEqual(0, json.loads(accepted.body)["error_code"])
        self.assertTrue(self.user.check_password("anything"), "the default rules are gone with the configured list")

    def test_an_operator_setting_someone_s(self) -> None:
        targets: dict[str, dict[str, Any]] = {
            "/control/oldman_user/<object_id>/password": {"object_id": "12"},
            "/people/<user_id:int>/password": {"user_id": 12},
        }
        for route, kwargs in targets.items():
            with self.subTest(route):
                self.assert_refused(self.submit(route, self.password("alice@example.test"), **kwargs))
                self.assertTrue(self.user.check_password("OldPass!2026"))

    def test_creating_an_account(self) -> None:
        """The new account is not stored yet: the rule sees what the form says about it."""
        new = {"username": "bob", "email": "Bob@Example.test", "is_active": "y", **self.password("bob@example.test")}
        for route in ("/control/oldman_user/new", "/people/new"):
            with self.subTest(route):
                self.assert_refused(self.submit(route, new))
        self.assertEqual([], self.manager.session.added)

    def test_a_reset_link(self) -> None:
        generator = PasswordResetTokenGenerator(self.settings.web.security.secret_key, expiry=self.auth_settings.password_reset.expiry)
        link: dict[str, Any] = {"uidb64": encode_user_id(12), "token": generator.make_token(self.user)}
        route = "/control/password-reset/<uidb64:str>/<token:str>"
        refused = self.submit(route, self.password("alice@example.test"), **link)
        self.assertEqual(200, refused.status)
        self.assertIn("That is your email address", refused.body.decode())
        self.assertTrue(self.user.check_password("OldPass!2026"))

        done = self.submit(route, self.password("anything"), **link)
        self.assertEqual(303, done.status)
        self.assertTrue(self.user.check_password("anything"))

    def test_the_form_cannot_be_built_without_the_account(self) -> None:
        """Left out, a rule that compares with the account would pass everything and say nothing."""
        with self.assertRaises(TypeError):
            UserPasswordForm(data=self.password("x"))  # type: ignore[call-arg]  # pyrefly: ignore[missing-argument]


if __name__ == "__main__":
    unittest.main()
