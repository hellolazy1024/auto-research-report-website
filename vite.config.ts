import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import Ajv from "ajv";
import standaloneCode from "ajv/dist/standalone/index.js";
import groupSchema from "./schemas/GroupResearch.schema.json";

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
export default defineConfig(({ mode, command, isPreview }) => {
  const localReports = mode === "docx" && command === "serve" && !isPreview;
  const pipelinePreview = mode === "pipeline" && command === "serve" && !isPreview;
  const env = loadEnv(mode, ".", "");
  const researchProxy = env.RESEARCH_API_PROXY
    ? Object.fromEntries(["/api/research", "/api/agent", "/api/notes", "/auth", "/api/session"]
      .map(prefix => [prefix, { target: env.RESEARCH_API_PROXY, changeOrigin: true }]))
    : undefined;
  if (pipelinePreview && !env.VITE_DAILY_REPORTS_DIR) {
    throw new Error("Set VITE_DAILY_REPORTS_DIR to the pipeline import --output directory.");
  }
  return {
    // Project pages serve from /<repo>/; local dev and custom domains use "/".
    base: localReports || pipelinePreview ? "/" : env.VITE_BASE_PATH || "/",
    publicDir: pipelinePreview ? env.VITE_DAILY_REPORTS_DIR : localReports ? "../work/docx-preview" : "public",
    plugins: [react(), groupValidator],
    build: { rollupOptions: { input: { workbench: "index.html", workloads: "workloads/index.html" } } },
    server: { port: 5173, strictPort: true, proxy: researchProxy },
    preview: { port: 5173, strictPort: true, proxy: researchProxy },
  };
});
