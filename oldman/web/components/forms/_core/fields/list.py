# Adapted from WTForms 3.2.2 (tag 3.2.2 of pallets-eco/wtforms).
# Original path: src/wtforms/fields/list.py.
# BSD 3-Clause notice: LICENSES/WTForms-BSD-3-Clause.txt.

import inspect
import itertools
import sys
from typing import Any, Unpack

from .. import widgets
from ..utils import unset_value
from .core import BaseFieldOptions, Field, UnboundField
from .form import FormField

__all__ = ("FieldList",)

_INDEX_DIGITS = len(str(sys.maxsize))


class FieldList(Field):
    """
    Encapsulate an ordered list of multiple instances of the same field type,
    keeping data as a list.

    >>> authors = FieldList(StringField('Name', [validators.DataRequired()]))

    :param unbound_field:
        A partially-instantiated field definition, just like that would be
        defined on a form directly.
    :param min_entries:
        if provided, always have at least this many entries on the field,
        creating blank ones if the provided input does not specify a sufficient
        amount.
    :param max_entries:
        accept no more than this many entries as input, even if more exist in
        formdata.
    :param separator:
        A string which will be suffixed to this field's name to create the
        prefix to enclosed list entries. The default is fine for most uses.
    """

    widget = widgets.ListWidget()

    def __init__(
        self,
        unbound_field,
        label=None,
        validators=None,
        min_entries=0,
        max_entries=None,
        separator="-",
        default=(),
        **kwargs: Unpack[BaseFieldOptions],
    ):
        super().__init__(label, validators, default=default, **kwargs)
        if self.filters:
            raise TypeError("FieldList does not accept any filters. Instead, define them on the enclosed field.")
        assert isinstance(unbound_field, UnboundField), "Field must be unbound, not a field class"
        self.unbound_field = unbound_field
        self.min_entries = min_entries
        self.max_entries = max_entries
        self.last_index = -1
        self._prefix = kwargs.get("_prefix", "")
        # Oldman: handed to nested forms and lists among the entries, which are bound without a form.
        self._enclosing_form: Any = kwargs.get("_form")
        self._separator = separator
        self._field_separator = unbound_field.kwargs.get("separator", "-")

    def process(self, formdata, data: Any = unset_value, extra_filters=None):
        if extra_filters:
            raise TypeError("FieldList does not accept any filters. Instead, define them on the enclosed field.")

        self.entries = []
        if data is unset_value or not data:
            try:
                data = self.default()
            except TypeError:
                data = self.default

        self.object_data = data

        if formdata:
            indices = sorted(set(self._extract_indices(self.name, formdata)))
            if self.max_entries:
                indices = indices[: self.max_entries]

            idata = iter(data)
            for index in indices:
                try:
                    obj_data = next(idata)
                except StopIteration:
                    obj_data = unset_value
                self._add_entry(formdata, obj_data, index=index)
        else:
            for obj_data in data:
                self._add_entry(formdata, obj_data)

        while len(self.entries) < self.min_entries:
            self._add_entry(formdata)

    def _extract_indices(self, prefix, formdata):
        """
        Yield indices of any keys with given prefix.

        formdata must be an object which will produce keys when iterated.  For
        example, if field 'foo' contains keys 'foo-0-bar', 'foo-1-baz', then
        the numbers 0 and 1 will be yielded, but not necessarily in order.
        """
        # Oldman: an entry is named prefix + separator + index, as _add_entry writes it. Matching the prefix alone
        # took a field named "foo_2" for entry 2, and a separator longer than one character never matched.
        start = f"{prefix}{self._separator}"
        for k in formdata:
            if k.startswith(start):
                index = self._entry_index(k[len(start) :].split(self._field_separator, 1)[0])
                if index is not None:
                    yield index

    @staticmethod
    def _entry_index(text):
        """
        Return the index ``text`` names, or None when it is not an index this
        list writes.

        Oldman: _add_entry writes str(index), and only that text is an index. A
        submitted name is anything a client sends, and checking the text first
        with str.isdigit() let through "²" and digit strings longer than int()
        accepts, both of which raised while the form was being built; "007" read
        the input of entry 7 and lost its own value. An index is also at most
        sys.maxsize: the list numbers the entries it adds from the largest index,
        and the name of the entry after a 4300-digit index cannot be written.

        Known limit, accepted: after an index of exactly sys.maxsize, an entry
        the list adds itself is numbered sys.maxsize + 1, which a resubmit of
        the rendered names does not read back. JSONListField reports an invalid
        index. FieldList skips the name silently: an entry it adds again for
        min_entries reads the same value under that name, while an entry from
        append_entry() is lost. Only a client that sent sys.maxsize meets it;
        the browser repeater of a JSONListField numbers the rows from 0 when it
        starts.
        """
        if not (text.isascii() and text.isdigit()) or len(text) > _INDEX_DIGITS:
            return None
        index = int(text)
        return index if index <= sys.maxsize and str(index) == text else None

    async def validate(self, form, extra_validators=()):  # pyrefly: ignore[bad-override] -- a container field validates its entries asynchronously; the form awaits it
        """
        Validate this FieldList.

        Note that FieldList validation differs from normal field validation in
        that FieldList validates all its enclosed fields first before running any
        of its own validators.
        """
        self.errors = []

        # Run validators on all entries within. An entry can fail without an error message: a nested
        # form added with append_entry() has no input, and an unbound form never validates.
        entries_valid = True
        for subfield in self.entries:
            valid = subfield.validate(form)
            if inspect.isawaitable(valid):
                valid = await valid
            if not valid:
                entries_valid = False
            self.errors.append(subfield.errors)

        if not any(x for x in self.errors):
            self.errors = []

        chain = itertools.chain(self.validators, extra_validators)
        self._run_validation_chain(form, chain)

        return entries_valid and len(self.errors) == 0

    def error_items(self, name):
        """Report each entry under its HTML input name, and the list's own validators' messages under ``name``."""
        for entry in self.entries:
            yield from entry.error_items(entry.name)
        own = [error for error in self.errors if not isinstance(error, list | tuple | dict)]
        if own:
            yield name, own

    def write_cleaned_value(self, obj, name, value):
        # Nested forms fill the objects already in the list; plain entries write the cleaned list, which
        # the form's clean() may have changed after the entries were validated.
        if issubclass(self.unbound_field.field_class, FormField):
            self.populate_obj(obj, name)
        else:
            setattr(obj, name, value)

    def populate_obj(self, obj, name):
        values: Any = getattr(obj, name, None)
        try:
            ivalues = iter(values)
        except TypeError:
            ivalues = iter([])

        candidates = itertools.chain(ivalues, itertools.repeat(None))
        _fake = type("_fake", (object,), {})
        output = []
        for field, data in zip(self.entries, candidates, strict=False):
            fake_obj: Any = _fake()
            fake_obj.data = data
            field.populate_obj(fake_obj, "data")
            output.append(fake_obj.data)

        setattr(obj, name, output)

    def _add_entry(self, formdata=None, data: Any = unset_value, index=None):
        assert not self.max_entries or len(self.entries) < self.max_entries, "You cannot have more than max_entries entries in this FieldList"
        if index is None:
            index = self.last_index + 1
        self.last_index = index
        name = f"{self.short_name}{self._separator}{index}"
        id = f"{self.id}{self._separator}{index}"
        field = self.unbound_field.bind(
            form=None,
            name=name,
            prefix=self._prefix,
            id=id,
            _meta=self.meta,
            translations=self._translations,
        )
        if isinstance(field, FormField | FieldList):
            field._enclosing_form = self._enclosing_form
        field.process(formdata, data)
        self.entries.append(field)
        return field

    def append_entry(self, data: Any = unset_value):
        """
        Create a new entry with optional default data.

        Entries added in this way will *not* receive formdata however, and can
        only receive object data.
        """
        return self._add_entry(data=data)

    def pop_entry(self):
        """Removes the last entry from the list and returns it."""
        entry = self.entries.pop()
        self.last_index -= 1
        return entry

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, index):
        return self.entries[index]

    @property
    def data(self):  # pyrefly: ignore[bad-override] -- computed from the entries, where a plain field stores it
        return [f.data for f in self.entries]
