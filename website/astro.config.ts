// The settings are in site.json; README.md of docs-kit (kit/) explains them.
// 页面的源是 docs/public/<语言>/。这个站自己的只有首页、页尾那一行、文字（src/i18n/）和 src/site.ts；
// 外观、页面组件和组装脚本都在 kit/，oldman-sanic 的文档站装的是同一份。

import { docsSite } from "docs-kit";

export default docsSite({ components: { Footer: "./src/components/Footer.astro" } });
