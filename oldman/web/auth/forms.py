"""Forms shared by every site that manages the configured User model: login, filter, create/edit, password."""

from __future__ import annotations

import inspect
import secrets
from functools import cache
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy import inspect as sqlalchemy_inspect

from oldman.auth import (
    AuthSettings,
    PasswordValidationError,
    normalize_email,
    password_input_attributes,
    set_user_password,
    user_identity,
    user_identity_matches,
    validate_password,
)
from oldman.db import explicit_primary_key_column, session_dialect
from oldman.i18n import gettext, gettext_lazy
from oldman.web.auth.permissions import can_manage_user, permissions_not_held, roles_installed
from oldman.web.components.forms import (
    BooleanField,
    CheckboxGroupField,
    CheckboxWidget,
    DateTimeLocalField,
    DateTimePickerWidget,
    EmailField,
    FieldLayout,
    FormLayout,
    PasswordField,
    Row,
    SelectField,
    StringField,
    TailwindForm,
    TailwindModelForm,
    TailwindTableFilterForm,
)
from oldman.web.components.forms.models import model_field_for_column
from oldman.web.components.forms.validators import DataRequired, InputRequired, Length, Optional, ValidationError


def _show_password_rules(form: Any, auth_settings: AuthSettings | None) -> None:
    """Put the HTML attributes of the configured rules on the form's new-password input; its own ``render_kw`` wins."""
    # A new dict: the declared render_kw belongs to the class, so every form of the process shares it.
    form.password.render_kw = {**password_input_attributes(auth_settings=auth_settings), **(form.password.render_kw or {})}


async def _password_follows_rules(form: Any, user: Any, auth_settings: AuthSettings | None) -> bool:
    """Report every configured rule the entered password breaks on the ``password`` field.

    由表单的 ``validate()`` 在其他校验都跑完之后调用，不放在 ``clean()`` 或 ``clean_password()`` 里：项目的子类
    覆写那两个方法又不调用 ``super()`` 是正常写法，规则不能因此失效。字段本身已经有错（没填）时不再检查。
    空密码不管有没有规则都不接受：允许留空的表单不调用这里。
    """
    if "password" not in form.cleaned_data:
        return True
    password = form.cleaned_data["password"]
    if password is None and form.password.data:
        raise TypeError(f"{type(form).__name__} turned the entered password into None; clean_password() must return the password")
    try:
        if not password:
            raise PasswordValidationError(form.password.gettext("This field is required."))
        # The same value, converted the same way, as the one that gets stored.
        await validate_password(str(password), user, auth_settings=auth_settings)
    except PasswordValidationError as error:
        for message in error.messages:
            form.add_error("password", message)
        form._cleaned_data.pop("password", None)
        form._validation_succeeded = False
        return False
    return True


def _check_confirmation(form: Any) -> None:
    """Require the second entry to match, unless a subclass left it out; the rules are not reported there again."""
    if "confirm_password" in form._fields and form.password.data != form.confirm_password.data:
        form.add_error("confirm_password", gettext("Passwords do not match"))


class UserPasswordForm(TailwindForm):
    """A new password for one account, entered twice, under the Auth setting ``password_validators``.

    ``user`` 是要改密码的账户，必须传：有的规则拿新密码和账户的资料比较，不传就会不声不响地失效。
    ``auth_settings`` 省略时用已安装的 Auth App 的设置。
    """

    password = PasswordField(
        cast(str, gettext_lazy("New Password")),
        validators=[DataRequired()],
        render_kw={"required": True, "autocomplete": "new-password"},
    )
    confirm_password = PasswordField(
        cast(str, gettext_lazy("Confirm Password")),
        validators=[DataRequired()],
        render_kw={"required": True, "autocomplete": "new-password"},
    )

    field_layout = (
        FieldLayout("password", "md:col-span-12"),
        FieldLayout("confirm_password", "md:col-span-12"),
    )

    def __init__(self, *args: Any, user: Any, auth_settings: AuthSettings | None = None, **kwargs: Any) -> None:
        """Keep the account whose password this is, and let the browser check the configured rules too."""
        super().__init__(*args, **kwargs)
        self.user = user
        self.auth_settings = auth_settings
        _show_password_rules(self, auth_settings)

    async def validate(self, extra_validators: dict[str, Any] | None = None) -> bool:
        """Hold the password to the configured rules once everything else has been validated."""
        valid = await super().validate(extra_validators=extra_validators)
        return await _password_follows_rules(self, self.user, self.auth_settings) and valid

    async def clean(self) -> None:
        """Require the confirmation to match."""
        _check_confirmation(self)


class SessionPasswordForm(UserPasswordForm):
    """A signed-in user changing their own password, which takes the current one as well.

    `UserPasswordForm` is what an administrator uses to set *another* account's password,
    and what the reset flow uses once a mailed token has already proved the request; neither
    can ask for a password the requester does not have. This one can, and must: its caller
    is holding a session, and a session is exactly what an attacker steals.
    """

    current_password = PasswordField(
        cast(str, gettext_lazy("Current Password")),
        validators=[DataRequired()],
        render_kw={"required": True, "autocomplete": "current-password"},
    )

    field_layout = (
        FieldLayout("current_password", "md:col-span-12"),
        FieldLayout("password", "md:col-span-12"),
        FieldLayout("confirm_password", "md:col-span-12"),
    )


BOOLEAN_FILTER_CHOICES = (
    ("", cast(str, gettext_lazy("All"))),
    ("true", cast(str, gettext_lazy("Yes"))),
    ("false", cast(str, gettext_lazy("No"))),
)
EDITABLE_USER_FIELDS = ("username", "email", "display_name", "is_active", "is_staff", "is_superuser")


class LoginForm(TailwindForm):
    """Collect login credentials plus the remember-me choice."""

    username = StringField(
        cast(str, gettext_lazy("Username")),
        id="username",
        validators=[DataRequired()],
        render_kw={
            "required": True,
            "autocomplete": "username",
            "placeholder": gettext_lazy("Enter username"),
            "autofocus": True,
        },
    )
    password = PasswordField(
        cast(str, gettext_lazy("Password")),
        id="password-input",
        validators=[DataRequired()],
        render_kw={
            "required": True,
            "autocomplete": "current-password",
            "placeholder": gettext_lazy("Enter password"),
        },
    )
    remember_me = BooleanField(cast(str, gettext_lazy("Remember me")), id="remember-me", widget=CheckboxWidget())


class UserFilterForm(TailwindTableFilterForm):
    """Filter a configured User table: search, the three flags and a last-login range."""

    q = StringField(
        cast(str, gettext_lazy("Search")),
        render_kw={"type": "search", "placeholder": gettext_lazy("Search username, email, display name")},
    )
    is_active = SelectField(cast(str, gettext_lazy("Active")), choices=BOOLEAN_FILTER_CHOICES, validators=[Optional()])
    is_staff = SelectField(cast(str, gettext_lazy("Staff")), choices=BOOLEAN_FILTER_CHOICES, validators=[Optional()])
    is_superuser = SelectField(cast(str, gettext_lazy("Superuser")), choices=BOOLEAN_FILTER_CHOICES, validators=[Optional()])
    last_login_from = DateTimeLocalField(
        cast(str, gettext_lazy("Last Login From")),
        format="%Y-%m-%dT%H:%M",
        validators=[Optional()],
        widget=DateTimePickerWidget(date_format="Y-m-d\\TH:i"),
    )
    last_login_to = DateTimeLocalField(
        cast(str, gettext_lazy("Last Login To")),
        format="%Y-%m-%dT%H:%M",
        validators=[Optional()],
        widget=DateTimePickerWidget(date_format="Y-m-d\\TH:i"),
    )

    # Inline bar: search, three prefixed selects, one "last login" range control.
    # The widths only matter when a project switches layout_style to "grid".
    layout = FormLayout(
        FieldLayout("q", "lg:col-span-6 md:col-span-12"),
        FieldLayout("is_active", "lg:col-span-2 md:col-span-4"),
        FieldLayout("is_staff", "lg:col-span-2 md:col-span-4"),
        FieldLayout("is_superuser", "lg:col-span-2 md:col-span-4"),
        Row(
            "last_login_from",
            "last_login_to",
            width="lg:col-span-6 md:col-span-12",
            as_range=True,
            label=cast(str, gettext_lazy("Last Login")),
        ),
    )


class UserModelForm(TailwindModelForm):
    """Shared validation and persistence for the configured User model (create and edit)."""

    current_user_id: int | None = None
    confirm_password: Any
    email: Any
    password: Any
    roles: Any
    username: Any

    def __init__(self, *args: Any, auth_settings: AuthSettings | None = None, **kwargs: Any) -> None:
        """Offer roles only where the service installs the roles App; a create form also shows the password rules."""
        super().__init__(*args, **kwargs)
        self.auth_settings = auth_settings
        if "password" in self._fields:
            _show_password_rules(self, auth_settings)
        self._roles_prepared = False
        if "roles" in self._fields and not roles_installed(getattr(self.request, "app", None)):
            del self["roles"]

    async def prepare_async_fields(self) -> None:
        """Load the roles to offer and, when showing a saved user, the ones they hold."""
        await super().prepare_async_fields()
        if "roles" not in self._fields or self._roles_prepared:
            return
        if self.session is None:
            raise RuntimeError("The user form lists roles from the database; bind it to a session")
        from oldman.apps.roles.models import Role, UserRole

        rows = (await self.session.execute(select(Role.id, Role.name).order_by(Role.name))).all()
        if not rows:
            # No roles yet: nothing to offer, and nothing for save_roles() to write.
            del self["roles"]
            return
        self.roles.choices = [(role_id, name) for role_id, name in rows]
        # raw_data is None only when no submission was read: then show what the user holds now.
        if self.roles.raw_data is None and self.instance is not None:
            held = await self.session.execute(select(UserRole.role_id).where(UserRole.user_id == user_identity(self.instance)))
            self.roles.data = list(held.scalars().all())
        self._roles_prepared = True

    async def clean_roles(self) -> list[int]:
        """The checked roles. A role given anew must grant only what the operator holds, unless they are a superuser.

        Otherwise whoever may edit users could hand an ordinary account the most powerful role,
        and every page that checks only `has_perm` would let that account in. Roles the user
        already holds, and taking roles away, are not restricted.
        """
        chosen = list(self.roles.data or [])
        if self.session is None:
            return chosen
        from oldman.apps.roles.models import Role, UserRole

        held: set[int] = set()
        if self.instance is not None:
            rows = await self.session.execute(select(UserRole.role_id).where(UserRole.user_id == user_identity(self.instance)))
            held = set(rows.scalars().all())
        added = set(chosen) - held
        if not added:
            return chosen
        granting = (await self.session.execute(select(Role.name, Role.permissions).where(Role.id.in_(added)))).all()
        refused = sorted([name for name, permissions in granting if await permissions_not_held(self.request, permissions)])
        if refused:
            raise ValidationError(gettext("You can only give roles whose permissions you hold: %(roles)s", roles=", ".join(refused)))
        return chosen

    async def clean_username(self) -> str:
        """Validate username uniqueness before a database constraint can fail."""
        username = str(self.username.data or "").strip()
        if self.session is None or not username:
            return username
        result = await self.session.execute(select(self.model).where(self.model.username == username))
        existing = result.scalar_one_or_none()
        if existing is not None and not self.is_same_instance(existing):
            self.add_error("username", gettext("Username already exists"))
        return username

    async def clean_email(self) -> str | None:
        """Validate optional email uniqueness before persistence; EmailField already settled the spelling."""
        email = normalize_email(str(self.email.data or ""))
        if email is None:
            return None
        if self.session is None:
            return email
        # Legacy rows may still carry mixed case; compare lowercased so they count as taken too.
        result = await self.session.execute(select(self.model).where(func.lower(self.model.email) == email))
        existing = result.scalar_one_or_none()
        if existing is not None and not self.is_same_instance(existing):
            self.add_error("email", gettext("Email already exists"))
        return email

    async def clean_explicit_primary_key(self) -> Any:
        """Validate a user-supplied primary key before database persistence."""
        primary_key = list(self.mapper.primary_key)[0]
        field_name = primary_key.key
        value = self._fields[field_name].data
        if self.session is None or value is None or value == "":
            return value
        result = await self.session.execute(select(self.model).where(getattr(self.model, field_name) == value))
        existing = result.scalar_one_or_none()
        if existing is not None and not self.is_same_instance(existing):
            self.add_error(
                field_name,
                gettext("%(field)s already exists", field=self._fields[field_name].label.text),
            )
        return value

    async def validate(self, extra_validators: dict[str, Any] | None = None) -> bool:
        """Hold the password, where the form takes one, to the configured rules once everything else has been validated."""
        valid = await super().validate(extra_validators=extra_validators)
        if "password" not in self._fields or not (self.password.data or self.cleaned_data.get("password")):
            # Nothing entered: an error by now, unless a subclass made the password optional. save() knows what that means.
            return valid
        # The rules get the account as saving would leave it, on an object of its own: a new account does not exist
        # yet, and an existing one belongs to a database session that would write what a refused form put on it.
        account = self.model()
        if self.instance is not None:
            stored = sqlalchemy_inspect(self.instance).dict
            for attribute in self.mapper.column_attrs:
                if attribute.key in stored:
                    setattr(account, attribute.key, stored[attribute.key])
        # super(): a subclass's own populate_obj() may count on a form that passed, and this one may have errors.
        super().populate_obj(account)
        return await _password_follows_rules(self, account, self.auth_settings) and valid

    async def clean(self) -> None:
        """Keep other operators to ordinary accounts, protect the current user and validate password confirmation."""
        await super().clean()
        # Only a superuser may touch a staff or superuser account, or make one (the rule every
        # user-management path applies). A form bound to no request has no operator to go by,
        # and refuses as it would for anyone else.
        makes_privileged = bool(self.cleaned_data.get("is_staff") or self.cleaned_data.get("is_superuser"))
        if not can_manage_user(self.request, self.instance, makes_privileged=makes_privileged):
            raise ValidationError(gettext("Permission denied"))
        if self.instance is not None and user_identity_matches(self.instance, self.current_user_id):
            if self.cleaned_data.get("is_active") is False:
                self.add_error("is_active", gettext("cannot disable current user"))
            if self.cleaned_data.get("is_staff") is False:
                self.add_error("is_staff", gettext("cannot remove current user staff access"))
            if self.cleaned_data.get("is_superuser") is False:
                self.add_error("is_superuser", gettext("cannot remove current user superuser access"))
        if "password" in self._fields:
            _check_confirmation(self)

    async def save(self, *, commit: bool = False, session: Any = None) -> Any:
        """Persist profile fields and hash the entered password.

        子类把密码改成选填、又没有填时：已有账户的密码不变；新账户得到一个没有人知道的随机密码，
        要靠找回密码或项目自己的邀请流程来设置。存空字符串的话，空密码就能登录。
        """
        creating = self.instance is None  # super().save() makes the new account the form's instance
        user = await super().save(commit=False)
        if bool(getattr(user, "is_superuser", False)):
            user.is_staff = True
        if "password" in self._fields:
            password = self.cleaned_data["password"]
            if not password and creating:
                password = secrets.token_urlsafe(32)
            if password:
                await set_user_password(user, str(password))
        if commit:
            active_session = session or self.session
            if active_session is None:
                raise ValueError("save(commit=True) requires a session")
            active_session.add(user)
            flush_result = active_session.flush()
            if inspect.isawaitable(flush_result):
                await flush_result
        return user

    async def save_roles(self, session: Any, user: Any) -> bool:
        """Make the user hold the checked roles, and report whether that changed anything.

        Call it once the user row is written, inside the same transaction: a new user has no
        id before then. When it returns True, end the user's logins after the commit, as for
        changed access flags: sessions and tokens carry the role ids they were opened with.
        A form without the roles field (no roles App, or no roles yet) writes nothing.
        """
        if "roles" not in self._fields:
            return False
        from oldman.apps.roles.store import replace_user_roles

        return await replace_user_roles(session, user_identity(user), self.cleaned_data.get("roles") or [])

    def is_same_instance(self, other: Any) -> bool:
        """Compare rows without assuming the primary key is named ``id``."""
        if self.instance is None:
            return False
        try:
            primary_key = list(self.mapper.primary_key)
            return len(primary_key) == 1 and getattr(other, primary_key[0].key) == getattr(self.instance, primary_key[0].key)
        except (AttributeError, TypeError):
            return other is self.instance

    @property
    def mapper(self):
        """Return the mapped model metadata used by identity comparisons."""
        return sqlalchemy_inspect(self.model)


@cache
def user_edit_form_class(user_model: type[Any]) -> type[UserModelForm]:
    """A ModelForm for editing the configured User model's profile and flags."""
    return _user_model_form_class(user_model, create=False, include_explicit_primary_key=False)


def user_create_form_class(user_model: type[Any], *, session: Any = None, dialect: Any = None) -> type[UserModelForm]:
    """A ModelForm for creating a User: profile, flags, password plus confirmation."""
    mapper = sqlalchemy_inspect(user_model)
    resolved_dialect = dialect or session_dialect(session)
    include_primary_key = explicit_primary_key_column(mapper, dialect=resolved_dialect) is not None
    return _user_model_form_class(
        user_model,
        create=True,
        include_explicit_primary_key=include_primary_key,
    )


@cache
def _user_model_form_class(
    user_model: type[Any],
    *,
    create: bool,
    include_explicit_primary_key: bool,
) -> type[UserModelForm]:
    mapper = sqlalchemy_inspect(user_model)
    model_fields = list(EDITABLE_USER_FIELDS)
    field_layout: list[FieldLayout] = [
        FieldLayout("username", "md:col-span-6"),
        FieldLayout("email", "md:col-span-6"),
        FieldLayout("display_name", "md:col-span-6"),
    ]
    fields: dict[str, Any] = {
        "username": StringField(
            cast(str, gettext_lazy("Username")),
            validators=[DataRequired(), Length(max=150)],
            render_kw={"required": True, "maxlength": 150},
        ),
        "email": EmailField(
            cast(str, gettext_lazy("Email")),
            validators=[Optional()],
        ),
        "display_name": StringField(
            cast(str, gettext_lazy("Display Name")),
            validators=[Optional(), Length(max=150)],
            render_kw={"maxlength": 150},
        ),
        # Checked on a new user, like the model's default: an account created without touching it can sign in.
        # An edit shows the stored value, and a submitted form without the box still means inactive.
        "is_active": BooleanField(cast(str, gettext_lazy("Active")), description=cast(str, gettext_lazy("Can sign in")), default=True),
        "is_staff": BooleanField(cast(str, gettext_lazy("Staff")), description=cast(str, gettext_lazy("Staff member; can sign in to the Admin"))),
        "is_superuser": BooleanField(cast(str, gettext_lazy("Superuser")), description=cast(str, gettext_lazy("Has every permission"))),
        # Dropped per form where the service has no roles App; choices come from the database.
        "roles": CheckboxGroupField(cast(str, gettext_lazy("Roles")), coerce=int, choices=[]),
    }
    primary_key = list(mapper.primary_key)[0]
    if not create and primary_key.key in model_fields:
        # Session identity is backed by the persisted primary key.  Editing it
        # would orphan the active session and bypass the self-protection
        # rules, so custom protocol models may only collect it during create.
        model_fields.remove(primary_key.key)
        fields.pop(primary_key.key, None)
        field_layout = [item for item in field_layout if item.name != primary_key.key]
    if create:
        if include_explicit_primary_key:
            field_name = primary_key.key
            if field_name not in fields:
                fields[field_name] = model_field_for_column(primary_key, mapper=mapper)
                model_fields.insert(0, field_name)
                field_layout.insert(0, FieldLayout(field_name, "md:col-span-6"))
            validators = list(fields[field_name].kwargs.get("validators", []))
            if fields[field_name].field_class is not BooleanField and not any(
                isinstance(validator, (DataRequired, InputRequired)) for validator in validators
            ):
                fields[field_name].kwargs["validators"] = [InputRequired(), *validators]
            if not hasattr(UserModelForm, f"clean_{field_name}"):
                fields[f"clean_{field_name}"] = UserModelForm.clean_explicit_primary_key
        fields.update(
            password=PasswordField(
                cast(str, gettext_lazy("Password")),
                validators=[DataRequired()],
                render_kw={"required": True, "autocomplete": "new-password"},
            ),
            confirm_password=PasswordField(
                cast(str, gettext_lazy("Confirm Password")),
                validators=[DataRequired()],
                render_kw={"required": True, "autocomplete": "new-password"},
            ),
        )
        field_layout.extend(
            (
                FieldLayout("password", "md:col-span-6"),
                FieldLayout("confirm_password", "md:col-span-6"),
            )
        )
    field_layout.extend(
        (
            # The three switch cards share one row under the text fields.
            FieldLayout("is_active", "md:col-span-4 md:col-start-1"),
            FieldLayout("is_staff", "md:col-span-4"),
            FieldLayout("is_superuser", "md:col-span-4"),
            FieldLayout("roles"),
        )
    )
    fields["field_layout"] = tuple(field_layout)
    fields["Meta"] = type("Meta", (), {"model": user_model, "fields": model_fields})
    suffix = "CreateForm" if create else "EditForm"
    return type(f"{user_model.__name__}{suffix}", (UserModelForm,), fields)


__all__ = [
    "BOOLEAN_FILTER_CHOICES",
    "EDITABLE_USER_FIELDS",
    "LoginForm",
    "SessionPasswordForm",
    "UserFilterForm",
    "UserModelForm",
    "UserPasswordForm",
    "user_create_form_class",
    "user_edit_form_class",
]
