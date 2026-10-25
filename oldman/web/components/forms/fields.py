"""Form 字段类。"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, Unpack, cast

from slugify import slugify

from oldman.i18n import LazyTranslation

from ._core import EmailField as HTML5EmailField
from ._core import FieldList, FileField, FormField, SelectField, SelectMultipleField, StringField, TextAreaField, ValidationError
from ._core import Form as CoreForm
from ._core.fields.choices import SelectFieldOptions
from ._core.fields.core import BaseFieldOptions, FieldOptions
from ._core.form import BaseForm
from ._core.utils import unset_value
from ._core.widgets import CheckboxInput
from .choices import ModelChoice
from .widgets import AjaxAutocompleteWidget, AjaxSelectWidget, ColorPickerWidget, RichTextWidget, TagsInputWidget

EMAIL_MAX_LENGTH = 254
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LoadedChoiceOptions(SelectFieldOptions, total=False):
    """The keywords a select field that supplies its own choices and coercion takes (ModelChoiceField, AjaxSelectField)."""

    validate_choice: bool


class RemoteChoiceOptions(LoadedChoiceOptions, total=False):
    """The keywords of a remote select field: those of a select that loads its choices, and ``allowed_values``."""

    allowed_values: Any


class RemoteFieldOptions(FieldOptions, total=False):
    """The keywords of a remote autocomplete field: the field options and ``allowed_values``."""

    allowed_values: Any


class JSONListOptions(BaseFieldOptions, total=False):
    """The keywords ``JSONListField`` passes on to ``FieldList``."""

    min_entries: int
    max_entries: int | None
    separator: str
    default: Any


def normalize_email_text(value: object) -> str:
    """One spelling per address: stripped and lowercased. Mail providers compare addresses this way in practice."""
    return str(value or "").strip().lower()


class EmailField(HTML5EmailField):
    """An `<input type="email">` that stores the address normalized (stripped, lowercased) and checks its shape.

    The User table's unique index is case-sensitive, so the form has to settle on one spelling before
    the row is written; lookups such as the password reset can then match exactly.
    """

    def __init__(self, label: Any = None, validators: Any = None, **kwargs: Unpack[FieldOptions]) -> None:
        render_kw = dict(kwargs.get("render_kw") or {})
        render_kw.setdefault("maxlength", EMAIL_MAX_LENGTH)
        render_kw.setdefault("autocomplete", "email")
        kwargs["render_kw"] = render_kw
        super().__init__(label, validators, **kwargs)

    def process_formdata(self, valuelist: list[Any]) -> None:
        super().process_formdata(valuelist)
        if self.data:
            self.data = normalize_email_text(self.data)

    def pre_validate(self, form: BaseForm) -> None:
        """Reject a malformed or oversized address; emptiness is left to DataRequired/Optional."""
        super().pre_validate(form)
        if not self.data:
            return
        value = str(self.data)
        if len(value) > EMAIL_MAX_LENGTH or EMAIL_PATTERN.fullmatch(value) is None:
            raise ValidationError(self.gettext("Enter a valid email address"))


def _normalize_tags(value: object, delimiter: str) -> str:
    """把分隔文本整理为去空、去重且顺序稳定的字符串。"""
    items = (item.strip() for item in str(value or "").split(delimiter))
    return delimiter.join(dict.fromkeys(item for item in items if item))


class ColorPickerField(StringField):
    """Store normalized six-digit RGB or eight-digit RGBA hex colors.

    保存规范化的六位 RGB 或八位 RGBA HEX 颜色。
    """

    def __init__(self, label: Any = None, validators: Any = None, *, allow_alpha: bool = True, **kwargs: Unpack[FieldOptions]) -> None:
        kwargs.setdefault("widget", ColorPickerWidget(allow_alpha=allow_alpha))
        super().__init__(label, validators, **kwargs)
        self.allow_alpha = allow_alpha

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Emit lowercase hex consistently for stable model/browser comparisons.

        统一输出小写 HEX，便于模型和前端稳定比较。
        """
        super().process_formdata(valuelist)
        if self.data:
            self.data = str(self.data).strip().lower()

    def pre_validate(self, form: BaseForm) -> None:
        """Reject non-hex browser or client submissions.

        拒绝浏览器或客户端提交的非 HEX 值。
        """
        super().pre_validate(form)
        if not self.data:
            return
        pattern = r"#[0-9a-f]{6}(?:[0-9a-f]{2})?" if self.allow_alpha else r"#[0-9a-f]{6}"
        if re.fullmatch(pattern, str(self.data)) is None:
            raise ValidationError(self.gettext("Not a valid color value."))


class SlugField(StringField):
    """Normalize submissions as URL slugs, optionally filling empty values from another form field.

    把提交值规范为 URL slug，并可从同一表单的其他字段补全空值。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        source_field: str | None = None,
        allow_unicode: bool = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        super().__init__(label, validators, **kwargs)
        self.source_field = source_field
        self.allow_unicode = allow_unicode

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Normalize only submitted values without rewriting model initial values used for editing.

        只规范用户提交的值，不改写用于编辑展示的模型初始值。
        """
        super().process_formdata(valuelist)
        if self.data:
            self.data = slugify(str(self.data), allow_unicode=self.allow_unicode)

    def validate(self, form: BaseForm, extra_validators: Any = ()) -> bool:
        """Generate empty values from a source field while preserving the meaning of user-supplied values.

        空值可从指定源字段生成；用户已填写时始终保留其语义。
        """
        if not self.data and self.source_field:
            source = form._fields.get(self.source_field)
            if source is None:
                raise ValueError(f"SlugField source_field {self.source_field!r} does not exist")
            self.data = slugify(str(source.data or ""), allow_unicode=self.allow_unicode)
            if self.data and self.raw_data is not None:
                self.raw_data = [self.data]
        return super().validate(form, extra_validators)


class TagsField(StringField):
    """Store progressively enhanced text tags as one string.

    以单个字符串保存可渐进增强的文本标签。
    """

    def __init__(self, label: Any = None, validators: Any = None, *, delimiter: str = ",", **kwargs: Unpack[FieldOptions]) -> None:
        if not isinstance(delimiter, str):
            raise TypeError("delimiter must be a string")
        if len(delimiter) != 1:
            raise ValueError("delimiter must be exactly one character")
        self.delimiter = delimiter
        kwargs.setdefault("widget", TagsInputWidget(delimiter=delimiter))
        super().__init__(label, validators, **kwargs)

    def process_data(self, value: Any) -> None:
        """Normalize model/default values so initial rendering matches submission results.

        规范模型或默认值，确保首次渲染与提交结果一致。
        """
        super().process_data(value)
        self.data = _normalize_tags(self.data, self.delimiter)

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Normalize browser submissions while preserving the string-data contract.

        规范浏览器提交值，保留字符串数据合同。
        """
        super().process_formdata(valuelist)
        self.data = _normalize_tags(self.data, self.delimiter)


class RichTextField(TextAreaField):
    """Submit HTML through a native textarea with explicit optional server-side sanitization.

    使用原生 textarea 提交 HTML，并可在服务端显式清洗。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        sanitizer: Callable[[str], str] | None = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        kwargs.setdefault("widget", RichTextWidget())
        super().__init__(label, validators, **kwargs)
        self.sanitizer = sanitizer

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Sanitize submissions only when a sanitizer is configured, without guessing business trust policies.

        只在配置 sanitizer 时清洗提交值，不猜测业务信任策略。
        """
        super().process_formdata(valuelist)
        if self.sanitizer is not None and self.data is not None:
            self.data = self.sanitizer(str(self.data))


class JSONListField(FieldList):
    """Bind a JSON array in Text to a list of scalar fields.

    把 Text 中的 JSON 数组绑定为标量字段列表。
    """

    def __init__(self, unbound_field: Any, label: Any = None, validators: Any = None, **kwargs: Unpack[JSONListOptions]) -> None:
        """拒绝嵌套字段；第一版只维护一维标量列表。"""
        if issubclass(unbound_field.field_class, (FieldList, FormField)):
            raise TypeError("JSONListField only accepts scalar child fields")
        self.list_errors: list[Any] = []
        self._process_list_errors: list[Any] = []
        super().__init__(unbound_field, label, validators, **kwargs)

    def process(self, formdata: Any, data: Any = unset_value, extra_filters: Any = None) -> None:
        """Decode model values and check submitted indexes/counts before FieldList truncates them.

        解码模型值，并在 FieldList 截断前检查提交索引和数量。
        """
        self._process_list_errors = []
        decoded = data if data is unset_value else self._decode_model_value(data)
        if formdata is not None:
            indices = self._submitted_indices(formdata)
            if self.max_entries is not None and len(indices) > self.max_entries:
                self._process_list_errors.append(self.gettext("This field accepts at most %(max)d entries.") % {"max": self.max_entries})
        self.list_errors = list(self._process_list_errors)
        super().process(formdata, decoded, extra_filters=extra_filters)

    async def validate(self, form: BaseForm, extra_validators: Any = ()) -> bool:
        """Preserve child-field errors and pass list-level failures to the top form message.

        保留子字段错误，并把列表级失败交给表单顶部消息。
        """
        valid = await super().validate(form, extra_validators=extra_validators)
        self.list_errors = list(self._process_list_errors)
        self.list_errors.extend(error for error in self.errors if not isinstance(error, (list, tuple)))
        child_errors = [list(entry.errors) for entry in self.entries]
        self.errors = child_errors if any(child_errors) else []
        try:
            self.encode(self.data)
        except (TypeError, ValueError):
            self.list_errors.append(self.gettext("This field must contain JSON-compatible scalar values."))
        return valid and not self.list_errors and not self.errors

    def template_entry(self, index: str = "__index__") -> Any:
        """Create an empty child field outside entries for HTML-template cloning.

        创建不写入 entries 的空白子字段，供 HTML template 克隆。
        """
        field_list = cast(Any, self)
        entry = cast(Any, self.unbound_field).bind(
            form=None,
            name=f"{self.short_name}{field_list._separator}{index}",
            prefix=field_list._prefix,
            id=f"{self.id}{field_list._separator}{index}",
            _meta=self.meta,
            translations=field_list._translations,
        )
        # Not in entries, so it cannot be found in the form tree; the renderer looks up its siblings through the list.
        entry._list_field = self
        entry.process(None)
        return entry

    @staticmethod
    def encode(value: list[Any]) -> str:
        """Return stable compact JSON for database Text storage.

        返回数据库 Text 使用的稳定紧凑 JSON。
        """
        if any(not isinstance(item, (str, int, float, bool, type(None))) for item in value):
            raise TypeError("JSONListField values must be scalar")
        # 这里刻意用 stdlib：allow_nan=False 的语义是"遇到 NaN/Infinity 就报错"，
        # 而 orjson 会把它们静默写成 null——把一次显式校验换成静默的数据损坏。
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def _decode_model_value(self, value: Any) -> list[Any]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                self._process_list_errors.append(self.gettext("Stored JSON value is invalid."))
                return []
        if not isinstance(value, list):
            self._process_list_errors.append(self.gettext("Stored JSON value must be a list."))
            return []
        try:
            self.encode(value)
        except (TypeError, ValueError):
            self._process_list_errors.append(self.gettext("This field must contain JSON-compatible scalar values."))
            return []
        return value

    def _submitted_indices(self, formdata: Any) -> set[int]:
        prefix = f"{self.name}{cast(Any, self)._separator}"
        indices: set[int] = set()
        for key in formdata:
            if not key.startswith(prefix):
                continue
            index = self._entry_index(key[len(prefix) :])
            if index is None:
                self._process_list_errors.append(self.gettext("This field contains an invalid item index."))
                continue
            indices.add(index)
        return indices


class UploadField(FileField):
    """A form field binding one Sanic upload.

    The form renders it as a drop zone: ``prompt`` is the line inviting a file and ``hint`` the line
    under it, which by default lists the types and size its FileExtension and FileSize validators
    allow; ``hint=""`` leaves that line out. When the form edits a record, the stored file is shown
    above the drop zone, and a model's nullable file column gets a checkbox to clear it
    (``clear_requested``) unless the field is required.

    绑定 Sanic 单个上传文件的表单字段。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        prompt: str | LazyTranslation | None = None,
        hint: str | LazyTranslation | None = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        super().__init__(label, validators, **kwargs)
        self.prompt = prompt
        self.hint = hint
        #: Set by ModelForm for a model's file column: the storage alias the file is saved to, which tells
        #: whether the stored file has a public media URL, and whether the field may be emptied (a nullable
        #: column and a field that is not required), which offers the clear checkbox.
        self.file_storage: str | None = None
        self.clearable = False
        self._clear_submitted = False

    @property
    def clear_name(self) -> str:
        """The input name of the clear checkbox, as Django names it: the field's name and ``-clear``."""
        return f"{self.name}-clear"

    @property
    def clear_requested(self) -> bool:
        """The clear checkbox was ticked on a field that may be cleared."""
        return self.clearable and self._clear_submitted

    def process(self, formdata: Any, data: Any = unset_value, extra_filters: Any = None) -> None:
        # The checkbox is read here and counts once the form says the field may be cleared: ModelForm learns that
        # from the column only after the fields have read their input.
        super().process(formdata, data, extra_filters)
        self._clear_submitted = formdata is not None and bool(formdata.getlist(self.clear_name))

    def process_data(self, value: Any) -> None:
        """Do not treat the database's logical filename as a new upload when editing models.

        编辑模型时不把数据库中的逻辑文件名当作本次上传。
        """
        del value
        self.data = None

    def pre_validate(self, form: Any) -> None:
        """Refuse a new file sent together with the clear checkbox: which of the two was meant is not known."""
        del form
        if self.clear_requested and self.data is not None:
            raise ValidationError(self.gettext("Please either submit a file or check the clear checkbox, not both."))


class FileSize:
    """Limit upload size in bytes.

    限制上传文件的字节数。
    """

    def __init__(self, max_bytes: int, message: str | LazyTranslation | None = None) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
            raise TypeError("max_bytes must be an integer")
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes
        self.message = message

    def __call__(self, form: CoreForm, field: UploadField) -> None:
        del form
        file = field.data
        if file is None:
            return
        if len(file.body) > self.max_bytes:
            message = self.message if self.message is not None else field.gettext("File is too large.")
            raise ValidationError(cast(str, message))


class FileExtension:
    """Restrict the final extension in uploaded filenames.

    限制上传文件名最后一个扩展名。
    """

    def __init__(self, extensions: Collection[str], message: str | LazyTranslation | None = None) -> None:
        if isinstance(extensions, (str, bytes)) or not isinstance(extensions, Collection):
            raise TypeError("extensions must be a collection of strings")
        normalized: set[str] = set()
        for extension in extensions:
            if not isinstance(extension, str):
                raise TypeError("extensions must contain only strings")
            value = extension.removeprefix(".").lower()
            if not value:
                raise ValueError("extensions must not contain empty values")
            normalized.add(value)
        if not normalized:
            raise ValueError("extensions must not be empty")
        self.extensions = frozenset(normalized)
        self.message = message

    def __call__(self, form: CoreForm, field: UploadField) -> None:
        del form
        file = field.data
        if file is None:
            return
        suffix = PurePosixPath(file.name.replace("\\", "/")).suffix.removeprefix(".").lower()
        if suffix not in self.extensions:
            message = self.message if self.message is not None else field.gettext("File extension is not allowed.")
            raise ValidationError(cast(str, message))


class CheckboxGroupField(SelectMultipleField):
    """Several values from fixed choices, shown as a list of checkboxes instead of a list box.

    Choices may be grouped as SelectField accepts them, a dict of group label to choices; each group
    gets its own small heading. It submits like any multiple select: the checked values.
    Render it through the form (``await form.render()`` / ``render_field``), which lays the
    checkboxes out; calling the field directly still gives the multiple select.
    """

    option_widget = CheckboxInput()


class ModelChoiceField(SelectField):
    """Local model foreign-key choice field.

    本地模型外键选择字段。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        model_choice: ModelChoice,
        coerce: Any = int,
        **kwargs: Unpack[LoadedChoiceOptions],
    ) -> None:
        """保存 ModelChoice 配置并初始化 SelectField。"""

        def coerce_choice(value: Any) -> Any:
            return None if value is None or value == "" else coerce(value)

        super().__init__(label, validators, choices=[], coerce=coerce_choice, **kwargs)
        self.model_choice = model_choice
        self._choice_values: set[Any] = set()
        self._choices_prepared = False

    async def prepare_choices(self, form: Any) -> None:
        """Load local candidates into the field's choices.

        加载本地候选项并写入字段的 choices。
        """
        if self._choices_prepared:
            return
        # The entries of a FieldList(ModelChoiceField(...)) share one ModelChoice; the form keeps what it loaded, so
        # the list runs one query rather than one per entry. A form lives for one request, so the rows are current.
        # The ModelChoice is kept next to its choices so that its id() cannot be reused while it is a key.
        # The values and labels are read as soon as the rows are loaded, and only they are kept: a template row or an
        # appended entry gets its choices at render time, which may follow a rollback or a commit that expired the rows.
        loaded: dict[int, tuple[ModelChoice, tuple[tuple[Any, str], ...]]] = form.__dict__.setdefault("_loaded_model_choices", {})
        if id(self.model_choice) not in loaded:
            objects = await self.model_choice.get_queryset(form.request, form.session)
            loaded_choices: list[tuple[Any, str]] = []
            if self.model_choice.empty_label is not None:
                loaded_choices.append(("", self.model_choice.empty_label))
            for obj in objects:
                value = self.model_choice.value_from_instance(obj)
                loaded_choices.append((value, self.model_choice.label_from_instance(obj)))
            loaded[id(self.model_choice)] = (self.model_choice, tuple(loaded_choices))
        choices = list(loaded[id(self.model_choice)][1])
        self.choices = choices
        self._choice_values = {self.coerce(value) for value, _label in choices if value != ""}
        self._choices_prepared = True

    def pre_validate(self, form: BaseForm) -> None:
        """Require submitted values to belong to currently visible choices.

        校验提交值必须来自当前可见 choices。
        """
        if self.data in {None, ""}:
            return
        if self.data not in self._choice_values:
            raise ValidationError(self.gettext("Not a valid choice."))


AllowedValuesResolver = Callable[[Any, list[str]], Awaitable[Iterable[Any]]]


class RemoteChoiceValidationMixin:
    """Validate a submitted remote-select value against a source the form declares.

    A remote select renders no local choices, so SelectField has nothing to validate against
    and these fields disable choice validation outright. That leaves the submitted value
    unchecked: any integer the browser sends is accepted.

    The fix is not to reuse what the provider *displays*. What a user may see and what a
    user may submit are different sets, and conflating them breaks ordinary cases — a
    form that reassigns a record to any user while the dropdown shows only the twenty
    most recent, for instance. The reference implementations keep them apart too: the
    permission hook scopes the search endpoint, while the submitted value is validated
    against a source declared on the form field.

    So `allowed_values` is that source, and it is optional. Left unset, nothing is
    validated and nothing is queried — the behavior this field has always had. Set, it
    is awaited with `(request, submitted_values)` and returns the values this request may
    use; anything else fails validation.

    Works for any backing store, not only a database: the resolver is an ordinary async
    callable, so structured data, a cache or a remote service answer it the same way.
    """

    if TYPE_CHECKING:
        name: str
        data: Any
        widget: Any

        def gettext(self, string: str) -> str: ...

    def __init__(self, *args: Any, allowed_values: AllowedValuesResolver | None = None, **kwargs: Any) -> None:
        """Take the validation source here, so the three field variants do not each copy it.

        The mixin sits first in all three MROs, so it can consume its own keyword and
        pass everything else down to whichever field class this is combined with.
        """
        self.allowed_values = allowed_values
        super().__init__(*args, **kwargs)

    async def prepare_choices(self, form: Any) -> None:
        """Ask the declared source which of the submitted values are allowed."""
        self._allowed: set[str] | None = None

        resolver = self.allowed_values
        if resolver is None:
            return
        widget = getattr(self, "widget", None)
        if widget is not None and getattr(widget, "tags", False):
            # `tags` exists so a user can enter something that does not exist yet.
            return

        submitted = self._submitted_values()
        if not submitted:
            self._allowed = set()
            return
        self._allowed = {str(value) for value in await resolver(form.request, submitted)}

    def _submitted_values(self) -> list[str]:
        """Return the submitted identifiers as text, however this field stores them."""
        data = getattr(self, "data", None)
        # The multiple variant stores a list, which is unhashable — so the container
        # check has to come before any set membership test.
        if isinstance(data, list | tuple | set):
            return [str(item) for item in data if item is not None and item != ""]
        if data is None or data == "":
            return []
        return [str(data)]

    def pre_validate(self, form: BaseForm) -> None:
        """Refuse a value the declared source did not return."""
        allowed = getattr(self, "_allowed", None)
        if allowed is None:
            return
        if any(value not in allowed for value in self._submitted_values()):
            raise ValidationError(self.gettext("Not a valid choice."))


class AjaxSelectField(RemoteChoiceValidationMixin, SelectField):
    """Convenience field for remote Select providers.

    远程 Select provider 的便捷字段封装。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        provider: str,
        endpoint: str | None = None,
        route_name: str | None = None,
        page_size: int = 20,
        dependent_fields: Sequence[str] = (),
        enhance_choices: bool = False,
        label_mode: Literal["text", "html"] = "text",
        route_kwargs: dict[str, object] | None = None,
        coerce: Any = int,
        **kwargs: Unpack[RemoteChoiceOptions],
    ) -> None:
        """组合 SelectField 和 AjaxSelectWidget，供简单场景快速声明。"""
        kwargs.setdefault("validate_choice", False)
        kwargs.setdefault(
            "widget",
            AjaxSelectWidget(
                provider=provider,
                endpoint=endpoint,
                route_name=route_name,
                page_size=page_size,
                dependent_fields=dependent_fields,
                enhance_choices=enhance_choices,
                label_mode=label_mode,
                route_kwargs=route_kwargs,
            ),
        )
        super().__init__(label, validators, choices=[], coerce=coerce, **kwargs)

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Accept cleared remote selects as None, leaving requiredness to validators.

        清空远程 select 是合法提交：空值存成 None，由 validators 决定是否必填。
        """
        if valuelist and valuelist[0] in {"", None}:
            self.data = None
            return
        super().process_formdata(valuelist)

    def initial_choice(self, value: Any, label: Any) -> None:
        """Display the current value on the initial edit page.

        编辑页首屏回显当前值。

        远程字段的 choices 初始为空，不先放入当前值就会渲染成空选项。表单一旦带着提交数据处理过
        （`raw_data` 不是 None，哪怕是空列表），这次提交说了算；空值也不改。所以在表单 `__init__`
        里可以无条件调用。
        """
        if self.raw_data is not None or value in {None, ""}:
            return
        coerced = self.coerce(value)
        self.choices = [(coerced, str(label))]
        self.data = coerced


class AjaxSelectMultipleField(RemoteChoiceValidationMixin, SelectMultipleField):
    """Convenience field for remote multiple-selection providers.

    远程多选 Select provider 的便捷字段封装。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        provider: str,
        endpoint: str | None = None,
        route_name: str | None = None,
        page_size: int = 20,
        dependent_fields: Sequence[str] = (),
        enhance_choices: bool = False,
        tags: bool = False,
        label_mode: Literal["text", "html"] = "text",
        route_kwargs: dict[str, object] | None = None,
        coerce: Any = int,
        **kwargs: Unpack[RemoteChoiceOptions],
    ) -> None:
        """组合 SelectMultipleField 和 AjaxSelectWidget，供多选场景快速声明。"""
        kwargs.setdefault("validate_choice", False)
        kwargs.setdefault(
            "widget",
            AjaxSelectWidget(
                provider=provider,
                endpoint=endpoint,
                route_name=route_name,
                page_size=page_size,
                dependent_fields=dependent_fields,
                enhance_choices=enhance_choices,
                tags=tags,
                label_mode=label_mode,
                route_kwargs=route_kwargs,
            ),
        )
        super().__init__(label, validators, choices=[], coerce=coerce, **kwargs)

    def process_formdata(self, valuelist: list[Any]) -> None:
        """Accept cleared remote multiple selections, dropping empty values to produce an empty list.

        清空远程多选是合法提交：空值丢掉，结果是空列表。

        前端清空时提交一个空字符串（和单选一致），不提交这个 key 时表单核心给的是空列表。
        两条路径都应该落到 `[]`，不然调用方要为"提交了空"和"没提交"写两种处理。
        """
        super().process_formdata([value for value in valuelist if value not in {"", None}])

    def initial_choices(self, choices: Sequence[tuple[Any, Any]]) -> None:
        """Display initial multiple selections in input order, skipping empty values.

        编辑页首屏回显已选的多个值，顺序就是传入顺序。空值会被跳过。

        守卫看的是"表单有没有带着提交数据处理过"（`raw_data is not None`），不是"有没有值"：
        多选一个都不选时浏览器根本不提交这个 key，`raw_data` 是空列表，此时把旧值写回去等于把
        用户的清空操作吃掉。
        """
        if self.raw_data is not None:
            return
        pairs = [(self.coerce(value), str(label)) for value, label in choices if value not in {None, ""}]
        if not pairs:
            return
        self.choices = pairs
        self.data = [value for value, _label in pairs]


class AjaxAutocompleteField(RemoteChoiceValidationMixin, StringField):
    """Convenience remote Autocomplete field submitting IDs while displaying labels.

    远程 Autocomplete provider 的便捷字段封装：提交的是 ID，输入框显示标签。
    """

    def __init__(
        self,
        label: Any = None,
        validators: Any = None,
        *,
        provider: str,
        endpoint: str | None = None,
        route_name: str | None = None,
        page_size: int = 20,
        dependent_fields: Sequence[str] = (),
        label_mode: Literal["text", "html"] = "text",
        route_kwargs: dict[str, object] | None = None,
        **kwargs: Unpack[RemoteFieldOptions],
    ) -> None:
        """组合 StringField 和 AjaxAutocompleteWidget，供简单场景快速声明。"""
        kwargs.setdefault(
            "widget",
            AjaxAutocompleteWidget(
                provider=provider,
                endpoint=endpoint,
                route_name=route_name,
                page_size=page_size,
                dependent_fields=dependent_fields,
                label_mode=label_mode,
                route_kwargs=route_kwargs,
            ),
        )
        super().__init__(label, validators, **kwargs)

    def initial_choice(self, value: Any, label: Any) -> None:
        """Display initial edit values with the ID in the field and a user-facing label in the input.

        编辑页首屏回显：字段值放 ID，输入框里显示给用户看的标签。

        表单带着提交数据处理过（`raw_data` 不是 None）和空值都不改，所以可以无条件调用。
        """
        if self.raw_data is not None or value in {None, ""}:
            return
        self.data = str(value)
        render_kw = dict(self.render_kw or {})
        render_kw["value"] = str(label)
        self.render_kw = render_kw


__all__ = [
    "AjaxAutocompleteField",
    "AjaxSelectField",
    "AjaxSelectMultipleField",
    "CheckboxGroupField",
    "ColorPickerField",
    "EmailField",
    "FileExtension",
    "FileSize",
    "JSONListField",
    "ModelChoiceField",
    "RichTextField",
    "SlugField",
    "TagsField",
    "UploadField",
]
