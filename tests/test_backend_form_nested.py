"""A form nested with FormField, or listed in a FieldList, validates as part of the enclosing form."""

from __future__ import annotations

import re
import sys
import unittest
from collections import Counter
from types import SimpleNamespace
from typing import Any

from markupsafe import Markup
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from oldman.web.components.forms import (
    AjaxAutocompleteField,
    AjaxSelectField,
    FieldGroup,
    FieldList,
    FormField,
    FormLayout,
    FormStep,
    HiddenField,
    JSONListField,
    ModelChoice,
    ModelChoiceField,
    Row,
    SlugField,
    StringField,
    TailwindForm,
    UploadField,
    ValidationError,
)
from oldman.web.components.forms.validators import DataRequired


class AddressForm(TailwindForm):
    """The nested form."""

    city = StringField("City", validators=[DataRequired()])


class ProfileForm(TailwindForm):
    """One nested address."""

    name = StringField("Name", validators=[DataRequired()])
    address = FormField(AddressForm)


class TripForm(TailwindForm):
    """A list of nested addresses."""

    stops = FieldList(FormField(AddressForm), min_entries=1)


class CheckedAddressForm(AddressForm):
    """A nested form whose own clean() rejects the whole address."""

    async def clean(self):
        raise ValidationError("We do not deliver there.")


class CleanSpy(ProfileForm):
    """Records what clean_address() and clean() were given."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[str] = []

    async def clean_address(self):
        self.calls.append("clean_address")
        return self.cleaned_data["address"]

    async def clean(self):
        self.calls.append("clean sees address" if "address" in self.cleaned_data else "clean without address")


class NestedFormTest(unittest.IsolatedAsyncioTestCase):
    async def test_an_empty_required_field_in_a_nested_form_fails_the_enclosing_form(self) -> None:
        form = ProfileForm(data={"name": "Ann", "address-city": ""})

        self.assertFalse(await form.validate())
        self.assertEqual(["address-city"], list(form.errors))
        self.assertNotIn("address", form.cleaned_data)
        self.assertEqual({"address-city": form.errors["address-city"][0]}, form.to_api_response().errors)

    async def test_a_valid_nested_form_contributes_its_cleaned_data(self) -> None:
        form = ProfileForm(data={"name": "Ann", "address-city": "Paris"})

        self.assertTrue(await form.validate())
        self.assertEqual({"name": "Ann", "address": {"city": "Paris"}}, form.cleaned_data)

    async def test_every_nested_form_in_a_list_is_validated(self) -> None:
        form = TripForm(data={"stops-0-city": "Paris", "stops-1-city": ""})

        self.assertFalse(await form.validate())
        self.assertEqual(["stops-1-city"], list(form.errors))

        valid = TripForm(data={"stops-0-city": "Paris", "stops-1-city": "Rome"})
        self.assertTrue(await valid.validate())
        self.assertEqual([{"city": "Paris"}, {"city": "Rome"}], valid.cleaned_data["stops"])

    async def test_populate_obj_fills_the_nested_object_already_there(self) -> None:
        class Address:
            city = "Old"

        class Profile:
            name = "Old"

        address = Address()
        profile = Profile()
        profile.address = address  # type: ignore[attr-defined]
        form = ProfileForm(data={"name": "Ann", "address-city": "Paris"})

        self.assertTrue(await form.validate())
        form.populate_obj(profile)
        self.assertEqual("Ann", profile.name)
        self.assertIs(address, profile.address)  # type: ignore[attr-defined]
        self.assertEqual("Paris", address.city)

    async def test_clean_of_a_nested_form_field_can_reject_the_whole_nested_form(self) -> None:
        class Profile(CleanSpy):
            async def clean_address(self):
                await super().clean_address()
                raise ValidationError("Bad address.")

        form = Profile(data={"name": "Ann", "address-city": "Paris"})

        self.assertFalse(await form.validate())
        self.assertEqual({"address": ["Bad address."]}, form.errors)
        self.assertEqual(["clean_address", "clean without address"], form.calls)
        self.assertEqual({"name": "Ann"}, form.cleaned_data)
        self.assertEqual({"address": "Bad address."}, form.to_api_response().errors)

    async def test_add_error_on_a_nested_form_field_fails_the_form(self) -> None:
        class Profile(ProfileForm):
            async def clean(self):
                self.add_error("address", "Pick another address.")

        form = Profile(data={"name": "Ann", "address-city": "Paris"})

        self.assertFalse(await form.validate())
        self.assertEqual({"address": ["Pick another address."]}, form.errors)
        self.assertNotIn("address", form.cleaned_data)

    async def test_errors_added_to_a_nested_form_field_do_not_outlive_the_validation(self) -> None:
        class Profile(ProfileForm):
            rejections = 1

            async def clean_address(self):
                if self.rejections:
                    self.rejections -= 1
                    raise ValidationError("Bad address.")
                return self.cleaned_data["address"]

        form = Profile(data={"name": "Ann", "address-city": "Paris"})

        self.assertFalse(await form.validate())
        self.assertTrue(await form.validate())
        self.assertEqual({}, form.errors)

    async def test_clean_of_a_field_is_skipped_when_its_nested_form_rejected_itself(self) -> None:
        class Profile(CleanSpy):
            address = FormField(CheckedAddressForm)

        form = Profile(data={"name": "Ann", "address-city": "Paris"})

        self.assertFalse(await form.validate())
        self.assertEqual({"address": ["We do not deliver there."]}, form.errors)
        self.assertEqual(["clean without address"], form.calls)

    async def test_clean_of_a_list_is_skipped_when_one_of_its_nested_forms_rejected_itself(self) -> None:
        class Stop(AddressForm):
            async def clean(self):
                if self.cleaned_data.get("city") == "Nowhere":
                    raise ValidationError("We do not deliver there.")

        class Trip(TailwindForm):
            stops = FieldList(FormField(Stop), min_entries=1)

            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                self.calls: list[str] = []

            async def clean_stops(self):
                self.calls.append("clean_stops")
                return self.cleaned_data["stops"]

            async def clean(self):
                self.calls.append("clean sees stops" if "stops" in self.cleaned_data else "clean without stops")

        form = Trip(data={"stops-0-city": "Paris", "stops-1-city": "Nowhere"})

        self.assertFalse(await form.validate())
        self.assertEqual({"stops-1": ["We do not deliver there."]}, form.errors)
        self.assertEqual(["clean without stops"], form.calls)


def error_box(html: str, name: str) -> tuple[bool, str]:
    """The error box the renderer emits for one input name: whether it is hidden, and its text."""
    match = re.search(rf'<div([^>]*)data-om-error-for="{re.escape(name)}"([^>]*)>(.*?)</div>', html, re.S)
    assert match is not None, f"no error box for {name!r}"
    attrs = match.group(1) + match.group(2)
    return bool(re.search(r"\shidden(?=[\s>]|$)", attrs)), match.group(3)


class NestedFormRenderingTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_nested_form_renders_each_field_with_its_own_error(self) -> None:
        form = ProfileForm(data={"name": "Ann", "address-city": ""})
        self.assertFalse(await form.validate())

        html = str(await form.render())

        self.assertIn('name="address-city"', html)
        self.assertRegex(html, r"<fieldset[^>]*>\s*<legend[^>]*>Address</legend>")
        self.assertEqual((False, "This field is required."), error_box(html, "address-city"))
        self.assertTrue(error_box(html, "address")[0])

    async def test_a_message_about_the_whole_nested_form_is_shown_under_its_field(self) -> None:
        class Profile(ProfileForm):
            async def clean_address(self):
                raise ValidationError("Bad address.")

        form = Profile(data={"name": "Ann", "address-city": "Paris"})
        self.assertFalse(await form.validate())

        html = str(await form.render())

        self.assertEqual((False, "Bad address."), error_box(html, "address"))

    async def test_each_list_entry_shows_its_own_message_not_the_list_of_them(self) -> None:
        class Tags(TailwindForm):
            tags = FieldList(StringField("Tag", validators=[DataRequired()]), min_entries=2)

        form = Tags(data={"tags-0": "red", "tags-1": ""})
        self.assertFalse(await form.validate())

        html = str(await form.render())

        self.assertEqual((False, "This field is required."), error_box(html, "tags-1"))
        self.assertTrue(error_box(html, "tags-0")[0])
        self.assertTrue(error_box(html, "tags")[0])
        self.assertNotIn("[&#39;", html)

    async def test_error_boxes_carry_the_names_the_api_response_uses(self) -> None:
        class Stop(AddressForm):
            async def clean(self):
                if self.cleaned_data.get("city") == "Nowhere":
                    raise ValidationError("We do not deliver there.")

        class Trip(TailwindForm):
            stops = FieldList(FormField(Stop), min_entries=1)

        form = Trip(data={"p-stops-0-city": "", "p-stops-1-city": "Nowhere"}, prefix="p")
        self.assertFalse(await form.validate())
        api_errors = form.to_api_response().errors

        html = str(await form.render())

        self.assertEqual({"p-stops-0-city", "p-stops-1"}, set(api_errors))
        for name, message in api_errors.items():
            self.assertEqual((False, str(message)), error_box(html, name))
        self.assertNotIn("{&#39;", html)

    async def test_hidden_fields_of_a_nested_form_are_submitted_with_it(self) -> None:
        class Address(AddressForm):
            address_id = HiddenField()

        class Profile(TailwindForm):
            address = FormField(Address)

        form = Profile(initial={"address": {"address_id": "7", "city": "Paris"}})

        html = str(await form.render())

        inputs = re.findall(r'<input[^>]*\bname="address-address_id"[^>]*>', html)
        self.assertEqual(1, len(inputs), html)
        self.assertIn('type="hidden"', inputs[0])
        self.assertIn('value="7"', inputs[0])

    async def test_a_widget_given_to_a_nested_form_or_list_renders_it(self) -> None:
        class CardsWidget:
            def __call__(self, field, **kwargs):
                return Markup(f'<div class="cards" data-for="{field.name}">') + Markup("").join(sub() for sub in field) + Markup("</div>")

        class CardList(FieldList):
            widget = CardsWidget()

        class Profile(ProfileForm):
            other = FormField(AddressForm, widget=CardsWidget())
            tags = FieldList(StringField("Tag"), min_entries=1, widget=CardsWidget())
            more_tags = CardList(StringField("Tag"), min_entries=1)

        form = Profile(data={"name": "Ann", "address-city": "Paris", "other-city": "", "tags-0": "red", "more_tags-0": "blue"})
        self.assertFalse(await form.validate())

        html = str(await form.render())

        for name in ("other", "tags", "more_tags"):
            self.assertIn(f'<div class="cards" data-for="{name}">', html)
        self.assertNotIn('data-for="address"', html)
        self.assertTrue(error_box(html, "other")[0])

    async def test_render_kw_of_a_nested_form_or_list_is_put_on_its_fieldset(self) -> None:
        class Profile(ProfileForm):
            tags = FieldList(StringField("Tag"), min_entries=1, render_kw={"class": "tag-list", "data-kind": "tags"})

        html = str(await Profile().render())

        fieldset = re.search(r"<fieldset[^>]*\bdata-kind=\"tags\"[^>]*>", html)
        self.assertIsNotNone(fieldset, html)
        assert fieldset is not None
        self.assertRegex(fieldset.group(0), r'class="[^"]*\btag-list\b')
        self.assertRegex(fieldset.group(0), r'class="[^"]*\bom-form-group\b')
        self.assertIn('id="id_tags"', fieldset.group(0))

    async def test_a_slug_in_a_nested_form_takes_its_source_from_that_nested_form(self) -> None:
        class Post(TailwindForm):
            title = StringField("Title")
            slug = SlugField("Slug", source_field="title")

        class Page(TailwindForm):
            post = FormField(Post)

        class TitledPage(Page):
            title = StringField("Page title")

        class Pages(TailwindForm):
            title = StringField("Page title")
            posts = FieldList(FormField(Post), min_entries=1)

        for form_class, slug_name, source_id in (
            (Page, "post-slug", "id_post-title"),
            (TitledPage, "post-slug", "id_post-title"),
            (Pages, "posts-0-slug", "id_posts-0-title"),
        ):
            with self.subTest(form=form_class.__name__):
                html = str(await form_class().render())

                inputs = re.findall(rf'<input[^>]*\bname="{slug_name}"[^>]*>', html)
                self.assertEqual(1, len(inputs), html)
                self.assertIn(f'data-om-slug-source="#{source_id}"', inputs[0])

    async def test_a_nested_slug_rendered_on_its_own_takes_its_source_from_its_nested_form(self) -> None:
        class Post(TailwindForm):
            title = StringField("Title")
            slug = SlugField("Slug", source_field="title")

        class Page(TailwindForm):
            title = StringField("Page title")
            post = FormField(Post)

        page = Page()

        html = str(await page.render_field(page.post.slug))

        self.assertIn('data-om-slug-source="#id_post-title"', html)

    async def test_a_nested_field_named_error_keeps_its_own_id(self) -> None:
        class Report(TailwindForm):
            error = StringField("Error")

        class Ticket(TailwindForm):
            report = FormField(Report)
            reports = FieldList(FormField(Report), min_entries=1)
            # The separator joins the container's id and the subfield's name, and it can be any string.
            other = FormField(Report, separator="--")
            others = FieldList(FormField(Report, separator="--"), min_entries=1)

        html = str(await Ticket().render())

        ids = Counter(re.findall(r'\sid="([^"]*)"', html))
        self.assertEqual({}, {element_id: count for element_id, count in ids.items() if count > 1})
        for name in ("report-error", "reports-0-error", "other--error", "others-0--error"):
            with self.subTest(name=name):
                element_id = f"id_{name}"
                self.assertRegex(html, rf'<label[^>]*\bfor="{element_id}"')
                element = re.search(rf'<[a-z]+[^>]*\sid="{element_id}"[^>]*>', html)
                assert element is not None
                self.assertIn(f'name="{name}"', element.group(0))

    async def test_a_remote_field_finds_its_dependencies_in_its_own_nested_form(self) -> None:
        class Location(TailwindForm):
            country = StringField("Country")
            city = AjaxSelectField("City", provider="cities", endpoint="/select/cities", dependent_fields=("country",))
            street = AjaxAutocompleteField("Street", provider="streets", endpoint="/select/streets", dependent_fields=("country",))

        class Shipment(TailwindForm):
            country = StringField("Billing country")
            location = FormField(Location)
            stops = FieldList(FormField(Location), min_entries=1)

        html = str(await Shipment(select_secret_key="k" * 32).render())

        for prefix in ("location", "stops-0"):
            with self.subTest(prefix=prefix):
                select = re.search(rf'<select[^>]*\bname="{prefix}-city"[^>]*>', html)
                assert select is not None
                self.assertIn('data-om-select-dependent-fields="country"', select.group(0))
                self.assertIn(f'data-om-select-dependent-inputs="{prefix}-country"', select.group(0))
                street = re.search(rf'<div[^>]*\bdata-om-component="autocomplete"[^>]*>(?=\s*<input type="hidden" name="{prefix}-street")', html)
                assert street is not None, html
                self.assertIn(f'data-om-select-dependent-inputs="{prefix}-country"', street.group(0))

    async def test_the_template_row_of_a_list_in_a_nested_form_looks_up_siblings_in_that_form(self) -> None:
        class Location(TailwindForm):
            country = StringField("Country")
            title = StringField("Title")
            cities = JSONListField(
                AjaxSelectField("City", provider="cities", endpoint="/select/cities", dependent_fields=("country",), coerce=str),
                min_entries=1,
            )
            slugs = JSONListField(SlugField("Slug", source_field="title"), min_entries=1)

        class Shipment(TailwindForm):
            country = StringField("Billing country")
            location = FormField(Location)

        class Bare(TailwindForm):
            """No outer field with the nested fields' names, so a lookup in the outer form finds nothing."""

            location = FormField(Location)

        for form_class in (Shipment, Bare):
            with self.subTest(form=form_class.__name__):
                html = str(await form_class(select_secret_key="k" * 32).render())

                templates = re.findall(r"<template[^>]*>(.*?)</template>", html, re.S)
                city_template = next(part for part in templates if "location-cities-__index__" in part)
                slug_template = next(part for part in templates if "location-slugs-__index__" in part)
                self.assertIn('data-om-select-dependent-inputs="location-country"', city_template)
                self.assertIn('data-om-slug-source="#id_location-title"', slug_template)


class _ColorBase(DeclarativeBase):
    pass


class Color(_ColorBase):
    __tablename__ = "nested_form_test_color"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class ColorSession:
    """Answers the one query a ModelChoice runs."""

    def __init__(self, *colors: Color) -> None:
        self.colors = list(colors)
        self.queries = 0

    async def execute(self, query: Any) -> Any:
        self.queries += 1
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: self.colors))


class NestedFormContextTest(unittest.IsolatedAsyncioTestCase):
    """A nested form works with the request, database session and select key of the form it is in."""

    async def test_nested_forms_get_the_request_session_and_select_key_of_the_enclosing_form(self) -> None:
        class Street(TailwindForm):
            name = StringField("Name")

        class Address(TailwindForm):
            city = StringField("City")
            street = FormField(Street)

        class Profile(TailwindForm):
            address = FormField(Address)
            stops = FieldList(FormField(Address), min_entries=1)

        request, session = SimpleNamespace(ctx=SimpleNamespace()), ColorSession()
        form = Profile(request=request, session=session, select_secret_key="k" * 32)
        form.stops.append_entry()

        nested = [form.address.form, form.address.street.form, *(entry.form for entry in form.stops), form.stops[1].street.form]
        for nested_form in nested:
            with self.subTest(prefix=nested_form._prefix):
                self.assertIs(request, nested_form.request)
                self.assertIs(session, nested_form.session)
                self.assertEqual("k" * 32, nested_form.select_secret_key)

    async def test_a_model_choice_in_a_nested_form_validates_against_the_session(self) -> None:
        class Paint(TailwindForm):
            color = ModelChoiceField("Color", model_choice=ModelChoice(Color))

        class Order(TailwindForm):
            paint = FormField(Paint)

        form = Order(data={"paint-color": "2"}, session=ColorSession(Color(id=1, name="Red"), Color(id=2, name="Blue")))

        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual({"paint": {"color": 2}}, form.cleaned_data)

    async def test_allowed_values_of_a_remote_field_in_a_nested_form_are_asked_with_the_request(self) -> None:
        seen: list[Any] = []

        async def allowed(request: Any, submitted: Any) -> list[str]:
            seen.append(request)
            return ["1"]

        class Owner(TailwindForm):
            user = AjaxSelectField("User", provider="users", endpoint="/select/users", allowed_values=allowed)

        class Page(TailwindForm):
            owner = FormField(Owner)

        request = SimpleNamespace(ctx=SimpleNamespace())
        form = Page(data={"owner-user": "2"}, request=request)

        self.assertFalse(await form.validate())
        self.assertEqual({"owner-user": ["Not a valid choice."]}, form.errors)
        self.assertEqual([request], seen)


def option_values(html: str, name: str) -> list[str]:
    """The option values of the <select> named ``name``."""
    select = re.search(rf'<select[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</select>', html, re.S)
    assert select is not None, f"no select named {name!r}"
    return re.findall(r'<option[^>]*\bvalue="([^"]*)"', select.group(1))


class FormTreePreparationTest(unittest.IsolatedAsyncioTestCase):
    """Choices from the database and the upload encoding reach list entries and the fields of nested forms."""

    @staticmethod
    def colors() -> ColorSession:
        return ColorSession(Color(id=1, name="Red"), Color(id=2, name="Blue"))

    async def test_the_entries_of_a_list_of_model_choices_get_their_choices(self) -> None:
        class Palette(TailwindForm):
            colors = FieldList(ModelChoiceField("Color", model_choice=ModelChoice(Color)), min_entries=1)

        html = str(await Palette(session=self.colors()).render())
        form = Palette(data={"colors-0": "2"}, session=self.colors())

        self.assertEqual(["1", "2"], option_values(html, "colors-0"))
        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual({"colors": [2]}, form.cleaned_data)

    async def test_the_entries_of_a_list_of_model_choices_share_one_query(self) -> None:
        class Palette(TailwindForm):
            colors = FieldList(ModelChoiceField("Color", model_choice=ModelChoice(Color)), min_entries=1)
            spares = JSONListField(ModelChoiceField("Spare", model_choice=ModelChoice(Color)), min_entries=1)

        session = self.colors()
        form = Palette(data={**{f"colors-{index}": "1" for index in range(20)}, "spares-0": "2"}, session=session)
        self.assertTrue(await form.validate(), form.errors)
        validate_queries = session.queries

        rendering = self.colors()
        await Palette(session=rendering).render()

        # One query for each ModelChoice declaration: the twenty entries share theirs, the list template row too.
        self.assertEqual(2, validate_queries)
        self.assertEqual(2, rendering.queries)

    async def test_rows_added_after_a_rolled_back_save_render_their_choices(self) -> None:
        # A failed save is shown again with the same form. The rows loaded while validating are expired by the
        # rollback, and the template row and a newly appended entry get their choices only when rendered.
        class Palette(TailwindForm):
            colors = FieldList(ModelChoiceField("Color", model_choice=ModelChoice(Color)), min_entries=1)
            spares = JSONListField(ModelChoiceField("Spare", model_choice=ModelChoice(Color)), min_entries=1)

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(_ColorBase.metadata.create_all)
            async with async_sessionmaker(engine)() as session:
                session.add_all([Color(id=1, name="Red"), Color(id=2, name="Blue")])
                await session.commit()

            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                form = Palette(data={"colors-0": "1", "spares-0": "2"}, session=session)
                self.assertTrue(await form.validate(), form.errors)
                await session.rollback()
                form.colors.append_entry()
                html = str(await form.render())
        finally:
            await engine.dispose()

        for name in ("colors-0", "colors-1", "spares-0", "spares-__index__"):
            with self.subTest(name=name):
                self.assertEqual(["1", "2"], option_values(html, name))

    async def test_model_choices_in_nested_forms_and_list_template_rows_are_rendered_with_their_choices(self) -> None:
        class Paint(TailwindForm):
            color = ModelChoiceField("Color", model_choice=ModelChoice(Color))
            shades = JSONListField(ModelChoiceField("Shade", model_choice=ModelChoice(Color)), min_entries=1)

        class Order(TailwindForm):
            paint = FormField(Paint)
            paints = FieldList(FormField(Paint), min_entries=1)

        html = str(await Order(session=self.colors()).render())

        for name in ("paint-color", "paints-0-color", "paint-shades-0", "paint-shades-__index__"):
            with self.subTest(name=name):
                self.assertEqual(["1", "2"], option_values(html, name))

    async def test_remote_fields_in_list_entries_are_checked_against_their_allowed_values(self) -> None:
        async def allowed(request: Any, submitted: Any) -> list[str]:
            return ["1"]

        class Team(TailwindForm):
            members = FieldList(AjaxSelectField("User", provider="users", endpoint="/s", allowed_values=allowed), min_entries=1)
            backups = JSONListField(AjaxSelectField("User", provider="users", endpoint="/s", allowed_values=allowed, coerce=str), min_entries=1)

        rejected = Team(data={"members-0": "2", "backups-0": "2"})
        accepted = Team(data={"members-0": "1", "backups-0": "1"})

        self.assertFalse(await rejected.validate())
        self.assertEqual({"members-0": ["Not a valid choice."], "backups-0": ["Not a valid choice."]}, rejected.errors)
        self.assertTrue(await accepted.validate(), accepted.errors)

    async def test_the_enclosing_form_does_not_call_a_nested_forms_own_prepare_choices(self) -> None:
        calls: list[Any] = []

        class Address(TailwindForm):
            city = StringField("City")

            async def prepare_choices(self, form: Any) -> None:
                # A nested FormField forwards unknown attributes to its form, so this looks like a field's hook.
                calls.append(form)

        class Profile(TailwindForm):
            address = FormField(Address)
            stops = FieldList(FormField(Address), min_entries=1)

        form = Profile(data={"address-city": "Paris", "stops-0-city": "Lyon"})
        await form.validate()
        await form.render()

        self.assertEqual([], calls)

    async def test_an_upload_in_a_nested_form_or_list_makes_the_form_multipart(self) -> None:
        class Attachment(TailwindForm):
            file = UploadField("File")

        class Message(TailwindForm):
            attachment = FormField(Attachment)

        class Thread(TailwindForm):
            attachments = FieldList(FormField(Attachment), min_entries=1)

        for form_class in (Message, Thread):
            with self.subTest(form=form_class.__name__):
                html = str(await form_class().render())

                self.assertRegex(html, r'<form[^>]*\benctype="multipart/form-data"')


class NestedFormLayoutTest(unittest.IsolatedAsyncioTestCase):
    """A nested form is laid out by its own layout, inside the fieldset of the field it is in."""

    async def test_a_nested_form_is_rendered_with_its_groups_order_and_widths(self) -> None:
        class Period(TailwindForm):
            note = StringField("Note")
            start = StringField("Start")
            end = StringField("End")
            layout = FormLayout(FieldGroup("When", Row("start", "end", width="md:col-span-6")), "note")

        class Booking(TailwindForm):
            period = FormField(Period)
            periods = FieldList(FormField(Period), min_entries=1)

        html = str(await Booking().render())

        for prefix in ("period", "periods-0"):
            with self.subTest(prefix=prefix):
                fieldset = re.search(rf'<fieldset[^>]*\bid="id_{prefix}"[^>]*>(.*?)<div[^>]*data-om-error-for="{prefix}-note"', html, re.S)
                assert fieldset is not None, html
                body = fieldset.group(1)
                self.assertIn("When", body)
                self.assertLess(body.index(f'name="{prefix}-start"'), body.index(f'name="{prefix}-end"'))
                self.assertLess(body.index("When"), body.index(f'name="{prefix}-start"'))
                wrapper = re.search(rf'<div[^>]*\bdata-om-form-field-name="{prefix}-start"[^>]*>', body)
                assert wrapper is not None
                self.assertIn("md:col-span-6", wrapper.group(0))

    async def test_a_nested_form_with_steps_is_refused_when_rendered(self) -> None:
        class Wizard(TailwindForm):
            name = StringField("Name")
            layout = FormLayout(FormStep("Who", "name"))

        class Signup(TailwindForm):
            wizard = FormField(Wizard)

        with self.assertRaisesRegex(ValueError, "FormStep"):
            await Signup().render()


class ListEntryInputTest(unittest.IsolatedAsyncioTestCase):
    """A list finds its submitted entries among the uploaded files as well as the ordinary inputs."""

    async def test_entries_that_only_hold_files_are_found(self) -> None:
        class Attachment(TailwindForm):
            file = UploadField("File")

        class Thread(TailwindForm):
            uploads = FieldList(UploadField("File"))
            attachments = FieldList(FormField(Attachment))

        upload_a, upload_b, upload_c = (SimpleNamespace(name=name, type="text/plain", body=b"x") for name in ("a.txt", "b.txt", "c.txt"))
        form = Thread(data={}, files={"uploads-0": [upload_a], "uploads-1": [upload_b], "attachments-0-file": [upload_c]})

        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual([upload_a, upload_b], form.cleaned_data["uploads"])
        self.assertEqual([{"file": upload_c}], form.cleaned_data["attachments"])

    async def test_fields_whose_names_start_with_the_list_name_are_not_entries(self) -> None:
        class Contact(TailwindForm):
            phone = FieldList(StringField("Phone"))
            phone_2 = StringField("Second phone")
            phone_3 = UploadField("Scan")

        scan = SimpleNamespace(name="scan.png", type="image/png", body=b"x")
        form = Contact(data={"phone-0": "555", "phone_2": "777"}, files={"phone_3": [scan]})

        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual(["555"], form.cleaned_data["phone"])

    async def test_entries_are_found_with_a_separator_longer_than_one_character(self) -> None:
        class Contact(TailwindForm):
            phone = FieldList(StringField("Phone"), separator="--")

        form = Contact(data={"phone--0": "555", "phone--1": "777"})

        self.assertTrue(await form.validate(), form.errors)
        self.assertEqual(["555", "777"], form.cleaned_data["phone"])

    async def test_an_index_the_list_does_not_write_is_not_an_entry(self) -> None:
        class Contact(TailwindForm):
            phone = FieldList(StringField("Phone"))
            backup = JSONListField(StringField("Backup"))

        # "²" is a digit to str.isdigit() but not to int(); int() refuses more than 4300 digits; "007" would read
        # the input of entry 7; an index above sys.maxsize is not one a list reaches.
        for index in ("²", "1" * 4301, "9" * 4300, str(sys.maxsize + 1), "007"):
            with self.subTest(index=index[:8]):
                form = Contact(data={"phone-0": "555", f"phone-{index}": "777", "backup-0": "123", f"backup-{index}": "456"})

                self.assertFalse(await form.validate())
                self.assertEqual(["555"], form.phone.data)
                self.assertEqual(["This field contains an invalid item index."], form.backup.list_errors)

    async def test_a_list_adds_entries_after_an_index_it_does_not_write(self) -> None:
        # The list numbers the entries it adds from the largest index it accepted; one more than a 4300-digit index
        # is a name int() cannot write.
        class Contact(TailwindForm):
            phone = FieldList(StringField("Phone"), min_entries=2)
            backup = JSONListField(StringField("Backup"))

        form = Contact(data={f"phone-{'9' * 4300}": "777", f"backup-{'9' * 4300}": "456"})
        form.backup.append_entry()

        self.assertEqual(["phone-0", "phone-1"], [entry.name for entry in form.phone.entries])
        self.assertEqual(["backup-0"], [entry.name for entry in form.backup.entries])
