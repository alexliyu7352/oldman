# 表单、字段与远程选项

后端负责字段、校验和 HTML；浏览器负责提交与增强，不根据后端字段 schema 自动创建整张表单。普通页面与 Modal 内使用同一个 Form。完整 CRUD 接线见[Demo 的项目表格与 Modal](../users/tutorial-dashboard.md)。

Agent 写代码前先读[Dashboard CRUD 指南](https://github.com/alexliyu7352/oldman/blob/main/docs/public/en/agents/dashboard-crud.md)（`docs/public/en/agents/dashboard-crud.md`），它按任务给出该用的接口、接线步骤和完成标准。

本章业务代码摘自 EPG Demo 的 [apps/examples/forms.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/forms.py)，不另建示例 App。按[入门步骤](../users/getting-started.md)加载 fixture 并登录后，可在以下页面对照：

| 页面 | 对应类与实际效果 |
| --- | --- |
| `/examples/forms/basics` | BasicFieldsForm；同一声明演示 HTML/JSON 响应，只校验，不写库 |
| `/examples/forms/validation` | ValidationExampleForm；字段与跨字段错误，当前只有 JSON 表单 |
| `/examples/tables/html`、`/examples/tables/json` | Modal 中的 ExampleProjectForm；增改真实项目记录 |
| `/examples/forms/multi-step` | MultiStepProjectForm；一个多步骤 Form，最终创建一个项目 |
| `/examples/forms/json-list` | StreamProfileForm；不定数量 URL 与 Text 列之间的编码、解码及保存 |
| `/examples/forms/selects`、`/examples/forms/autocomplete` | LogoSelectForm、LogoAutocompleteForm；远程图文候选，保存所选 Logo 外键 |

类内字段、Meta 和方法节选不能单独执行；文件中的导入、模型、常量和配套路由仍需要保留。其他字段页面见[完整 Demo 索引](../users/demo-examples.md)。

## 选择基类

公开基类均在 `oldman.web.components.forms`：`Form` / `ModelForm` 是无主题表单，`TailwindForm` / `TailwindModelForm` 是 Dashboard 使用的表单；`TableFilterForm` / `TailwindTableFilterForm` 用于 Table 筛选。Demo 的 BasicFieldsForm、ExampleProjectForm、ExampleProjectFilterForm 分别展示后三种实际用法。

字段、同步 validator 和 HTML widget 来自框架自己的表单核心：字段（`StringField`、`IntegerField`、`SelectField`、`FieldList` 等）和 `ValidationError` 从 `oldman.web.components.forms` 导入，校验器（`DataRequired`、`Length`、`URL` 等）从 `oldman.web.components.forms.validators` 导入，`TextInput`、`Select` 这类 widget 从 `oldman.web.components.forms.widgets` 导入。核心改写自 WTForms 3.2.2（许可证见仓库的 `LICENSES/`），用法和 WTForms 相同，但框架不依赖、也不接受 WTForms 的对象：表单类上放着 `from wtforms import ...` 的字段，或字段的 validators 里有 wtforms 的校验器，都会直接报 TypeError 并写明改从哪里导入。WTForms 自带的 CSRF 没有带过来，`Meta.csrf = True` 同样报错；表单视图的 CSRF 用 `@csrf_protect()`。Oldman 在核心之上提供请求绑定、异步清洗、数据库选择、ModelForm、布局和渲染；不要求用户继承一套重复的字段代理。Tailwind 子类使用共享 `om-*` 样式，适合 Dashboard/Admin；无主题基类用于自己提供 renderer 的应用。

一个表单实例属于一次请求，不能做进程级单例。

## 绑定与清洗

常用构造参数为 `request`、`data`、`files`、`obj`、`session`、`initial`、`prefix`、`csrf_token`、`select_secret_key`。`data` 是提交数据，`initial` 是初值；`data=` 与 `formdata=` 不能同时传。ModelForm 使用 `instance=`，不使用 `obj=`。

- `Form.from_request(request, ...)`：POST/PUT/PATCH 绑定 `request.form` 和 `request.files`；GET 为未绑定。
- 上传文件只交给文件字段（`FileField`、`MultipleFileField`、`UploadField`），普通值只交给其他字段。一个分段算不算文件由客户端决定（带 `filename=` 就进 `request.files`），所以同名的另一种提交会被忽略：文本字段不会拿到 `File`，上传字段也不会拿到字符串；文件字段换成文本输入框也读不到文本，要收文本就用 `StringField`。浏览器里没选文件的上传框会提交一个 `filename=""`、内容为空的分段，它不算上传：字段得到 `None`（`MultipleFileField` 得到空列表），ModelForm 编辑时保留原文件。
- 留空的输入框，浏览器直接提交和脚本提交是同一个结果：数字、日期、时间字段得到 `None`，文本字段得到 `""`；必填由 `InputRequired` 检查。没有送来的字段不算留空，保留原来的值。直接读 `request.form` 时，留空的输入框是 `""`。项目如果设了服务器的 `FORM_KEEP_BLANK_VALUES = False`，浏览器直接提交时留空的输入框就等于没有送来，编辑时会保留旧值。
- `Form.from_query(request, ...)`：绑定查询参数，即使参数为空也是已绑定，适合筛选。
- `await form.validate()` / `await form.is_valid()`：执行同一校验生命周期。
- 未绑定校验返回 False，不生成错误，也不运行异步 choices 查询。
- `form.data` 是保存的输入映射；有效值读 `form.cleaned_data`，不要把全部用户输入直接写到模型。

例如 ExampleProjectForm 的以下两个完整方法分别处理唯一 slug 与日期范围。它们仍位于原类内部；`select` 来自 SQLAlchemy，`ValidationError` 来自 `oldman.web.components.forms`，`_` 是 `oldman.i18n.gettext_lazy`，ExampleProject 是 Demo 模型：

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

这里的查询用于友好提示，不替代模型上的唯一约束。并发提交仍可能在数据库写入时失败；不能把数据库异常一律变成“字段无效”。

顺序是准备异步字段 → 字段同步校验 → 无字段错误的 `clean_<name>()` → 整个 `clean()`。字段 cleaner 必须是异步方法，返回最终值；返回 None 就是最终值为 None。仅校验时也应返回原值，框架无法判断你是不是忘了 return。

即使部分字段失败，表单 `clean()` 仍会执行。它看到的 `cleaned_data` 只包含已通过字段校验的值；返回 None 保留原数据，返回 dict 则把其中的键**合并**进去，同名键以返回值为准。所以 `return {"extra": 1}` 是补一个键，不会丢掉别的字段。`cleaned_data` 属性返回副本，不能通过原地改这个副本指望修改内部状态。

隐藏字段的值**会**进入 `cleaned_data`，和其他字段一样——`HiddenField("record_id")` 声明出来就是为了读回来。渲染器按类型跳过它只是因为隐藏字段由 `hidden_fields()` 统一输出，那是渲染的事，不是数据的事。

`ValidationError` 是正常校验失败：字段 cleaner 的异常写字段错误，表单 `clean()` 的异常写唯一 `error_message`。也可用 `add_error(field_name, message)` 添加真实字段错误，最终该字段从 cleaned_data 排除；Demo 的 StreamProfileForm.clean_name 使用这一方式。无效字段名和 `__all__` 会报错；TypeError、数据库异常等程序错误继续抛出，不掩盖为校验错误。

Python `form.errors` 保留完整错误列表；HTML 和 `to_api_response()` 每个错误键只显示/输出第一条（嵌套表单和列表的子字段、条目各有自己的键，见下文）。跨字段错误优先挂到对应字段，无法归属时使用 `clean()` 的 ValidationError。没有独立 non-field errors 列表。

嵌套表单和列表跟着外层表单一起校验：`FormField(子表单类)` 里的必填字段为空，外层表单同样不通过；`FieldList(...)` 的每个条目（包括 `FieldList(FormField(...))` 里的每个子表单）都会校验。它们的错误在 `form.errors` 里按 HTML 输入名称列出（如 `address-city`、`stops-1-city`），`to_api_response()` 用的也是这个名称；列表自身校验器的错误仍在列表字段名下。`FormField` 字段的 `clean_<name>()` 抛出的 `ValidationError`、对它调用 `add_error()` 添加的消息，和子表单 `clean()` 的错误一起列在这个字段名下（如 `address`）；子表单没通过时，外层不运行它的 `clean_<name>()`，它也不在 `cleaned_data` 里。`cleaned_data` 里，`FormField` 的值是子表单的 `cleaned_data`（一个 dict），`FieldList` 的值是各条目值的列表。`populate_obj()` 只写 `cleaned_data`：`FormField`，以及条目是 `FormField` 的 `FieldList`，把值写进对象上已有的子对象而不是替换它；其他字段直接赋值。找不到可写的子对象时 `populate_obj()` 抛 `TypeError`，不会把一个 dict 赋给模型属性：新建记录、或者列表比对象上已有的多出条目时，给 `FormField(子表单类, default=子对象类)`（`default` 也可以是工厂函数，字段没有对象数据时调用）；编辑一条子对象为 None 的记录时，None 就是字段的对象数据，`default` 不生效，要先把子对象建好再调用 `populate_obj()`。用 `append_entry()` 加出来、没有输入的嵌套表单是未绑定的，会让外层校验不通过（没有错误消息）。子表单（包括列表条目里的子表单、多层嵌套）在外层表单构造时用它的 `request`、`session` 和 `select_secret_key` 创建（所以这三者要在构造外层表单时传入，构造之后再设置的，子表单拿不到），所以子表单里的 `ModelChoiceField` 能查库，远程字段的 `allowed_values` 收到的是当前请求。表单校验和渲染前准备选项时也会进入列表条目和子表单：`FieldList(ModelChoiceField(...))` 的每一条、子表单里的 `ModelChoiceField` 都有选项；表单里任何位置（包括子表单和列表）有文件字段时，整张表单按 multipart 提交。

## 渲染与响应

`await form.render(...)` 返回完整 `<form>` 的 Markup，主要参数：

| 参数 | 默认及用途 |
| --- | --- |
| `action`, `method` | `""`, `"post"`；为空 action 使用当前地址 |
| `form_mode` | `"html"`；也可 `"json"`，指响应格式 |
| `target`, `swap` | 默认不指定；HTML 替换位置与 inner/outer |
| `submit_label`, `cancel_url`, `cancel_label` | 提交及取消按钮 |
| `component_name` | `"form"`；None 不声明前端 Form，适合原生浏览器提交 |
| `validate` | False；True 启用前端校验增强，后端仍必须校验 |
| `warn_unsaved` | False；True 时有没保存的内容就离开页面，浏览器会先问一声 |
| `feedback_target`, `form_class`, `extra_buttons` | 明确反馈目标、容器类和附加按钮 HTML |

`FormField` 渲染为一个 fieldset：图例是字段标签，子表单的字段按子表单自己的 `layout`（或 `field_layout`）排列——`FieldGroup`、`Row`、宽度与顶层表单一样生效，layout 里没列出的字段不渲染，子表单的隐藏字段一并输出——各带自己的错误框；子表单不能用 `FormStep`，渲染时报错（多步骤只用于整张表单）；关于整个子表单的消息（子表单 `clean()`、外层 `clean_<name>()`、`add_error()`）显示在图例下方、子字段之前。`FieldList` 同样是一个 fieldset，逐条渲染现有条目，条目是 `FormField` 时每条又是一个子表单的 fieldset；它不带增删按钮，需要在浏览器里增删的标量列表用 `JSONListField`。错误框的 `data-om-error-for` 是 HTML 输入名（如 `address-city`、`stops-1`），与 `to_api_response()` 的键一致，JSON 模式下前端按它把消息放回原处。外观由字段渲染器的 `container_class`、`container_title_class`、`list_entry_class` 和模板 `container_field.html` 决定，字段的 `render_kw` 放在 fieldset 上。给 `FormField`/`FieldList` 指定了 widget（`widget=...`，或子类自己的 `widget`）时，按这个 widget 渲染，和普通字段一样带标签、帮助和关于它整体的错误框，子字段的错误由 widget 自己决定怎么显示。嵌套表单里 `SlugField` 的 `source_field` 指同一子表单里的字段。

文件字段（`UploadField`、`MultipleFileField`，以及保留文件输入框的 `FileField`）渲染成 oldman-web upload 组件的拖放区。拖放区是文件输入框的 `<label>`：点它由浏览器打开文件选择框；组件负责拖放、预览和移除。Tailwind 渲染器（`TailwindForm`、`TailwindModelForm`）给输入框加 `om-upload-input`：它只在视觉上隐藏，键盘可以聚焦，键盘聚焦时拖放区高亮，校验失败时拖放区边框变红。无主题的 `FieldRenderer` 不给输入框样式类，输入框照常显示在拖放区下面。

- 限制来自字段的验证器：`FileExtension` 给出 `accept`（`render_kw` 里自己写了 `accept` 时以它为准）和提示里的类型，`FileSize` 给出前端的大小提示（超过的文件在预览里标错误，并且不放进输入框，服务端照样校验）。只接受图片扩展名的字段，预览显示缩略图，其他显示文件图标。
- `UploadField(prompt=..., hint=...)` 覆盖拖放区的引导语和下面那行限制说明；不给 `hint` 时由验证器生成，如 `PDF, TXT up to 1 MiB`；`hint=""` 不显示这一行。
- 编辑记录时，拖放区上方显示已存的文件名。文件所在的 storage 是 `web.media.storage`（媒体路由发布的那个）时，名字是链接，图片再加缩略图；其他 storage 可能是私有的，只显示名字，下载由项目自己的视图负责。链接由 `oldman.storage.media_url_for(storage, name)` 生成。
- 模型可为空的文件列、字段不是必填（没有 `DataRequired` / `InputRequired`）、而且已有文件时，名字旁边有「清除」勾选框（名字是字段名加 `-clear`，和 Django 一样）。勾上且没有上传新文件，`save()` 把这一列设成 None，旧文件按[文件生命周期](storage.md#模型文件的替换与删除)在提交后删除；勾上又上传了新文件时校验失败。不可为空的列和必填的字段没有勾选框，提交里带了 `-clear` 也忽略：和 Django 一样，能不能清空由表单字段决定，列可为空只是前提。普通 Form 的 `UploadField` 不可清除；`clear_requested` 表示勾选框在可清除的字段上被勾上。
- 给文件字段指定了别的 widget 时，按那个 widget 渲染。

页面自己的文件输入框（例如只在浏览器里预览、不提交的上传）用同一个宏，`input_html` 是带 `id` 和 `data-om-upload-input` 的 `<input type="file">`，不给 `name` 就不会被提交：

```jinja
{% from "oldman/forms/default/upload_dropzone.html" import upload_dropzone %}
{% set logo_input %}<input type="file" id="logo-preview" accept="image/*" class="om-upload-input" data-om-upload-input>{% endset %}
{{ upload_dropzone(logo_input, "logo-preview", _("Drop a logo here or click to choose."), hint=_("PNG or SVG up to 1 MB."), image=true, max_size=1048576, remove_label=_("Remove")) }}
```

`render_field(field_or_name)` 渲染字段的 label、控件、帮助和错误；`render_actions()` 渲染操作区。自定义整张表单模板时保留字段真实 name、错误定位、顶部 message 和 CSRF 字段。多实例表单用不同 prefix，避免 id/name 冲突。

生成的 `<form>` 带 `novalidate`，前端组件按 `validate=True` 用浏览器约束 API 展示字段错误。字段插件和客户端验证不是保存安全边界；绕过浏览器发送无效输入仍必须失败。

`warn_unsaved=True`（自己写 `<form>` 时是属性 `data-om-form-warn-unsaved`）适合内容多、填起来费时的表单：使用者改过内容又没保存时，关闭或刷新页面、点取消按钮或会换掉这张表单的链接（包括 dashboard 侧栏），浏览器会先问要不要离开。文字由浏览器决定，不能自定义。改了又改回原样不会问；保存成功后也不会问，直到内容再次改变。`form_mode="json"` 时，等待保存期间又改的内容还没有保存，照样会问；html 模式的响应会重新渲染表单，期间改的内容会被盖掉。点取消按钮后选择离开，到的是 `cancel_url` 本身，列表原来的筛选和页码不保留。以下情况不会问：在 dashboard 里按浏览器的返回键或前进键、脚本调用 `Turbo.visit()`、提交同一区域里的另一张表单、关闭装着表单的弹窗（内容还留在弹窗里，之后离开页面时才会问）。询问由 Form 组件负责，`component_name=None` 时没有作用。

Demo 的 [views/forms.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/forms.py) 在 `_form_card()` 中传递 mode，[page.html](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/templates/pages/examples/forms/page.html) 调用 `form.render()`，POST 再使用相同 prefix 绑定。两张表单的 `html` / `json` prefix 不能在提交时丢掉，否则字段名对不上。

该文件的错误响应函数原样如下。由 Form 发出的 Accept 决定实际响应：JSON 客户端得到 `form.to_api_response()`（HTTP 200，校验失败是业务结果），片段客户端得到重新渲染的 Form（422）；`mode` 用于重新渲染出的 Form 配置，不能只看 URL 就假定后端已经返回某种格式：

```python
async def _form_error_response(request: Request, form: Any, *, action: str, mode: str):
    """Return the response contract selected by the mounted Form component."""
    return await form_invalid_response(
        request,
        form,
        fragment=lambda: form.render(action=action, form_mode=mode, submit_label=_("Submit example")),
    )
```

`form_invalid_response` 来自 `oldman.web.api`（同包还有 `accepts_json_form_response`、`form_success_response` 等，见[响应协议](responses.md#后端类型)）；Request、Any 和翻译函数在该文件导入。整页表单再传 `page=` 回调，见下文[网站：浏览器直接提交的表单](#网站浏览器直接提交的表单)。HTML 成功路径由 `_form_success_response()` 返回成功片段；JSON 成功路径返回 DefaultApiFormResponse 和 actions。普通字段示例不保存记录；`multi-step` 分支才在事务内调用 ModelForm.save。两条路径及前端事件顺序见[响应协议](responses.md)。

## 网站：浏览器直接提交的表单

没有加载框架前端的网站页面，表单由浏览器自己提交，收到什么就用什么换掉整个画面。所以校验失败时要回整页，成功时要跳转：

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

`contact.html` 是网站自己的整页模板，在要放表单的地方写 `{{ form.render(action="/contact") }}`。服务的 `init()` 里要创建 `StatelessCSRFManager`，见 [CSRF](web.md#csrf)。

- 校验失败得到状态为 422 的整页，错误和填过的内容都在表单里。不给 `page` 时只有 `<form>` 那一块，浏览器会显示成没有导航和页脚的一页。
- POST 也要加 `@add_csrf_token()`：重新渲染的表单要有令牌，改正后才能再提交。
- 同一个视图也能给前端 Form 组件用：组件的请求带 `X-Requested-With`，按它的模式得到 JSON 或表单那一块。
- `form_success_response` 给浏览器 303 跳转。`feedback_response`、`form_saved_response`、`modal_success_response` 只有 JSON，不要用在这种页面；要在下一页显示提示，用 [Cookie 页面消息](messages.md#cookie-页面消息)。

## ModelForm 的保存边界

ExampleProjectForm 继承 TailwindModelForm，类内 Meta 节选如下；上文的两个 cleaner 也属于这个类：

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

`Meta.fields` 必须显式列举，不支持 `"__all__"`。可在 Meta 中提供 `labels`、`help_texts`、`model_choices`。显式字段优先，不增加复杂类型的全局猜测器。

自动映射包括字符串/Text、整数、布尔、日期/日期时间、普通外键和带文件元数据的列。其他类型需要显式字段，例如 DecimalField；不是偷偷把所有未知类型当字符串。字符串列的长度会进入 maxlength，但业务需要的服务端 Length 等约束仍应显式声明。

留空的字段怎么存，看模型列：

- 列可以为空：存 `None`。文本也是 `None`，不是 `""`，所以唯一列可以有多笔留空的数据。下拉或单选字段有一个值为 `""` 的选项时，`None` 就显示为选了它，还没有填的新表单也一样；请求里没有这一栏也不算错，一定要选的加 `InputRequired()`。
- 列不可为空：文本存 `""`（没有默认值的列必填）；其他类型报“必填”。新建时，有默认值的列可以留空，由默认值补上。
- 允许留空：给字段加上 `Optional()`，编辑时也由列的默认值补上（`default=0` 这样的固定值）。补在 `before_save()` 之后，所以那里拿到的仍是 `None`，可以赋别的值；默认值是函数或由数据库产生的，编辑时要在那里赋值。要用别的值，也可以在 `clean_<name>()` 里返回它。

实际创建入口在 [views/tables.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/tables.py)。该模块的 `router` 来自 `oldman.web`，db_manager 来自 `oldman.db`，`login_required`、`require_perm` 来自 `oldman.web.auth`，CSRF 装饰器和 `modal_success_response`（`oldman.web.api`）来自框架，`ExamplePermissions` 是 Demo 声明的权限：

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

GET `example_project_create_modal()` 先用 `@add_csrf_token()` 取得 token，在只读 Session 内渲染数据库选项，最后把完整 Form HTML 交给普通 Modal。`modal_success_response()` 在事务成功退出后才被调用，返回反馈、关闭 Modal、刷新 Table 的动作；它的载荷见[响应协议](responses.md#后端类型)。

`save()` 默认 commit=False，只准备模型实例；commit=True 使用提供的 Session 做 add/flush，**不自行 commit**。事务由外层管理。没通过校验就 save 会抛 ValueError。Demo 编辑入口先以 `get_object_or_404(session, ExampleProject, project_id, ...)`（`oldman.web.shortcuts`）查询项目，再传 `instance=project`。当前 Demo 是所有登录用户共用的数据；需要用户/租户隔离的业务还须在查询中限定范围，不能把 request 中的主键当可信的保存对象。

模型自己的派生列（创建/更新时间、小写查找列、拼出来的 key）写在 `before_save(instance)` 里，不要重写 `save()`：这个钩子在表单值和上传文件名都装进实例之后、写库之前调用，session、add、flush 仍由框架处理。

```python
    async def before_save(self, channel: ChannelsEpg) -> None:
        """维护旧库遗留的派生字段。"""
        if channel.create_date is None:
            channel.create_date = utcnow_naive()
        channel.tvg_id_lookup = channel.tvg_id.lower() if channel.tvg_id else None
```

上传字段是例外：即使 commit=False，save 也可能把新文件写入 Storage。传入框架管理的 Session 才能关联已有文件生命周期处理；不要把 commit=False 理解为绝对没有外部副作用。

file_column、多个文件字段、替换/回滚/删除及 Storage 初始化的完整接线见[文件存储](storage.md#模型声明与-form)。

## 布局与多步骤

Demo `/examples/forms/layouts` 使用完整的 LayoutExampleForm。这里继承的是同文件中的 BasicFieldsForm；Actions、FieldLayout、FormLayout、FormStep、Row 均从 `oldman.web.components.forms` 导入：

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

`FieldLayout(name, width="md:col-span-12", advanced=False)` 控制单字段；Row 给同组字段同宽。`Row(start, end, as_range=True, label=...)` 把起止两个字段合成一个范围控件（`label` 是范围整体的标签，默认取起点字段的标签）（栅格里是一个标签下的两个输入，inline 筛选条里是一个前缀加两个输入）。`FieldGroup(title, *items, description="")` 把一组字段渲染成带标题（14/500）和一句说明的 `fieldset`，字段在其内部再排一张栅格；它可以和散字段混排，也可以放进 FormStep 里。MultiStepProjectForm 继承上面的 ExampleProjectForm，使用同文件内的 FormLayout/FormStep 分成 Identity、Planning、Details 三步，最后一个 Actions 提交整张表单。最终仍是一次后端校验和一次保存；不是每步提交数据库。服务端错误返回时仍需保留步骤与字段标记。动态模板必须经过 Page 的组件管理器挂载。

ModelForm 从列生成字段时，标签与帮助文字按三层取值：显式声明的字段 > `Meta.labels` / `Meta.help_texts` > 列的 `info={"label": ..., "help_text": ...}` > 字段名转写。模型级默认写在列上，表单需要改口时在 Meta 里覆盖。

筛选表单（`TailwindTableFilterForm`）默认 `layout_style = "inline"`：搜索框（`render_kw={"type": "search"}` 或字段名 `q`）占满剩余宽度，其余控件把标签作为左侧前缀段，`advanced=True` 的字段收进右端的"更多筛选"面板，右端固定是"重置"和"筛选"。字段特别多、都要一直可见的页面把 `layout_style` 改成 `"grid"`，就是标签在上的栅格。两种布局各自对应 `oldman/forms/default/` 下的模板，项目按同路径覆盖即可换样式。

## 扩展字段清单

以下类都从 `oldman.web.components.forms` 导入：

| 字段或 Widget | 保存值与用途 |
| --- | --- |
| `SlugField` | 普通字符串；生成/编辑 URL slug，不是标签列表 |
| `TagsField(delimiter=",")` | 分隔符字符串；前端可增删标签，适合 String/Text |
| `SwitchCardWidget` / `SwitchWidget` / `CheckboxWidget` | BooleanField 的三种呈现：带边框的开关卡片（标签与帮助文字在左、开关在右，Tailwind 渲染器的默认）、行内开关、复选框行。都仍提交普通 checkbox 值；帮助文字来自字段的 `description`，也就是 Django 的 help_text |
| `TagsInputWidget` | 为普通文本字段增加 tags-input DOM；需要规范化时使用 TagsField |
| `TagsSelectWidget` | 用现有 Select 增强本地多选；提交选项列表，不变成分隔符字符串 |
| `CheckboxGroupField` | 列表；从固定 choices 里选多个，渲染成一组复选框而不是多选列表框。choices 可以分组（dict：组名 → choices），每组上方一个小标题。和其他多选一样只接受列出的值；加 `DataRequired()` 表示至少勾一个，不会让每个复选框都变成必填。要经过 `await form.render()` / `render_field()` 渲染，直接调用字段得到的仍是多选列表框 |
| `JSONListField` | Text 中的 JSON 数组 ↔ 一维标量字段列表；新增/删除由 form-repeater 处理 |
| `InputSpinnerWidget` | Integer/Decimal 等字段的加减控件；底层仍是 number input |
| `DateTimePickerWidget` | 配合原有日期/时间字段增加选择器，字段负责实际格式验证 |
| `ColorPickerField` | 十六进制颜色；`allow_alpha` 控制透明度 |
| `EmailField` | `type="email"` 输入；提交值去空白并转小写后再校验格式和 254 长度，写库前只保留一种写法，用户表单和找回密码都用它 |
| `RichTextField` | HTML 字符串；渲染编辑器不等于可信 HTML，应在服务端按业务要求清理 |
| `UploadField` | 普通 Form 中是服务器的上传文件对象；不是一个本地文件路径。渲染为拖放区，`prompt` / `hint` 覆盖文案，见「渲染与响应」 |
| `FileSize(max_bytes)`、`FileExtension(extensions)` | 上传大小与扩展名验证；扩展名不证明真实文件内容安全 |

需要异步 Widget 的字段必须通过 `await form.render()` / `await form.render_field()` 或异步模板渲染，不直接同步调用 `field()`。

Demo 的 StreamProfileForm 字段节选如下。StringField 来自 `oldman.web.components.forms`，DataRequired、URL 来自 `oldman.web.components.forms.validators`：

```python
    sources_json = JSONListField(
        StringField(_("Source URL"), validators=[DataRequired(), URL()]),
        min_entries=1,
        max_entries=8,
    )
```

对应模型是 [ExampleStreamProfile](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/models.py)，`sources_json` 是 Text 列，并在 Form.Meta.fields 中明确列出。模板 [json_list.html](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/templates/pages/examples/forms/json_list.html) 的新建表单用 `prefix="create"` 和 HTML 响应，编辑表单用 `prefix="edit"` 和 JSON 响应。提交名称为 `create-sources_json-0`、`edit-sources_json-0` 等；不能忽略 prefix 或把字段改名为另一套后端协议。

普通 Form 的 cleaned_data 是 list；ModelForm 把对应模型字段编码为 JSON 文本，读取时解码。StreamProfileForm.clean() 还会去除 URL 首尾空白、拒绝重复 URL，并返回替换后的 cleaned_data。创建、编辑路由都在上面的 views/forms.py，均执行真实数据库事务。

只支持一维标量，不接受嵌套 FieldList/FormField。数字和日期的条目留空会存成 `null`，不允许时给条目字段加上 `InputRequired()`。条目错误定位到具体名称，列表数量/JSON 错误写顶部 message；不能把超量输入静默截断当成功。

### 自定义字段

继承一个字段、加上自己的参数时，其余参数原样交给父类，并把 `**kwargs` 标注为 `Unpack[FieldOptions]`。这样类型检查器会核对这个字段每一处声明的关键字，拼错的参数在写代码时就是类型错误，而不是等到表单实例化、绑定字段时才 `TypeError`：

```python
from typing import Unpack

from oldman.web.components.forms import FieldOptions, StringField


class PhoneField(StringField):
    def __init__(self, label=None, validators=None, *, region: str = "CN", **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(label, validators, **kwargs)
        self.region = region
```

`FieldOptions` 列出所有字段都接受的关键字（`default`、`description`、`render_kw`、`widget`、`filters`、`id`、`name`），只给类型检查器看，运行时不做任何事。父类还有自己的参数时（例如 `SelectField` 的 `choices`、`coerce`、`validate_choice`），从它派生一个 `class MySelectOptions(FieldOptions, total=False)` 把这些键加上；子类自己具名的参数不能再写进去。表单绑定字段时框架自己传的参数（`_form`、`_prefix`、`_translations`、`_meta`）不在 `FieldOptions` 里，声明里写它们会被标出来。

## 数据库选项和远程选择

少量候选可用 `ModelChoiceField(model_choice=ModelChoice(...))`，传入当前数据库 Session；准备 choices 后做同步选项校验。大量候选用远程 provider，不在页面初次加载时拉整张表。

远程链路是：Form Widget 签名绑定 → 浏览器请求 provider endpoint → 验证绑定和权限 → 搜索或初值回显 → JSON 候选。AjaxSelectField、AjaxSelectMultipleField、AjaxAutocompleteWidget 来自 `oldman.web.components.forms`；ModelSelectProvider、DataSelectProvider、SelectChoice、SelectResult、SelectProviderView、select_registry 来自 `oldman.web.components.selects`。

Demo 的 [providers.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/providers.py) 定义 ExampleLogoProvider、ExampleTagProvider 和 ExampleCountryProvider。`@select_registry.register("example_logos")` 注册类，provider 每次请求创建实例。ModelSelectProvider 提供 `model`、`search_fields`、`label_field`、`value_field` 等配置；业务查询覆盖 `get_queryset(request, context)`；候选是分页读取的，`order_by` 的最后要写主键，否则同名的候选可能重复或漏掉。ExampleLogoProvider 的查询只选可用 Logo，并按 name、id 排序；它没有重写 `check_auth`，中心接口只要求已登录。`filter_queryset()` 再按签名允许的 country_code 过滤。ExampleCountryProvider 则继承 DataSelectProvider，用 `get_choices()` 返回有限的国家列表。

字段提供 `provider` 及 `endpoint` 或 `route_name`，可设 `page_size`、`dependent_fields`、`enhance_choices`、`label_mode`。endpoint 使用 `SelectProviderView.as_view(secret_key=key)` 注册，并让 Form 的 `select_secret_key` 使用同一个密钥。密钥应从统一 Web security 根密钥派生，不在字段、views 和 YAML 各放一份新随机值。

### 注册路由与提供密钥

[views/data_inputs.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/data_inputs.py) 在 App 视图加载期间导入 providers，不能只定义类却不让注册代码执行。以下是该模块的导入和初始化节选：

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

SelectProviderView 默认只要求登录，整个接口的规则（staff、权限）写在它的 `check_permission()`，单个 provider 的规则写在 provider 的 `check_auth(request, context)`（见[数据组件的权限分层](permissions.md#数据组件的权限分层)）；`router` 来自 `oldman.web`，WebSecurityPurpose 和 configured_web_security_key 来自 `oldman.web.security`。这段初始化发生在服务配置已准备好的视图加载阶段，不在未初始化的裸 Python 进程中执行。

### 声明字段和加载初值

同一个 forms.py 中，LogoSelectForm 的字段节选：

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

Meta.model 为 ExampleStreamProfile，Meta.fields 仅包含 `logo_id`；country_code 是查询条件，不保存成该模型的字段。字段通过刚注册的 route_name 生成 provider endpoint。

`dependent_fields` 写的是同一表单里字段的名字。签名和发给 provider 的 `depends[名字]` 都用这个名字；浏览器按字段实际的输入名读值，渲染时由框架给出（`data-om-select-dependent-inputs`），所以表单带 prefix（`edit-country_code`）或字段在子表单里（`location-country_code`）时也能读到。不是该表单字段的名字，按原样在页面的同一个 `<form>` 里找输入框。

`render_remote_form_page()` 从数据库取得 profile 和当前 logo，再调用以下完整辅助函数（仍在 views/data_inputs.py）：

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

LogoSelectForm 自己的 `__init__()` 把 initial_logo 的国家和已选值写入字段。已选值用字段自带的回显入口，不要手写 choices 和 data：

```python
        self.country_code.data = initial_logo.country_code
        self.logo_id.initial_choice(initial_logo.id, f"{initial_logo.name} · {initial_logo.country_code}")
```

`AjaxSelectField.initial_choice(value, label)` 放入唯一一条 option 并选中它；`AjaxSelectMultipleField.initial_choices([(value, label), ...])` 按传入顺序回显多选；`AjaxAutocompleteField.initial_choice(value, label)` 把 ID 写进字段值、把标签写进输入框。三者都会跳过空值，以及表单带着提交数据处理过的情况（`raw_data is not None`），所以在 `__init__` 里无条件调用即可，不用自己判断 `is_bound`。判断的是有没有提交，而不是提交了什么：多选一个都不选时浏览器不提交这个 key，`raw_data` 是空列表，此时回显旧值等于把用户的清空吃掉。这样首次 HTML 有已选值，远程初值查询也能继续回显；不能用搜索第一页代替已选值查询。没有 profile 时返回 None，页面提示准备 fixture，不伪造一个已保存对象。

远程字段**默认不校验提交值**：它们没有本地 choices，字段无从比对，所以浏览器送什么整数都会被接受。要校验就给字段声明 `allowed_values`——一个 `async (request, values) -> 可迭代的允许值` 的可调用对象，返回本次请求允许提交的那些值，其余提交一律报 `Not a valid choice.`。

```python
async def my_logos(request, values):
    async with db_manager.get_read_session() as session:
        rows = await session.execute(
            select(Logo.id).where(Logo.owner_id == request.ctx.session.user_id, Logo.id.in_(values))
        )
        return [str(value) for value in rows.scalars()]

logo_id = AjaxSelectField("Logo", provider="example_logos", route_name="...", allowed_values=my_logos)
```

它**不是**复用 provider 的 `get_queryset`，这是有意的：“用户能看到什么”和“用户能提交什么”是两个集合。把记录改派给任意用户、而下拉只显示最近二十个，是很常见的表单，用显示集合当允许集合就会把它弄坏。允许集合由表单声明，显示集合由 provider 决定，两者互不牵连。

解析器就是普通的异步函数，所以数据来源不限于数据库；结构化数据、缓存、远程服务都用同一个钩子。不声明时零开销：不会产生任何额外查询。`tags=True` 的多选本来就是为了让用户输入尚不存在的值，声明了也会跳过校验。

可选的远程外键（`validators=[Optional()]`）被用户清空时提交空字符串，`AjaxSelectField` 把它存成 `None`，不需要给 `coerce` 再包一层“空值转 None”。多选清空时浏览器可能提交空字符串、也可能根本不提交这个 key，`AjaxSelectMultipleField` 两种都存成 `[]`，调用方不用分别处理。

### 提交仍需校验对象

POST `/examples/forms/selects/<profile_id>/edit` 由 `@csrf_protect()` 和框架的 `@login_required()` 保护，进入 `_update_logo()`：

1. 在框架写 Session 中查询 ExampleStreamProfile，不存在则 404。
2. 调用 LogoSelectForm.from_request，传入 instance、同一个 Session 和 SELECT_BINDING_SECRET。
3. `await form.validate()`；失败返回 HTTP 200 的字段错误，不保存。
4. 校验通过后 `save(commit=True, session=session)`，重新渲染包含已选 Logo 的表单。
5. 事务退出成功后，返回 FeedbackAction 和 ReplaceHtmlAction，替换 `#example-logo-select-form`。

LogoSelectForm 的完整字段校验和查询方法如下，保留了失败路径：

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

这个 AjaxSelectField 先按默认整数 coerce 转换；转换失败不会继续执行 cleaner。LogoAutocompleteForm 使用 StringField 加 AjaxAutocompleteWidget，所以它自己的 cleaner 还显式捕获整数转换失败。不能复制前者的 cleaner 到任意字符串控件却省掉这一边界。

### 图文、分页和多选

provider 成功 JSON 顶层是 `results` 和 `more`，不是表单 actions；每个候选有 id、text，按需带 html/data。搜索读取 q/page，`more` 控制继续加载；初值通过 value/values 单独查询回显。服务端同时限制 provider、字段绑定、分页上限和允许的依赖字段。

ExampleLogoProvider.get_option() 用 SelectChoice 返回纯文本标签和可信 Markup；图片取自 fixture 的本地 SVG 路径，名称等变量先 escape。字段需 `label_mode="html"`，Select 还需 `enhance_choices=True`。普通 html 字符串会被转义，不是直接执行。Autocomplete 使用对应 AjaxAutocompleteWidget，复用相同 provider 协议。

LogoMultipleSelectForm 在同页演示多个已选值、图文搜索和继续加载，但没有声称把多个 Logo 保存到单个 logo_id 外键；它不是新增的一套多对多持久化 API。

远程选项不在初始 HTML choices 中，因此字段关闭本地 choices 验证；**保存时仍必须验证提交 ID 存在且当前用户可选**。签名证明的是 Widget 绑定，不替代对象权限；不能因为搜索列表过滤过就信任手工构造的 POST。
