// The Astro configuration of a documentation site. Its settings are in site.json, which stage.py reads as well.
// 这里和它引用的文件由 Node 直接加载，所以是 .js：Node 不处理 node_modules 里的 TypeScript。

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { satteri } from "@astrojs/markdown-satteri";
import starlight from "@astrojs/starlight";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "astro/config";
import { tableScroll } from "./plugins/table-scroll.js";

const read = (path) => JSON.parse(readFileSync(path, "utf8"));
/** The texts of a language: named after its address prefix, or after its tag when it has none. */
const textsOf = ({ path, tag }) => resolve("src/i18n", `${path || tag}.json`);

/**
 * What the components read, as the module `virtual:docs-kit` (its types are in virtual.d.ts).
 *
 * 各站不同的东西都从这里进组件：site.json、界面文字、标志、字体，以及站点自己的 src/site.ts。
 */
const settings = (site) => ({
  name: "docs-kit",
  resolveId: (id) => (id === "virtual:docs-kit" ? "\0virtual:docs-kit" : undefined),
  load(id) {
    if (id !== "\0virtual:docs-kit") return;
    const file = (path) => JSON.stringify(resolve(path));
    const fonts = site.languages.filter(({ font }) => font);
    return [
      `import logo from ${JSON.stringify(`${resolve(site.logo)}?raw`)};`,
      `import site from ${file("src/site.ts")};`,
      ...site.languages.map((language, index) => `import texts${index} from ${JSON.stringify(textsOf(language))};`),
      ...fonts.map(({ font }, index) => `import font${index} from ${JSON.stringify(`${font}?url&no-inline`)};`),
      "export const LOGO = logo;",
      "export const SITE = site;",
      `export const OWN_MENU = ${JSON.stringify(site.ownMenu)};`,
      `export const TEXTS = { ${site.languages.map(({ path }, index) => `${JSON.stringify(path)}: texts${index}`).join(", ")} };`,
      `export const FONTS = { ${fonts.map(({ path }, index) => `${JSON.stringify(path)}: font${index}`).join(", ")} };`,
    ].join("\n");
  },
});

/** Texts of Starlight's own that a site words differently, or that Starlight lacks: the search dialog. */
const starlightTexts = (site) =>
  Object.fromEntries(
    site.languages.map((language) => [
      language.tag,
      Object.fromEntries(Object.entries(read(textsOf(language))).filter(([key]) => /^(pagefind|page)\./.test(key))),
    ]),
  );

/**
 * The configuration of the site in the current directory.
 *
 * @param {{ mdastPlugins?: object[], components?: Record<string, string> }} [options]
 *   Markdown plugins such as `diagram`, and components of the site's own in place of the kit's.
 */
export const docsSite = ({ mdastPlugins = [], components = {} } = {}) => {
  const site = read("site.json");
  return defineConfig({
    site: site.url,
    publicDir: "./static",
    // Every page is a file name.html, which Cloudflare Pages serves at /name.
    build: { format: "preserve" },
    trailingSlash: "never",

    markdown: {
      // Quotes and dashes stay as written: the pages are full of commands and options.
      processor: satteri({ mdastPlugins, hastPlugins: [tableScroll], features: { smartPunctuation: false } }),
    },

    vite: { plugins: [tailwindcss(), settings(site)] },

    integrations: [
      starlight({
        title: site.name,
        favicon: "/img/logo.svg",
        social: [{ icon: "github", label: "GitHub", href: site.repository }],
        customCss: ["docs-kit/styles/global.css", "docs-kit/styles/fonts.css", "docs-kit/styles/theme.css"],
        components: {
          Footer: "docs-kit/components/Footer.astro",
          Head: "docs-kit/components/Head.astro",
          Header: "docs-kit/components/Header.astro",
          PageTitle: "docs-kit/components/PageTitle.astro",
          ThemeSelect: "docs-kit/components/ThemeSelect.astro",
          ...components,
        },
        routeMiddleware: "docs-kit/route-data.ts",
        // The 404 pages are in src/pages/, one for each language.
        disable404Route: true,

        // The key is the part of the address; lang is the code of Starlight's own translations.
        defaultLocale: "root",
        locales: Object.fromEntries(site.languages.map(({ path, tag, label }) => [path || "root", { label, lang: tag }])),
        sidebar: read("src/sidebar.json"),
        plugins: [
          {
            name: "texts",
            hooks: {
              "i18n:setup": ({ injectTranslations }) => injectTranslations(starlightTexts(site)),
              // Starlight wants every plugin to have this one.
              "config:setup": () => {},
            },
          },
        ],
      }),
    ],
  });
};
