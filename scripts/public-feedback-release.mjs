import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

const root = fileURLToPath(new URL("../", import.meta.url));
export const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const digest = /^[a-f0-9]{64}$/;

export function isPinnedPublicRoute(route) {
  if (typeof route !== "string" || !route.startsWith("/") || route.startsWith("//")) return false;
  const url = new URL(route, "https://reader.invalid");
  if (url.hash || url.pathname !== route.split("?")[0]) return false;
  const name = /^\/group-mods(?:\/[a-z0-9-]+)?$/.test(url.pathname) ? "snapshot" :
    /^\/reports\/\d{4}-\d{2}-\d{2}$/.test(url.pathname) ||
    (/^\/topics\/[a-z0-9-]+$/.test(url.pathname) && url.searchParams.get("view") === "report")
      ? "version" : null;
  return name !== null && url.searchParams.getAll(name).length === 1 &&
    digest.test(url.searchParams.get(name) ?? "");
}

// Input files may legitimately have changed since publication; the old index and
// its receipt must still agree before they can define historical URL identities.
export async function previousPublicIndex(base = root) {
  const dir = join(base, "public/feedback-pages");
  const optional = async name => readFile(join(dir, name)).catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  const [bytes, receiptBytes] = await Promise.all([optional("index.json"), optional("release.json")]);
  if (!bytes && !receiptBytes) return {};
  if (!bytes || !receiptBytes) throw Error("Incomplete previous public publication");
  const receipt = JSON.parse(receiptBytes);
  if (receipt.index !== sha256(bytes) || !digest.test(receipt.inputs ?? ""))
    throw Error("Previous public publication index does not match its receipt");
  const index = JSON.parse(bytes);
  if (!index || Array.isArray(index) || typeof index !== "object" ||
      Object.values(index).some(value => typeof value !== "string" || !digest.test(value)))
    throw Error("Invalid previous public publication index");
  return index;
}

export async function verifiedPreviousPublicDocument(version, base = root) {
  const verified = async (folder, hash, extension) => {
    if (typeof hash !== "string" || !digest.test(hash)) throw Error("Invalid historical public digest");
    const path = join(base, "public/feedback-pages", folder, hash + extension);
    const bytes = await readFile(path);
    if (sha256(bytes) !== hash) throw Error("Historical public hash mismatch: " + path);
    return bytes;
  };
  const previous = JSON.parse(await verified("documents", version, ".json"));
  if (!Array.isArray(previous.blocks) || !previous.blocks.length)
    throw Error("Invalid historical public document: " + version);
  for (const block of previous.blocks) {
    if (Object.hasOwn(block, "media")) await verified("media", block.media, ".png");
  }
  return previous;
}

// Preserve the historical archive, not the pixels of today's renderer. Never
// infer cross-page image equality from a DOM fingerprint (CSS is not in it).
export async function preservedPublicVersion(document, previousIndex, base = root) {
  const version = previousIndex[document.route];
  if (!isPinnedPublicRoute(document.route) || version === undefined) return null;
  const previous = await verifiedPreviousPublicDocument(version, base);
  // A live appendix can change independently of an existing figure. Check each
  // retained figure before comparing whole documents so that changed text or
  // block positions cannot hide a failed screenshot of the same graphic.
  const archivedFigures = new Set(previous.blocks
    .filter(block => Object.hasOwn(block, "media") && block.fingerprint)
    .map(block => block.fingerprint));
  if (document.blocks.some(block => archivedFigures.has(block.fingerprint) &&
      !Object.hasOwn(block, "media") && !block.imageUrl))
    throw Error("Historical public image capture is incomplete: " + document.route);
  const identity = value => ({ ...value, blocks: value.blocks.map(block => {
    const copy = { ...block };
    if (Object.hasOwn(copy, "media")) copy.media = "archived-image";
    return copy;
  }) });
  if (!isDeepStrictEqual(identity(previous), identity(document))) {
    // A pinned report can have a live evidence appendix. Preserve the existing
    // content-update workflow, while keeping the prior archive available by SHA.
    return null;
  }
  return version;
}

// Track published data and reader rendering, including newly added topic modules.
// Workbench-only code, tests and generated archives do not define the public reader.
function readerFile(path) {
  if (path.startsWith("topics/")) return path.endsWith(".json");
  if (!path.startsWith("src/")) return true;
  const name = path.split("/").at(-1);
  return !/\.(?:test|spec|fixtures)\./i.test(name) &&
    !/(?:^|\/)(?:__tests__|__fixtures__)(?:\/|$)/.test(path) &&
    !/^src\/pages\/(?:workbench|auth(?:-|LoginPage|RegisterPage)|research(?:-(?:api|endpoint|polling|query)|Query|Workbench)|PageContentFeedback|SelectionFeedback|ContentFeedback|content-feedback)/i.test(path);
}

export async function readerInputs(base = root) {
  const entries = [];
  async function visit(path) {
    for (const entry of await readdir(join(base, path), { withFileTypes: true })) {
      const relative = path + "/" + entry.name;
      if (relative === "public/feedback-pages" || entry.name.startsWith(".")) continue;
      if (entry.isDirectory()) await visit(relative);
      else if (entry.isFile() && readerFile(relative)) entries.push(relative);
    }
  }
  for (const path of ["src", "public", "schemas", "topics"]) await visit(path);
  entries.push("index.html", "vite.config.ts", "package-lock.json", "scripts/freeze-public-pages.mjs",
    "scripts/public-feedback-release.mjs", "data/group-research/inference-stage-mapping.v1.json");
  const digest = createHash("sha256");
  for (const path of entries.sort()) {
    const bytes = await readFile(join(base, path));
    const content = /\.(?:[cm]?[jt]sx?|css|html|json|md|txt|ya?ml)$/i.test(path)
      ? bytes.toString("utf8").replaceAll("\r\n", "\n") : bytes;
    digest.update(path + "\0" + sha256(content) + "\n");
  }
  return digest.digest("hex");
}

export async function verifyReaderRelease(indexBytes, base = root) {
  const receipt = JSON.parse(await readFile(join(base, "public/feedback-pages/release.json"), "utf8"));
  if (receipt.index !== sha256(indexBytes) || receipt.inputs !== await readerInputs(base))
    throw Error("公开阅读内容或索引已变更。请运行 npm run prepare:feedback 并提交新快照。");
}
