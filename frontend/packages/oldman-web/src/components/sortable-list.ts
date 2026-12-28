import Sortable from "sortablejs";
import type { SortableEvent } from "sortablejs";
import "./sortable-list.scss";
import { Component, type ComponentOptions } from "../core/component/component";
import { cssEscape } from "../core/dom/helpers";

const LIST_SELECTOR = "[data-om-sortable-list]";
const ITEM_SELECTOR = "[data-om-sortable-item]";
const DEFAULT_HANDLE_SELECTOR = "[data-om-sortable-handle]";

export interface SortableListOptions extends ComponentOptions {
  group?: string;
  handle?: string | null;
}

export interface SortableMoveIntent {
  itemId: string;
  sourceList: string;
  targetList: string;
  targetPosition: number;
}

interface ListMove {
  item: HTMLElement;
  from: HTMLElement;
  to: HTMLElement;
  oldIndex: number;
  newIndex: number;
}

/**
 * 管理同一分组中的平面拖拽列表，并通过标准 data action 提交移动意图。
 *
 * 键盘用同一个把手：上下键在列表内移动一位，左右键移到相邻的列表；每按一次就提交一次，和拖动走同一条路。
 */
export class SortableList extends Component {
  static readonly componentName = "sortable-list";
  private readonly configuredGroup: string | undefined;
  private readonly configuredHandle: string | null | undefined;
  private instances: Sortable[] = [];
  private pending = false;
  private actionTrigger: HTMLButtonElement | null = null;
  private status: HTMLElement | null = null;

  constructor(root: HTMLElement, options: SortableListOptions = {}) {
    super(root, options);
    this.configuredGroup = options.group;
    this.configuredHandle = options.handle;
  }

  /** 初始化当前组件中的全部列表。 */
  override async mount(): Promise<void> {
    const group = this.configuredGroup ?? this.root.dataset.omSortableGroup;
    if (!group) throw new Error("SortableList requires data-om-sortable-group");
    const url = this.root.dataset.omSortableUrl;
    if (!url) throw new Error("SortableList requires data-om-sortable-url");

    const lists = Array.from(this.root.querySelectorAll<HTMLElement>(LIST_SELECTOR));
    if (lists.length === 0) throw new Error("SortableList requires at least one data-om-sortable-list");
    for (const list of lists) this.validateList(list);

    this.actionTrigger = this.root.ownerDocument.createElement("button");
    this.actionTrigger.type = "button";
    this.actionTrigger.hidden = true;
    this.actionTrigger.dataset.omAction = this.root.dataset.omSortableAction || "post";
    this.actionTrigger.dataset.omUrl = url;
    this.status = this.root.ownerDocument.createElement("span");
    this.status.className = "sr-only";
    this.status.setAttribute("role", "status");
    this.root.append(this.actionTrigger, this.status);

    const handle = this.configuredHandle === undefined
      ? this.root.dataset.omSortableHandle || DEFAULT_HANDLE_SELECTOR
      : this.configuredHandle;
    this.instances = lists.map((list) => new Sortable(list, {
      animation: 150,
      chosenClass: "om-sortable-chosen",
      dataIdAttr: "data-om-item-id",
      dragClass: "om-sortable-drag",
      draggable: ITEM_SELECTOR,
      fallbackOnBody: true,
      ghostClass: "om-sortable-ghost",
      group,
      ...(handle ? { handle } : {}),
      onEnd: (event) => this.handleEnd(event)
    }));
    const gripSelector = handle || ITEM_SELECTOR;
    this.on("keydown", gripSelector, (event, grip) => {
      if (grip instanceof HTMLElement) void this.handleKey(event, grip, gripSelector);
    });
  }

  /** 销毁 SortableJS 实例，避免 Turbo 页面切换后遗留监听器。 */
  override async unmount(): Promise<void> {
    for (const instance of this.instances) instance.destroy();
    this.instances = [];
    this.actionTrigger?.remove();
    this.actionTrigger = null;
    this.status?.remove();
    this.status = null;
  }

  private async handleEnd(event: SortableEvent): Promise<void> {
    const oldIndex = event.oldDraggableIndex ?? event.oldIndex;
    const newIndex = event.newDraggableIndex ?? event.newIndex;
    if (oldIndex === undefined || newIndex === undefined) return;
    if (event.from === event.to && oldIndex === newIndex) return;
    if (this.pending) {
      this.place(event.item, event.from, oldIndex);
      return;
    }
    await this.submitMove({ item: event.item, from: event.from, to: event.to, oldIndex, newIndex });
  }

  /** Move the item whose handle has the focus one place, or into the list beside its own. */
  private async handleKey(event: KeyboardEvent, grip: HTMLElement, gripSelector: string): Promise<void> {
    const item = grip.closest<HTMLElement>(ITEM_SELECTOR);
    const from = item?.closest<HTMLElement>(LIST_SELECTOR);
    if (!item || !from || event.target !== grip || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const vertical = event.key === "ArrowUp" || event.key === "ArrowDown";
    if (!vertical && event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    if (this.pending) return;

    const { ownerDocument } = this.root;
    const step = event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 1;
    const lists = Array.from(this.root.querySelectorAll<HTMLElement>(LIST_SELECTOR));
    const oldIndex = this.items(from).indexOf(item);
    const to = vertical ? from : lists[lists.indexOf(from) + step];
    if (!to) return;
    const newIndex = to === from ? oldIndex + step : Math.min(oldIndex, this.items(to).length);
    if (newIndex < 0 || (to === from && newIndex >= this.items(from).length)) return;

    this.place(item, to, newIndex);
    grip.focus();
    if (await this.submitMove({ item, from, to, oldIndex, newIndex })) this.announce(to, newIndex);
    // The focus is lost when the item is put back, or when the answer renders the lists anew: go on from the same item.
    if (ownerDocument.activeElement !== ownerDocument.body) return;
    const current = item.isConnected
      ? item
      : ownerDocument.querySelector<HTMLElement>(`${ITEM_SELECTOR}[data-om-item-id="${cssEscape(item.dataset.omItemId ?? "")}"]`);
    (current?.matches(gripSelector) ? current : current?.querySelector<HTMLElement>(gripSelector))?.focus();
  }

  /** Send one move that the page already shows; put the item back when the server does not accept it. */
  private async submitMove(move: ListMove): Promise<boolean> {
    const { item, from, oldIndex } = move;
    this.pending = true;
    this.setDisabled(true);
    try {
      const intent = this.moveIntent(move);
      if (!this.actionTrigger) throw new Error("SortableList is not mounted");
      const response = await this.runAction(this.actionTrigger, {
        params: {
          item_id: intent.itemId,
          source_list: intent.sourceList,
          target_list: intent.targetList,
          target_position: String(intent.targetPosition)
        }
      });
      if (response && response.error_code === 0) return true;
      this.place(item, from, oldIndex);
      return false;
    } catch (error) {
      this.place(item, from, oldIndex);
      if (!this.signal.aborted) this.logger.error("SortableList move failed", error);
      return false;
    } finally {
      this.pending = false;
      if (!this.signal.aborted) this.setDisabled(false);
    }
  }

  private moveIntent(move: ListMove): SortableMoveIntent {
    const itemId = move.item.dataset.omItemId;
    const sourceList = move.from.dataset.omListId;
    const targetList = move.to.dataset.omListId;
    if (!itemId || !sourceList || !targetList) {
      throw new Error("SortableList items and lists require stable IDs");
    }
    return { itemId, sourceList, targetList, targetPosition: move.newIndex };
  }

  private announce(list: HTMLElement, index: number): void {
    if (!this.status) return;
    const place = this.i18n.t("Position {position} of {total}", { position: index + 1, total: this.items(list).length });
    this.status.textContent = [list.getAttribute("aria-label"), place].filter(Boolean).join(", ");
  }

  private items(list: HTMLElement): HTMLElement[] {
    return Array.from(list.querySelectorAll<HTMLElement>(`:scope > ${ITEM_SELECTOR}`));
  }

  private place(item: HTMLElement, list: HTMLElement, index: number): void {
    const items = this.items(list).filter((candidate) => candidate !== item);
    const reference = items[index];
    if (reference) {
      list.insertBefore(item, reference);
    } else if (items.length > 0) {
      items.at(-1)!.after(item);
    } else {
      list.prepend(item);
    }
  }

  private setDisabled(disabled: boolean): void {
    this.root.toggleAttribute("data-om-sortable-pending", disabled);
    for (const instance of this.instances) instance.option("disabled", disabled);
  }

  private validateList(list: HTMLElement): void {
    if (!list.dataset.omListId) throw new Error("SortableList lists require data-om-list-id");
    for (const item of list.querySelectorAll<HTMLElement>(`:scope > ${ITEM_SELECTOR}`)) {
      if (!item.dataset.omItemId) throw new Error("SortableList items require data-om-item-id");
    }
  }
}
