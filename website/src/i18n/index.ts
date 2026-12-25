// 首页、页头页尾和 404 的文字。en 与 zh-Hans 是源；zh-Hant.json 由组装脚本从 zh-Hans 转换，不进 git。

import en from "./en.json" with { type: "json" };
import hans from "./zh-Hans.json" with { type: "json" };
import hant from "./zh-Hant.json" with { type: "json" };

export type Key = keyof typeof en;

const STRINGS: Record<string, Record<Key, string>> = { "zh-Hans": hans, "zh-Hant": hant };

/** What Starlight does not translate (the search dialog) or words differently, handed to it by language tag. */
export const STARLIGHT_STRINGS = Object.fromEntries(
  Object.entries({ en, "zh-CN": hans, "zh-TW": hant }).map(([tag, strings]) => [
    tag,
    Object.fromEntries(Object.entries(strings).filter(([key]) => /^(pagefind|page)\./.test(key))),
  ]),
);

/** Address prefixes of the languages other than the default one. */
export const PREFIXES = Object.keys(STRINGS);

/** The strings of one language. `locale` is its address prefix, undefined for English. */
export const translator =
  (locale: string | undefined) =>
  (key: Key): string =>
    (locale ? STRINGS[locale] : en)[key];

/** The address of a page of this site in one language. */
export const localized = (locale: string | undefined, path: string): string =>
  locale ? `/${locale}${path === "/" ? "" : path}` : path;
