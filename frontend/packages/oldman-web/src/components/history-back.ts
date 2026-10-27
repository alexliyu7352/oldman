import { Component } from "../core/component/component";
import { goBackOrFallback, HISTORY_BACK_SELECTOR, isHistoryBackClick } from "../core/runtime/history-back";

/**
 * 标准历史返回行为：优先走 Turbo 历史，缺少历史时才使用声明的 fallback。
 * 运行时在 document 上还有一条同样的兜底监听，覆盖页面尚未挂载完的那段时间；两者用同一个
 * `isHistoryBackClick` 决定接不接这次点击，挂载前后行为一致。
 *
 * 一次点击可能经过几个实例：dashboard 外壳在页面根上挂一个，模板还可以在链接外面再命名一个。
 * 已经被处理过（defaultPrevented）的点击不再处理，否则会后退两步。带修饰键或非主键的点击交给浏览器。
 */
export class HistoryBack extends Component {
  static readonly componentName = "history-back";

  override async mount(): Promise<void> {
    this.on("click", HISTORY_BACK_SELECTOR, (event, matchedElement) => {
      if (!isHistoryBackClick(event)) return;
      event.preventDefault();
      goBackOrFallback(matchedElement as HTMLElement, (url) => this.navigateToFallback(url));
    });
  }

  protected navigateToFallback(url: string): void {
    window.location.assign(url);
  }
}
