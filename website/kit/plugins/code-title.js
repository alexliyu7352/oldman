import { definePlugin } from "@astrojs/starlight/expressive-code";

const LANGUAGES = {
  bash: "Shell",
  css: "CSS",
  dockerfile: "Dockerfile",
  html: "HTML",
  ini: "INI",
  jinja: "Jinja",
  json: "JSON",
  nginx: "nginx",
  python: "Python",
  sh: "Shell",
  shell: "Shell",
  sql: "SQL",
  ts: "TypeScript",
  typescript: "TypeScript",
  yaml: "YAML",
};

/**
 * Gives a code block a title bar with the name of its language, unless it has a title of its own.
 *
 * 一两行的代码是命令或签名，加标题栏只是占地方；没有语言的代码块（输出、目录树）也不加。
 */
export const codeTitle = () =>
  definePlugin({
    name: "code-title",
    hooks: {
      preprocessCode: ({ codeBlock }) => {
        const { props, language } = codeBlock;
        if (codeBlock.getLines().length > 2) props.title ??= LANGUAGES[language.toLowerCase()];
        if (props.title) props.frame = "code";
      },
    },
  });
