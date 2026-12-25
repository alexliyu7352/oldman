// 文档站配置。内容不在这里，也不属于这里：源是 docs/public/<语言>/，
// scripts/build-docs-site.py 把它组装成 Starlight 要的形状，侧边栏也由它生成。
//
// 外观分两层：src/theme/ 是与项目无关的版式和组件，src/brand.css 是 Oldman 自己的颜色与字体。

import { satteri } from "@astrojs/markdown-satteri";
import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";
import { SEARCH_STRINGS } from "./src/i18n/index.ts";
import sidebar from "./src/sidebar.json";
import { NAME, REPOSITORY, SITE } from "./src/site.ts";
import { tableScroll } from "./src/theme/table-scroll.ts";

export default defineConfig({
  site: SITE,
  // README（含已发布到 PyPI 与 npm 的）里的截图指向 website/static/img/，所以目录不叫 public。
  publicDir: "./static",
  // 每页写成 name.html，Cloudflare Pages 以 /name 提供。
  build: { format: "preserve" },
  trailingSlash: "never",

  markdown: {
    // 不把引号和连字符换成排版符号：文档里大量是命令和参数。
    processor: satteri({ hastPlugins: [tableScroll], features: { smartPunctuation: false } }),
  },

  integrations: [
    starlight({
      title: NAME,
      favicon: "/img/logo.svg",
      social: [{ icon: "github", label: "GitHub", href: REPOSITORY }],
      customCss: [
        "@fontsource/dm-sans/latin-400.css",
        "@fontsource/dm-sans/latin-500.css",
        "@fontsource/dm-sans/latin-600.css",
        "@fontsource/dm-sans/latin-700.css",
        "./src/theme/theme.css",
        "./src/brand.css",
      ],
      components: {
        Footer: "./src/theme/Footer.astro",
        Header: "./src/theme/Header.astro",
        PageTitle: "./src/theme/PageTitle.astro",
        ThemeSelect: "./src/theme/ThemeSelect.astro",
      },
      routeMiddleware: "./src/theme/route-data.ts",
      // 404 页在 src/pages/ 下，每种语言一份。
      disable404Route: true,

      // 键是网址里的那一段；lang 用 Starlight 自带界面译文的代码。
      defaultLocale: "root",
      locales: {
        root: { label: "English", lang: "en" },
        "zh-Hans": { label: "简体中文", lang: "zh-CN" },
        "zh-Hant": { label: "繁體中文", lang: "zh-TW" },
      },
      sidebar,
      plugins: [
        {
          name: "search-strings",
          hooks: {
            "i18n:setup": ({ injectTranslations }) => injectTranslations(SEARCH_STRINGS),
            // Starlight 要求每个插件都有这一个。
            "config:setup": () => {},
          },
        },
      ],

      expressiveCode: {
        themes: ["github-dark-default", "github-light-default"],
        defaultProps: { frame: "none" },
        frames: { extractFileNameFromCode: false },
        // markdown 代码块只有两段示例文字；按 Markdown 高亮要带上它可能嵌的全部语言，缺一个就报警告。
        shiki: { langAlias: { markdown: "txt" } },
        styleOverrides: {
          borderColor: "var(--sl-color-hairline)",
          borderRadius: "0.75rem",
          codeBackground: "var(--subtle)",
          codeFontFamily: "var(--__sl-font-mono)",
          codeFontSize: "var(--sl-text-code)",
          codeLineHeight: "1.65",
          codePaddingBlock: "0.9375rem",
          codePaddingInline: "1.125rem",
          frames: { shadowColor: "transparent" },
        },
      },
    }),
  ],
});
