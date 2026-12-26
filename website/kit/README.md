# docs-kit

The look and the build of the documentation sites of [Oldman](https://oldman.go5.si) and [oldman-sanic](https://oldman-sanic.go5.si), on [Astro Starlight](https://starlight.astro.build/). The pages are Markdown that reads well on GitHub, one directory per language, without frontmatter; the kit turns them into a site with a menu, search, light and dark theme, and a check for links that lead nowhere.

It is not on npm. Oldman's own site uses this directory; another repository installs a commit of it:

```json
"docs-kit": "github:alexliyu7352/oldman#<full commit SHA>&path:/website/kit"
```

- Write all 40 characters of the SHA: it is what pins the content. Not every version of pnpm records an integrity hash for a package from GitHub; pnpm 9 does not.
- Pin the version of pnpm with `packageManager`. Both sites use 9.12.3. pnpm 10.34.5 and 10.34.10 leave the path out of `pnpm-lock.yaml`: `pnpm install --frozen-lockfile` then installs the root of the repository instead of the kit, without an error. After changing the version, delete `node_modules` and try that command.
- Use the `github:` form. With a `git+file:` address, pnpm 9 puts a `#` into the name of the installed directory, and Astro cannot load files from it.

The kit runs no install scripts. To update, change the SHA, run `pnpm install`, build, and look at the site.

## What a site consists of

| File | What is in it |
|---|---|
| `site.json` | The settings, read by Astro and by `stage.py` (below) |
| `astro.config.ts` | `import { docsSite } from "docs-kit"; export default docsSite();` |
| `ec.config.mjs` | `export { default } from "docs-kit/code-blocks.js";` |
| `src/content.config.ts` | `export { collections } from "docs-kit/content.ts";` |
| `src/site.ts` | Links of the header, the footer and the 404 page: `export default { ... } satisfies Site`, with the type from `docs-kit/site.ts` |
| `src/i18n/<language>.json` | All texts outside of the pages, by key. The file is named after the `path` of the language, or after its `tag` when the path is empty. A key that is used and missing stops the build. The kit uses `nav.main`, `nav.overview`, `theme.toggle`, `notFound.title` and `notFound.text`, and the texts named below with the settings that need them. Keys that begin with `pagefind.` or `page.` replace Starlight's own texts |
| `src/components/Home.astro`, `src/pages/index.astro` | The homepage |
| `src/pages/404.astro` | `NotFound` from `docs-kit/components/NotFound.astro` |
| `src/pages/[locale].astro`, `src/pages/[locale]/404.astro` | With more than one language: the same two pages for the others. Their `getStaticPaths` returns one path for each of `PREFIXES` from `docs-kit/i18n.ts` |
| `static/` | Files that are copied as they are, such as `_headers`, `robots.txt` and pictures of the homepage; Astro's usual `public/` is not used |
| `src/pages/img/logo.svg.ts` | `export { GET } from "docs-kit/logo.ts";` |

`package.json` has `astro`, `@astrojs/starlight`, `docs-kit` and the fonts named in `site.json`, and these scripts, with `python` being any Python 3.12 or later:

```json
"stage": "python node_modules/docs-kit/stage.py stage",
"check": "python node_modules/docs-kit/stage.py check",
"verify": "python node_modules/docs-kit/stage.py verify",
"dev": "pnpm run stage && astro dev",
"build": "pnpm run stage && astro build --force && pnpm run verify"
```

Write `pnpm run stage`, not `pnpm stage`, which is a command of its own since pnpm 11.

`stage` writes `src/content/docs/`, `src/assets/docs/`, `src/sidebar.json` and the `src/i18n/<language>.json` of a converted language; keep them out of git. `check` lists missing and stale translations and pages nobody has checked, `verify` the links that lead nowhere.

[Oldman's site](https://github.com/alexliyu7352/oldman/tree/main/website) is a complete example with three languages.

## site.json

Paths are relative to the directory of `site.json`, except `docs`, which is relative to `root`. Every setting is required unless it says otherwise.

| Setting | Meaning |
|---|---|
| `name`, `url`, `repository` | Name of the project, address of the site without a slash at the end, address on GitHub |
| `logo` | An SVG file. A shape filled with `var(--om-brand-tile, ...)` gets a lighter colour in the dark theme |
| `root`, `docs` | Root of the repository; the directory in it that holds one directory per language, and `images/` for the pictures of all of them |
| `source` | Directory of the language the pages are written in. A page that another language lacks is shown in this one, and `check` compares translations with it |
| `languages` | The languages, the default one first; see below |
| `sections` | Directories whose name in the menu is a text from `src/i18n`, as `"users": "home.users.title"`. Any other directory goes by the title of its README; `{}` for none |
| `ownMenu` | A directory with a menu to itself, for a long reference such as an API; `null` for none. Its pages may have names of any length |
| `markBorrowed` | Whether a page shown in another language says so at its top (text `borrowed.text`) and names the original as its canonical address |

A language:

| Setting | Meaning |
|---|---|
| `path` | First part of its addresses, such as `zh-Hans`; empty for the default language |
| `tag` | Its language tag, such as `zh-CN` |
| `label` | Its name in the language menu |
| `directory` | Its directory below `docs` |
| `width` | The longest name in the menu that stays on one line, a Chinese character counting as two; `stage` reports longer ones. 27 fits a window 1440 pixels wide |
| `font` | Optional: a stylesheet from a package, loaded on Linux desktops only, which often have no Chinese font |
| `conversion` | Optional: an OpenCC configuration such as `s2twp`. The language then has no pages of its own; they are converted from the other one with the same `directory`. Needs the Python package `opencc` |

## Options of docsSite

- `components`: components of the site in place of the kit's, as in Starlight. A line at the very end of every page is a `Footer.astro` of the site that wraps `docs-kit/components/Footer.astro` and passes the line as its content.
- `mdastPlugins`: Markdown plugins. `diagram` from `docs-kit/plugins/diagram.js` draws `mermaid` code blocks while the site is built; the site then installs `beautiful-mermaid` 1.1.3 itself.

## How pages are written

- **Title**: the first line, `# ...`.
- **Links** between pages are relative and name the file, as in `../basics/routing.md#path-parameters`.
- **Menu**: order and names come from the links in the `README.md` of each directory. A page it does not mention comes last, by its title, and `stage` says so.
- **Notices** are GitHub's: `> [!NOTE]`, `[!IMPORTANT]`, `[!TIP]`, `[!WARNING]`, `[!CAUTION]`. A first line that is all bold becomes the title.
- **Pictures** are in `<docs>/images/` and written as Markdown pictures, not as HTML, with a relative address such as `../../images/name.png`.
- **A translation** names what it was made from: `<!-- source: en/basics/routing.md @ <commit> -->`. `check` calls it stale when that file changed after the commit, or does not exist. Without the line, or in a clone that lacks the commit, the later of the two last changes decides.
- **A page taken from another project** says so, and whether it has been checked: `<!-- from: <where from>; not verified -->` or `<!-- from: <where from>; verified with <what> -->`. The site shows a note on pages that are not verified; its texts are `unverified.title` and `unverified.text`, its link is `unverified` in `src/site.ts`. Both lines may stand in one page.

## Changing the kit

`python test_stage.py` tests `stage.py`; the tests of the conversion need `opencc`. A change of the look is checked by building Oldman's site (`pnpm verify:docs` in the root of the repository) and opening it. Give a change that other sites must react to a new version in `package.json`, and say what to do in the commit message.
