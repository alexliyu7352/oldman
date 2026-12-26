/** Made by the plugin in index.js from the site's own files. */
declare module "virtual:docs-kit" {
  /** The logo as SVG. */
  export const LOGO: string;
  export const SITE: import("./site.ts").Site;
  /** The directory with a sidebar to itself, or null. */
  export const OWN_MENU: string | null;
  /** The texts of src/i18n by address prefix; the default language has the empty one. */
  export const TEXTS: Record<string, Record<string, string>>;
  /** Stylesheets of fonts that Linux desktops may lack, by address prefix. */
  export const FONTS: Record<string, string>;
}
