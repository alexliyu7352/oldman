"""Strongly typed settings owned by the Auth application."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from oldman.auth.password_validation import PasswordValidator


def _dotted_path(value: str, *, setting: str) -> str:
    """Strip one configured import path and require a module attribute."""
    normalized = value.strip()
    module_name, separator, attribute = normalized.rpartition(".")
    if not separator or not module_name or not attribute:
        raise ValueError(f"{setting} must be a dotted import path")
    return normalized


class PasswordResetSettings(BaseModel):
    """How long a reset link lives and how often one client may ask for one."""

    model_config = ConfigDict(extra="forbid")

    expiry: int = Field(default=60 * 60 * 24, gt=0, description="Seconds a password reset link stays valid")
    ip_limit: int = Field(default=5, ge=0, description="Reset requests one IP may make per ip_window; more get a 429")
    ip_window: int = Field(default=60 * 15, gt=0, description="Window in seconds for ip_limit")
    email_limit: int = Field(default=3, ge=0, description="Reset mails one address may receive per email_window; more are silently skipped")
    email_window: int = Field(default=60 * 60, gt=0, description="Window in seconds for email_limit")


class LoginSettings(BaseModel):
    """How many failed sign-ins one caller or one account may spend before it has to wait.

    Only failures count, so an ordinary visitor who signs in on the first try never reaches
    these numbers. The address limit is the looser of the two because a whole office can
    share one: the username limit is what actually protects a single account.
    """

    model_config = ConfigDict(extra="forbid")

    ip_limit: int = Field(default=20, ge=0, description="Failed sign-ins one IP may make per ip_window; more get a 429. 0 disables")
    ip_window: int = Field(default=60 * 15, gt=0, description="Window in seconds for ip_limit")
    username_limit: int = Field(
        default=5, ge=0, description="Failed sign-ins one username may collect per username_window; more get a 429. 0 disables"
    )
    username_window: int = Field(default=60 * 15, gt=0, description="Window in seconds for username_limit")


class PasswordValidatorConfig(BaseModel):
    """One rule for new passwords and the options it is built with."""

    model_config = ConfigDict(extra="forbid")

    validator: str = Field(description="Import path of the password validator class")
    options: dict[str, Any] = Field(default_factory=dict, description="Keyword arguments the class is built with")

    @field_validator("validator")
    @classmethod
    def normalize_validator_path(cls, value: str) -> str:
        """Strip the import path and require a module attribute."""
        return _dotted_path(value, setting="auth.password_validators[].validator")


def _default_password_validators() -> list[PasswordValidatorConfig]:
    """8 to 128 characters, with letters and numbers."""
    return [
        PasswordValidatorConfig(validator="oldman.auth.password_validation.LengthValidator"),
        PasswordValidatorConfig(validator="oldman.auth.password_validation.LettersAndNumbersValidator"),
    ]


class AuthSettings(BaseModel):
    """The User model of one service and the rules its accounts follow."""

    model_config = ConfigDict(extra="forbid")

    user_model: str = Field(
        default="oldman.auth.models.User",
        min_length=1,
        description="Import path of the configured User model",
    )
    password_validators: list[PasswordValidatorConfig] = Field(
        default_factory=_default_password_validators,
        description=(
            "Rules a new password must meet, wherever someone enters one; the list replaces the default "
            "(8-128 characters, letters and numbers). Services that share users need the same list"
        ),
    )
    password_reset: PasswordResetSettings = Field(
        default_factory=PasswordResetSettings,
        description="Password reset link lifetime and request limits",
    )
    login: LoginSettings = Field(
        default_factory=LoginSettings,
        description="Failed sign-in limits per client address and per username",
    )

    @field_validator("user_model")
    @classmethod
    def normalize_user_model_path(cls, value: str) -> str:
        """Strip the import path and require a module attribute."""
        return _dotted_path(value, setting="auth.user_model")

    @cached_property
    def built_password_validators(self) -> tuple[PasswordValidator, ...]:
        """The configured rules, built once per settings instance.

        规则类可能在构造时读文件，所以不在每次改密码时重建。延后导入：规则所在的模块要用到这里的类型。
        """
        from oldman.auth.password_validation import build_password_validators

        return build_password_validators(self.password_validators)


__all__ = ["AuthSettings", "LoginSettings", "PasswordResetSettings", "PasswordValidatorConfig"]
