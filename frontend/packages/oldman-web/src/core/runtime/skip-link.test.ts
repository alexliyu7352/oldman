import { afterEach, describe, expect, it } from "vitest";
import { startSkipLink } from "./skip-link";

describe("startSkipLink", () => {
  let stop: (() => void) | undefined;

  afterEach(() => {
    stop?.();
    document.body.replaceChildren();
  });

  function click(init: MouseEventInit = {}): MouseEvent {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true, ...init });
    document.querySelector("a")!.dispatchEvent(event);
    return event;
  }

  it("moves the focus and keeps the click from Turbo and from the browser's history", () => {
    document.body.innerHTML = `<a href="#content" data-om-skip-link>Skip</a><main id="content" tabindex="-1"></main>`;
    stop = startSkipLink(document);
    const entries = history.length;

    expect(click().defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe("content");
    expect(location.hash).toBe("");
    expect(history.length).toBe(entries);
  });

  it("leaves other clicks alone", () => {
    document.body.innerHTML = `<a href="#content" data-om-skip-link>Skip</a><main id="content" tabindex="-1"></main>`;
    stop = startSkipLink(document);
    expect(click({ ctrlKey: true }).defaultPrevented).toBe(false);

    document.body.innerHTML = `<a href="#gone" data-om-skip-link>Skip</a>`;
    expect(click().defaultPrevented).toBe(false);

    document.body.innerHTML = `<a href="#content">Contents</a><main id="content" tabindex="-1"></main>`;
    expect(click().defaultPrevented).toBe(false);
  });
});
