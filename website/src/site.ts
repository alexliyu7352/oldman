// Oldman 自己的名字、地址和导航。src/components/ 只从这里取，不写死项目。

import type { Key } from "./i18n/index.ts";

export const NAME = "Oldman";
export const SITE = "https://oldman.go5.si";
export const REPOSITORY = "https://github.com/alexliyu7352/oldman";

/** Header links. */
export const NAVIGATION: { path: string; label: Key }[] = [
  { path: "/docs", label: "nav.docs" },
  { path: "/docs/api", label: "nav.api" },
];

/** Footer columns on the home page. A `path` is a page of this site, an `href` another site. */
export const FOOTER: { title: Key; links: ({ path: string; label: Key } | { href: string; label: Key | string })[] }[] = [
  {
    title: "footer.docs",
    links: [
      { path: "/docs/users", label: "home.guides.users.title" },
      { path: "/docs/developers", label: "home.guides.developers.title" },
      { path: "/docs/agents", label: "home.guides.agents.title" },
      { path: "/docs/api", label: "home.guides.api.title" },
    ],
  },
  {
    title: "footer.demos",
    links: [
      { href: "https://github.com/alexliyu7352/oldman-epg-dashboard", label: "home.demos.epg.name" },
      { href: "https://github.com/alexliyu7352/oldman-admin-demo", label: "home.demos.admin.name" },
      { href: "https://github.com/alexliyu7352/oldman-ops-demo", label: "home.demos.ops.name" },
    ],
  },
  {
    title: "footer.project",
    links: [
      { href: REPOSITORY, label: "GitHub" },
      { href: `${REPOSITORY}/releases`, label: "footer.releases" },
      { href: "https://pypi.org/project/oldman/", label: "PyPI" },
      { href: "https://www.npmjs.com/package/oldman-web", label: "npm" },
    ],
  },
];
