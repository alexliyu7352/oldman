import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HttpClient } from "../core/http/client";
import { Page } from "../core/page/page";
import { PageRegistry } from "../core/page/registry";
import { createOldmanContext, resetOldmanContext, setOldmanContext } from "../core/runtime/context";
import { Form } from "./form";

class FormTestPage extends Page {
  static readonly pageName = "form-test";
  readonly privateActions: string[] = [];

  override async mount(): Promise<void> {
    this.components.register(Form);
    await this.components.mount(this.root);
  }

  override async handleResponseAction(action: { action: string }): Promise<boolean> {
    if (action.action !== "private") return false;
    this.privateActions.push(action.action);
    return true;
  }
}

let registry: PageRegistry | null = null;

afterEach(async () => {
  await registry?.unmount();
  registry = null;
  resetOldmanContext();
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

describe("Form", () => {
  it("requires the current Page ComponentManager", async () => {
    const root = document.createElement("form");
    root.dataset.omForm = "";
    document.body.append(root);

    await expect(new Form(root).start()).rejects.toThrow(
      "Form must be mounted by the current Page ComponentManager"
    );
  });

  it("keeps password visibility on the ordinary Form component", async () => {
    const { form } = await mountForm(
      '<form data-om-component="form" data-om-form>'
      + '<input id="account-password" name="password" type="password" value="secret">'
      + '<button type="button" aria-controls="account-password" data-om-password-toggle '
      + 'data-om-label-show="Show password" data-om-label-hide="Hide password"></button></form>'
    );
    const input = form.querySelector<HTMLInputElement>("input")!;
    const toggle = form.querySelector<HTMLButtonElement>("button")!;

    toggle.click();
    expect(input.type).toBe("text");
    expect(input.value).toBe("secret");
    expect(toggle.getAttribute("aria-label")).toBe("Hide password");
  });

  it("defaults to HTML and converts a successful fragment into one replace action", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: '<form data-om-component="form" data-om-form data-revision="2" action="/profile/updated">'
        + '<div data-om-form-message hidden></div><input name="display_name" value="new">'
        + '<p data-om-form-status hidden></p></form>',
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form action="/profile" method="post">'
      + '<div data-om-form-message hidden></div><input name="display_name" value="old">'
      + '<p data-om-form-status hidden></p></form>',
      http
    );
    const success = vi.fn();
    form.addEventListener("om:form:success", success);

    await component.submitForm(form);

    expect(http.postForm).toHaveBeenCalledWith(
      "/profile",
      form,
      expect.objectContaining({
        method: "post",
        headers: { Accept: "text/html" },
        responseType: "text",
        signal: expect.any(AbortSignal),
        validateStatus: expect.any(Function)
      }),
      undefined
    );
    expect(form.getAttribute("action")).toBe("/profile/updated");
    expect(form.dataset.revision).toBe("2");
    expect(form.querySelector<HTMLInputElement>("[name='display_name']")?.value).toBe("new");
    expect(success).toHaveBeenCalledOnce();
    expect((success.mock.calls[0]?.[0] as CustomEvent).detail.response.error_code).toBe(0);
  });

  it("treats HTML 422 as a rendered business error without a network failure", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: '<form data-om-component="form" data-om-form action="/profile">'
        + '<div data-om-form-message role="alert" data-om-tone="error">Form validation failed</div>'
        + '<input name="email" value="bad" aria-invalid="true">'
        + '<p data-om-error-for="email">Email is invalid</p><p data-om-form-status hidden></p></form>',
      status: 422
    });
    const { component, form, page } = await mountForm(
      '<form data-om-component="form" data-om-form action="/profile">'
      + '<div data-om-form-message hidden></div><input name="email" value="bad">'
      + '<p data-om-error-for="email" hidden></p><p data-om-form-status hidden></p></form>',
      http
    );
    const failed = vi.fn();
    form.addEventListener("om:form:error", failed);
    const alert = vi.fn().mockResolvedValue({});
    page.feedback = { alert, toast: vi.fn(), close: vi.fn() };

    await component.submitForm(form);

    expect(form.querySelector("[aria-invalid='true']")).not.toBeNull();
    expect(form.querySelector("[data-om-form-message]")?.textContent).toBe("Form validation failed");
    expect(failed).toHaveBeenCalledOnce();
    expect((failed.mock.calls[0]?.[0] as CustomEvent).detail.response.error_code).toBe(1100);
    expect((failed.mock.calls[0]?.[0] as CustomEvent).detail.error).toBeUndefined();
    expect(alert).not.toHaveBeenCalled();
  });

  it.each(["html", "json"])("shows one shared request failure for %s Form without a business message", async (mode) => {
    const http = createHttp();
    const error = new Error("Network Error");
    vi.mocked(http.postForm).mockRejectedValue(error);
    const { component, form, page } = await mountForm(
      `<form data-om-component="form" data-om-form data-om-form-mode="${mode}" action="/profile">`
      + '<div data-om-form-message hidden></div><p data-om-form-status hidden></p></form>',
      http
    );
    const alert = vi.fn().mockResolvedValue({});
    page.feedback = { alert, toast: vi.fn(), close: vi.fn() };
    const failed = vi.fn();
    const success = vi.fn();
    form.addEventListener("om:form:error", failed);
    form.addEventListener("om:form:success", success);

    await component.submitForm(form);

    expect(alert).toHaveBeenCalledOnce();
    expect(alert).toHaveBeenCalledWith({ icon: "error", titleText: "Request failed" });
    expect(failed).toHaveBeenCalledOnce();
    expect((failed.mock.calls[0]?.[0] as CustomEvent).detail.error).toBe(error);
    expect(success).not.toHaveBeenCalled();
    expect(form.dataset.omStatus).toBe("error");
    expect(form.querySelector<HTMLElement>("[data-om-form-status]")?.hidden).toBe(true);
    expect(form.querySelector<HTMLElement>("[data-om-form-message]")?.hidden).toBe(true);
  });

  it("says what the server said when it refused the submission in the framework's own answer", async () => {
    const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
    const refused = (status: number, data: unknown) => new AxiosError(`Request failed with status code ${status}`, "ERR_BAD_RESPONSE", config, {}, {
      data,
      status,
      statusText: "",
      headers: {},
      config,
      request: {}
    });
    const titles: unknown[] = [];
    for (const error of [
      // A role saved while the permission store is down: the framework's envelope, translated by the server.
      refused(503, { errors: {}, error_code: 1503, message: "权限存储暂时不可用", data: {}, actions: [] }),
      // The server's own error body is an English diagnostic, not a message for users.
      refused(503, { description: "Service Unavailable", status: 503, message: "The permission store is unavailable" }),
      refused(403, "<p>Forbidden</p>")
    ]) {
      const http = createHttp();
      vi.mocked(http.postForm).mockRejectedValue(error);
      const { component, form, page } = await mountForm(
        '<form data-om-component="form" data-om-form data-om-form-mode="json" action="/roles/1/edit">'
        + '<div data-om-form-message hidden></div><p data-om-form-status hidden></p></form>',
        http
      );
      const alert = vi.fn().mockResolvedValue({});
      page.feedback = { alert, toast: vi.fn(), close: vi.fn() };

      await component.submitForm(form);

      titles.push(alert.mock.calls[0]?.[0]);
      await registry?.unmount();
      registry = null;
    }

    expect(titles).toEqual([
      { icon: "error", titleText: "权限存储暂时不可用" },
      { icon: "error", titleText: "Request failed" },
      { icon: "error", titleText: "Permission denied" }
    ]);
  });

  it("renders JSON message and errors before running business-error actions", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: {
        error_code: 1100,
        message: "<b>Form validation failed</b>",
        data: {},
        errors: { email: "Email is invalid" },
        actions: [{ action: "replace_html", target: "#summary", html: "<strong>invalid</strong>" }]
      },
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json" action="/profile">'
      + '<div data-om-form-message hidden></div><input name="email" value="bad">'
      + '<p data-om-error-for="email" hidden></p><p data-om-form-status hidden></p></form>'
      + '<div id="summary">old</div>',
      http
    );
    const failed = vi.fn();
    form.addEventListener("om:form:error", failed);

    await component.submitForm(form);

    const message = form.querySelector<HTMLElement>("[data-om-form-message]")!;
    expect(message.textContent).toBe("<b>Form validation failed</b>");
    expect(message.querySelector("b")).toBeNull();
    expect(message.dataset.omTone).toBe("error");
    expect(message.getAttribute("role")).toBe("alert");
    expect(form.querySelector("[data-om-error-for='email']")?.textContent).toBe("Email is invalid");
    expect(document.querySelector("#summary")?.innerHTML).toBe("<strong>invalid</strong>");
    expect(failed).toHaveBeenCalledOnce();
  });

  it("continues later actions after an outer replace removes the source Form", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: {
        error_code: 0,
        message: "",
        data: {},
        errors: {},
        actions: [
          { action: "replace_html", target: "#profile", swap: "outer", html: "<p id='profile'>saved</p>" },
          { action: "private" }
        ]
      },
      status: 200
    });
    const { component, form, page } = await mountForm(
      '<form id="profile" data-om-component="form" data-om-form data-om-form-mode="json" action="/profile">'
      + '<p data-om-form-status hidden></p></form>',
      http
    );
    const success = vi.fn();
    form.addEventListener("om:form:success", success);

    await component.submitForm(form);

    expect(document.querySelector("#profile")?.textContent).toBe("saved");
    expect(page.privateActions).toEqual(["private"]);
    expect(success).not.toHaveBeenCalled();
  });

  it("stops on an action failure without emitting a Form status event", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: {
        error_code: 0,
        message: "",
        data: {},
        errors: {},
        actions: [{ action: "unknown" }, { action: "private" }]
      },
      status: 200
    });
    const { component, form, page } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json" action="/profile">'
      + '<p data-om-form-status hidden></p></form>',
      http
    );
    const alert = vi.fn().mockResolvedValue({});
    page.feedback = { alert, toast: vi.fn(), close: vi.fn() };
    const success = vi.fn();
    const failed = vi.fn();
    form.addEventListener("om:form:success", success);
    form.addEventListener("om:form:error", failed);

    await component.submitForm(form);

    expect(alert).toHaveBeenCalledWith({ icon: "error", titleText: "Request failed" });
    expect(page.privateActions).toEqual([]);
    expect(success).not.toHaveBeenCalled();
    expect(failed).not.toHaveBeenCalled();
  });

  it.each(["turbo:before-fetch-request", "turbo:before-frame-render"])(
    "cancels on source Turbo Frame %s and restores loading",
    async (eventName) => {
    const http = createHttp();
    vi.mocked(http.postForm).mockImplementation((_url, _form, config) => new Promise((_resolve, reject) => {
      (config?.signal as AbortSignal | undefined)?.addEventListener(
        "abort",
        () => reject(new DOMException("Aborted", "AbortError")),
        { once: true }
      );
    }));
    const { component, form, page } = await mountForm(
      '<turbo-frame id="main"><form data-om-component="form" data-om-form action="/profile">'
      + '<p data-om-form-status hidden></p></form></turbo-frame>',
      http
    );
    const success = vi.fn();
    const failed = vi.fn();
    const alert = vi.fn().mockResolvedValue({});
    page.feedback = { alert, toast: vi.fn(), close: vi.fn() };
    form.addEventListener("om:form:success", success);
    form.addEventListener("om:form:error", failed);

    const pending = component.submitForm(form);
    form.closest("turbo-frame")!.dispatchEvent(new CustomEvent(eventName));
    await pending;

    expect(form.dataset.omStatus).toBe("idle");
    expect(form.querySelector<HTMLElement>("[data-om-form-status]")?.hidden).toBe(true);
    expect(success).not.toHaveBeenCalled();
    expect(failed).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
    }
  );

  it("ignores other Frames and removes operation listeners after completion", async () => {
    const http = createHttp();
    const pendingResponse = deferred<{ data: string; status: number }>();
    let operationSignal: AbortSignal | undefined;
    vi.mocked(http.postForm).mockImplementation((_url, _form, config) => {
      operationSignal = config?.signal as AbortSignal | undefined;
      return pendingResponse.promise;
    });
    const { component, form } = await mountForm(
      '<turbo-frame id="main"><form data-om-component="form" data-om-form action="/profile">'
      + '<p data-om-form-status hidden></p></form></turbo-frame><turbo-frame id="other"></turbo-frame>',
      http
    );

    const pending = component.submitForm(form);
    document.querySelector("#other")!.dispatchEvent(new CustomEvent("turbo:before-frame-render"));
    expect(operationSignal?.aborted).toBe(false);
    pendingResponse.resolve({
      data: '<form data-om-component="form" data-om-form action="/profile"><p data-om-form-status hidden></p></form>',
      status: 200
    });
    await pending;

    form.closest("turbo-frame")!.dispatchEvent(new CustomEvent("turbo:before-frame-render"));
    expect(operationSignal?.aborted).toBe(false);
  });

  it.each(["html", "json"])("moves to the first field with an error the server found, %s mode", async (mode) => {
    const http = createHttp();
    const fields = (invalid: string) => '<div data-om-form-message hidden></div><input name="name" value="ok">'
      + `<input name="email" value="taken"${invalid}><p data-om-error-for="email" hidden></p>`
      + `<input name="slug" value="taken"${invalid}><p data-om-error-for="slug" hidden></p>`;
    vi.mocked(http.postForm).mockResolvedValue(mode === "json"
      ? { data: { error_code: 1100, message: "", data: {}, errors: { slug: "Taken", email: "Taken" }, actions: [] }, status: 200 }
      : { data: `<form data-om-component="form" data-om-form>${fields(' aria-invalid="true"')}</form>`, status: 422 });
    const { component, form } = await mountForm(
      `<form data-om-component="form" data-om-form data-om-form-mode="${mode}">${fields("")}</form>`,
      http
    );

    await component.submitForm(form);

    expect(document.activeElement).toBe(form.querySelector("[name='email']"));
  });

  it("moves to the control shown for a field whose own control is hidden", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: { error_code: 1100, message: "", data: {}, errors: { body: "Required" }, actions: [] },
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json"><div><input name="title"></div>'
      + '<div id="body"><div><input type="hidden" name="body"><button type="button">Bold</button>'
      + '<div contenteditable="true" tabindex="0"></div></div><p data-om-error-for="body" hidden></p></div></form>',
      http
    );

    await component.submitForm(form);

    expect(document.activeElement).toBe(form.querySelector("[contenteditable]"));
  });

  it("passes over a hidden field and names the field that got the focus", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: { error_code: 1100, message: "", data: {}, errors: { version: "Stale", note: "Required" }, actions: [] },
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json"><input type="hidden" name="version">'
      + '<div><input name="note"><p data-om-error-for="note" hidden></p></div>'
      + '<div><div contenteditable="true" tabindex="0"></div><p data-om-error-for="body" hidden></p></div></form>',
      http
    );
    const named = vi.fn();
    form.addEventListener("om:form:focus", (event) => named((event.target as HTMLInputElement).name, document.activeElement));

    await component.submitForm(form);

    const note = form.querySelector("[name='note']");
    expect(document.activeElement).toBe(note);
    expect(named.mock.calls).toEqual([["note", note]]);
  });

  it("moves the focus after the listeners of the error have shown the field", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: { error_code: 1100, message: "", data: {}, errors: { email: "Taken" }, actions: [] },
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json"><section hidden><input name="email">'
      + '<p data-om-error-for="email" hidden></p></section></form>',
      http
    );
    const step = form.querySelector("section")!;
    const shown = vi.fn();
    form.addEventListener("om:form:error", () => { step.hidden = false; });
    form.querySelector("input")!.addEventListener("focus", () => shown(!step.hidden));

    await component.submitForm(form);

    expect(shown.mock.calls).toEqual([[true]]);
  });

  it("asks before leaving only while a form that wants it holds unsaved values", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: { error_code: 0, message: "", data: {}, errors: {}, actions: [] },
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json" data-om-form-warn-unsaved>'
      + '<input type="hidden" name="csrfmiddlewaretoken" value="one"><input name="title" value="old"></form>',
      http
    );
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    touch(title);
    expect(asksBeforeLeaving()).toBe(false);

    form.querySelector<HTMLInputElement>("[name='csrfmiddlewaretoken']")!.value = "two";
    expect(asksBeforeLeaving()).toBe(false);
    title.value = "new";
    expect(asksBeforeLeaving()).toBe(true);
    title.value = "old";
    expect(asksBeforeLeaving()).toBe(false);

    title.value = "new";
    await component.submitForm(form);
    expect(asksBeforeLeaving()).toBe(false);
    title.value = "newer";
    expect(asksBeforeLeaving()).toBe(true);
    form.remove();
    expect(asksBeforeLeaving()).toBe(false);
  });

  it("counts a form as saved before the answer's actions leave the page, and not when it was refused", async () => {
    const http = createHttp();
    const { component, form, page } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json" data-om-form-warn-unsaved>'
      + '<input name="title" value="old"></form>',
      http
    );
    const asked: boolean[] = [];
    vi.spyOn(page, "handleResponseAction").mockImplementation(async () => {
      asked.push(asksBeforeLeaving());
      return true;
    });
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    touch(title);
    title.value = "new";

    const answer = (errorCode: number) => ({
      data: { error_code: errorCode, message: "", data: {}, errors: {}, actions: [{ action: "leave" }] },
      status: 200
    });
    vi.mocked(http.postForm).mockResolvedValueOnce(answer(1100)).mockResolvedValueOnce(answer(0));
    await component.submitForm(form);
    await component.submitForm(form);

    expect(asked).toEqual([true, false]);
  });

  it("does not take what is typed after sending for saved, while waiting or while the answer's actions run", async () => {
    const http = createHttp();
    const { component, form, page } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-mode="json" data-om-form-warn-unsaved>'
      + '<input type="hidden" name="version" value="1"><input name="title" value="old"></form>',
      http
    );
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    const version = form.querySelector<HTMLInputElement>("[name='version']")!;
    const type = (text: string) => {
      touch(title);
      title.value = text;
    };
    const answer = { data: { error_code: 0, message: "", data: {}, errors: {}, actions: [{ action: "version" }] }, status: 200 };
    let typed = { waiting: "", acting: "" };
    vi.mocked(http.postForm).mockImplementation(async () => {
      if (typed.waiting) type(typed.waiting);
      return answer;
    });
    vi.spyOn(page, "handleResponseAction").mockImplementation(async () => {
      version.value += "1";
      if (typed.acting) type(typed.acting);
      return true;
    });

    type("sent");
    await component.submitForm(form);
    expect(asksBeforeLeaving()).toBe(false);

    typed = { waiting: "sent and more", acting: "" };
    await component.submitForm(form);
    expect(asksBeforeLeaving()).toBe(true);

    typed = { waiting: "", acting: "and more again" };
    await component.submitForm(form);
    expect(asksBeforeLeaving()).toBe(true);
  });

  it("takes what an html answer renders into the form for saved", async () => {
    const http = createHttp();
    vi.mocked(http.postForm).mockResolvedValue({
      data: '<form data-om-component="form" data-om-form><input name="title" value="stored"></form>',
      status: 200
    });
    const { component, form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-warn-unsaved><input name="title" value="old"></form>',
      http
    );
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    touch(title);
    title.value = " stored ";

    await component.submitForm(form);

    expect(form.querySelector<HTMLInputElement>("[name='title']")!.value).toBe("stored");
    expect(asksBeforeLeaving()).toBe(false);
  });

  it("does not take an upload field without a file for a change", async () => {
    const { form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-warn-unsaved><input name="title"><input type="file" name="logo"></form>'
    );
    touch(form.querySelector<HTMLInputElement>("[name='title']")!);
    // The empty file such a field yields is dated at the moment it is read.
    const later = Date.now() + 60_000;
    vi.spyOn(Date, "now").mockReturnValue(later);

    expect(asksBeforeLeaving()).toBe(false);
  });

  it("does not ask for a form without the attribute", async () => {
    const { form } = await mountForm('<form data-om-component="form" data-om-form><input name="title" value="old"></form>');
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    touch(title);
    title.value = "new";

    expect(asksBeforeLeaving()).toBe(false);
    expect(turboFollows(document.body.appendChild(document.createElement("a")))).toBe(true);
  });

  it("hands a link that replaces the form to the browser, and no other link", async () => {
    const { form } = await mountForm(
      '<turbo-frame id="menu" target="main"><a id="menu-link"></a><a id="menu-own" data-turbo-frame="_self"></a></turbo-frame>'
      + '<turbo-frame id="main"><form data-om-component="form" data-om-form data-om-form-warn-unsaved>'
      + '<input name="title" value="old"></form><a id="inside"></a>'
      + '<turbo-frame id="side"><a id="side-link"></a><a id="side-top" data-turbo-frame="_top"></a></turbo-frame></turbo-frame>'
    );
    const links = ["menu-link", "menu-own", "inside", "side-link", "side-top"];
    const followed = () => links.filter((id) => turboFollows(document.getElementById(id)!));
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    touch(title);
    expect(followed()).toEqual(links);

    title.value = "new";
    expect(followed()).toEqual(["menu-own", "side-link"]);

    // Turbo listens to the same event, and to the click: neither may reach it.
    const turbo = vi.fn();
    document.addEventListener("turbo:click", turbo);
    turboFollows(document.getElementById("inside")!);
    expect(turbo).not.toHaveBeenCalled();
    turboFollows(document.getElementById("side-link")!);
    expect(turbo).toHaveBeenCalledTimes(1);
    document.removeEventListener("turbo:click", turbo);
  });

  it("hands the Cancel link to the browser while there is something to ask about", async () => {
    const { form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-warn-unsaved><input name="title" value="old">'
      + '<a href="#list" data-om-history-back data-om-history-fallback="#list">Cancel</a></form>'
    );
    const back = vi.fn((event: Event) => event.preventDefault());
    form.addEventListener("click", back);
    const title = form.querySelector<HTMLInputElement>("[name='title']")!;
    const cancel = form.querySelector<HTMLAnchorElement>("a")!;
    touch(title);
    cancel.click();
    expect(back).toHaveBeenCalledTimes(1);

    title.value = "new";
    expect(cancel.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }))).toBe(true);
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("uses native constraint validation before sending a request", async () => {
    const http = createHttp();
    const { form } = await mountForm(
      '<form data-om-component="form" data-om-form data-om-form-validate action="/profile">'
      + '<div data-om-form-message hidden></div>'
      + '<input name="email" type="email" value="bad">'
      + '<p data-om-error-for="email" hidden></p><p data-om-form-status hidden></p></form>',
      http
    );
    const email = form.elements.namedItem("email") as HTMLInputElement;

    form.dispatchEvent(new SubmitEvent("submit", { bubbles: true, cancelable: true }));

    expect(http.postForm).not.toHaveBeenCalled();
    expect(form.classList.contains("was-validated")).toBe(true);
    expect(form.dataset.omStatus).toBe("error");
    expect(email.getAttribute("aria-invalid")).toBe("true");
    expect(form.querySelector<HTMLElement>("[data-om-error-for='email']")?.textContent).toBe(
      email.validationMessage
    );
    expect(form.querySelector<HTMLElement>("[data-om-error-for='email']")?.hidden).toBe(false);
    expect(form.querySelector<HTMLElement>("[data-om-form-message]")?.textContent).toBe(
      "Form validation failed"
    );
    expect(document.activeElement).toBe(email);
  });
});

async function mountForm(markup: string, http = createHttp()) {
  document.body.innerHTML = '<main data-om-page="form-test">' + markup + "</main>";
  registry = new PageRegistry();
  setOldmanContext(createOldmanContext({ http, pageRegistry: registry }));
  registry.register(FormTestPage);
  const page = await registry.mount(document) as FormTestPage;
  const form = page.root.querySelector<HTMLFormElement>("[data-om-form]")!;
  const componentRoot = form.closest<HTMLElement>("[data-om-component='form']")!;
  const component = page.components.get<Form>(componentRoot)!;
  return { component, form, http, page };
}

/** The visitor's first key in a field, before it changes anything. */
function touch(field: HTMLElement): void {
  field.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "Tab" }));
}

/** Whether the browser would ask, were the page left now. */
function asksBeforeLeaving(): boolean {
  return !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
}

/** Whether Turbo would follow a click on the link itself. */
function turboFollows(link: HTMLElement): boolean {
  return link.dispatchEvent(new CustomEvent("turbo:click", { bubbles: true, cancelable: true }));
}

function createHttp(): HttpClient {
  return {
    axios: {} as HttpClient["axios"],
    getJson: vi.fn(),
    postJson: vi.fn(),
    html: vi.fn(),
    postForm: vi.fn()
  };
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}
