// The collection of pages; a site has `export { collections } from "docs-kit/content.ts"` in its src/content.config.ts.

import { defineCollection } from "astro:content";
import { z } from "astro/zod";
import { docsLoader } from "@astrojs/starlight/loaders";
import { docsSchema } from "@astrojs/starlight/schema";

export const collections = {
  docs: defineCollection({
    // The address of a page is its path; the rule built in would drop dots, as in docs/api/oldman.web.auth.
    loader: docsLoader({ generateId: ({ entry }) => entry.replace(/\.md$/, "") }),
    // Both are written by stage.py: nobody has checked the page yet; the address of the page in the language it is shown in.
    schema: docsSchema({ extend: z.object({ unverified: z.boolean().default(false), original: z.string().optional() }) }),
  }),
};
