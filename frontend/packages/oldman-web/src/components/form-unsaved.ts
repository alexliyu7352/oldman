import type { Component } from "../core/component/component";
import { HISTORY_BACK_SELECTOR, isHistoryBackClick } from "../core/runtime/history-back";

const WARNED_FORM_SELECTOR = "form[data-om-form-warn-unsaved]";
const FIRST_TOUCH_EVENTS = ["pointerdown", "keydown", "beforeinput", "dragenter"] as const;

/**
 * Have the browser ask before the page is left while a form marked data-om-form-warn-unsaved holds unsaved values.
 *
 * 比较的基准是使用者第一次碰到表单那一刻的值，不是组件挂载时的：富文本、远程下拉这类控件在挂载过程中会改写
 * 自己的值，那不是使用者填的。焦点不算“碰到”：脚本也会移动焦点。只换 Turbo Frame 的链接和取消按钮（它在 Turbo 的历史里
 * 后退）都不会触发 beforeunload，所以有没保存的内容时让浏览器自己打开这个链接，询问也由浏览器来做。
 */
export class UnsavedChanges {
  private readonly saved = new Map<HTMLFormElement, string>();
  // The forms that the visitor has not touched since they were sent.
  private readonly untouched = new WeakSet<HTMLFormElement>();

  constructor(component: Component) {
    const root = component.root;
    if (!root.matches(WARNED_FORM_SELECTOR) && !root.querySelector(WARNED_FORM_SELECTOR)) return;

    for (const type of FIRST_TOUCH_EVENTS) {
      component.on(type, WARNED_FORM_SELECTOR, (_event, form) => {
        if (!(form instanceof HTMLFormElement)) return;
        this.untouched.delete(form);
        if (!this.saved.has(form)) this.saved.set(form, formValues(form));
      });
    }
    component.listen<BeforeUnloadEvent>(window, "beforeunload", (event) => {
      if (this.changedForms().length === 0) return;
      event.preventDefault();
      event.returnValue = true;
    });
    // Captured, before Turbo's own listeners: they would start loading the frame.
    component.listen(document, "turbo:click", (event) => {
      const link = event.target;
      if (!(link instanceof Element) || !this.changedForms().some((form) => replacesForm(link, form))) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, { capture: true });
    component.listen<MouseEvent>(document, "click", (event) => {
      const link = event.target instanceof Element ? event.target.closest(`a[href]${HISTORY_BACK_SELECTOR}`) : null;
      if (link && isHistoryBackClick(event) && this.changedForms().length > 0) event.stopImmediatePropagation();
    }, { capture: true });
  }

  /** The form is sent now. Returns what a success saves; nothing for a form that is not watched, or not touched yet. */
  send(form: HTMLFormElement): string | undefined {
    if (!this.saved.has(form)) return undefined;
    this.untouched.add(form);
    return formValues(form);
  }

  /**
   * What was sent is saved: nothing to ask about while the form holds it.
   *
   * 送出后使用者没有再碰过表单时，表单里和送出时不同的值都是响应写进去的，也算已保存；碰过就只认送出的值。
   */
  markSaved(form: HTMLFormElement, sent: string | undefined): void {
    if (sent !== undefined) this.saved.set(form, this.untouched.has(form) ? formValues(form) : sent);
  }

  private changedForms(): HTMLFormElement[] {
    return Array.from(this.saved).flatMap(([form, values]) => form.isConnected && formValues(form) !== values ? [form] : []);
  }
}

/**
 * What the form would submit, without the CSRF token, which each rendering of the form changes.
 *
 * 没有选文件的上传框也会给出一个空文件，它的修改时间是读取的那一刻，不能拿来比较。
 */
function formValues(form: HTMLFormElement): string {
  return JSON.stringify(Array.from(new FormData(form))
    .filter(([name]) => name !== "csrfmiddlewaretoken")
    .map(([name, value]) => [name, value instanceof File ? value.name && [value.name, value.size, value.lastModified] : value]));
}

/** Whether following the link replaces the form: its target is the whole page, or a frame around the form. */
function replacesForm(link: Element, form: HTMLFormElement): boolean {
  const ownFrame = link.closest("turbo-frame");
  const name = link.getAttribute("data-turbo-frame") || ownFrame?.getAttribute("target") || "_self";
  const frame = name === "_self" ? ownFrame : document.getElementById(name);
  return !frame || frame.contains(form);
}
