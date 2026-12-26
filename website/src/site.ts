// The navigation of this site, for the components of docs-kit. Labels are keys of src/i18n/.

import type { Site } from "docs-kit/site.ts";
import { repository } from "../site.json";

export default {
  navigation: [
    { path: "/docs", label: "nav.docs" },
    { path: "/docs/api", label: "nav.api" },
  ],
  notFound: [
    { path: "/docs", label: "notFound.docs" },
    { path: "/docs/api", label: "notFound.api" },
  ],
  footer: [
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
        { href: repository, label: "GitHub" },
        { href: `${repository}/releases`, label: "footer.releases" },
        { href: "https://pypi.org/project/oldman/", label: "PyPI" },
        { href: "https://www.npmjs.com/package/oldman-web", label: "npm" },
      ],
    },
  ],
} satisfies Site;
