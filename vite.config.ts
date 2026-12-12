import { defineConfig, loadEnv, type Plugin } from "vite";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { getTopicDirectoryStats } from "./src/pages/topic-directory-stats";
import { projectTopicDirectoryIndex } from "./src/pages/topic-directory-model";
import react from "@vitejs/plugin-react";
import { localFileUploadProxy } from "./scripts/local-file-upload-proxy";
import Ajv from "ajv";
import standaloneCode from "ajv/dist/standalone/index.js";
import groupSchema from "./schemas/GroupResearch.schema.json";
import { getAclGraphAnalysisStats } from "./src/pages/aclgraph-analysis";

const validatorId = "virtual:group-research-validator";
// Compile on the build/dev server; browsers execute only the generated validator.
const groupValidator = {
  name: "group-research-static-validator",
  resolveId(id: string) { if (id === validatorId) return "\0" + id; },
  load(id: string) {
    if (id !== "\0" + validatorId) return;
    const ajv = new Ajv({ strict: false, allErrors: true, code: { source: true, esm: true } });
    const code = standaloneCode(ajv, ajv.compile(groupSchema))
      .replaceAll('require("ajv/dist/runtime/ucs2length").default', "groupUcs2Length");
    if (/\brequire\s*\(/.test(code)) throw new Error("Unexpected group schema runtime dependency.");
    return 'import groupUcs2Length from "ajv/dist/runtime/ucs2length.js";\n' + code;
  },
};

const aclGraphSummaryId = "virtual:aclgraph-summary";
const aclGraphSummary = {
  name: "aclgraph-summary",
  resolveId(id: string) { if (id === aclGraphSummaryId) return "\0" + id; },
  load(id: string) {
    if (id !== "\0" + aclGraphSummaryId) return;
    const { problems, papers, prs } = getAclGraphAnalysisStats();
    return `export default ${JSON.stringify({ problems, papers, prs })};`;
  },
};

const topicDirectoryStatsId = "virtual:topic-directory-stats";
const topicDirectoryIndexId = "virtual:topic-directory-index";
function topicDirectoryData(build: boolean): Plugin {
  let root = process.cwd();
  return {
    name: "topic-directory-data",
    configResolved(config) { root = config.root; },
    resolveId(id) {
      if (id === topicDirectoryStatsId || id === topicDirectoryIndexId) return "\0" + id;
    },
    load(id) {
      if (id === "\0" + topicDirectoryStatsId) return `export default ${JSON.stringify(getTopicDirectoryStats())};`;
      if (id !== "\0" + topicDirectoryIndexId) return;
      if (!build) return "export default undefined;";
      const path = resolve(root, "public/word-reports/topics.json");
      this.addWatchFile(path);
      const index = projectTopicDirectoryIndex(JSON.parse(readFileSync(path, "utf8")));
      return `export default ${JSON.stringify(index)};`;
    },
  };
}

export default defineConfig(({ mode, command, isPreview }) => {
  const localReports = mode === "docx" && command === "serve" && !isPreview;
  const pipelinePreview = mode === "pipeline" && command === "serve" && !isPreview;
  const env = loadEnv(mode, ".", "");
  const researchProxy = env.RESEARCH_API_PROXY
    ? Object.fromEntries(["/api/research", "/api/agent", "/api/feedback", "/api/notes", "/api/admin", "/auth", "/api/session"]
      .map(prefix => [prefix, { target: env.RESEARCH_API_PROXY, changeOrigin: false }]))
    : undefined;
  if (pipelinePreview && !env.VITE_DAILY_REPORTS_DIR) {
    throw new Error("Set VITE_DAILY_REPORTS_DIR to the pipeline import --output directory.");
  }
  return {
    // Project pages serve from /<repo>/; local dev and custom domains use "/".
    base: localReports || pipelinePreview ? "/" : env.VITE_BASE_PATH || "/",
    publicDir: pipelinePreview ? env.VITE_DAILY_REPORTS_DIR : localReports ? "../work/docx-preview" : "public",
    plugins: [react(), groupValidator, aclGraphSummary, topicDirectoryData(command === "build"), localFileUploadProxy(env.RESEARCH_API_PROXY)],
    build: { rollupOptions: { input: { workbench: "index.html", workloads: "workloads/index.html" } } },
    server: { port: 5173, strictPort: true, proxy: researchProxy },
    preview: { port: 5173, strictPort: true, proxy: researchProxy },
  };
});
