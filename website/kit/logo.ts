// The brand mark as a file of its own: the favicon, and the picture at the top of a README.
// 单独的图片读不到页面的变量，所以暗色下的底色写在图片自己的样式里，跟随系统或所在页面的明暗。

import type { APIRoute } from "astro";
import { LOGO } from "virtual:docs-kit";

const DARK = "<style>@media (prefers-color-scheme: dark) { svg { --om-brand-tile: #1d293d } }</style>";

export const GET: APIRoute = () =>
  new Response(LOGO.replace(/<svg[^>]*>/, `$&${DARK}`), { headers: { "Content-Type": "image/svg+xml" } });
