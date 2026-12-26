// Settings of the code blocks; a site has `export { default } from "docs-kit/code-blocks.js"` in its ec.config.mjs.
// 只能放在那个文件里：首页的 <Code> 只从那里读。
// 代码块在亮、暗两种主题下都是深色，所以只有一套语法配色。标题栏是 Expressive Code 自带的，这里只定它的颜色；
// 复制按钮的位置在 styles/docs.css。

import { defineEcConfig } from "@astrojs/starlight/expressive-code";
import { codeTitle } from "./plugins/code-title.js";

export default defineEcConfig({
  themes: ["tokyo-night"],
  // Its variables on each block instead of the page: the homepage gives one block other colours.
  themeCssRoot: ".expressive-code",
  plugins: [codeTitle()],
  defaultProps: { frame: "none" },
  frames: { extractFileNameFromCode: false },
  // A block of Markdown stays plain: colouring it needs every language that may be inside it, with a warning for each one missing.
  shiki: { langAlias: { markdown: "txt" } },
  styleOverrides: {
    borderColor: "var(--code-line)",
    borderRadius: "0.75rem",
    codeBackground: "var(--code)",
    codeFontFamily: "var(--__sl-font-mono)",
    codeFontSize: "var(--sl-text-code)",
    codeLineHeight: "1.7",
    codePaddingBlock: "0.9375rem",
    codePaddingInline: "1.125rem",
    uiFontSize: "0.75rem",
    uiPaddingBlock: "0.625rem",
    uiPaddingInline: "1.125rem",
    frames: {
      editorActiveTabBackground: "transparent",
      editorActiveTabBorderColor: "transparent",
      editorActiveTabForeground: "var(--color-gray-400)",
      editorActiveTabIndicatorBottomColor: "transparent",
      editorActiveTabIndicatorHeight: "0px",
      editorActiveTabIndicatorTopColor: "transparent",
      editorTabBarBackground: "var(--code)",
      editorTabBarBorderBottomColor: "var(--code-line)",
      editorTabBarBorderColor: "var(--code-line)",
      inlineButtonBorder: "transparent",
      shadowColor: "transparent",
    },
  },
});
