"""Account commands of the Auth App: create a superuser, change a password.

They belong with the users, not with the built-in Admin: a dashboard without the Admin creates its first
account with them too. Ending the logins a password change leaves behind is the web layer's work
(sessions, tokens), so that import waits until a command runs and ``oldman.auth`` itself never imports
``oldman.web``.
"""

from __future__ import annotations

import os

from oldman.auth import (
    AbstractUser,
    PasswordValidationError,
    change_user_password,
    ensure_superuser,
    get_user_by_username,
    get_user_model,
    normalize_email,
    user_identity,
    validate_password,
)
from oldman.cli import Command, tui
from oldman.i18n import gettext
from oldman.i18n import gettext_lazy as _


def _username(value: str | None, *, noinput: bool = False) -> str:
    """Return one non-empty username from an option or a question.

    `--noinput` 下不提问：要么有参数，要么直接说缺了 `--username`，比"需要终端"的报错更好查。
    """
    if value is None and noinput:
        raise ValueError(gettext("--username is required for a non-interactive run."))
    username = (value if value is not None else tui.ask(gettext("Username"))).strip()
    if not username:
        raise ValueError(gettext("Username cannot be empty."))
    return username


SUPERUSER_PASSWORD_ENV = "OLDMAN_SUPERUSER_PASSWORD"


async def _warn_about_password(password: str, user: AbstractUser) -> bool:
    """Say which of the configured password rules it breaks; True when it breaks none."""
    try:
        await validate_password(password, user)
    except PasswordValidationError as error:
        for message in error.messages:
            tui.warning(message)
        return False
    return True


async def _prompt_password(user: AbstractUser, *, key: str | None = None) -> str:
    """Read one password twice without exposing it in command arguments or terminal output.

    With `key` the password can be preset through the environment (see `tui.answer_variable`),
    which, like `OLDMAN_SUPERUSER_PASSWORD`, keeps it out of the process list and shell history.

    密码不合 `password_validators` 的规则时说明原因，再问要不要照用（与 Django 的 createsuperuser 相同）：命令行是管理员的
    救急手段，不能把人挡在外面。预置的密码没有人可以回答，只提醒。
    """
    while True:
        password = str(tui.ask(gettext("Password"), secret=True, confirm_secret=True, key=key))
        if await _warn_about_password(password, user) or (key is not None and tui.answer_variable(key) in os.environ):
            return password
        if tui.confirm(gettext("Use this password anyway?")):
            return password


def _noninteractive_password() -> str:
    """Read the password from the environment for scripted runs.

    命令行参数会进入进程列表和 shell 历史，所以自动化场景用环境变量，不加 --password。
    """
    password = os.environ.get(SUPERUSER_PASSWORD_ENV, "")
    if not password:
        raise ValueError(gettext("%(variable)s must be set for a non-interactive run.", variable=SUPERUSER_PASSWORD_ENV))
    return password


class CreateSuperuser(Command):
    """Create one new active staff superuser."""

    name = "createsuperuser"
    help = _("Create Superuser")

    async def handle(
        self,
        username: str | None = None,
        email: str | None = None,
        noinput: bool = False,
        update: bool = False,
    ) -> str:
        """Prompt for missing credentials and create one configured User.

        `--noinput` 给脚本和门禁用：用户名和邮箱来自参数，密码来自 `OLDMAN_SUPERUSER_PASSWORD`；密码不合规则时只提醒。

        同名用户存在时默认拒绝，`--noinput` 也一样：`ensure_superuser` 会覆盖密码并把账号提成
        active+staff+superuser，发布脚本重复执行会静默回滚管理员自己改过的密码，拿一个普通用户名
        执行则等于提权。要这种"有就更新"的语义得显式写 `--update`。更新时该用户已有的登录
        全部结束，和其他改密入口一样。
        """
        selected_username = _username(username, noinput=noinput)
        existing = await get_user_by_username(selected_username)
        if existing is not None and not update:
            raise ValueError(gettext("Username already exists"))

        answered_email = email if email is not None or noinput else tui.ask(gettext("Email"), required=False)
        selected_email = (answered_email or "").strip() or None
        # Only for the rules that compare the password with the account's details; nothing is written with it.
        account = existing or get_user_model()(username=selected_username, email=normalize_email(selected_email))
        if noinput:
            password = _noninteractive_password()
            await _warn_about_password(password, account)
        else:
            password = await _prompt_password(account)
        await ensure_superuser(selected_username, password, selected_email)
        if existing is None:
            return gettext("User created")
        from oldman.web.auth import end_user_logins

        await end_user_logins(user_identity(existing))
        return gettext("User updated")


class ChangePassword(Command):
    """Change one existing configured User password."""

    name = "changepassword"
    help = _("Change Password")

    async def handle(self, username: str) -> str:
        """Find the selected User, replace its password and end the logins opened under the old one."""
        selected_username = _username(username)
        user = await get_user_by_username(selected_username)
        if user is None:
            raise ValueError(gettext("User not found."))

        user_id = user_identity(user)
        changed = await change_user_password(user_id, await _prompt_password(user, key="changepassword.password"))
        if changed is None:
            raise ValueError(gettext("User not found."))
        from oldman.web.auth import end_user_logins

        await end_user_logins(user_id)
        return gettext("Password changed")


__all__ = ["SUPERUSER_PASSWORD_ENV", "ChangePassword", "CreateSuperuser"]
