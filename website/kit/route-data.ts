import { defineRouteMiddleware, type StarlightRouteData } from "@astrojs/starlight/route-data";
import { OWN_MENU } from "virtual:docs-kit";

type Entry = StarlightRouteData["sidebar"][number];
type Link = Extract<Entry, { type: "link" }>;

const links = (entries: Entry[]): Link[] => entries.flatMap((entry) => (entry.type === "link" ? [entry] : links(entry.entries)));

/** The pages in reading order. The first of a group is its overview, which goes by the group's name outside of it. */
const readingOrder = (entries: Entry[]): Link[] =>
  entries.flatMap((entry) => {
    if (entry.type === "link") return [entry];
    const [overview, ...pages] = readingOrder(entry.entries);
    return [{ ...overview, label: entry.label }, ...pages];
  });

/**
 * A reference with a sidebar to itself (`ownMenu` in site.json): it can be as long as all the other sections together.
 *
 * 组装脚本把它放在侧边栏的最后一组。在它的页面只留这一组，在别的页去掉它；上一页、下一页也只在自己这一侧走。
 */
const splitSidebar = (route: StarlightRouteData) => {
  const own = route.sidebar.at(-1);
  if (own?.type !== "group") return;
  const inside = links(own.entries).some((link) => link.isCurrent);
  route.sidebar = inside ? [own] : route.sidebar.slice(0, -1);
};

/** The page before and the page after go by the names they have in reading order. */
const nameNeighbours = (route: StarlightRouteData) => {
  const pages = readingOrder(route.sidebar);
  const current = pages.findIndex((link) => link.isCurrent);
  if (current >= 0) route.pagination = { prev: pages[current - 1], next: pages[current + 1] };
};

/**
 * Cloudflare Pages serves `name.html` at `/name` and redirects the longer
 * address, so the addresses given to search engines must be the short ones.
 */
const cleanAddresses = (route: StarlightRouteData, origin: string) => {
  for (const { attrs } of route.head)
    for (const name of ["href", "content"]) {
      const value = attrs?.[name];
      if (typeof value === "string" && value.startsWith(origin)) attrs![name] = value.replace(/(\/index)?\.html$/, "");
    }
};

/** A page shown in another language is a copy; search engines are sent to the page in the language it is written in. */
const nameOriginal = (route: StarlightRouteData, origin: string) => {
  const { original } = route.entry.data;
  if (original) for (const { attrs } of route.head) if (attrs?.rel === "canonical") attrs.href = `${origin}${original}`;
};

export const onRequest = defineRouteMiddleware(({ locals, site }) => {
  if (OWN_MENU) splitSidebar(locals.starlightRoute);
  nameNeighbours(locals.starlightRoute);
  nameOriginal(locals.starlightRoute, site!.origin);
  cleanAddresses(locals.starlightRoute, site!.origin);
});
