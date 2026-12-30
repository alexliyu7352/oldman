"""``request.ctx``: the framework's values are there whenever somebody reads them, and cost nothing when nobody does."""

from __future__ import annotations

import asyncio
import gc
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch
from weakref import ref

import httpx
from oldman_server import OldmanServer
from oldman_server import Request as ServerRequest
from oldman_server.compat import Header
from oldman_server.exceptions import NotFound
from oldman_server.response import ResponseStream, json, text

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.i18n import bind_translations, gettext, reset_translations, translations
from oldman.web import messages
from oldman.web.auth import api_login_required, authenticated_by, login_required
from oldman.web.authentication import SessionAuthentication, install_authentication
from oldman.web.context import on_first_read
from oldman.web.i18n.translation import install_request_language
from oldman.web.request import existing_context
from oldman.web.session import DefaultSessionInterface, Session
from oldman.web.template import default_template_environment, render_to_string
from tests.web_support import served


class Catalog:
    """Translates by naming the language."""

    def __init__(self, language: str) -> None:
        self.language = language

    def gettext(self, message: str) -> str:
        return f"{self.language}:{message}"

    def ngettext(self, singular: str, plural: str, n: int) -> str:
        return self.gettext(singular if n == 1 else plural)

    def pgettext(self, context: str, message: str) -> str:
        return self.gettext(message)


class ApplicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        settings = DefaultSettings.model_validate({"web": {"security": {"secret_key": "context-test-secret-0123456789abcdef"}}})
        self.enterContext(patch.dict(conf.__dict__, {"settings": settings}))
        self.enterContext(patch("oldman.i18n.translations._catalog_of_current_request", None))
        self.asked = 0
        self.app = OldmanServer(f"context_{self.id().rpartition('.')[2]}")
        self.addCleanup(OldmanServer.unregister_app, self.app)

    def speak_languages(self, *, use_i18n_path: bool = False) -> None:
        def locale(request: Any, auto_detect: bool = True) -> str:
            self.asked += 1
            return request.headers.get("accept-language", "en") if auto_detect else "en"

        service = SimpleNamespace(use_i18n_path=use_i18n_path, get_locale=locale, get_translations=Catalog)
        self.enterContext(patch("oldman.web.i18n.translation.translation", service))
        install_request_language(self.app)

    async def get(self, path: str, language: str = "zh") -> Any:
        return (await self.app.async_test_client.get(path, headers={"accept-language": language}))[1]


class OnFirstReadTest(ApplicationTest):
    async def test_a_value_is_worked_out_once_and_only_for_who_reads_it(self) -> None:
        asked: list[str] = []

        def work_out(request: Any) -> str:
            asked.append(request.path)
            return f"for {request.path}"

        on_first_read(self.app, "value", work_out)

        @self.app.get("/read")
        async def read(request):
            return json([request.ctx.value, request.ctx.value, sorted(vars(request.ctx))])

        @self.app.get("/written")
        async def written(request):
            request.ctx.value = "mine"
            return json(request.ctx.value)

        @self.app.get("/other")
        async def other(request):
            return json([hasattr(request.ctx, "nothing"), getattr(request.ctx, "nothing", "default")])

        self.assertEqual(["for /read", "for /read", ["value"]], (await self.get("/read")).json)
        self.assertEqual("mine", (await self.get("/written")).json)
        self.assertEqual([False, "default"], (await self.get("/other")).json)
        self.assertEqual(["/read"], asked)

    async def test_a_value_that_is_not_kept_is_asked_for_at_every_reading(self) -> None:
        answers = iter("abc")
        on_first_read(self.app, "value", lambda request: next(answers), keep=False)

        @self.app.get("/read")
        async def read(request):
            return json([request.ctx.value, request.ctx.value, sorted(vars(request.ctx))])

        self.assertEqual(["a", "b", []], (await self.get("/read")).json)

    async def test_a_request_class_of_the_project_keeps_what_it_adds(self) -> None:
        class Shouting(ServerRequest):
            @property
            def loud_path(self) -> str:
                return self.path.upper()

        app = OldmanServer("context_own_request", request_class=Shouting)
        self.addCleanup(OldmanServer.unregister_app, app)
        on_first_read(app, "value", lambda request: request.loud_path)

        @app.get("/read")
        async def read(request):
            return json(request.ctx.value)

        self.assertEqual("/READ", (await app.async_test_client.get("/read"))[1].json)

    async def test_the_context_does_not_keep_its_request(self) -> None:
        """Otherwise every request would have to wait for the garbage collector."""
        on_first_read(self.app, "value", lambda request: 1)
        request = self.app.request_class(b"/", Header({}), "1.1", "GET", cast(Any, None), self.app)
        self.assertEqual(1, request.ctx.value)
        gone = ref(request)
        gc.disable()
        self.addCleanup(gc.enable)
        del request
        self.assertIsNone(gone())


class NothingReadTest(ApplicationTest):
    async def test_an_endpoint_that_reads_nothing_leaves_the_request_as_it_came(self) -> None:
        """Languages, sessions, messages and sign-in are all on; the request pays for none of them."""
        self.speak_languages()
        messages.init_app(self.app)
        Session(self.app, DefaultSessionInterface())
        install_authentication(self.app, (SessionAuthentication(),), session_enabled=True)
        untouched: list[bool] = []

        @self.app.get("/plain")
        async def plain(request):
            return json("ok")

        @self.app.get("/reads")
        async def reads(request):
            ctx = request.ctx
            caller = [ctx.user.is_anonymous, ctx.auth]
            return json([ctx.locale, *caller, "session" in vars(ctx), ctx.session.user_id, gettext("Save")])

        @self.app.get("/mine")
        @login_required(response_mode="json")
        async def mine(request):
            return json("never")

        @self.app.on_response
        async def note(request, response):
            untouched.append(existing_context(request) is None)

        self.assertEqual("ok", (await self.get("/plain")).json)
        self.assertEqual((True, 0), (untouched.pop(), self.asked))
        self.assertEqual(["zh", True, None, False, None, "zh:Save"], (await self.get("/reads")).json)
        refused = await self.get("/mine")
        self.assertEqual((401, "zh:Authentication required"), (refused.status, refused.json["message"]))
        self.assertNotIn("set-cookie", refused.headers)


class RefusedProgramTest(ApplicationTest):
    """A program gets the same 401 in every language, worded by the settings; only a person's is translated."""

    def setUp(self) -> None:
        super().setUp()

        class NobodyAuthentication:
            name = "nobody"

            def authenticate(self, request: Any) -> None:
                return None

        self.speak_languages()
        install_authentication(self.app, (NobodyAuthentication(),), session_enabled=False)

        async def never(request):
            raise AssertionError(request)

        checks: dict[str, Any] = {
            "callers": authenticated_by("nobody"),
            "mine": api_login_required,
            "page": login_required(response_mode="json"),
        }
        for name, check in checks.items():
            self.app.add_route(check(never), f"/{name}", name=name)

    async def refusals(self) -> dict[str, tuple[int, int, str, dict[str, str]]]:
        answers = {name: await self.get(f"/{name}") for name in ("callers", "mine", "page")}
        return {name: (a.status, a.json["error_code"], a.json["message"], a.json["data"]) for name, a in answers.items()}

    async def test_a_program_is_told_the_same_in_every_language(self) -> None:
        login_page = {"login_url": "/login"}
        self.assertEqual(
            {
                "callers": (401, 1401, "Authentication required", {}),
                "mine": (401, 1401, "Authentication required", login_page),
                "page": (401, 1401, "zh:Authentication required", login_page),
            },
            await self.refusals(),
        )
        self.assertEqual(1, self.asked, "the two for programs did not ask for the language")

    async def test_the_settings_word_it(self) -> None:
        conf.settings.web.auth.unauthenticated_message = "先登入再呼叫"
        refusals = await self.refusals()
        self.assertEqual(["先登入再呼叫", "先登入再呼叫", "zh:Authentication required"], [message for _, _, message, _ in refusals.values()])


class LanguageInTheAddressTest(ApplicationTest):
    async def test_an_address_without_a_language_is_in_the_default_one(self) -> None:
        """Whatever the browser prefers: the same address must not be another page for another visitor."""
        self.speak_languages(use_i18n_path=True)

        @self.app.get("/page")
        async def page(request):
            return json([request.ctx.locale, gettext("Save")])

        self.assertEqual(["en", "en:Save"], (await self.get("/page", "zh")).json)


class CurrentLanguageTest(ApplicationTest):
    """``gettext()`` without a request speaks the language of the request being answered, wherever it is called."""

    def setUp(self) -> None:
        super().setUp()
        self.speak_languages()
        self.heard: dict[str, str] = {}
        self.tasks: list[asyncio.Task[None]] = []

        @self.app.on_request
        async def before(request):
            self.heard["request middleware"] = gettext("Save")

        @self.app.on_response
        async def after(request, response):
            self.heard["response middleware"] = gettext("Save")

        @self.app.exception(NotFound)
        async def missing(request, exception):
            return text(gettext("Missing"), status=404)

        @self.app.get("/page")
        async def page(request):
            await asyncio.sleep(0)
            return text(gettext("Save"))

        @self.app.get("/stream")
        async def stream(request):
            async def write(response):
                await response.write(gettext("Save"))
                await asyncio.sleep(0)
                await response.write(" " + gettext("Close"))

            return ResponseStream(write, content_type="text/plain")

        @self.app.get("/bound")
        async def bound(request):
            token = bind_translations(Catalog("fr"))
            try:
                return text(f"{gettext('Save')} {gettext('Save', request=request)}")
            finally:
                reset_translations(token)

        @self.app.get("/later")
        async def later(request):
            async def after_the_answer() -> None:
                await asyncio.sleep(0.05)
                self.heard["later"] = gettext("Save")

            self.tasks.append(asyncio.create_task(after_the_answer()))
            return text("ok")

    async def test_everywhere_in_a_request(self) -> None:
        for language in ("zh", "fr", "zh"):
            with self.subTest(language=language):
                self.assertEqual(f"{language}:Save", (await self.get("/page", language)).text)
                self.assertEqual({"request middleware": f"{language}:Save", "response middleware": f"{language}:Save"}, self.heard)
                self.assertEqual(f"{language}:Save {language}:Close", (await self.get("/stream", language)).text)
                self.assertEqual(f"{language}:Missing", (await self.get("/nowhere", language)).text)

    async def test_many_requests_at_once_do_not_mix(self) -> None:
        languages = [f"l{number}" for number in range(40)]
        async with served(self.app) as (host, port), httpx.AsyncClient(base_url=f"http://{host}:{port}") as client:
            answers = await asyncio.gather(*(client.get("/page", headers={"accept-language": language}) for language in languages))
        self.assertEqual([f"{language}:Save" for language in languages], [answer.text for answer in answers])

    async def test_a_catalog_bound_on_purpose_comes_first_and_a_given_request_before_it(self) -> None:
        self.assertEqual("fr:Save zh:Save", (await self.get("/bound")).text)

    async def test_a_page_asks_for_its_language_once(self) -> None:
        """Also with parts that are rendered while the page is; afterwards nothing stays bound."""
        environment = default_template_environment()
        part = environment.from_string("{{ _('Part') }}")
        page = environment.from_string("{{ _('Save') }} {{ part() }} {{ _('Close') }}")

        @self.app.get("/rendered")
        async def rendered(request):
            current = Mock(wraps=translations._catalog_of_current_request)
            with patch.object(translations, "_catalog_of_current_request", current):
                content = await render_to_string(page, {"part": lambda: render_to_string(part, {})})
            return json([content, current.call_count, translations.current_translations.get() is None])

        self.assertEqual(["zh:Save zh:Part zh:Close", 1, True], (await self.get("/rendered")).json)

    async def test_work_the_request_started_goes_on_in_its_language(self) -> None:
        await self.get("/later")
        await asyncio.gather(*self.tasks)
        self.assertEqual("zh:Save", self.heard["later"])

    async def test_outside_a_request_messages_stay_as_written(self) -> None:
        await self.get("/page")
        self.assertEqual("Save", gettext("Save"))


if __name__ == "__main__":
    unittest.main()
