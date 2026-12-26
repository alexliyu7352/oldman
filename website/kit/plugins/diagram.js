import { renderMermaidSVG } from "beautiful-mermaid";

/**
 * Draws a `mermaid` code block while the site is built; GitHub draws the same block itself.
 *
 * 这个包会去 Google 取字体，这里改用页面自己的。有两种写法它会画错而不提示，遇到就让构建失败。
 * 要用它的站点自己安装 beautiful-mermaid，并把它传给 docsSite({ mdastPlugins: [diagram] })。
 */
export const diagram = () => ({
  name: "diagram",
  code(node, ctx) {
    if (node.lang !== "mermaid") return;
    const lines = node.value.split("\n").map((line) => line.trim());
    const note = lines.findIndex((line) => /^note /i.test(line));
    const message = lines.findIndex((line) => line.includes("->"));
    if (note >= 0 && note < message) throw new Error(`A diagram cannot draw a note before the first message: ${lines[note]}`);
    if (lines.some((line) => /^rect /i.test(line))) throw new Error("A diagram cannot draw a colored background (rect)");
    const svg = renderMermaidSVG(node.value, {
      bg: "var(--sl-color-bg)",
      fg: "var(--sl-color-text)",
      accent: "var(--sl-color-text-accent)",
      muted: "var(--sl-color-gray-3)",
      transparent: true,
    })
      .replace(/@import url\([^)]*\);/, "")
      .replace(/font-family: 'Inter'[^;]*;/, "font-family: inherit;");
    // A block of raw HTML ends at an empty line.
    ctx.replaceNode(node, { rawHtml: `<div class="diagram not-content">${svg.replace(/\n\s*\n/g, "\n")}</div>` });
  },
});
