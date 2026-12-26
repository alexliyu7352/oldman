// Settings of the code blocks. In a file of its own because the homepage's <Code> can read them only from here.
// 代码块在亮、暗两种主题下都是深色，所以只有一套语法配色。标题栏是 Expressive Code 自带的，这里只定它的颜色；
// 复制按钮的位置在 src/styles/docs.css。

import { defineEcConfig } from "@astrojs/starlight/expressive-code";
import { codeTitle } from "./src/plugins/code-title.ts";

export default defineEcConfig({
  themes: ["tokyo-night"],
  // Its variables on each block instead of the page: the homepage gives one block other colours.
  themeCssRoot: ".expressive-code",
  plugins: [codeTitle()],
  defaultProps: { frame: "none" },
  frames: { extractFileNameFromCode: false },
  // markdown 代码块只有两段示例文字；按 Markdown 高亮要带上它可能嵌的全部语言，缺一个就报警告。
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
