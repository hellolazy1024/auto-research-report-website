/// <reference types="vite/client" />


declare module "virtual:group-research-validator" {
  const validate: (data: unknown) => boolean;
  export default validate;
}

declare module "virtual:aclgraph-summary" {
  const summary: { problems: number; papers: number; prs: number };
  export default summary;
}

declare module "virtual:topic-directory-stats" {
  const stats: ReturnType<typeof import("./pages/topic-directory-stats").getTopicDirectoryStats>;
  export default stats;
}

declare module "virtual:topic-directory-index" {
  const index: import("./pages/topic-directory-model").DirectoryIndex | undefined;
  export default index;
}
