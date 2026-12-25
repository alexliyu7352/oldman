import { defineCollection } from "astro:content";
import { docsLoader } from "@astrojs/starlight/loaders";
import { docsSchema } from "@astrojs/starlight/schema";

export const collections = {
  docs: defineCollection({
    // 地址就是组装好的路径。默认的规则会去掉点号，API 页（docs/api/oldman.web.auth）的地址会变。
    loader: docsLoader({ generateId: ({ entry }) => entry.replace(/\.md$/, "") }),
    schema: docsSchema(),
  }),
};
