"""模型文件列、上传字段与 ModelForm 保存协议测试。"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from oldman_server.request import File
from sqlalchemy import String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import oldman
import oldman.conf as conf
from oldman.i18n import bind_translations, reset_translations
from oldman.i18n.catalogs import CatalogLoader
from oldman.storage import InMemoryStorage, InvalidStorageName, StorageBackendError, file_column, storages
from oldman.storage.base import StorageContent
from oldman.storage.models import _CREATED_FILES_KEY, _get_model_file_config
from oldman.web.components.forms import (
    DateField,
    FieldList,
    FileExtension,
    FileField,
    FileSize,
    FloatField,
    Form,
    IntegerField,
    ModelForm,
    MultipleFileField,
    RequestFormData,
    SelectField,
    StringField,
    UploadField,
)
from oldman.web.components.forms.renderers import format_file_size
from oldman.web.components.forms.validators import DataRequired
from oldman.web.components.forms.widgets import TextInput
from oldman.web.template import default_template_environment, package_template_dir


def upload_to_owner(instance: Any, filename: str) -> str:
    """使用本次表单更新后的 owner 生成文件名。"""
    return f"owners/{instance.owner}/{filename}"


class ModelFileTestBase(DeclarativeBase):
    """隔离本文件模型 metadata。"""


class ModelFileAsset(ModelFileTestBase):
    """覆盖字符串和 callable upload_to 以及多个 Storage alias。"""

    __tablename__ = "task5_model_file_asset"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner: Mapped[str]
    avatar: Mapped[str] = file_column(
        upload_to=upload_to_owner,
        storage="images",
        max_length=180,
        index=True,
        unique=True,
        default="owners/default.png",
        comment="owner avatar",
        info={"public": True},
    )
    contract: Mapped[str | None] = file_column(upload_to="contracts", storage="documents", nullable=True)


class AssetForm(ModelForm):
    """由模型文件元数据自动生成上传字段。"""

    class Meta(ModelForm.Meta):
        model = ModelFileAsset
        fields = ("owner", "avatar", "contract")


class RecordingStorage(InMemoryStorage):
    """记录 Storage 收到的名称，并可模拟保存失败或重命名。"""

    def __init__(self, alias: str, *, returned_name: str | None = None, fail: bool = False) -> None:
        super().__init__(alias=alias)
        self.returned_name = returned_name
        self.fail = fail
        self.saved: list[tuple[str, bytes]] = []

    async def _save(self, name: str, content: StorageContent, *, overwrite: bool) -> str:
        if self.fail:
            raise OSError("storage unavailable")
        payload = content if isinstance(content, bytes) else await self._collect(content)
        self.saved.append((name, payload))
        if self.returned_name is not None:
            return self.returned_name
        return await super()._save(name, payload, overwrite=overwrite)

    @staticmethod
    async def _collect(content: AsyncIterable[bytes]) -> bytes:
        return b"".join([chunk async for chunk in content])


class RecordingStorageRegistry:
    """按 alias 返回测试 Storage。"""

    def __init__(self, **items: RecordingStorage) -> None:
        self.items = items
        self.used: list[str] = []

    def using(self, alias: str) -> RecordingStorage:
        self.used.append(alias)
        return self.items[alias]


class RecordingSession:
    """记录 ModelForm 对当前数据库事务的最小操作。"""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.added: list[Any] = []
        self.flush_calls = 0

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        self.flush_calls += 1


def uploaded_file(name: str, body: bytes = b"content") -> File:
    """构造服务器已缓存到内存的上传文件。"""
    return File(type="application/octet-stream", body=body, name=name)


class ModelFileDeclarationTest(unittest.TestCase):
    """验证 file_column 的普通 String 列边界。"""

    def test_file_column_preserves_sqlalchemy_options_and_private_metadata(self) -> None:
        column = ModelFileAsset.__table__.c.avatar
        config = _get_model_file_config(column)
        column_type = cast(String, column.type)

        self.assertIsInstance(column_type, String)
        self.assertEqual(180, column_type.length)
        self.assertFalse(column.nullable)
        self.assertTrue(column.index)
        self.assertTrue(column.unique)
        self.assertEqual("owners/default.png", column.default.arg)
        self.assertEqual("owner avatar", column.comment)
        self.assertIs(column.info["public"], True)
        self.assertIsNotNone(config)
        assert config is not None
        self.assertEqual("images", config.storage)
        self.assertIs(config.upload_to, upload_to_owner)

    def test_file_column_validates_declaration_without_resolving_storage(self) -> None:
        with patch.object(storages, "using", side_effect=AssertionError("registry must stay lazy")):
            column = file_column(upload_to="uploads", storage="later", nullable=True)
        self.assertIsNotNone(column)

        invalid_calls = (
            ({"upload_to": "uploads", "storage": ""}, (ValueError, TypeError)),
            ({"upload_to": "uploads", "storage": "   "}, (ValueError, TypeError)),
            ({"upload_to": "uploads", "max_length": 0}, (ValueError, TypeError)),
            ({"upload_to": "uploads", "max_length": True}, (ValueError, TypeError)),
            ({"upload_to": "uploads", "max_length": "255"}, (ValueError, TypeError)),
            ({"upload_to": "uploads", "type_": String(32)}, (ValueError, TypeError)),
        )
        for kwargs, errors in invalid_calls:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(errors):
                    file_column(**kwargs)  # type: ignore[arg-type]

        reserved_key = next(key for key in ModelFileAsset.__table__.c.avatar.info if key != "public")
        with self.assertRaises((ValueError, TypeError)):
            file_column(upload_to="uploads", info={reserved_key: "override"})


class UploadFieldTest(unittest.IsolatedAsyncioTestCase):
    """验证服务器文件绑定、validator 和 multipart 输出。"""

    async def test_request_files_bind_to_upload_field_and_cleaned_data(self) -> None:
        class UploadForm(Form):
            title = StringField("Title")
            attachment = UploadField("Attachment", validators=[DataRequired()])

        class Request:
            method = "POST"
            form = {"title": "Report"}
            files = {"attachment": uploaded_file("report.txt")}

        form = UploadForm.from_request(Request())

        self.assertTrue(await form.validate())
        self.assertEqual("Report", form.cleaned_data["title"])
        self.assertIs(Request.files["attachment"], form.cleaned_data["attachment"])

        empty = UploadForm(data={"title": "Report"}, files={})
        self.assertFalse(await empty.validate())
        self.assertIsNone(empty.attachment.data)

        file_only = UploadForm(files={"attachment": uploaded_file("report.txt")})
        self.assertTrue(file_only.is_bound)
        self.assertTrue(await file_only.validate())

    async def test_file_validators_check_size_and_final_suffix(self) -> None:
        class UploadForm(Form):
            attachment = UploadField(
                "Attachment",
                validators=[FileSize(4), FileExtension((".txt", "PDF"))],
            )

        valid = UploadForm(data={}, files={"attachment": uploaded_file(r"C:\fakepath\REPORT.PDF", b"1234")})
        self.assertTrue(await valid.validate())

        too_large = UploadForm(data={}, files={"attachment": uploaded_file("report.txt", b"12345")})
        self.assertFalse(await too_large.validate())
        self.assertIn("attachment", too_large.errors)

        wrong_suffix = UploadForm(data={}, files={"attachment": uploaded_file("archive.tar.gz", b"1")})
        self.assertFalse(await wrong_suffix.validate())
        self.assertIn("attachment", wrong_suffix.errors)

        empty = UploadForm(data={}, files={})
        self.assertTrue(await empty.validate())

    def test_file_validators_reject_invalid_configuration(self) -> None:
        for max_bytes in (0, -1, True, "10"):
            with self.subTest(max_bytes=max_bytes):
                with self.assertRaises((TypeError, ValueError)):
                    FileSize(max_bytes)  # type: ignore[arg-type]

        for extensions in ((), "jpg", ("",), (1,)):
            with self.subTest(extensions=extensions):
                with self.assertRaises((TypeError, ValueError)):
                    FileExtension(extensions)  # type: ignore[arg-type]

    async def test_renderer_adds_multipart_only_for_a_form_with_a_file_field(self) -> None:
        class PlainForm(Form):
            title = StringField("Title")

        class UploadForm(Form):
            attachment = UploadField("Attachment")

        self.assertNotIn("multipart/form-data", str(await PlainForm().render()))
        self.assertIn('enctype="multipart/form-data"', str(await UploadForm().render()))


class ModelFileFormTest(unittest.IsolatedAsyncioTestCase):
    """验证 ModelForm 文件字段映射、校验和保存顺序。"""

    async def test_model_form_maps_file_columns_and_validates_existing_value(self) -> None:
        self.assertIsInstance(AssetForm()._fields["avatar"], UploadField)
        self.assertIsInstance(AssetForm()._fields["contract"], UploadField)

        unbound = AssetForm()
        self.assertFalse(await unbound.validate())
        self.assertEqual({}, unbound.errors)
        self.assertEqual({}, unbound.cleaned_data)
        self.assertIsNone(unbound.error_message)

        missing = AssetForm(data={"owner": "alice"})
        self.assertFalse(await missing.validate())
        self.assertIn("avatar", missing.errors)
        self.assertNotIn("contract", missing.errors)

        existing = ModelFileAsset(owner="old", avatar="owners/old/avatar.png", contract=None)
        edit = AssetForm(data={"owner": "new"}, instance=existing)
        self.assertTrue(await edit.validate())

    async def test_explicit_upload_field_keeps_its_own_validators_and_the_not_null_rule(self) -> None:
        """显式声明只接管字段本身，不会取消“非空列新建必传、编辑可沿用”。"""

        class ExplicitAssetForm(ModelForm):
            avatar = UploadField("Custom avatar")

            class Meta(ModelForm.Meta):
                model = ModelFileAsset
                fields = ("owner", "avatar")

        create_form = ExplicitAssetForm(formdata=RequestFormData({"owner": ["alice"]}))

        self.assertEqual("Custom avatar", create_form.avatar.label.text)
        self.assertEqual((), tuple(create_form.avatar.validators))
        self.assertFalse(await create_form.validate())
        self.assertEqual(["This field is required."], create_form.errors["avatar"])

        edit_form = ExplicitAssetForm(
            formdata=RequestFormData({"owner": ["alice"]}),
            instance=ModelFileAsset(owner="alice", avatar="owners/alice/avatar.png"),
        )

        self.assertTrue(await edit_form.validate())

    async def test_save_uses_new_normal_fields_safe_basename_and_storage_result(self) -> None:
        image_storage = RecordingStorage("images", returned_name="owners/alice/avatar_renamed.JPG")
        registry = RecordingStorageRegistry(images=image_storage, documents=RecordingStorage("documents"))
        session = RecordingSession()
        form = AssetForm(
            data={"owner": "alice"},
            files={"avatar": uploaded_file(r"C:\fakepath\avatar.JPG", b"image")},
            session=session,
        )
        self.assertTrue(await form.validate())

        with patch("oldman.web.components.forms.models.storages", registry):
            instance = await form.save(commit=False)

        self.assertEqual([("owners/alice/avatar.JPG", b"image")], image_storage.saved)
        self.assertEqual("owners/alice/avatar_renamed.JPG", instance.avatar)
        self.assertIsNone(instance.id)
        self.assertEqual([], session.added)
        self.assertEqual(0, session.flush_calls)
        records = session.info[_CREATED_FILES_KEY]
        self.assertEqual(1, len(records))
        self.assertIs(instance, records[0].instance)
        self.assertEqual("avatar", records[0].field_name)
        self.assertEqual("images", records[0].storage_alias)
        self.assertEqual("owners/alice/avatar_renamed.JPG", records[0].path)

    async def test_multiple_file_fields_use_independent_storage_and_preserve_missing_upload(self) -> None:
        image_storage = RecordingStorage("images")
        document_storage = RecordingStorage("documents")
        registry = RecordingStorageRegistry(images=image_storage, documents=document_storage)
        instance = ModelFileAsset(owner="old", avatar="owners/old/old.png", contract="contracts/old.pdf")
        form = AssetForm(
            data={"owner": "new"},
            files={"avatar": uploaded_file("../../new.png", b"avatar")},
            instance=instance,
            session=RecordingSession(),
        )
        self.assertTrue(await form.validate())

        with patch("oldman.web.components.forms.models.storages", registry):
            await form.save()

        self.assertEqual("owners/new/new.png", instance.avatar)
        self.assertEqual("contracts/old.pdf", instance.contract)
        self.assertEqual(["images"], registry.used)
        self.assertEqual([], document_storage.saved)

        both = AssetForm(
            data={"owner": "next"},
            files={
                "avatar": uploaded_file("next.png", b"avatar2"),
                "contract": uploaded_file("contract.pdf", b"document"),
            },
            instance=instance,
            session=RecordingSession(),
        )
        self.assertTrue(await both.validate())
        with patch("oldman.web.components.forms.models.storages", registry):
            await both.save()

        self.assertEqual("owners/next/next.png", instance.avatar)
        self.assertEqual("contracts/contract.pdf", instance.contract)
        self.assertEqual(["images", "images", "documents"], registry.used)

    async def test_storage_failure_does_not_assign_requested_name(self) -> None:
        instance = ModelFileAsset(owner="old", avatar="owners/old/old.png", contract=None)
        registry = RecordingStorageRegistry(
            images=RecordingStorage("images", fail=True),
            documents=RecordingStorage("documents"),
        )
        form = AssetForm(
            data={"owner": "new"},
            files={"avatar": uploaded_file("new.png")},
            instance=instance,
            session=RecordingSession(),
        )
        self.assertTrue(await form.validate())

        with patch("oldman.web.components.forms.models.storages", registry):
            with self.assertRaises(StorageBackendError):
                await form.save()

        self.assertEqual("owners/old/old.png", instance.avatar)
        self.assertEqual("new", instance.owner)

    async def test_commit_true_adds_and_flushes_without_committing(self) -> None:
        storage = RecordingStorage("images")
        registry = RecordingStorageRegistry(images=storage, documents=RecordingStorage("documents"))
        session = RecordingSession()
        form = AssetForm(
            data={"owner": "alice"},
            files={"avatar": uploaded_file("avatar.png")},
        )
        self.assertTrue(await form.validate())

        with patch("oldman.web.components.forms.models.storages", registry):
            instance = await form.save(commit=True, session=session)

        self.assertEqual([instance], session.added)
        self.assertEqual(1, session.flush_calls)
        self.assertFalse(hasattr(session, "commit_calls"))

    async def test_commit_true_without_session_fails_before_storage_write(self) -> None:
        storage = RecordingStorage("images")
        registry = RecordingStorageRegistry(images=storage, documents=RecordingStorage("documents"))
        form = AssetForm(
            data={"owner": "alice"},
            files={"avatar": uploaded_file("avatar.png")},
        )
        self.assertTrue(await form.validate())

        with patch("oldman.web.components.forms.models.storages", registry):
            with self.assertRaisesRegex(ValueError, "requires a session"):
                await form.save(commit=True)

        self.assertEqual([], registry.used)
        self.assertEqual([], storage.saved)

    async def test_storage_rejects_unsafe_callable_result(self) -> None:
        class UnsafeAsset(ModelFileTestBase):
            __tablename__ = "task5_unsafe_asset"

            id: Mapped[int] = mapped_column(primary_key=True)
            file: Mapped[str] = file_column(upload_to=lambda _instance, filename: f"../{filename}")

        class UnsafeForm(ModelForm):
            class Meta(ModelForm.Meta):
                model = UnsafeAsset
                fields = ("file",)

        form = UnsafeForm(data={}, files={"file": uploaded_file("safe.txt")}, session=RecordingSession())
        self.assertTrue(await form.validate())
        registry = RecordingStorageRegistry(default=RecordingStorage("default"))

        with patch("oldman.web.components.forms.models.storages", registry):
            with self.assertRaises(InvalidStorageName):
                await form.save()


class SubmittedFilesTest(unittest.IsolatedAsyncioTestCase):
    """An uploaded file reaches only a file field, and an ordinary value only the other fields."""

    async def test_a_file_sent_under_the_name_of_an_ordinary_field_is_not_its_value(self) -> None:
        # Whether a part is a file is up to the client: a part with filename= under any name lands in request.files.
        class Profile(Form):
            name = StringField("Name", validators=[DataRequired()])
            age = IntegerField("Age")
            ratio = FloatField("Ratio")
            born = DateField("Born")
            colour = SelectField("Colour", coerce=int, choices=[(1, "Red")])

        upload = uploaded_file("x.txt", b"12")
        form = Profile(data={}, files={name: [upload] for name in ("name", "age", "ratio", "born", "colour")})

        self.assertFalse(await form.validate())
        self.assertEqual([None, None, None, None, None], [field.data for field in form])
        self.assertEqual(["This field is required."], form.errors["name"])

    async def test_an_ordinary_value_sent_under_the_name_of_a_file_field_is_not_an_upload(self) -> None:
        class Document(Form):
            file = UploadField("File", validators=[FileSize(10), FileExtension(["txt"])])

        form = Document(data={"file": "plain text"})

        self.assertTrue(await form.validate(), form.errors)
        self.assertIsNone(form.file.data)

    async def test_a_multiple_file_field_gets_every_uploaded_file(self) -> None:
        class Gallery(Form):
            photos = MultipleFileField("Photos")

        first, second = uploaded_file("a.png"), uploaded_file("b.png")
        form = Gallery(data={}, files={"photos": [first, second]})

        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual([first, second], form.photos.data)

    async def test_a_form_that_wraps_its_input_still_gets_the_uploads(self) -> None:
        class Forwarding:
            """Passes everything on to the input it wraps, as a Meta.wrap_formdata wrapper may."""

            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def __getattr__(self, name: str) -> Any:
                return getattr(self._inner, name)

            def __iter__(self) -> Any:
                return iter(self._inner)

            def __contains__(self, key: str) -> bool:
                return key in self._inner

        class Document(Form):
            class Meta(Form.Meta):
                def wrap_formdata(self, form: Any, formdata: Any) -> Any:
                    formdata = super().wrap_formdata(form, formdata)
                    return None if formdata is None else Forwarding(formdata)

            file = UploadField("File")

        upload = uploaded_file("a.txt", b"a")
        form = Document(data={}, files={"file": [upload]})

        self.assertTrue(await form.validate(), form.errors)
        self.assertIs(upload, form.file.data)

    async def test_a_file_input_left_empty_is_not_an_upload(self) -> None:
        # A browser submits an <input type="file"> with no file chosen as a part with filename="" and no body.
        class Document(Form):
            file = UploadField("File", validators=[FileSize(10), FileExtension(["txt"])])
            attachments = FieldList(UploadField("File"))

        chosen = uploaded_file("a.txt", b"a")
        form = Document(data={}, files={"file": [uploaded_file("", b"")], "attachments-0": [chosen], "attachments-1": [uploaded_file("", b"")]})

        self.assertTrue(await form.validate(), form.errors)
        self.assertIsNone(form.file.data)
        self.assertEqual([chosen], form.cleaned_data["attachments"])

    async def test_editing_without_choosing_new_files_keeps_the_stored_ones(self) -> None:
        images, documents = RecordingStorage("images"), RecordingStorage("documents")
        registry = RecordingStorageRegistry(images=images, documents=documents)
        instance = ModelFileAsset(owner="old", avatar="owners/old/old.png", contract="contracts/old.pdf")
        form = AssetForm(
            data={"owner": "new"},
            files={"avatar": [uploaded_file("", b"")], "contract": [uploaded_file("", b"")]},
            instance=instance,
            session=RecordingSession(),
        )

        self.assertTrue(await form.validate(), form.errors)
        with patch("oldman.web.components.forms.models.storages", registry):
            await form.save()

        self.assertEqual(("new", "owners/old/old.png", "contracts/old.pdf"), (instance.owner, instance.avatar, instance.contract))
        self.assertEqual(([], []), (images.saved, documents.saved))


def media_settings(storage: str) -> SimpleNamespace:
    """Settings publishing ``storage`` as media at /media/; the template directory is the framework's, as with no settings."""
    return SimpleNamespace(
        core=SimpleNamespace(debug=False),
        web=SimpleNamespace(
            media=SimpleNamespace(url="/media/", storage=storage),
            template=SimpleNamespace(dir=str(package_template_dir()), auto_reload=None),
        ),
    )


def field_html(html: str, name: str) -> str:
    """The rendered wrapper of the field named ``name``, up to the next field."""
    return html.split(f'data-om-form-field-name="{name}"', 1)[1].split('data-om-form-field-name="', 1)[0]


class UploadRenderingTest(unittest.IsolatedAsyncioTestCase):
    """How a form renders its file fields."""

    async def test_a_form_with_any_file_field_is_sent_as_multipart(self) -> None:
        class Gallery(Form):
            photos = MultipleFileField("Photos")

        class Attachment(Form):
            file = FileField("File")

        for form_class in (Gallery, Attachment):
            with self.subTest(form=form_class.__name__):
                html = str(await form_class().render())

                self.assertRegex(html, r'<form[^>]*\benctype="multipart/form-data"')

    async def test_a_file_field_renders_a_drop_zone_with_the_limits_of_its_validators(self) -> None:
        class Document(Form):
            file = UploadField("Document", validators=[FileSize(1024 * 1024), FileExtension(("txt", "pdf"))])
            photo = UploadField("Photo", validators=[FileSize(512 * 1024), FileExtension(("png", "jpg"))], prompt="Drop a photo", hint="PNG or JPG")
            pages = MultipleFileField("Pages")

        html = str(await Document().render())
        file, photo, pages = (field_html(html, name) for name in ("file", "photo", "pages"))

        self.assertIn('<div class="om-upload" data-om-component="upload" data-om-upload-max-size="1048576">', file)
        self.assertIn('<label class="om-upload-dropzone" for="id_file">', file)
        self.assertRegex(file, r'<input accept="\.pdf,\.txt" [^>]*data-om-upload-input id="id_file" name="file" type="file">')
        self.assertIn("Drop a file here or click to choose.", file)
        self.assertIn('<span class="om-upload-hint">PDF, TXT up to 1 MiB</span>', file)
        self.assertIn("ri-file-text-line", file)
        self.assertNotIn("data-om-upload-thumbnail", file)

        self.assertIn('data-om-upload-max-size="524288"', photo)
        self.assertIn('<span class="om-upload-prompt">Drop a photo</span>', photo)
        self.assertIn('<span class="om-upload-hint">PNG or JPG</span>', photo)
        self.assertIn("data-om-upload-thumbnail", photo)

        self.assertIn("Drop files here or click to choose.", pages)
        self.assertRegex(pages, r'<input [^>]*\bmultiple\b[^>]*name="pages" type="file">')
        self.assertNotIn("data-om-upload-max-size", pages)
        self.assertNotIn("om-upload-hint", pages)

    def test_the_size_hint_never_shows_more_than_the_limit(self) -> None:
        cases = {
            300: "300 B",
            512 * 1024: "512 KiB",
            1024 * 1024: "1 MiB",
            1536 * 1024: "1.5 MiB",
            1024 * 1024 - 1: "1023.9 KiB",
            2_055_000: "1.9 MiB",
            10_000_000: "9.5 MiB",
        }

        self.assertEqual(cases, {size: format_file_size(size) for size in cases})

    async def test_the_drop_zone_macro_translates_its_default_remove_label(self) -> None:
        """A page calling the macro without remove_label gets the translated Remove, as a form's file field does."""
        translations = CatalogLoader((Path(oldman.__file__).parent / "locales",)).load("zh_Hans")
        template = default_template_environment().from_string(
            '{% from "oldman/forms/default/upload_dropzone.html" import upload_dropzone %}'
            '{{ upload_dropzone("<input type=file id=logo>"|safe, "logo", "Drop a logo") }}'
        )

        class Document(Form):
            file = UploadField("Document")

        token = bind_translations(translations)
        try:
            page = await template.render_async()
            form = str(await Document().render())
        finally:
            reset_translations(token)

        self.assertIn("data-om-upload-remove>移除</button>", page)
        self.assertIn("data-om-upload-remove>移除</button>", form)

    async def test_an_empty_hint_leaves_the_line_out(self) -> None:
        class Document(Form):
            file = UploadField("Document", validators=[FileSize(1024 * 1024), FileExtension(("pdf",))], hint="")

        html = field_html(str(await Document().render()), "file")

        self.assertNotIn("om-upload-hint", html)
        self.assertIn('data-om-upload-max-size="1048576"', html)

    async def test_a_file_field_given_another_widget_or_an_accept_of_its_own_keeps_them(self) -> None:
        class Document(Form):
            name = FileField("Name", widget=TextInput())
            photo = UploadField("Photo", validators=[FileExtension(("png",))], render_kw={"accept": "image/*"})

        html = str(await Document().render())

        self.assertRegex(field_html(html, "name"), r'<input [^>]*name="name" type="text"')
        self.assertNotIn('data-om-component="upload"', field_html(html, "name"))
        self.assertRegex(field_html(html, "photo"), r'<input accept="image/\*" ')
        self.assertEqual(1, field_html(html, "photo").count("accept="))

    async def test_editing_shows_the_stored_file_and_links_it_only_from_the_media_storage(self) -> None:
        instance = ModelFileAsset(owner="alice", avatar="owners/alice/a.png", contract="contracts/c.pdf")
        with patch.dict(conf.__dict__, {"settings": media_settings("images")}):
            html = str(await AssetForm(instance=instance).render())
        avatar, contract = field_html(html, "avatar"), field_html(html, "contract")
        created = str(await AssetForm().render())

        self.assertIn(
            '<a class="om-link om-upload-current-name" href="/media/owners/alice/a.png" target="_blank" rel="noopener">owners/alice/a.png</a>', avatar
        )
        self.assertIn('<img class="om-upload-current-thumbnail" src="/media/owners/alice/a.png" alt="">', avatar)
        # "documents" is not the media storage: the name is shown without a public link.
        self.assertIn('<span class="om-upload-current-name">contracts/c.pdf</span>', contract)
        self.assertNotIn("om-upload-current-thumbnail", contract)
        self.assertNotIn("data-om-upload-current", created)

    async def test_a_stored_file_renders_without_configured_settings(self) -> None:
        """A unit test or a script may render a form before settings are bootstrapped: there is no media route then."""

        class Document(Form):
            file = UploadField("Document")

        instance = ModelFileAsset(owner="alice", avatar="owners/alice/a.png", contract=None)
        with patch.dict(conf.__dict__):
            conf.__dict__.pop("settings", None)
            plain = field_html(str(await Document(obj=SimpleNamespace(file="docs/a.pdf")).render()), "file")
            model = field_html(str(await AssetForm(instance=instance).render()), "avatar")

        self.assertIn('<span class="om-upload-current-name">docs/a.pdf</span>', plain)
        self.assertIn('<span class="om-upload-current-name">owners/alice/a.png</span>', model)


class ClearUploadTest(unittest.IsolatedAsyncioTestCase):
    """A model's nullable file column can be emptied from its upload field."""

    def instance(self) -> ModelFileAsset:
        return ModelFileAsset(owner="alice", avatar="owners/alice/a.png", contract="contracts/c.pdf")

    async def test_the_clear_checkbox_empties_a_nullable_file_column(self) -> None:
        instance = self.instance()
        registry = RecordingStorageRegistry(images=RecordingStorage("images"), documents=RecordingStorage("documents"))
        form = AssetForm(data={"owner": "alice", "contract-clear": "on"}, files={}, instance=instance, session=RecordingSession())

        self.assertTrue(await form.validate(), form.errors)
        with patch("oldman.web.components.forms.models.storages", registry):
            await form.save()

        self.assertIsNone(instance.contract)
        self.assertEqual("owners/alice/a.png", instance.avatar)
        self.assertEqual([], registry.used)

    async def test_a_new_file_together_with_the_clear_checkbox_is_refused(self) -> None:
        form = AssetForm(
            data={"owner": "alice", "contract-clear": "on"},
            files={"contract": [uploaded_file("new.pdf")]},
            instance=self.instance(),
            session=RecordingSession(),
        )

        self.assertFalse(await form.validate())
        self.assertEqual(["Please either submit a file or check the clear checkbox, not both."], form.errors["contract"])

    async def test_a_column_that_may_not_be_empty_ignores_the_clear_checkbox(self) -> None:
        instance = self.instance()
        form = AssetForm(data={"owner": "alice", "avatar-clear": "on"}, files={}, instance=instance, session=RecordingSession())

        self.assertTrue(await form.validate(), form.errors)
        with patch("oldman.web.components.forms.models.storages", RecordingStorageRegistry()):
            await form.save()

        self.assertFalse(cast(UploadField, form._fields["avatar"]).clear_requested)
        self.assertEqual("owners/alice/a.png", instance.avatar)

    async def test_only_a_nullable_column_with_a_stored_file_offers_the_checkbox(self) -> None:
        failed = AssetForm(data={"owner": "", "contract-clear": "on"}, files={}, instance=self.instance(), session=RecordingSession())
        await failed.validate()

        with patch.dict(conf.__dict__, {"settings": media_settings("images")}):
            edited = str(await AssetForm(instance=self.instance()).render())
            resubmitted = str(await failed.render())
        created = str(await AssetForm().render())

        self.assertIn(
            '<input class="om-check" type="checkbox" id="id_contract-clear" name="contract-clear" value="on">', field_html(edited, "contract")
        )
        self.assertNotIn("-clear", field_html(edited, "avatar"))
        self.assertNotIn("-clear", created)
        self.assertIn('name="contract-clear" value="on" checked>', field_html(resubmitted, "contract"))

    async def test_a_required_field_offers_no_checkbox_even_on_a_nullable_column(self) -> None:
        """The form decides, as Django's ClearableFileInput does: a field that must get a file cannot be emptied."""

        class RequiredContractForm(ModelForm):
            contract = UploadField("Contract", validators=[DataRequired()])

            class Meta(ModelForm.Meta):
                model = ModelFileAsset
                fields = ("owner", "contract")

        form = RequiredContractForm(data={"owner": "alice", "contract-clear": "on"}, files={}, instance=self.instance())
        with patch.dict(conf.__dict__, {"settings": media_settings("images")}):
            html = field_html(str(await form.render()), "contract")

        self.assertIn("contracts/c.pdf", html)
        self.assertNotIn("-clear", html)
        self.assertFalse(cast(UploadField, form._fields["contract"]).clear_requested)


if __name__ == "__main__":
    unittest.main()
