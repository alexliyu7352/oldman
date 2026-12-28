import { afterEach, describe, expect, it, vi } from "vitest";
import type { DefaultApiResponse } from "../core/actions/response-actions";
import type { ComponentRunActionOptions } from "../core/component/component";
import { SortableList } from "./sortable-list";

interface SortableOptionsProbe {
  disabled?: boolean;
  group?: string;
  handle?: string;
  onEnd?: (event: SortableEventProbe) => void | Promise<void>;
}

interface SortableEventProbe {
  from: HTMLElement;
  item: HTMLElement;
  newIndex?: number;
  oldIndex?: number;
  to: HTMLElement;
}

const sortableState = vi.hoisted(() => ({
  instances: [] as Array<{
    destroy: ReturnType<typeof vi.fn>;
    element: HTMLElement;
    option: ReturnType<typeof vi.fn>;
    options: SortableOptionsProbe;
  }>
}));

vi.mock("sortablejs", () => ({
  default: class SortableMock {
    readonly destroy = vi.fn();
    readonly option = vi.fn((name: string, value?: unknown) => {
      if (value !== undefined) this.options[name as keyof SortableOptionsProbe] = value as never;
      return this.options[name as keyof SortableOptionsProbe];
    });

    constructor(readonly element: HTMLElement, readonly options: SortableOptionsProbe) {
      sortableState.instances.push(this);
    }
  }
}));

const successResponse: DefaultApiResponse = { actions: [], data: {}, error_code: 0, message: "" };
const rejectedResponse: DefaultApiResponse = { actions: [], data: {}, error_code: 1, message: "Rejected" };

class TestSortableList extends SortableList {
  readonly calls: ComponentRunActionOptions[] = [];
  responses: Array<DefaultApiResponse | null | Promise<DefaultApiResponse | null>> = [successResponse];

  override runAction(_trigger: HTMLElement, options: ComponentRunActionOptions = {}) {
    this.calls.push(options);
    return Promise.resolve(this.responses.length > 0 ? this.responses.shift()! : successResponse);
  }
}

function markup(): string {
  return `
    <section
      data-om-component="sortable-list"
      data-om-sortable-group="review"
      data-om-sortable-url="/tasks/move"
    >
      <div data-om-sortable-list data-om-list-id="todo">
        <article data-om-sortable-item data-om-item-id="task-1"><button data-om-sortable-handle>Move</button></article>
        <article data-om-sortable-item data-om-item-id="task-2"><button data-om-sortable-handle>Move</button></article>
      </div>
      <div data-om-sortable-list data-om-list-id="done">
        <article data-om-sortable-item data-om-item-id="task-3"><button data-om-sortable-handle>Move</button></article>
      </div>
    </section>
  `;
}

function setup(): { component: TestSortableList; lists: HTMLElement[] } {
  document.body.innerHTML = markup();
  const component = new TestSortableList(document.querySelector<HTMLElement>("[data-om-component='sortable-list']")!);
  const lists = Array.from(document.querySelectorAll<HTMLElement>("[data-om-sortable-list]"));
  return { component, lists };
}

async function move(
  instanceIndex: number,
  item: HTMLElement,
  from: HTMLElement,
  to: HTMLElement,
  oldIndex: number,
  newIndex: number
): Promise<void> {
  const reference = to.querySelectorAll<HTMLElement>("[data-om-sortable-item]").item(newIndex);
  to.insertBefore(item, reference || null);
  await sortableState.instances[instanceIndex]!.options.onEnd?.({ from, item, newIndex, oldIndex, to });
}

/** Press one key and wait for the move it starts; false when the component took the key. */
async function press(target: HTMLElement, key: string, init: KeyboardEventInit = {}): Promise<boolean> {
  const left = target.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key, ...init }));
  await settle();
  return left;
}

function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

describe("SortableList", () => {
  afterEach(() => {
    document.body.replaceChildren();
    sortableState.instances = [];
    vi.restoreAllMocks();
  });

  it("为同一组列表创建 SortableJS 实例并在卸载时销毁", async () => {
    const { component } = setup();

    await component.start();

    expect(sortableState.instances).toHaveLength(2);
    expect(sortableState.instances.map(({ options }) => options.group)).toEqual(["review", "review"]);
    expect(sortableState.instances.map(({ options }) => options.handle)).toEqual([
      "[data-om-sortable-handle]",
      "[data-om-sortable-handle]"
    ]);
    const trigger = document.querySelector<HTMLButtonElement>("[data-om-action='post']")!;
    expect(trigger.hidden).toBe(true);
    expect(trigger.dataset.omUrl).toBe("/tasks/move");

    await component.stop();
    expect(sortableState.instances.every(({ destroy }) => destroy.mock.calls.length === 1)).toBe(true);
    expect(trigger.isConnected).toBe(false);
  });

  it("提交同列和跨列移动意图，成功后保留新位置", async () => {
    const { component, lists } = setup();
    await component.start();
    const [todo, done] = lists as [HTMLElement, HTMLElement];
    const task2 = todo.querySelectorAll<HTMLElement>("[data-om-sortable-item]").item(1);

    await move(0, task2, todo, todo, 1, 0);
    expect(component.calls[0]?.params).toEqual({
      item_id: "task-2",
      source_list: "todo",
      target_list: "todo",
      target_position: "0"
    });
    expect(todo.firstElementChild).toBe(task2);

    component.responses.push(successResponse);
    await move(0, task2, todo, done, 0, 1);
    expect(component.calls[1]?.params).toEqual({
      item_id: "task-2",
      source_list: "todo",
      target_list: "done",
      target_position: "1"
    });
    expect(done.lastElementChild).toBe(task2);

    await component.stop();
  });

  it.each([
    ["业务拒绝", rejectedResponse],
    ["网络失败", null]
  ])("%s 时把同一个节点放回原列表和位置", async (_name, response) => {
    const { component, lists } = setup();
    component.responses = [response];
    await component.start();
    const [todo, done] = lists as [HTMLElement, HTMLElement];
    const task2 = todo.querySelectorAll<HTMLElement>("[data-om-sortable-item]").item(1);

    await move(0, task2, todo, done, 1, 1);

    expect(todo.lastElementChild).toBe(task2);
    expect(done.contains(task2)).toBe(false);
    await component.stop();
  });

  it("moves the item with the arrow keys on its handle, one request for each key", async () => {
    const { component, lists } = setup();
    await component.start();
    const [todo, done] = lists as [HTMLElement, HTMLElement];
    done.setAttribute("aria-label", "Done");
    const task2 = todo.querySelector<HTMLElement>("[data-om-item-id='task-2']")!;
    const grip = task2.querySelector<HTMLElement>("[data-om-sortable-handle]")!;
    grip.focus();

    await press(grip, "ArrowUp");
    expect(todo.querySelector("[data-om-sortable-item]")).toBe(task2);
    expect(component.calls[0]?.params).toEqual({
      item_id: "task-2", source_list: "todo", target_list: "todo", target_position: "0"
    });
    expect(document.activeElement).toBe(grip);
    expect(document.querySelector("[role='status']")?.textContent).toBe("Position 1 of 2");

    await press(grip, "ArrowUp");
    await press(grip, "ArrowLeft");
    expect(component.calls).toHaveLength(1);

    await press(grip, "ArrowRight");
    expect(done.querySelector("[data-om-sortable-item]")).toBe(task2);
    expect(component.calls[1]?.params).toEqual({
      item_id: "task-2", source_list: "todo", target_list: "done", target_position: "0"
    });
    expect(document.querySelector("[role='status']")?.textContent).toBe("Done, Position 1 of 2");
    await component.stop();
    expect(document.querySelector("[role='status']")).toBeNull();
  });

  it("puts the item back and keeps the focus on it when a keyboard move is refused", async () => {
    const { component, lists } = setup();
    component.responses = [rejectedResponse];
    await component.start();
    const [todo] = lists as [HTMLElement];
    const grip = todo.querySelector<HTMLElement>("[data-om-item-id='task-1'] [data-om-sortable-handle]")!;
    grip.focus();

    await press(grip, "ArrowDown");

    expect(Array.from(todo.children, (item) => (item as HTMLElement).dataset.omItemId)).toEqual(["task-1", "task-2"]);
    expect(document.activeElement).toBe(grip);
    expect(document.querySelector("[role='status']")?.textContent).toBe("");
    await component.stop();
  });

  it("stays on its own item when another list on the page has the same ids", async () => {
    const { component } = setup();
    component.responses = [rejectedResponse];
    await component.start();
    const section = component.root;
    section.insertAdjacentHTML("beforebegin", markup());
    const grip = section.querySelector<HTMLElement>("[data-om-item-id='task-1'] [data-om-sortable-handle]")!;
    // A browser takes the focus away from an element that is moved.
    const place = Element.prototype.insertBefore;
    vi.spyOn(Element.prototype, "insertBefore").mockImplementation(function (this: Element, node, before) {
      (document.activeElement as HTMLElement | null)?.blur();
      return place.call(this, node, before) as typeof node;
    });
    grip.focus();

    await press(grip, "ArrowDown");

    expect(document.activeElement).toBe(grip);
    await component.stop();
  });

  it("takes no further key while a move is on its way", async () => {
    const { component, lists } = setup();
    let resolve!: (response: DefaultApiResponse) => void;
    component.responses = [new Promise((done) => { resolve = done; })];
    await component.start();
    const grip = lists[0]!.querySelector<HTMLElement>("[data-om-item-id='task-1'] [data-om-sortable-handle]")!;

    await press(grip, "ArrowDown");
    expect(await press(grip, "ArrowRight")).toBe(false);
    resolve(successResponse);
    await settle();

    expect(component.calls).toHaveLength(1);
    expect(Array.from(lists[0]!.children, (item) => (item as HTMLElement).dataset.omItemId)).toEqual(["task-2", "task-1"]);
    await component.stop();
  });

  it("goes on from the same item when the answer renders the lists anew", async () => {
    const { component, lists } = setup();
    let resolve!: (response: DefaultApiResponse) => void;
    component.responses = [new Promise((done) => { resolve = done; })];
    await component.start();
    const grip = lists[0]!.querySelector<HTMLElement>("[data-om-item-id='task-2'] [data-om-sortable-handle]")!;
    grip.focus();

    grip.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "ArrowUp" }));
    document.body.innerHTML = markup();
    resolve(successResponse);
    await settle();

    expect(document.activeElement).toBe(document.querySelector("[data-om-item-id='task-2'] [data-om-sortable-handle]"));
  });

  it("leaves the arrow keys to controls inside an item and to shortcuts", async () => {
    const { component, lists } = setup();
    await component.start();
    const item = lists[0]!.querySelector<HTMLElement>("[data-om-item-id='task-2']")!;
    const input = item.appendChild(document.createElement("input"));
    const grip = item.querySelector<HTMLElement>("[data-om-sortable-handle]")!;

    expect(await press(input, "ArrowUp")).toBe(true);
    expect(await press(grip, "ArrowUp", { altKey: true })).toBe(true);
    expect(await press(grip, "Enter")).toBe(true);
    expect(component.calls).toHaveLength(0);
    await component.stop();
  });

  it("请求期间禁用全部列表并拒绝重复提交", async () => {
    const { component, lists } = setup();
    let resolve!: (response: DefaultApiResponse) => void;
    component.responses = [new Promise((done) => { resolve = done; })];
    await component.start();
    const [todo, done] = lists as [HTMLElement, HTMLElement];
    const task1 = todo.firstElementChild as HTMLElement;

    const pending = move(0, task1, todo, done, 0, 1);
    await Promise.resolve();

    expect(component.calls).toHaveLength(1);
    expect(sortableState.instances.every(({ option }) => option.mock.calls.some((call) => call[0] === "disabled" && call[1] === true))).toBe(true);

    resolve(successResponse);
    await pending;
    expect(sortableState.instances.every(({ option }) => option.mock.calls.at(-1)?.[1] === false)).toBe(true);
    await component.stop();
  });
});
