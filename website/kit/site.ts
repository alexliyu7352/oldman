/** A `path` is a page of this site, an `href` another site; `label` is a key of src/i18n/<language>.json. */
export type Link = { path: string; label: string } | { href: string; label: string };

/** What a site says to the components of the kit: the default export of its src/site.ts. */
export interface Site {
  /** Links in the header. On phones only those to pages of this site are shown. */
  navigation: Link[];
  /** Columns above the footer of the homepage. A label without a dot is a name, the same in every language. */
  footer: { title: string; links: Link[] }[];
  /** Where the 404 page leads. */
  notFound: { path: string; label: string }[];
  /** The page linked from the note on pages that nobody has checked; a site without such pages leaves it out. */
  unverified?: { href: string; label: string };
}
