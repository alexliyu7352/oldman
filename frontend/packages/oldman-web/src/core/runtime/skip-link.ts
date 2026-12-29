import { isPlainClick } from "./history-back";

export const SKIP_LINK_SELECTOR = "[data-om-skip-link]";

/**
 * "Skip to main content": the focus moves to the place the link names, and nothing else happens.
 *
 * Turbo 把指向本页某处的链接也当成一次页面访问，会重新载入整页，填到一半的表单就没了；
 * 交给浏览器则会多一条浏览历史，之后按“取消”要退两次才离开表单。
 */
export function startSkipLink(target: Document = document): () => void {
  const handler = (event: MouseEvent): void => {
    if (!isPlainClick(event)) return;
    const link = (event.target as Element | null)?.closest?.(SKIP_LINK_SELECTOR);
    const place = link instanceof HTMLAnchorElement ? target.getElementById(link.hash.slice(1)) : null;
    if (!place) return;

    event.preventDefault();
    place.focus();
  };

  target.addEventListener("click", handler);
  return () => target.removeEventListener("click", handler);
}
