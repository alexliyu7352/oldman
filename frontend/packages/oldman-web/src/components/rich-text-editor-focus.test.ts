import { afterEach, expect, it } from "vitest";
import { RichTextEditor } from "./rich-text-editor";

// Its own file: rich-text-editor.test.ts replaces Quill, and this is about what Quill itself does.
afterEach(() => {
  document.body.replaceChildren();
});

it("shows its value without taking the focus, when the page opens and when the form is reset", async () => {
  document.body.innerHTML = `
    <form>
      <input name="title">
      <div data-om-component="rich-text-editor">
        <textarea name="body" data-om-rich-text-value>&lt;p&gt;Initial &lt;strong&gt;text&lt;/strong&gt;&lt;/p&gt;</textarea>
        <div data-om-rich-text-editor hidden></div>
      </div>
    </form>
  `;
  const title = document.querySelector<HTMLInputElement>("[name='title']")!;
  const component = new RichTextEditor(document.querySelector<HTMLElement>("[data-om-component='rich-text-editor']")!);
  title.focus();

  await component.start();
  expect(document.querySelector(".ql-editor")?.innerHTML).toBe("<p>Initial <strong>text</strong></p>");
  expect(document.activeElement).toBe(title);

  document.querySelector("form")!.reset();
  await Promise.resolve();
  expect(document.activeElement).toBe(title);
  await component.stop();
});
