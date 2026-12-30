# Forms, fields, and remote choices

The backend owns fields, validation, and HTML. The browser submits and enhances forms rather than generating an entire form from backend field schemas. Ordinary pages and Modals use the same Form. For complete CRUD wiring, see [Demo HTML/JSON tables and Modal forms](../users/tutorial-dashboard.md).

Agents: before writing code, read the [dashboard CRUD guide](../agents/dashboard-crud.md). It says which interface the task needs, how to wire it and what counts as done.

Business code in this chapter comes from the EPG demo's [apps/examples/forms.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/forms.py), without another example App. Follow [the getting-started instructions](../users/getting-started.md) to load fixtures and sign in, then compare these pages:

| Page | Class and actual behavior |
| --- | --- |
| `/examples/forms/basics` | BasicFieldsForm; the same declaration demonstrates HTML/JSON responses, validating without database writes |
| `/examples/forms/validation` | ValidationExampleForm; field and cross-field errors; currently JSON forms only |
| `/examples/tables/html`, `/examples/tables/json` | ExampleProjectForm inside Modals; creates/updates actual project records |
| `/examples/forms/multi-step` | MultiStepProjectForm; one multi-step Form that ultimately creates one project |
| `/examples/forms/json-list` | StreamProfileForm; encodes, decodes, and saves a variable-length URL list in a Text column |
| `/examples/forms/selects`, `/examples/forms/autocomplete` | LogoSelectForm and LogoAutocompleteForm; remote image/text choices, saving the selected Logo foreign key |

Class field, Meta, and method excerpts cannot run independently. Retain the original imports, models, constants, and accompanying routes. See [Demo page and source index](../users/demo-examples.md) for other field pages.

## Choosing a base class

Public base classes live in `oldman.web.components.forms`. `Form` / `ModelForm` are unthemed; `TailwindForm` / `TailwindModelForm` serve dashboards; `TableFilterForm` / `TailwindTableFilterForm` filter Tables. The demo's BasicFieldsForm, ExampleProjectForm, and ExampleProjectFilterForm demonstrate the latter three respectively.

Fields, synchronous validators, and HTML widgets come from the framework's own form core. Import fields (`StringField`, `IntegerField`, `SelectField`, `FieldList`, and others) and `ValidationError` from `oldman.web.components.forms`, validators (`DataRequired`, `Length`, `URL`, and others) from `oldman.web.components.forms.validators`, and widgets such as `TextInput` and `Select` from `oldman.web.components.forms.widgets`. The core is adapted from WTForms 3.2.2 (the license is in the repository's `LICENSES/`) and is used the same way as WTForms, but the framework neither depends on nor accepts WTForms objects. A form class that holds a field from `from wtforms import ...`, or a field whose validators include a wtforms validator, raises TypeError with a message saying where to import from instead. WTForms' built-in CSRF was not brought over, and `Meta.csrf = True` raises an error too; use `@csrf_protect()` for CSRF in form views. On top of the core, Oldman supplies request binding, asynchronous cleaning, database choices, ModelForm, layout, and rendering, without requiring you to subclass a duplicate set of field wrappers. Tailwind subclasses use shared `om-*` styles for dashboard and Admin use. Unthemed bases suit applications that provide their own renderers.

A form instance belongs to one request and must not be a process-wide singleton.

## Binding and cleaning

Common constructor parameters are `request`, `data`, `files`, `obj`, `session`, `initial`, `prefix`, `csrf_token`, and `select_secret_key`. `data` is submitted data; `initial` supplies initial values. Do not pass both `data=` and `formdata=`. ModelForm uses `instance=` rather than `obj=`.

- `Form.from_request(request, ...)` binds `request.form` and `request.files` for POST/PUT/PATCH; GET remains unbound.
- Uploaded files go only to file fields (`FileField`, `MultipleFileField`, `UploadField`), and ordinary values go only to other fields. The client decides whether a part counts as a file (a part with `filename=` goes into `request.files`), so the other kind of submission under the same name is ignored: a text field never receives a `File`, and an upload field never receives a string. A file field replaced with a text input cannot read the text either; use `StringField` to accept text. In a browser, an upload input with no file selected submits a part with `filename=""` and empty content. That is not an upload: the field gets `None` (`MultipleFileField` gets an empty list), and a ModelForm keeps the original file when editing.
- An input left empty gives the same result whether the browser submits the form or a script does: number, date, and time fields get `None`, text fields get `""`, and `InputRequired` checks required fields. A field that was not sent does not count as left empty and keeps its existing value. Read directly from `request.form`, an input left empty is `""`. If a project sets the server's `FORM_KEEP_BLANK_VALUES = False`, an input left empty in a form that the browser submits counts as not sent, and editing keeps the old value.
- `Form.from_query(request, ...)` binds query parameters even when empty, making it suitable for filters.
- `await form.validate()` / `await form.is_valid()` run the same validation lifecycle.
- Validating an unbound form returns False without generating errors or running asynchronous choices queries.
- `form.data` is the stored input mapping. Read valid values from `form.cleaned_data`; do not write all user input directly to models.

For example, the following complete ExampleProjectForm methods handle unique slugs and date ranges. They remain inside the original class. `select` comes from SQLAlchemy, `ValidationError` from `oldman.web.components.forms`, `_` is `oldman.i18n.gettext_lazy`, and ExampleProject is the demo model:

```python
    async def clean_slug(self) -> str:
        """Reject duplicate stable slugs before the database constraint fires."""
        slug = str(self.slug.data or "").strip()
        if self.session is None:
            raise RuntimeError("ExampleProjectForm validation requires a database session")
        result = await self.session.execute(select(ExampleProject).where(ExampleProject.slug == slug))
        existing = result.scalar_one_or_none()
        if existing is not None and int(existing.id) != int(getattr(self.instance, "id", 0) or 0):
            raise ValidationError(_("A project with this slug already exists."))
        return slug

    async def clean(self) -> dict[str, object] | None:
        """Validate the optional project date range."""
        start_date = self.cleaned_data.get("start_date")
        end_date = self.cleaned_data.get("end_date")
        if start_date is not None and end_date is not None and end_date < start_date:
            raise ValidationError(_("End date must not be earlier than start date."))
        return None
```

This query provides a friendly message; it does not replace the model's unique constraint. Concurrent submissions can still fail during database writes. Do not turn every database exception into an invalid-field error.

The order is asynchronous field preparation → synchronous field validation → `clean_<name>()` for fields without errors → form-wide `clean()`. Field cleaners must be asynchronous and return the final value; returning None sets the value to None. Even validation-only cleaners should return the original value. The framework cannot infer a forgotten return.

Form `clean()` still runs when some fields fail. Its `cleaned_data` contains only values that passed field validation. Returning None retains existing data; returning a dict **merges** its keys, overriding matching names. Thus `return {"extra": 1}` adds a key without discarding other fields. The `cleaned_data` property returns a copy; modifying that copy does not alter internal state.

Hidden-field values **do** enter `cleaned_data`, like other fields: `HiddenField("record_id")` exists to read that value back. Renderers skip them by type only because `hidden_fields()` renders them together. That is a rendering rule, not a data rule.

`ValidationError` means ordinary validation failure: field-cleaner exceptions become field errors, while form `clean()` exceptions populate the single `error_message`. `add_error(field_name, message)` also adds an actual field error and excludes that field from cleaned_data; the demo's StreamProfileForm.clean_name uses it. Invalid field names and `__all__` raise errors. Programming failures such as TypeError or database exceptions propagate without becoming validation errors.

Python `form.errors` retains complete error lists. HTML and `to_api_response()` display or output only the first error for each error key (child fields and entries of nested forms and lists have their own keys; see below). Attach cross-field errors to their relevant field where possible; otherwise raise ValidationError from `clean()`. There is no separate non-field-error list.

Nested forms and lists are validated together with the outer form. If a required field in a `FormField(SubForm)` is empty, the outer form fails too. Every entry of a `FieldList(...)` is validated, including each child form in `FieldList(FormField(...))`. Their errors are listed in `form.errors` under HTML input names (such as `address-city` and `stops-1-city`), and `to_api_response()` uses the same names. Errors from the list's own validators stay under the list field's name. A `ValidationError` raised by the `clean_<name>()` of a `FormField` field, and messages added to it with `add_error()`, are listed under that field's name (such as `address`) together with the errors of the child form's `clean()`. When the child form fails, the outer form does not run that field's `clean_<name>()`, and the field is not in `cleaned_data` either. In `cleaned_data`, the value of a `FormField` is the child form's `cleaned_data` (a dict), and the value of a `FieldList` is a list of the entry values. `populate_obj()` writes only `cleaned_data`. A `FormField`, and a `FieldList` whose entries are `FormField`, write their values into the child objects that already exist on the object instead of replacing them; other fields are assigned directly. When there is no child object to write to, `populate_obj()` raises `TypeError` and does not assign a dict to a model attribute. When you create a record, or when a list has more entries than the object already holds, give `FormField(SubForm, default=ChildModel)` (`default` can also be a factory function, called when the field has no object data). When you edit a record whose child object is None, None is the field's object data and `default` does not apply, so create the child object before calling `populate_obj()`. A nested form added with `append_entry()` that has no input is unbound, and it makes outer validation fail without an error message. Child forms (including those in list entries and in several levels of nesting) are created when the outer form is constructed, using its `request`, `session`, and `select_secret_key`. Pass these three when you construct the outer form, because child forms do not receive values that you set afterwards. As a result, a `ModelChoiceField` in a child form can query the database, and the `allowed_values` of a remote field receives the current request. Form validation and the preparation of choices before rendering also reach list entries and child forms: every entry of `FieldList(ModelChoiceField(...))` and every `ModelChoiceField` in a child form has choices. When a file field is anywhere in the form (including child forms and lists), the whole form is submitted as multipart.

## Rendering and responses

`await form.render(...)` returns Markup for a complete `<form>`. Main parameters:

| Parameter | Default and purpose |
| --- | --- |
| `action`, `method` | `""`, `"post"`; an empty action uses the current URL |
| `form_mode` | `"html"` or `"json"`; specifies response format |
| `target`, `swap` | Unspecified by default; HTML replacement target and inner/outer mode |
| `submit_label`, `cancel_url`, `cancel_label` | Submit and cancel buttons |
| `component_name` | `"form"`; None omits the browser Form declaration for native browser submission |
| `validate` | False; True enables browser validation enhancement; backend validation is still required |
| `warn_unsaved` | False; True has the browser ask before the page is left with unsaved changes |
| `feedback_target`, `form_class`, `extra_buttons` | Explicit feedback target, container classes, and additional button HTML |

A `FormField` renders as a fieldset. The legend is the field label, and the child form's fields are arranged by the child form's own `layout` (or `field_layout`). `FieldGroup`, `Row`, and widths work as they do in a top-level form, fields not listed in the layout are not rendered, and the child form's hidden fields are output with them. Each field has its own error box. A child form cannot use `FormStep`, and rendering it raises an error (multiple steps apply only to a whole form). Messages about the whole child form (from the child form's `clean()`, the outer `clean_<name>()`, or `add_error()`) appear below the legend and before the child fields. A `FieldList` is also a fieldset that renders the existing entries one by one, and when the entries are `FormField`, each one is another child-form fieldset. It has no add or remove buttons; for a list of scalars that users add to or remove from in the browser, use `JSONListField`. The `data-om-error-for` of an error box is the HTML input name (such as `address-city` or `stops-1`), which matches the keys of `to_api_response()`, and in JSON mode the frontend uses it to put each message back in place. The appearance is set by the field renderer's `container_class`, `container_title_class`, and `list_entry_class` and by the template `container_field.html`, and the field's `render_kw` goes on the fieldset. When you give a `FormField` or `FieldList` a widget (`widget=...`, or a subclass's own `widget`), it renders with that widget, with a label, help text, and an error box for the field as a whole, like an ordinary field; the widget decides how to show child-field errors. In a nested form, the `source_field` of a `SlugField` refers to a field in the same child form.

A file field (`UploadField`, `MultipleFileField`, and a `FileField` that keeps its file input) renders as the drop zone of the oldman-web upload component. The drop zone is the `<label>` of the file input, so clicking it makes the browser open the file picker, and the component handles drag and drop, previews, and removal. The Tailwind renderers (`TailwindForm`, `TailwindModelForm`) give the input the class `om-upload-input`: the input is only visually hidden and can be focused with the keyboard, the drop zone is highlighted while it has keyboard focus, and the drop zone border turns red when validation fails. The unthemed `FieldRenderer` gives the input no style class, so the input is shown as usual below the drop zone.

- The limits come from the field's validators. `FileExtension` supplies `accept` (an `accept` that you write in `render_kw` takes precedence) and the file types in the hint. `FileSize` supplies the size check in the frontend: a file over the limit is marked as an error in the preview and is not put into the input, and the server still validates it. A field that accepts only image extensions previews thumbnails; other fields show a file icon.
- `UploadField(prompt=..., hint=...)` overrides the prompt in the drop zone and the line below it that describes the limits. Without `hint`, the validators generate that line, for example `PDF, TXT up to 1 MiB`; `hint=""` hides it.
- When you edit a record, the stored file name appears above the drop zone. When the file's storage is `web.media.storage` (the one the media route publishes), the name is a link, and images also get a thumbnail. Other storages may be private, so only the name is shown, and your own views are responsible for downloads. `oldman.storage.media_url_for(storage, name)` generates the link.
- A "Clear" checkbox appears next to the name when the model's file column is nullable, the field is not required (it has no `DataRequired` or `InputRequired`), and a file already exists. The checkbox name is the field name plus `-clear`, as in Django. If it is checked and no new file is uploaded, `save()` sets the column to None, and the old file is deleted after the commit according to the [file lifecycle](storage.md#model-file-replacement-and-deletion). If it is checked and a new file is uploaded, validation fails. Non-nullable columns and required fields have no checkbox, and a submitted `-clear` is ignored: as in Django, the form field decides whether a value can be cleared, and a nullable column is only a precondition. An `UploadField` on a plain Form cannot be cleared; `clear_requested` indicates that the checkbox was checked on a clearable field.
- When you give a file field a different widget, it renders with that widget.

A file input of your own page (for example, an upload that is only previewed in the browser and never submitted) uses the same macro. `input_html` is an `<input type="file">` with an `id` and `data-om-upload-input`, and without a `name` it is not submitted:

```jinja
{% from "oldman/forms/default/upload_dropzone.html" import upload_dropzone %}
{% set logo_input %}<input type="file" id="logo-preview" accept="image/*" class="om-upload-input" data-om-upload-input>{% endset %}
{{ upload_dropzone(logo_input, "logo-preview", _("Drop a logo here or click to choose."), hint=_("PNG or SVG up to 1 MB."), image=true, max_size=1048576, remove_label=_("Remove")) }}
```

`render_field(field_or_name)` renders a field's label, control, help, and errors. `render_actions()` renders the action area. Custom whole-form templates must retain actual field names, error locations, the top message, and CSRF fields. Use distinct prefixes for multiple forms to avoid id/name collisions.

Generated `<form>` elements have `novalidate`. With `validate=True`, the browser component uses constraint-validation APIs to display field errors. Field plugins and client validation are not save-security boundaries; invalid input sent around the browser must still fail.

`warn_unsaved=True` (the attribute `data-om-form-warn-unsaved` when you write the `<form>` yourself) suits forms that take time to fill in. When a user has changed something and not saved it, the browser asks before the page is closed or reloaded, and before the Cancel button or a link that replaces the form is followed, including the links in the dashboard sidebar. The browser chooses the wording; you cannot change it. It does not ask when a change was undone by hand, nor after a successful save until something changes again. With `form_mode="json"`, what was changed while the save was on its way is not saved yet, so it does ask about that; in html mode the response renders the form anew and overwrites such changes. A user who clicks Cancel and chooses to leave arrives at `cancel_url` itself, without the filters and page number the list had before. It does not ask in these cases: the browser's back and forward buttons inside the dashboard, a script calling `Turbo.visit()`, submitting another form in the same area, and closing a modal that holds the form (the content stays in the modal, and leaving the page later does ask). The Form component does the asking, so the parameter has no effect with `component_name=None`.

The demo's [views/forms.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/forms.py) passes mode in `_form_card()`, [page.html](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/templates/pages/examples/forms/page.html) calls `form.render()`, and POST binds with the same prefix. Retain the two forms' `html` / `json` prefixes during submission or field names will not match.

The file's error-response function follows unchanged. The Accept header sent by Form determines the actual response. JSON clients receive `form.to_api_response()` (HTTP 200 because validation failure is a business result); fragment clients receive the rerendered Form (422). `mode` configures the rerendered Form. Do not infer backend response format from the URL alone:

```python
async def _form_error_response(request: Request, form: Any, *, action: str, mode: str):
    """Return the response contract selected by the mounted Form component."""
    return await form_invalid_response(
        request,
        form,
        fragment=lambda: form.render(action=action, form_mode=mode, submit_label=_("Submit example")),
    )
```

`form_invalid_response` comes from `oldman.web.api`, alongside `accepts_json_form_response`, `form_success_response`, and others; see [the response protocol](responses.md#backend-types). Request, Any, and translation functions are imported in that file. Whole-page forms also pass a `page=` callback; see [Websites: forms the browser submits itself](#websites-forms-the-browser-submits-itself) below. HTML success uses `_form_success_response()` for a success fragment; JSON success returns DefaultApiFormResponse and actions. Ordinary-field examples save no records; only `multi-step` calls ModelForm.save in a transaction. See [the response protocol](responses.md) for both paths and browser event order.

## Websites: forms the browser submits itself

On website pages that do not load the framework frontend, the browser submits the form itself and replaces the whole screen with whatever it receives. So a failed validation must return the whole page, and success must redirect:

```python
from oldman.web import render_template, router
from oldman.web.api import form_invalid_response, form_success_response
from oldman.web.components.forms import StringField, TailwindForm
from oldman.web.components.forms.validators import DataRequired, Length
from oldman.web.security.csrf import add_csrf_token, csrf_protect


class ContactForm(TailwindForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=50)])


async def contact_page(form):
    return await render_template("contact.html", context={"form": form})


@router.get("/contact", name="contact")
@add_csrf_token()
async def contact(request):
    return await contact_page(ContactForm(request=request))


@router.post("/contact", name="contact_submit")
@csrf_protect()
@add_csrf_token()
async def contact_submit(request):
    form = ContactForm.from_request(request)
    if not await form.validate():
        return await form_invalid_response(request, form, page=lambda: contact_page(form))
    return form_success_response(request, "/thanks")
```

`contact.html` is the website's own whole-page template; write `{{ form.render(action="/contact") }}` where the form goes. The service's `init()` must create `StatelessCSRFManager`; see [CSRF](web.md#csrf).

- A failed validation gets the whole page with status 422, with the errors and the entered values in the form. Without `page`, there is only the `<form>` block, which the browser shows as a page without navigation or footer.
- The POST also needs `@add_csrf_token()`: the rerendered form needs a token so that it can be submitted again after correction.
- The same view also serves the frontend Form component: the component's requests carry `X-Requested-With`, and it gets JSON or the form block according to its mode.
- `form_success_response` gives the browser a 303 redirect. `feedback_response`, `form_saved_response`, and `modal_success_response` are JSON only; do not use them on such pages. To show a notice on the next page, use [Cookie page messages](messages.md#cookie-page-messages).

## ModelForm save boundaries

ExampleProjectForm inherits TailwindModelForm. Its Meta excerpt follows; the two cleaners above also belong to this class:

```python
    class Meta(TailwindModelForm.Meta):
        """Bind only fields exercised by the Table CRUD example."""

        model = ExampleProject
        fields = (
            "team_id",
            "name",
            "slug",
            "description",
            "status",
            "priority",
            "budget",
            "progress",
            "start_date",
            "end_date",
            "is_active",
        )
```

`Meta.fields` must enumerate fields explicitly; `"__all__"` is unsupported. Meta can provide `labels`, `help_texts`, and `model_choices`. Explicit fields take precedence, without a global heuristic for complex types.

Automatic mappings cover strings/Text, integers, booleans, dates/datetimes, ordinary foreign keys, and file-metadata columns. Other types require explicit fields such as DecimalField; unknown types do not silently become strings. String-column lengths set maxlength, but business-required server constraints such as Length still need explicit declarations.

How a field left empty is stored depends on the model column:

- The column allows NULL: `None` is stored. This includes text, which becomes `None` rather than `""`, so a unique column can hold several records without a value. If a select or radio field has an option whose value is `""`, `None` is shown as that option being selected, and so is a new form nobody has filled in yet. A request without the field is not an error either; add `InputRequired()` when a choice has to be made.
- The column does not allow NULL: text is stored as `""` (a column without a default is required), and other types report a required field. When you create a record, a column with a default can be left empty, and the default fills it in.
- To allow an empty input, add `Optional()` to the field. The column's default then also fills in when a record is edited (a fixed value such as `default=0`). That happens after `before_save()`, which therefore still sees `None` and can assign another value; when the default is a function or comes from the database, an edited record needs one from there. To use another value, return it from `clean_<name>()`.

The actual creation endpoint is in [views/tables.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/tables.py). Its `router` comes from `oldman.web`, db_manager from `oldman.db`, and `login_required`/`require_perm` from `oldman.web.auth`. CSRF decorators and `modal_success_response` (`oldman.web.api`) come from the framework. `ExamplePermissions` contains demo-declared permissions:

```python
@router.post("/examples/tables/projects/create", name="example_project_create")
@csrf_protect()
@login_required()
async def example_project_create(request: Request):
    """Create one Project and reload the mounted HTML or JSON Table."""
    await require_perm(request, ExamplePermissions.change_projects)
    async with db_manager.get_session() as session:
        form = ExampleProjectForm.from_request(request, session=session)
        if not await form.validate():
            return json(form.to_api_response().to_dict())
        await form.save(commit=True, session=session)
    return modal_success_response(_("Project created."), table_target="#example-projects-table")
```

GET `example_project_create_modal()` first gets a token through `@add_csrf_token()`, renders database choices in a read Session, and gives the complete Form HTML to an ordinary Modal. `modal_success_response()` runs only after successful transaction exit and returns feedback, close-Modal, and refresh-Table actions. See [the response protocol](responses.md#backend-types) for its payload.

`save()` defaults to commit=False and only prepares the model instance. commit=True adds/flushes with the supplied Session but **does not commit itself**. The outer scope owns the transaction. Saving without successful validation raises ValueError. The demo edit endpoint first queries through `get_object_or_404(session, ExampleProject, project_id, ...)` (`oldman.web.shortcuts`), then passes `instance=project`. The current demo shares data among all signed-in users. Business applications requiring user/tenant isolation must restrict the query too; a request primary key is not a trusted save target.

Maintain model-derived columns (created/updated times, lowercase lookup columns, constructed keys) in `before_save(instance)` rather than overriding `save()`. This hook runs after form values and uploaded filenames enter the instance but before database writes. The framework still handles session, add, and flush.

```python
    async def before_save(self, channel: ChannelsEpg) -> None:
        """Maintain derived fields inherited from the legacy database."""
        if channel.create_date is None:
            channel.create_date = utcnow_naive()
        channel.tvg_id_lookup = channel.tvg_id.lower() if channel.tvg_id else None
```

Upload fields are an exception: save may write new files to Storage even with commit=False. Pass a framework-managed Session to participate in the existing file lifecycle. Do not interpret commit=False as an absolute guarantee of no external side effects.

See [file storage](storage.md#model-declarations-and-forms) for complete wiring of file_column, multiple file fields, replacement/rollback/deletion, and Storage initialization.

## Layout and multiple steps

The demo's `/examples/forms/layouts` uses the complete LayoutExampleForm. It inherits BasicFieldsForm in the same file. Actions, FieldLayout, FormLayout, FormStep, and Row all come from `oldman.web.components.forms`:

```python
class LayoutExampleForm(BasicFieldsForm):
    """The same scalar fields arranged through Oldman's declarative layout."""

    layout = FormLayout(
        Row("name", "email", width="md:col-span-6"),
        Row("age", "budget", "enabled", width="md:col-span-4"),
        FieldLayout("notes"),
        Actions(submit=_("Submit layout")),
    )
```

`FieldLayout(name, width="md:col-span-12", advanced=False)` controls one field; Row gives grouped fields equal widths. `Row(start, end, as_range=True, label=...)` combines start/end fields into one range control. Its `label` describes the whole range, defaulting to the start field's label. Grid layouts show two inputs under one label; inline filters use one prefix with two inputs. `FieldGroup(title, *items, description="")` renders a titled (14/500) `fieldset` with a one-sentence description and an internal field grid. It can mix with ungrouped fields or appear inside FormStep. MultiStepProjectForm inherits ExampleProjectForm above and uses FormLayout/FormStep from the same file for Identity, Planning, and Details steps. A final Actions submits the entire form. There is still one backend validation and one save, not a database submission per step. Server errors must preserve step/field markers. Dynamic templates must mount through Page's component manager.

When ModelForm generates fields from columns, labels/help follow these priorities: explicitly declared fields > `Meta.labels` / `Meta.help_texts` > column `info={"label": ..., "help_text": ...}` > humanized field names. Put model-level defaults on columns and form-specific overrides in Meta.

Filter forms (`TailwindTableFilterForm`) default to `layout_style = "inline"`. Search inputs (`render_kw={"type": "search"}` or field name `q`) fill remaining width; other controls use labels as left prefixes. `advanced=True` fields move into a "More filters" panel on the right, followed by fixed "Reset" and "Filter" controls. Pages with many always-visible fields can set `layout_style` to `"grid"` for labels above controls. Each layout has corresponding templates under `oldman/forms/default/`; override matching project paths to restyle them.

## Extended fields

Import all the following from `oldman.web.components.forms`:

| Field or Widget | Stored value and purpose |
| --- | --- |
| `SlugField` | Ordinary string for URL slug generation/editing, not a tag list |
| `TagsField(delimiter=",")` | Delimited string; browser tag addition/removal for String/Text |
| `SwitchCardWidget` / `SwitchWidget` / `CheckboxWidget` | Three BooleanField presentations: bordered switch card (label/help left, switch right; Tailwind default), inline switch, or checkbox row. All submit ordinary checkbox values. Help comes from field `description`, equivalent to Django help_text |
| `TagsInputWidget` | Adds tags-input DOM to an ordinary text field; use TagsField for normalization |
| `TagsSelectWidget` | Enhances an existing Select for local multiple selection; submits an option list rather than a delimited string |
| `CheckboxGroupField` | List selecting multiple fixed choices, rendered as checkboxes rather than a multi-select listbox. Choices can be grouped (dict of group name → choices), and each group has a subheading. Like other multiple-selection fields, only listed values are accepted. `DataRequired()` requires at least one selection without making every checkbox required. Render through `await form.render()` / `render_field()`; direct field calls still produce a multi-select listbox |
| `JSONListField` | JSON array in Text ↔ a one-dimensional scalar-field list; form-repeater handles additions/removals |
| `InputSpinnerWidget` | Increment/decrement controls for Integer/Decimal fields; still a number input underneath |
| `DateTimePickerWidget` | Adds a picker to existing date/time fields; fields validate actual formats |
| `ColorPickerField` | Hex color; `allow_alpha` controls transparency |
| `EmailField` | `type="email"` input; trims/lowercases submissions before format and 254-character validation, preserving one database representation; used by user forms and password reset |
| `RichTextField` | HTML string; an editor does not make HTML trusted; sanitize server-side according to business requirements |
| `UploadField` | An upload object of the server on ordinary Forms, not a local file path. Renders as a drop zone; `prompt` and `hint` override its text (see "Rendering and responses") |
| `FileSize(max_bytes)`, `FileExtension(extensions)` | Upload-size/extension validation; extensions do not prove actual content safety |

Fields needing asynchronous Widgets must render through `await form.render()`, `await form.render_field()`, or asynchronous templates, not synchronous `field()` calls.

The demo's StreamProfileForm field excerpt follows. StringField comes from `oldman.web.components.forms`, and DataRequired and URL come from `oldman.web.components.forms.validators`:

```python
    sources_json = JSONListField(
        StringField(_("Source URL"), validators=[DataRequired(), URL()]),
        min_entries=1,
        max_entries=8,
    )
```

Its model is [ExampleStreamProfile](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/models.py). `sources_json` is a Text column explicitly included in Form.Meta.fields. In [json_list.html](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/templates/pages/examples/forms/json_list.html), creation uses `prefix="create"` with HTML responses; editing uses `prefix="edit"` with JSON responses. Submitted names include `create-sources_json-0` and `edit-sources_json-0`. Do not omit prefixes or rename fields into another backend protocol.

An ordinary Form's cleaned_data contains a list. ModelForm encodes it as JSON text for the corresponding model field and decodes it on reading. StreamProfileForm.clean() also trims URLs, rejects duplicates, and returns replacement cleaned_data. Creation/edit routes in views/forms.py above both use real database transactions.

Only one-dimensional scalars are supported, not nested FieldList/FormField. A number or date item left empty is stored as `null`; add `InputRequired()` to the item field to refuse it. Item errors target exact names; list-size/JSON errors populate the top message. Do not silently truncate excessive input and report success.

### Custom fields

When you subclass a field and add your own parameters, pass the remaining arguments to the parent class unchanged and annotate `**kwargs` as `Unpack[FieldOptions]`. A type checker then checks the keywords at every place the field is declared, so a misspelled argument is a type error while you write the code, instead of a `TypeError` only when the form is instantiated and the field is bound:

```python
from typing import Unpack

from oldman.web.components.forms import FieldOptions, StringField


class PhoneField(StringField):
    def __init__(self, label=None, validators=None, *, region: str = "CN", **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(label, validators, **kwargs)
        self.region = region
```

`FieldOptions` lists the keywords that every field accepts (`default`, `description`, `render_kw`, `widget`, `filters`, `id`, `name`). It exists only for type checkers and does nothing at runtime. When the parent class has parameters of its own (for example, the `choices`, `coerce`, and `validate_choice` of `SelectField`), derive a `class MySelectOptions(FieldOptions, total=False)` from it and add those keys. Do not add the parameters that your subclass names itself. The arguments that the framework passes when a form binds a field (`_form`, `_prefix`, `_translations`, `_meta`) are not in `FieldOptions`, so a declaration that writes them is flagged.

## Database choices and remote selection

For small choice sets, use `ModelChoiceField(model_choice=ModelChoice(...))` with the current database Session. Synchronous choice validation runs after choices are prepared. For large sets, use remote providers instead of loading an entire table on initial page load.

The remote sequence is Form Widget binding signature → browser provider-endpoint request → binding/permission verification → search or initial-value lookup → JSON choices. AjaxSelectField, AjaxSelectMultipleField, and AjaxAutocompleteWidget come from `oldman.web.components.forms`. ModelSelectProvider, DataSelectProvider, SelectChoice, SelectResult, SelectProviderView, and select_registry come from `oldman.web.components.selects`.

The demo's [providers.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/providers.py) defines ExampleLogoProvider, ExampleTagProvider, and ExampleCountryProvider. `@select_registry.register("example_logos")` registers the class; each request creates an instance. ModelSelectProvider supplies `model`, `search_fields`, `label_field`, `value_field`, and other settings. Override `get_queryset(request, context)` for business queries. Candidates are read page by page, so end its `order_by` with the primary key; otherwise candidates with equal names may be repeated or skipped. ExampleLogoProvider selects available Logos ordered by name/id. It does not override `check_auth`; the central endpoint requires only sign-in. `filter_queryset()` further filters by the signature-permitted country_code. ExampleCountryProvider inherits DataSelectProvider and returns a finite country list through `get_choices()`.

Fields specify `provider` and either `endpoint` or `route_name`, with optional `page_size`, `dependent_fields`, `enhance_choices`, and `label_mode`. Register the endpoint with `SelectProviderView.as_view(secret_key=key)` and use the same key for the Form's `select_secret_key`. Derive it from the unified Web security root key instead of placing separate random values in fields, views, and YAML.

### Registering routes and supplying keys

[views/data_inputs.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/data_inputs.py) imports providers during App view loading. Defining classes without executing registration is insufficient. Its import/initialization excerpt follows:

```python
from apps.examples import providers as _providers  # noqa: F401 - import registers providers.
```

```python
SELECT_BINDING_SECRET = configured_web_security_key(WebSecurityPurpose.SELECT_BINDING)
router.add_route(
    SelectProviderView.as_view(secret_key=SELECT_BINDING_SECRET),
    "/examples/select/<provider_name:str>",
    name="example_select_provider",
)
```

SelectProviderView requires only sign-in by default. Put endpoint-wide rules (staff/permissions) in its `check_permission()` and provider-specific rules in provider `check_auth(request, context)`; see [permission layers in data components](permissions.md#permission-layers-in-data-components). `router` comes from `oldman.web`; WebSecurityPurpose and configured_web_security_key come from `oldman.web.security`. This initialization runs during view loading after service configuration is ready, not in an uninitialized bare Python process.

### Declaring fields and loading initial values

LogoSelectForm's field excerpt from the same forms.py:

```python
    country_code = SelectField(_("Country"), choices=LOGO_COUNTRY_CHOICES, validators=[Optional()])
    logo_id = AjaxSelectField(
        _("Logo"),
        provider="example_logos",
        route_name="example_select_provider",
        page_size=8,
        dependent_fields=("country_code",),
        enhance_choices=True,
        label_mode="html",
        validators=[DataRequired()],
    )
```

Meta.model is ExampleStreamProfile, and Meta.fields contains only `logo_id`. country_code is a query condition, not a saved model field. Fields generate their provider endpoint through the registered route_name.

`dependent_fields` holds the names of fields in the same form. Both the signature and the `depends[name]` sent to the provider use these names. The browser reads the value from the field's actual input name, which the framework supplies at render time (`data-om-select-dependent-inputs`), so the value is also read when the form has a prefix (`edit-country_code`) or the field is in a child form (`location-country_code`). A name that is not a field of the form is looked up as written among the inputs of the same `<form>` on the page.

`render_remote_form_page()` loads profile and its current logo from the database, then calls this complete helper, also in views/data_inputs.py:

```python
def _select_form(request: Request, profile: ExampleStreamProfile | None, logo: ExampleLogo | None) -> LogoSelectForm | None:
    """Build the real edit Select form when fixture data exists."""
    if profile is None:
        return None
    return LogoSelectForm(
        request=request,
        instance=profile,
        initial_logo=logo,
        select_secret_key=SELECT_BINDING_SECRET,
    )
```

LogoSelectForm's own `__init__()` sets the initial_logo country and selected value. Use the fields' built-in initial-selection methods rather than handwritten choices and data:

```python
        self.country_code.data = initial_logo.country_code
        self.logo_id.initial_choice(initial_logo.id, f"{initial_logo.name} · {initial_logo.country_code}")
```

`AjaxSelectField.initial_choice(value, label)` inserts/selects one option. `AjaxSelectMultipleField.initial_choices([(value, label), ...])` displays multiple selections in supplied order. `AjaxAutocompleteField.initial_choice(value, label)` puts the ID in the field value and label in the input. All three skip empty values and forms already processed with submitted data (`raw_data is not None`), so call them unconditionally in `__init__` without checking `is_bound`. The check is whether submission happened, not what was submitted. When a user clears every multiple-selection option, browsers omit the key and `raw_data` is an empty list; restoring old values would discard that clearing. Initial HTML thus includes selections, and remote initial-value queries can continue displaying them. The first search page must not replace selected-value lookup. Without profile, return None and ask the user to prepare fixtures rather than fabricating a saved object.

Remote fields **do not validate submitted values by default**. Without local choices, the field has nothing to compare them with, so any browser-submitted integer is accepted. To validate, declare field `allowed_values`: an `async (request, values) -> iterable of allowed values` callable returning values permitted for this request. Other submissions fail with `Not a valid choice.`.

```python
async def my_logos(request, values):
    async with db_manager.get_read_session() as session:
        rows = await session.execute(
            select(Logo.id).where(Logo.owner_id == request.ctx.session.user_id, Logo.id.in_(values))
        )
        return [str(value) for value in rows.scalars()]

logo_id = AjaxSelectField("Logo", provider="example_logos", route_name="...", allowed_values=my_logos)
```

It deliberately **does not** reuse provider `get_queryset`. Values a user can see and values they can submit are distinct sets. A common form may permit reassignment to any user while showing only the twenty most recent users in the dropdown. Using the display set as the allowed set would break it. Forms declare allowed sets; providers determine display sets, independently.

The resolver is an ordinary asynchronous function, so sources are not limited to databases. Structured data, caches, and remote services use the same hook. Without a declaration it adds no overhead or queries. Multiple-selection fields with `tags=True` intentionally allow nonexistent values and skip validation even when declared.

Clearing an optional remote foreign key (`validators=[Optional()]`) submits an empty string, which `AjaxSelectField` stores as `None`. No extra empty-to-None `coerce` wrapper is needed. Cleared multiple selections may submit an empty string or omit the key entirely; `AjaxSelectMultipleField` stores `[]` in both cases, without separate caller handling.

### Submissions still require object validation

POST `/examples/forms/selects/<profile_id>/edit` is protected by `@csrf_protect()` and framework `@login_required()` and enters `_update_logo()`:

1. Query ExampleStreamProfile in a framework write Session; return 404 if absent.
2. Call LogoSelectForm.from_request with instance, the same Session, and SELECT_BINDING_SECRET.
3. Run `await form.validate()`; failure returns HTTP-200 field errors without saving.
4. After validation, call `save(commit=True, session=session)` and rerender the form with its selected Logo.
5. After successful transaction exit, return FeedbackAction and ReplaceHtmlAction to replace `#example-logo-select-form`.

LogoSelectForm's complete field-validation/query method follows, retaining failure paths:

```python
    async def clean_logo_id(self) -> int:
        """Reject forged, unavailable or country-mismatched submitted IDs."""
        logo_id = int(str(self.logo_id.data))
        logo = await self._submitted_logo(logo_id)
        if logo is None or not logo.is_available:
            raise ValidationError(_("Select an available logo."))
        country_code = str(self.country_code.data or "")
        if country_code and logo.country_code != country_code:
            raise ValidationError(_("The selected logo does not belong to this country."))
        return logo_id

    async def _submitted_logo(self, logo_id: int) -> ExampleLogo | None:
        """Read the submitted Logo in the active write transaction."""
        if self.session is None:
            raise RuntimeError("LogoSelectForm validation requires a database session")
        return await self.session.get(ExampleLogo, logo_id)
```

This AjaxSelectField first applies default integer coerce. Failed conversion prevents the cleaner from running. LogoAutocompleteForm uses StringField plus AjaxAutocompleteWidget, so its own cleaner explicitly catches integer-conversion failure. Do not copy the former cleaner to arbitrary string controls while omitting this boundary.

### Image/text choices, pagination, and multiple selection

Successful provider JSON has top-level `results` and `more`, not form actions. Each choice has id/text and optional html/data. Searches read q/page, and `more` controls further loading. Initial values use separate value/values lookups. The server limits providers, field bindings, page sizes, and permitted dependent fields.

ExampleLogoProvider.get_option() returns plain-text labels and trusted Markup through SelectChoice. Images use local fixture SVG paths; names and other variables are escaped first. Fields require `label_mode="html"`; Select also requires `enhance_choices=True`. Ordinary html strings are escaped rather than executed directly. Autocomplete uses the corresponding AjaxAutocompleteWidget with the same provider protocol.

LogoMultipleSelectForm demonstrates multiple initial selections, image/text search, and further loading on the same page. It does not claim to save multiple Logos to one logo_id foreign key and introduces no new many-to-many persistence API.

Remote choices are absent from initial HTML choices, so fields disable local-choice validation. **Saving must still verify that submitted IDs exist and are selectable by the current user**. Signatures prove Widget binding rather than object permissions. A filtered search list does not justify trusting a hand-crafted POST.

<!-- source: zh/developers/forms.md @ 73a64805 -->
