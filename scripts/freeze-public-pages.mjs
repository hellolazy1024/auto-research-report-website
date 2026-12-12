// Publish snapshots only from the local, anonymous reader built from this checkout.
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, readdir, rename, rm, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { build, preview } from "vite";
import { tmpdir } from "node:os";
import { join } from "node:path";
import ts from "typescript";
import { readerInputs, previousPublicIndex, isPinnedPublicRoute, preservedPublicVersion, verifiedPreviousPublicDocument } from "./public-feedback-release.mjs";

const dir = fileURLToPath(new URL("../public/feedback-pages/", import.meta.url));
const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
async function immutable(folder, extension, bytes) {
  const digest = sha(bytes),
    path = dir + folder + "/" + digest + extension;
  await mkdir(dir + folder, { recursive: true });
  try {
    await writeFile(path, bytes, { flag: "wx" });
  } catch (e) {
    if (e.code !== "EEXIST" || !(await readFile(path)).equals(Buffer.from(bytes))) throw e;
  }
  return digest;
}
const inputs = await readerInputs();
const previousIndex = await previousPublicIndex();
const staging = await mkdtemp(join(tmpdir(), "public-feedback-"));
let server, browser;
try {
  await build({
    mode: "feedback-freeze",
    base: "/",
    define: {
      "import.meta.env.VITE_WORKBENCH_MODE": JSON.stringify("disabled"),
      "import.meta.env.VITE_PUBLIC_SELECTION_PREVIEW": JSON.stringify("false"),
      "import.meta.env.VITE_WORKBENCH_ORIGIN": JSON.stringify(""),
    },
    build: { outDir: staging },
    logLevel: "warn",
  });
  server = await preview({ base: "/", build: { outDir: staging }, preview: { host: "127.0.0.1", port: 0 } });
  const origin = "http://127.0.0.1:" + server.httpServer.address().port;
  const source = await readFile(new URL("../src/pages/public-page-dom.ts", import.meta.url), "utf8");
  const emit = (module) =>
    ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module } }).outputText;
  const { publicPageRoute } = await import(
    "data:text/javascript;base64," + Buffer.from(emit(ts.ModuleKind.ESNext)).toString("base64")
  );
  const groupIndexSource = await readFile(new URL("../src/features/group-mods/group-index.ts", import.meta.url), "utf8");
  const groupIndexModule = ts.transpileModule(groupIndexSource, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  }).outputText;
  const { validateIndex, snapshotRecord } = await import(
    "data:text/javascript;base64," + Buffer.from(groupIndexModule).toString("base64")
  );
  const json = async (path) =>
    JSON.parse(await readFile(new URL("../public/" + path, import.meta.url), "utf8"));
  const groupIndex = await json("group-research/index.json");
  validateIndex(groupIndex);
  const isWithdrawnRoute = (key) => {
    if (!isPinnedPublicRoute(key)) return false;
    const route = new URL(key, origin);
    return route.pathname.startsWith("/group-mods") &&
      snapshotRecord(groupIndex, route.searchParams.get("snapshot"))?.withdrawn === true;
  };
  browser = await chromium.launch(
    process.env.FEEDBACK_CHROMIUM
      ? { executablePath: process.env.FEEDBACK_CHROMIUM }
      : process.platform === "win32"
        ? { channel: "msedge" }
        : {},
  );
  const context = await browser.newContext({
    viewport: { width: 1366, height: 960 },
    reducedMotion: "reduce",
    serviceWorkers: "block",
    timezoneId: "Asia/Shanghai",
  });
  await context.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return url.origin === origin && !/^\/(api|auth)\//.test(url.pathname) ? route.continue() : route.abort();
  });
  await context.addInitScript({
    content: "(()=>{const exports={};" + emit(ts.ModuleKind.CommonJS) + ";window.__readerFreeze=exports;})()",
  });
  const seen = new Set(),
    queue = [],
    index = {},
    mediaCache = new Map();
  const excluded = new Set();
  const excludeWithdrawn = (key) => {
    if (!isWithdrawnRoute(key)) return false;
    if (!excluded.has(key)) {
      excluded.add(key);
      console.log("Excluded withdrawn public route:", key, previousIndex[key] ?? "(not previously published)",
        "(group-research/index.json marks this snapshot withdrawn; previous archive retained)");
    }
    return true;
  };
  for (const key of Object.keys(previousIndex)) {
    if (isWithdrawnRoute(key)) {
      await verifiedPreviousPublicDocument(previousIndex[key]);
      excludeWithdrawn(key);
    }
  }
  const add = (hash) => {
    if (typeof hash !== "string") return;
    const key = publicPageRoute(hash);
    if (key && !seen.has(key)) {
      seen.add(key);
      if (excludeWithdrawn(key)) return;
      queue.push(key);
    }
  };
  ["/", "/reports", "/contributors", "/topics", "/group-mods"].forEach(add);
  // Old fixed-version URLs remain published even when current navigation stops
  // linking to them, except explicitly withdrawn group snapshots. The rest are
  // recaptured and checked, never silently redirected.
  Object.keys(previousIndex).filter(isPinnedPublicRoute).forEach(add);
  const catalog = await json("word-reports/catalog.json");
  for (const [day, record] of Object.entries(catalog.days)) {
    add("/reports/" + day);
    for (const v of record.versions) add("/reports/" + day + "?version=" + v.sha256);
  }
  for (const topic of (await json("word-reports/topics.json")).topics) {
    add("/topics/" + topic.id);
    if (topic.report) {
      const folder = new URL("../public/word-reports/topic-reports/" + topic.id + "/", import.meta.url);
      for (const version of await readdir(folder))
        if (/^[a-f0-9]{64}$/.test(version)) add("/topics/" + topic.id + "?view=report&version=" + version);
    }
  }
  async function freeze(page, key) {
    const parsed = await page.evaluate(async () => {
      const { publicPageRoot, pageBlocks, graphicFingerprint } = window.__readerFreeze;
      document
        .querySelectorAll("[data-freeze-figure]")
        .forEach((e) => e.removeAttribute("data-freeze-figure"));
      const root = publicPageRoot();
      for (const detail of root.querySelectorAll("details")) detail.open = true;
      const rendered = pageBlocks(root);
      const blocks = await Promise.all(
        rendered.map(async (b, i) => {
          const data = { text: b.text, context: b.context };
          if (b.graphic) {
            data.fingerprint = await graphicFingerprint(b.graphic);
            if (!data.fingerprint) return null;
            if (b.graphic instanceof HTMLImageElement) {
              const url = new URL(b.graphic.currentSrc || b.graphic.src, location.href);
              if (url.origin !== location.origin) {
                data.imageUrl = url.href;
                return data;
              }
            }
            b.graphic.setAttribute("data-freeze-figure", String(i));
            data.imageIndex = i;
          }
          return data;
        }),
      );
      const links = Array.from(root.querySelectorAll('a[href*="#/"]'), (a) =>
        a instanceof HTMLAnchorElement && a.origin === location.origin ? a.hash : null,
      );
      return {
        blocks: blocks.filter(Boolean),
        title: root.querySelector("h1,h2")?.textContent?.trim() || "公开页面",
        links,
      };
    });
    if (!parsed.blocks.length) throw Error("No public source blocks: " + key);
    // External images are never fetched. Archive only pixels from the trusted site.
    for (const block of parsed.blocks) {
      if (block.imageIndex === undefined) continue;
      const graphic = page.locator('[data-freeze-figure="' + block.imageIndex + '"]').first();
      let media = mediaCache.get(block.fingerprint);
      if (!media) {
        const box = await graphic.boundingBox();
        if (box && box.width * box.height < 12000000) {
          const bytes = await graphic.screenshot({ animations: "disabled", timeout: 5000 });
          media = await immutable("media", ".png", bytes);
          mediaCache.set(block.fingerprint, media);
        }
      }
      delete block.imageIndex;
      if (media) block.media = media;
    }
    const pageId = key.split("?")[0].replace(/^\//, "").replaceAll("/", "-") || "home";
    const document = { page: pageId, route: key, title: parsed.title, blocks: parsed.blocks };
    index[key] = await preservedPublicVersion(document, previousIndex) ??
      await immutable("documents", ".json", JSON.stringify(document) + "\n");
    if (isPinnedPublicRoute(key) && previousIndex[key] && index[key] !== previousIndex[key])
      console.log("Updated fixed-version page content:", key, previousIndex[key], "->", index[key], "(previous archive retained)");
    if (!key.includes("card=")) parsed.links.forEach(add);
    // Pipeline problem-only links can render different evidence after a card closes.
    if (key.startsWith("/topics/pipeline-reordering?") && key.includes("view=analysis")) {
      const route = new URL(key, origin);
      route.searchParams.delete("card");
      if (route.searchParams.has("problem")) add(route.pathname + route.search);
      else {
        for (const id of await page.locator(".acl-problem-section[id]").evaluateAll(nodes => nodes.map(n => n.id))) {
          route.searchParams.set("problem", id.slice("problem-".length));
          add(route.pathname + route.search);
        }
      }
    }
  }
  let number = 0;
  const pages = await Promise.all(Array.from({ length: 3 }, () => context.newPage()));
  for (const page of pages) page.on("pageerror", (error) => console.error(page.url(), error.message));
  while (queue.length) {
    const batch = queue.splice(0, pages.length);
    await Promise.all(
      batch.map(async (requested, i) => {
        const page = pages[i];
        console.log("Capture", requested);
        await page.goto(origin + "/?capture=" + ++number + "#" + requested, { waitUntil: "networkidle" });
        await page
          .waitForFunction(
            () => {
              const m = document.getElementById("main-content");
              return m?.querySelector("h1,h2,h3");
            },
            {},
            { timeout: 12000 },
          )
          .catch(async (e) => {
            throw Error(
              requested + " " + (await page.locator("body").innerText()).slice(0, 240) + " " + e.message,
            );
          });
        const key = publicPageRoute(new URL(page.url()).hash);
        if (!key) throw Error("Unexpected public route: " + requested);
        if (previousIndex[requested] && isPinnedPublicRoute(requested) && key !== requested)
          throw Error("Historical public route redirected: " + requested + " -> " + key);
        if (isPinnedPublicRoute(key)) {
          const url = new URL(key, origin);
          const kind = url.pathname.startsWith("/group-mods") ? "group" : url.pathname.startsWith("/reports/") ? "daily" : "topic";
          const id = kind === "group" ? url.pathname : url.pathname.split("/").at(-1);
          const version = url.searchParams.get(kind === "group" ? "snapshot" : "version");
          // Error pages may still have a heading. Require the primary reader's
          // verified source identity rather than accepting a fallback/loading UI.
          await page.waitForFunction(({ kind, id, version }) => {
            const root = document.getElementById("main-content");
            const reader = Array.from(root?.querySelectorAll("[data-public-reader-kind]") ?? [])
              .find(node => node.getAttribute("data-public-reader-kind") === kind && node.getAttribute("data-public-reader-id") === id);
            return reader?.getAttribute("data-public-reader-version") === version;
          }, { kind, id, version }, { timeout: 12000 }).catch(() => {
            throw Error("Historical public source is unavailable or has the wrong version: " + key);
          });
        }
        if (!index[key]) await freeze(page, key);
        index[requested] = index[key];
        if (key.includes("view=analysis") && !key.includes("card=")) {
          const buttons = page.locator("button.acl-summary-card[aria-haspopup=dialog]");
          for (let n = 0; n < (await buttons.count()); n++) {
            await buttons.nth(n).evaluate((b) => b.click());
            await page.locator("dialog[open], [role=dialog][aria-modal=true]").first().waitFor();
            const card = publicPageRoute(new URL(page.url()).hash);
            if (!card?.includes("card=")) throw Error("Missing evidence card source: " + key);
            if (!index[card]) await freeze(page, card);
            await page.keyboard.press("Escape");
            await page.locator("dialog[open], [role=dialog][aria-modal=true]").waitFor({ state: "hidden" });
          }
        }
      }),
    );
  }
  if (index["/reports/" + Object.keys(catalog.days).sort().at(-1)])
    index["/reports/latest"] = index["/reports/" + Object.keys(catalog.days).sort().at(-1)];
  if (inputs !== await readerInputs()) throw Error("Public inputs changed during capture; rerun the publisher.");
  for (const route of Object.keys(previousIndex)) {
    if (isPinnedPublicRoute(route) && !excluded.has(route) && !index[route])
      throw Error("Historical public mapping is missing: " + route);
  }
  const indexBytes = JSON.stringify(Object.fromEntries(Object.entries(index).sort()), null, 2) + "\n";
  const receipt = JSON.stringify({ inputs, index: sha(indexBytes) }, null, 2) + "\n";
  // The build checks the pair, so an interrupted publication cannot pass as complete.
  for (const [name, bytes] of [["index", indexBytes], ["release", receipt]]) {
    const tmp = dir + name + "." + process.pid + ".tmp";
    await writeFile(tmp, bytes);
    await rename(tmp, dir + name + ".json");
  }
  console.log(Object.keys(index).length + " public reader views published");
} finally {
  await browser?.close();
  await server?.close();
  await rm(staging, { recursive: true, force: true });
}
