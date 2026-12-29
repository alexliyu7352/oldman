"""An input left empty means the same whether the browser posts the form or a script does."""

from __future__ import annotations

import datetime
import enum
import unittest
from typing import Any
from urllib.parse import parse_qs, urlencode
from uuid import uuid4

from oldman_server import OldmanServer, Request
from oldman_server.response import json
from sqlalchemy import Boolean, Date, DateTime, Enum, Integer, LargeBinary, String, Text, TypeDecorator, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, column_property, make_transient_to_detached, mapped_column
from sqlalchemy.orm.attributes import set_committed_value

from oldman.web.components.forms import (
    DecimalField,
    FloatField,
    HiddenField,
    IntegerField,
    RadioField,
    SelectField,
    StringField,
    TailwindForm,
    TailwindModelForm,
    TimeField,
)
from oldman.web.components.forms.base import submitted_form
from oldman.web.components.forms.validators import InputRequired, Optional


class Base(DeclarativeBase):
    """The metadata of this file's only model."""


class Kind(enum.Enum):
    small = "small"
    large = "large"


class State(enum.StrEnum):
    none = ""
    live = "live"


class Sealed(TypeDecorator):
    """Text that a project stores in a form of its own."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> bytes:
        return value.encode()

    def process_result_value(self, value: Any, dialect: Any) -> str:
        return value.decode()


class Record(Base):
    __tablename__ = "form_empty_inputs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    note: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(50), default="untitled")
    day: Mapped[datetime.date | None] = mapped_column(Date)
    seen: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    level: Mapped[int | None] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=5)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    size: Mapped[str | None] = mapped_column(String(10))
    kind: Mapped[Kind] = mapped_column(Enum(Kind), default=Kind.small)
    stage: Mapped[str] = mapped_column(Enum("", "draft", "live"), default="draft")
    state: Mapped[State] = mapped_column(Enum(State), default=State.live)  # the column holds the names of the members
    past: Mapped[State | None] = mapped_column(Enum(State))
    secret: Mapped[str] = mapped_column(Sealed, default="none")
    shout = column_property(name + "!")


class RecordForm(TailwindModelForm):
    class Meta(TailwindModelForm.Meta):
        model = Record
        fields = ("name", "note", "title", "day", "seen", "level", "count", "active")


class PlainForm(TailwindForm):
    whole = IntegerField("Whole", default=3)
    exact = DecimalField("Exact")
    rough = FloatField("Rough")
    at = TimeField("At")
    needed = IntegerField("Needed", validators=[InputRequired()])
    maybe = IntegerField("Maybe", validators=[Optional()])
    text = StringField("Text")


def record(**values: Any) -> Record:
    """A row that is in the database already."""
    seen = datetime.datetime(2026, 1, 2, 3, 4)
    old = {
        "stage": "live",
        "state": State.live,
        "past": State.live,
        "secret": "s",
        "id": 1,
        "name": "Al",
        "note": "old",
        "title": "old",
        "day": seen.date(),
        "seen": seen,
        "level": 7,
        "count": 3,
        "active": True,
    }
    row = Record(**(old | {"size": "x", "kind": Kind.large} | values))
    make_transient_to_detached(row)
    set_committed_value(row, "shout", f"{row.name}!")
    return row


def inserted(row: Record, *names: str) -> tuple[Any, ...]:
    """What the database holds once the new record is written."""
    with Session(create_engine("sqlite://")) as session:
        Base.metadata.create_all(session.connection())
        session.add(row)
        session.flush()
        session.refresh(row)
        return tuple(getattr(row, name) for name in names)


def encoded(kind: str, values: dict[str, str]) -> dict[str, Any]:
    """The body and the header of a form as the browser posts it, or as FormData posts it from a script."""
    if kind == "urlencoded":
        return {"content": urlencode(values), "headers": {"content-type": "application/x-www-form-urlencoded; charset=UTF-8"}}
    parts = "".join(f'--formboundary\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n' for name, value in values.items())
    return {"content": f"{parts}--formboundary--\r\n", "headers": {"content-type": "multipart/form-data; boundary=formboundary"}}


class EmptyInputsTest(unittest.IsolatedAsyncioTestCase):
    async def submit(self, form_class: Any, values: dict[str, str], **options: Any) -> list[tuple[Any, Any]]:
        """Post the values both ways; the form and what it answered, for each."""
        answers = []
        for kind in ("urlencoded", "multipart"):
            app = OldmanServer(f"empty-inputs-{uuid4().hex}")
            made: list[Any] = []

            @app.post("/")
            async def save(request: Request, made: list[Any] = made):
                form = form_class.from_request(request, **{name: make() for name, make in options.items()})
                made.append(form)
                return json(await form.validate())

            _request, response = await app.async_test_client.post("/", **encoded(kind, values))
            self.assertEqual(200, response.status, response.text)
            answers.append((made[0], response.json))
        return answers

    async def test_clearing_the_inputs_of_a_record_clears_its_columns(self) -> None:
        values = {"name": "Bob", "note": "", "title": "", "day": "", "seen": " ", "level": "", "count": "4", "active": "y"}
        for form, valid in await self.submit(RecordForm, values, instance=record):
            self.assertTrue(valid, form.errors)
            saved = await form.save()
            self.assertEqual(
                ("Bob", None, "", None, None, None, 4, True),
                (saved.name, saved.note, saved.title, saved.day, saved.seen, saved.level, saved.count, saved.active),
            )

    async def test_what_is_parsed_already_is_read_again_only_when_an_input_was_left_empty(self) -> None:
        for body in ("a=1&b=2", "a=1&b=", "a=&b=2", "a=1&b", "a&b=1=2", "a=1=&b=2", "a=%20&b=2", "a=1&&b=2", "a=1&a=", ""):
            app = OldmanServer(f"empty-inputs-{uuid4().hex}")
            seen: list[Any] = []

            @app.post("/")
            async def read(request: Request, seen: list[Any] = seen):
                parsed = request.form
                values, _files = submitted_form(request)
                seen.append((dict(values.items()) if values else {}, request.form is parsed))
                return json(None)

            headers = {"content-type": "application/x-www-form-urlencoded"}
            await app.async_test_client.post("/", content=body, headers=headers)
            with self.subTest(body=body):
                self.assertEqual(parse_qs(body, keep_blank_values=True), seen[0][0])
                if body == "a=1&b=2":
                    self.assertTrue(seen[0][1])

    async def test_an_input_that_was_not_sent_leaves_the_column_alone(self) -> None:
        for form, valid in await self.submit(RecordForm, {"name": "Bob"}, instance=record):
            self.assertTrue(valid, form.errors)
            saved = await form.save()
            self.assertEqual(("Bob", "old", record().day, 7, 3), (saved.name, saved.note, saved.day, saved.level, saved.count))

    async def test_a_column_that_needs_a_value_says_so_only_where_nothing_can_fill_it_in(self) -> None:
        values = {"name": "", "count": ""}
        for form, valid in await self.submit(RecordForm, values, instance=record):
            self.assertFalse(valid)
            self.assertEqual({"name": ["This field is required."], "count": ["This field is required."]}, dict(form.errors))
        for form, valid in await self.submit(RecordForm, values | {"name": "New"}):  # the default of the column fills it in
            self.assertTrue(valid, form.errors)
            self.assertEqual((5,), inserted(await form.save(), "count"))

    async def test_a_field_the_form_declares_follows_the_column_too(self) -> None:
        class Declared(RecordForm):
            count = IntegerField("Count")

        class Filled(Declared):
            async def clean_count(self) -> int:
                return self.cleaned_data["count"] or 9

        class MayBeEmpty(Declared):
            count = IntegerField("Count", validators=[Optional()])

        class Responsible(MayBeEmpty):
            async def before_save(self, instance: Any) -> None:
                if instance.count is None:  # nothing has filled it in before
                    instance.count = 8

        values = {"name": "Bob", "count": ""}
        for form, valid in await self.submit(Declared, values, instance=record):
            self.assertFalse(valid)
            self.assertEqual({"count": ["This field is required."]}, dict(form.errors))
        for kind, expected in ((Filled, 9), (MayBeEmpty, 5), (Responsible, 8)):  # 5: what the column gives a new record
            for form, valid in await self.submit(kind, values, instance=record):
                self.assertTrue(valid, form.errors)
                self.assertEqual(expected, (await form.save()).count)
        for sent in (values, {"name": "New"}):
            for form, valid in await self.submit(Responsible, sent):
                self.assertTrue(valid, form.errors)
                self.assertEqual(8, (await form.save()).count)

    async def test_an_object_that_is_no_row_yet_gets_the_defaults_too(self) -> None:
        for form, valid in await self.submit(RecordForm, {"name": "New", "count": ""}, instance=lambda: Record(level=2)):
            self.assertTrue(valid, form.errors)
            saved = await form.save()
            self.assertEqual((2, 5), inserted(saved, "level", "count"))

    async def test_an_empty_option_is_what_a_cleared_column_shows(self) -> None:
        class Radio(TailwindModelForm):
            size = RadioField("Size", choices=[("", "None"), ("x", "X")])

            class Meta(TailwindModelForm.Meta):
                model = Record
                fields = ("name", "size")

        class Select(TailwindModelForm):
            size = SelectField("Size", choices=[("x", "X"), ("", "None")])

            class Meta(Radio.Meta):
                pass

        for kind in (Radio, Select):
            for form, valid in await self.submit(kind, {"name": "Al", "size": ""}, instance=record):
                self.assertTrue(valid, form.errors)
                self.assertIsNone((await form.save()).size)
            shown = {option.data: option.checked for option in kind(instance=record(size=None))["size"]}
            self.assertEqual({"": True, "x": False}, shown)
            for form, valid in await self.submit(kind, {"name": "Bob"}, instance=lambda: record(size=None)):  # an edit of another field only
                self.assertTrue(valid, form.errors)
                self.assertIsNone((await form.save()).size)

    async def test_text_that_is_empty_never_reaches_a_column_of_another_type(self) -> None:
        class Hidden(TailwindModelForm):
            id = HiddenField()

            class Meta(TailwindModelForm.Meta):
                model = Record
                fields = ("id", "name", "kind")

        for form, valid in await self.submit(Hidden, {"id": "", "name": "New", "kind": ""}):
            self.assertTrue(valid, form.errors)
            self.assertEqual((1, Kind.small), inserted(await form.save(), "id", "kind"))
        for form, valid in await self.submit(Hidden, {"id": "", "name": "New", "kind": ""}, instance=record):
            self.assertFalse(valid)
            self.assertEqual({"id", "kind"}, set(form.errors))

    async def test_a_column_that_can_hold_an_empty_text_keeps_it(self) -> None:
        class Texts(TailwindModelForm):
            stage = SelectField("Stage", choices=[("", "None"), ("draft", "Draft"), ("live", "Live")])
            state = SelectField("State", coerce=State, choices=[("", "None"), ("live", "Live")])
            past = SelectField("Past", coerce=State, choices=[("", "None"), ("live", "Live")])
            secret = StringField("Secret")  # what the type of a project can hold is the project's business
            shout = StringField("Shout")  # computed: such a column says nothing about NULL

            class Meta(TailwindModelForm.Meta):
                model = Record
                fields = ("name", "stage", "state", "past", "secret", "shout")

        class Uncoerced(Texts):
            state = SelectField("State", choices=[("", "None"), ("live", "Live")])  # gives the text; the column takes it for the member

            class Meta(Texts.Meta):
                pass

        for kind in (Texts, Uncoerced):
            for options in ({}, {"instance": record}):
                for form, valid in await self.submit(kind, {"name": "New", "stage": "", "state": "", "past": "", "secret": ""}, **options):
                    with self.subTest(kind=kind.__name__, options=options):
                        self.assertTrue(valid, form.errors)
                        saved = await form.save()
                        self.assertEqual(("", State.none, State.none, ""), (saved.stage, saved.state, saved.past, saved.secret))

    async def test_what_is_no_number_or_date_is_still_refused(self) -> None:
        for form, valid in await self.submit(RecordForm, {"name": "Bob", "level": "x", "day": "x", "seen": "x"}, instance=record):
            self.assertFalse(valid)
            self.assertEqual({"level", "day", "seen"}, set(form.errors))

    async def test_fields_of_a_form_without_a_model(self) -> None:
        values = dict.fromkeys(("whole", "exact", "rough", "at", "maybe", "text"), "")
        for form, valid in await self.submit(PlainForm, values | {"needed": "1"}):
            self.assertTrue(valid, form.errors)
            self.assertEqual(
                {"whole": None, "exact": None, "rough": None, "at": None, "needed": 1, "maybe": None, "text": ""},
                {name: form.cleaned_data[name] for name in (*values, "needed")},
            )
        for needed, error in (("", "This field is required."), (" ", "This field is required."), ("x", "Not a valid integer value.")):
            for form, valid in await self.submit(PlainForm, values | {"needed": needed}):
                self.assertFalse(valid)
                self.assertEqual({"needed": [error]}, dict(form.errors))


if __name__ == "__main__":
    unittest.main()
