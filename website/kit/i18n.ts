// The texts of a site outside of its pages: the homepage, the header and footer, the 404 page.

import { TEXTS } from "virtual:docs-kit";

/** Address prefixes of the languages other than the default one. */
export const PREFIXES = Object.keys(TEXTS).filter(Boolean);

/** The texts of one language. `locale` is its address prefix, undefined for the default language. A missing text stops the build. */
export const translator =
  (locale: string | undefined) =>
  (key: string): string => {
    const text = TEXTS[locale ?? ""][key];
    if (text === undefined) throw new Error(`src/i18n has no text "${key}" for the language "${locale ?? "(default)"}"`);
    return text;
  };

/** The address of a page of this site in one language. */
export const localized = (locale: string | undefined, path: string): string =>
  locale ? `/${locale}${path === "/" ? "" : path}` : path;
