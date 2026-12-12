/** Build a versioned, same-origin private workbench outside the Pages artifact. */
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { lstat, mkdir, readdir, readFile, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync, gunzipSync } from "node:zlib";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const digest = (value) => createHash("sha256").update(value).digest("hex");
const compareEntries = ([a], [b]) => (a < b ? -1 : a > b ? 1 : 0);
const compressibleExtensions = new Set([".html", ".js", ".mjs", ".css", ".json", ".svg", ".txt", ".xml"]);

export function isCompressibleExtension(relativePath) {
  return compressibleExtensions.has(path.extname(relativePath).toLowerCase());
}

export function deterministicGzip(buffer) {
  const compressed = gzipSync(buffer, { level: 9 });
  if (compressed.length < 10 || compressed[0] !== 0x1f || compressed[1] !== 0x8b
    || compressed[2] !== 0x08 || compressed[3] !== 0x00) {
    throw new Error("Unexpected gzip header.");
  }
  compressed.fill(0, 4, 8);
  compressed[9] = 0;
  if (Buffer.compare(gunzipSync(compressed), buffer) !== 0) throw new Error("Gzip round-trip verification failed.");
  return compressed;
}

const allowedWebsiteOrigins = new Set([
  "https://github.com/XilingGao/auto-research-report-website.git",
  "https://github.com/XilingGao/auto-research-report-website",
  "git@github.com:XilingGao/auto-research-report-website.git",
  "git@github.com:XilingGao/auto-research-report-website",
  "ssh://git@github.com:XilingGao/auto-research-report-website.git",
  "ssh://git@github.com:XilingGao/auto-research-report-website",
  "https://github.com/KazzeMaru/auto-research-report-website.git",
  "https://github.com/KazzeMaru/auto-research-report-website",
  "git@github.com:KazzeMaru/auto-research-report-website.git",
  "https://github.com/intellistream/auto-research-report-website.git",
  "https://github.com/intellistream/auto-research-report-website",
  "git@github.com:intellistream/auto-research-report-website.git",
  "git@github.com:intellistream/auto-research-report-website",
  "ssh://git@github.com/intellistream/auto-research-report-website.git",
  "ssh://git@github.com/intellistream/auto-research-report-website",
]);

export function isAllowedWebsiteOrigin(origin) {
  return typeof origin === "string" && allowedWebsiteOrigins.has(origin);
}

export async function sealBuild(directory, sourceCommit) {
  if (!/^[a-f0-9]{40}$/.test(sourceCommit)) throw new Error("A full reviewed Git SHA is required.");
  const files = new Map();
  async function visit(folder) {
    for (const item of await readdir(folder, { withFileTypes: true })) {
      const full = path.join(folder, item.name);
      const relative = path.relative(directory, full).split(path.sep).join("/");
      if (relative === "workbench-release.json" || relative === "static-encodings.json"
        || relative === "encoded" || relative.startsWith("encoded/")) {
        throw new Error("A reserved build path already exists: " + relative);
      }
      if (item.name.startsWith(".") || item.isSymbolicLink()) throw new Error("Hidden files and symlinks are forbidden.");
      if (relative.includes("\\")) throw new Error("Web assets require safe POSIX relative paths.");
      if (item.isDirectory()) { await visit(full); continue; }
      if (!item.isFile() || /\.(?:db|sqlite3?|key|pem|log)$/i.test(item.name)) {
        throw new Error("Private runtime files must not be packaged as web assets.");
      }
      files.set(relative, digest(await readFile(full)));
    }
  }
  await visit(directory);
  if (!files.has("index.html")) throw new Error("The workbench entry is missing.");
  const encodings = new Map();
  // Finish validating every original path before creating any reserved output.
  for (const [relative, identitySha256] of [...files].sort(compareEntries)) {
    if (!isCompressibleExtension(relative)) continue;
    const identity = await readFile(path.join(directory, relative));
    if (identity.length < 512) continue;
    const gzip = deterministicGzip(identity);
    if (gzip.length * 100 > identity.length * 95) continue;
    const gzipPath = `encoded/${relative}.gz`;
    const gzipSha256 = digest(gzip);
    await mkdir(path.dirname(path.join(directory, gzipPath)), { recursive: true });
    await writeFile(path.join(directory, gzipPath), gzip, { flag: "wx" });
    files.set(gzipPath, gzipSha256);
    encodings.set(relative, { identitySha256, identitySize: identity.length, gzipPath, gzipSha256, gzipSize: gzip.length });
  }
  const manifest = JSON.stringify({
    format: "research-workbench-encodings-v1", files: Object.fromEntries([...encodings].sort(compareEntries)),
  }, null, 2) + "\n";
  await writeFile(path.join(directory, "static-encodings.json"), manifest, { flag: "wx" });
  files.set("static-encodings.json", digest(manifest));
  const receipt = {
    format: "research-workbench-web-v1", mode: "workbench", api: "same-origin",
    base: "/", sourceCommit, files: Object.fromEntries([...files].sort(compareEntries)),
  };
  await writeFile(path.join(directory, "workbench-release.json"), JSON.stringify(receipt, null, 2) + "\n", { flag: "wx" });
  return receipt;
}

export async function buildWorkbench(output) {
  if (!path.isAbsolute(output) || path.parse(output).root === output) throw new Error("Use a dedicated absolute output directory.");
  try { await lstat(output); throw new Error("The output must not already exist; artifacts are immutable."); }
  catch (error) { if (error.code !== "ENOENT") throw error; }
  // Remove only Git's output newline; whitespace in the configured URL remains invalid.
  const origin = execFileSync("git", ["remote", "get-url", "origin"], { cwd: root, encoding: "utf8" }).replace(/\n$/, "");
  if (!isAllowedWebsiteOrigin(origin)) throw new Error("Unexpected website repository origin.");
  const dirty = execFileSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).trim();
  if (dirty) throw new Error("Commit or isolate source changes before building a versioned workbench.");
  const source = await readFile(path.join(root, "src/pages/ResearchQuery.tsx"), "utf8");
  if (!source.includes("import.meta.env.VITE_WORKBENCH_MODE") || !source.includes("ResearchWorkbench")) {
    throw new Error("The T03 workbench build capability is missing; integrate website PR #87 first.");
  }
  const sourceCommit = execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim();
  await mkdir(path.dirname(output), { recursive: true });
  const staging = output + ".building-" + process.pid;
  await mkdir(staging, { recursive: false, mode: 0o700 });
  // Workbench mode is an explicit private build; no runtime address discovery or cross-origin proxy.
  execFileSync("npm", ["run", "build", "--", "--mode", "workbench", "--outDir", staging], {
    cwd: root, stdio: "inherit",
    env: {
      ...process.env, VITE_BASE_PATH: "/", VITE_RESEARCH_MODE: "private",
      VITE_WORKBENCH_MODE: "enabled", VITE_WORKBENCH_ORIGIN: "", VITE_RESEARCH_API_BASE: "",
      VITE_RESEARCH_API_CONFIG_URL: "", RESEARCH_API_PROXY: "",
    },
  });
  if (execFileSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).trim()) {
    throw new Error("The build changed source files; review and commit them before packaging.");
  }
  await sealBuild(staging, sourceCommit);
  await rename(staging, output);
  return { directory: output, sourceCommit, mode: "workbench", api: "same-origin", deployed: false };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (process.argv.length !== 4 || process.argv[2] !== "--output") throw new Error("Usage: node scripts/build-workbench.mjs --output /absolute/new-artifact-directory");
    console.log(JSON.stringify(await buildWorkbench(process.argv[3]), null, 2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : "Workbench build failed.");
    process.exitCode = 1;
  }
}
