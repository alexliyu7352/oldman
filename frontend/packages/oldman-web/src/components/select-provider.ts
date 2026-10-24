/**
 * Select 和 Autocomplete 共用的远程 provider 协议工具。
 *
 * 这两个组件走同一套后端协议，`autocomplete.ts` 本来就从 `select.ts` import
 * `normalizeSelectOptions`。解析共用了，判定和合并却各抄了一份，而且**已经分叉**：
 * select 的 `deduplicateOptions` 合并时保留 `selected`（分页追加不能丢掉已选中项），
 * autocomplete 的那份先到先得、后来的整条丢弃。这里收敛到前者。
 *
 * 只收敛纯函数。两个组件的请求管线**没有**合并：Select 挂在 Choices 的下拉里、用
 * `listen(button)` 绑分页按钮；Autocomplete 自己渲染列表、用事件委托。强行统一
 * 只会造出一个带两套分支的抽象。
 */

import { cssEscape } from "../core/dom/helpers";
import type { SelectOption } from "./select";

/** 连续输入合并成一次远程查询的延迟。 */
export const REMOTE_SEARCH_DELAY_MS = 150;

/** 判断响应是否符合后端 provider 的分页协议。 */
export function isProviderResponse(input: unknown): input is { more: boolean; results: unknown[] } {
  if (typeof input !== "object" || input === null) return false;
  const candidate = input as { more?: unknown; results?: unknown };
  return Array.isArray(candidate.results) && typeof candidate.more === "boolean";
}

/**
 * 按 value 合并分页结果，保留任一侧的 `selected`。
 *
 * 保留 selected 是必须的：编辑表单里已选中的值可能出现在第二页，合并时丢掉它，
 * 用户翻一次页就看到选择被清空了。
 */
export function deduplicateOptions(options: SelectOption[]): SelectOption[] {
  const unique = new Map<string, SelectOption>();
  for (const option of options) {
    const current = unique.get(option.value);
    unique.set(option.value, current ? { ...current, selected: Boolean(current.selected || option.selected) } : option);
  }
  return [...unique.values()];
}

type DependentControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

function splitNames(names: string | null): string[] {
  return (names ?? "").split(",").map((name) => name.trim()).filter(Boolean);
}

/**
 * 白名单依赖字段和页面上对应的控件，每项是 [声明名, 控件]。
 *
 * 声明名（`data-om-select-dependent-fields`）是签名里的名字，也是发给 provider 的 `depends[名]`；
 * 控件按输入名找。表单带前缀或字段在子表单里时两者不同（`edit-country_id`、`location-country_id`），
 * 后端把每个声明名解析成输入名，按同样顺序写在 `inputs`（`data-om-select-dependent-inputs`）；
 * 没有给出时输入名就是声明名。
 */
export function dependentControls(root: HTMLElement, fields: string | null, inputs: string | null): Array<[string, DependentControl]> {
  const inputNames = splitNames(inputs);
  const container = root.closest("form") ?? root;
  return splitNames(fields).flatMap((field, index): Array<[string, DependentControl]> => {
    const control = container.querySelector<DependentControl>(`[name="${cssEscape(inputNames[index] ?? field)}"]`);
    return control ? [[field, control]] : [];
  });
}

/** 读取白名单依赖字段的当前值，按声明名返回，空值不提交。 */
export function dependentValues(root: HTMLElement, fields: string | null, inputs: string | null): Array<[string, string]> {
  return dependentControls(root, fields, inputs).flatMap(([field, control]): Array<[string, string]> => {
    const value = control instanceof HTMLSelectElement && control.multiple
      ? Array.from(control.selectedOptions).map((option) => option.value).filter(Boolean).join(",")
      : control.value;
    return value === "" ? [] : [[field, value]];
  });
}
