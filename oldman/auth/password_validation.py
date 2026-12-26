"""Rules a new password must meet, after django.contrib.auth.password_validation.

规则由 Auth App 的设置 ``password_validators`` 列出，框架里每个有人输入新密码的地方（找回密码、改自己的密码、用户管理、
内置 Admin、命令行）都用这一份。``set_password()`` 不检查：和 Django 一样，直接调用它的是开发者写的代码，不是用户的输入。
"""

# UserAttributeSimilarityValidator, CommonPasswordValidator and common-passwords.txt.gz are adapted from
# Django 5.2 (django/contrib/auth/password_validation.py). BSD 3-Clause notice: LICENSES/Django-BSD-3-Clause.txt.

from __future__ import annotations

import gzip
import inspect
import re
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path
from typing import Any, Protocol

from oldman.auth.services import _auth_settings
from oldman.auth.settings import AuthSettings, PasswordValidatorConfig
from oldman.i18n import LazyTranslation, gettext, gettext_lazy
from oldman.utils.module_loading import import_string

COMMON_PASSWORDS_PATH = Path(__file__).with_name("common-passwords.txt.gz")


class PasswordValidationError(ValueError):
    """A new password breaks one or more rules; ``messages`` holds one sentence for each, and there is at least one."""

    def __init__(self, message: str | LazyTranslation, *more: str | LazyTranslation) -> None:
        super().__init__(message, *more)
        self.messages = (message, *more)

    def __str__(self) -> str:
        return " ".join(str(message) for message in self.messages)


class PasswordValidator(Protocol):
    """One rule, built from its entry in ``password_validators`` with ``options`` as keyword arguments.

    ``validate`` 在密码不合规则时抛 ``PasswordValidationError``，合格就什么也不做。``user`` 是这个密码所属的账户；
    新建账户时它还没有存进数据库，只有表单里填的字段。没有账户可言时是 None。

    类上可以另有 ``input_attributes``：一个字典，写进密码输入框的 HTML 属性（``minlength``、``pattern`` 这类），
    让浏览器在提交之前就先拦一次。
    """

    async def validate(self, password: str, user: Any | None) -> None: ...


class LengthValidator:
    """The password has at least ``min_length`` characters and, unless ``max_length`` is None, at most that many."""

    def __init__(self, min_length: int = 8, max_length: int | None = 128) -> None:
        if min_length < 1 or (max_length is not None and max_length < min_length):
            raise ValueError("LengthValidator needs 1 <= min_length <= max_length")
        self.min_length = min_length
        self.max_length = max_length
        self.input_attributes = {"minlength": min_length} | ({} if max_length is None else {"maxlength": max_length})

    async def validate(self, password: str, user: Any | None) -> None:
        del user
        if self.max_length is None:
            if len(password) < self.min_length:
                raise PasswordValidationError(gettext("Password must be at least %(min)s characters", min=self.min_length))
        elif not self.min_length <= len(password) <= self.max_length:
            raise PasswordValidationError(gettext("Password must be %(min)s-%(max)s characters", min=self.min_length, max=self.max_length))


class LettersAndNumbersValidator:
    """The password has at least one letter (a-z, either case) and one digit."""

    input_attributes = {"pattern": r"(?=.*[A-Za-z])(?=.*[0-9]).*"}

    async def validate(self, password: str, user: Any | None) -> None:
        del user
        if not (re.search("[A-Za-z]", password) and re.search("[0-9]", password)):
            raise PasswordValidationError(gettext("Password must include letters and numbers"))


@cache
def _common_passwords(path: Path) -> frozenset[str]:
    """Read one list of lowercase passwords, a line each; a ``.gz`` file is unpacked."""
    opened = gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open(encoding="utf-8")
    with opened as lines:
        return frozenset(line.strip() for line in lines)


class CommonPasswordValidator:
    """The password is not in a list of common ones, by default the 20,000 that Django ships.

    ``password_list_path`` 换成自己的名单：UTF-8 文本，一行一个，全部小写；文件名以 ``.gz`` 结尾时先解压。
    比较时不分大小写。
    """

    def __init__(self, password_list_path: str | Path = COMMON_PASSWORDS_PATH) -> None:
        self.passwords = _common_passwords(Path(password_list_path))

    async def validate(self, password: str, user: Any | None) -> None:
        del user
        if password.lower().strip() in self.passwords:
            raise PasswordValidationError(gettext("This password is too common"))


_ATTRIBUTE_LABELS = {
    "username": gettext_lazy("Username"),
    "email": gettext_lazy("Email"),
    "display_name": gettext_lazy("Display Name"),
}


class UserAttributeSimilarityValidator:
    """The password is not much like the account's own details: ``user_attributes``, whole or any word of them.

    ``max_similarity`` 是允许的最大相似度，1.0 表示只拒绝字符完全相同的，越小越严，最小 0.1。账户没有的属性、
    空的属性和不是字符串的属性跳过。
    """

    def __init__(self, user_attributes: Sequence[str] = ("username", "email", "display_name"), max_similarity: float = 0.7) -> None:
        if not 0.1 <= max_similarity <= 1.0:
            raise ValueError("UserAttributeSimilarityValidator needs 0.1 <= max_similarity <= 1.0")
        if isinstance(user_attributes, str):
            # YAML `user_attributes: email`: read as a sequence it would name the attributes "e", "m", "a"…, and check nothing.
            raise ValueError("UserAttributeSimilarityValidator needs a list of user_attributes, not one string")
        self.user_attributes = tuple(user_attributes)
        self.max_similarity = max_similarity

    async def validate(self, password: str, user: Any | None) -> None:
        if user is None:
            return
        lowered = password.lower()
        for name in self.user_attributes:
            value = getattr(user, name, None)
            if not isinstance(value, str):
                continue
            value = value.lower()
            if any(self._similar(lowered, part) for part in (*re.split(r"\W+", value), value) if part):
                label = _ATTRIBUTE_LABELS.get(name) or name.replace("_", " ")
                raise PasswordValidationError(gettext("Password is too similar to the account's details: %(field)s", field=label))

    def _similar(self, password: str, part: str) -> bool:
        # quick_ratio() cannot exceed 2 * len(part) / len(password) here, so a very long input skips the comparison.
        if len(password) >= 10 * len(part) and len(part) < self.max_similarity / 2 * len(password):
            return False
        return SequenceMatcher(a=password, b=part).quick_ratio() >= self.max_similarity


def build_password_validators(entries: Sequence[PasswordValidatorConfig]) -> tuple[PasswordValidator, ...]:
    """Build the listed rules in order; one that cannot be built names its entry in the error."""
    built: list[PasswordValidator] = []
    for entry in entries:
        try:
            validator = import_string(entry.validator)(**entry.options)
        except Exception as error:
            raise ValueError(f"auth.password_validators: {entry.validator!r} could not be built: {error}") from error
        # Django's validators are synchronous: called here, one would work until the first good password.
        if not inspect.iscoroutinefunction(getattr(validator, "validate", None)):
            raise TypeError(f"auth.password_validators: {entry.validator!r} needs `async def validate(self, password, user)`")
        built.append(validator)
    return tuple(built)


def resolve_password_validators(*, auth_settings: AuthSettings | None = None) -> tuple[PasswordValidator, ...]:
    """The rules in force, of the given settings or the installed Auth App's; the first call builds them."""
    return _auth_settings(auth_settings).built_password_validators


def password_input_attributes(*, auth_settings: AuthSettings | None = None) -> dict[str, Any]:
    """The HTML attributes that let the browser check a new password before it is sent.

    两条规则给出同一个属性时，以排在前面的为准；另一条仍由服务器检查。
    """
    attributes: dict[str, Any] = {}
    for validator in reversed(resolve_password_validators(auth_settings=auth_settings)):
        declared: Mapping[str, Any] = getattr(validator, "input_attributes", {})
        attributes.update(declared)
    return attributes


async def validate_password(password: str, user: Any | None, *, auth_settings: AuthSettings | None = None) -> None:
    """Check a new password against every configured rule; raise one error with all the reasons.

    项目自己的注册页等入口在写入密码之前调用它。``user`` 必须写出来：是账户就传账户（可以是还没存库的），
    确实没有账户才传 None，此时与账户资料比较的规则不起作用。
    """
    messages: list[str | LazyTranslation] = []
    for validator in resolve_password_validators(auth_settings=auth_settings):
        try:
            await validator.validate(password, user)
        except PasswordValidationError as error:
            messages.extend(error.messages)
    if messages:
        raise PasswordValidationError(*messages)


__all__ = [
    "CommonPasswordValidator",
    "LengthValidator",
    "LettersAndNumbersValidator",
    "PasswordValidationError",
    "PasswordValidator",
    "UserAttributeSimilarityValidator",
    "password_input_attributes",
    "resolve_password_validators",
    "validate_password",
]
