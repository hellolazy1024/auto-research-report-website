// Run explicitly with the same Chromium installation used by the snapshot publisher.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { cp, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromium } from "playwright-core";
import { createServer } from "vite";
import { isPinnedPublicRoute, preservedPublicVersion, previousPublicIndex, sha256 } from "../public-feedback-release.mjs";

const exec = promisify(execFile);
const root = fileURLToPath(new URL("../../", import.meta.url));
const route = "/topics/feedback-acceptance";
const historyPath = "/topics/pinned-acceptance";
const oldVersion = "a".repeat(64), newVersion = "b".repeat(64);
const pinnedRoute = `${historyPath}?view=report&version=${oldVersion}`;
const editionRoute = `${pinnedRoute}&edition=2026-11-18`;
const newPinnedRoute = `${historyPath}?view=report&version=${newVersion}`;
const groupVersion = "c".repeat(64), groupAlias = "d".repeat(64), currentGroupVersion = "e".repeat(64);
const groupRoutes = [groupVersion, groupAlias].map(version => "/group-mods?snapshot=" + version);
function groupFixture() {
  return { schemaVersion: 1, currentSnapshotId: currentGroupVersion, modSearchIndex: [],
    snapshots: [groupVersion, currentGroupVersion].map(snapshotId => ({ snapshotId, previousSnapshotId: null,
      bundlePath: "versions/" + snapshotId + "/bundle.json", bundleSha256: "f".repeat(64),
      asOf: "2026-12-09", isBaseline: snapshotId === groupVersion,
      ...(snapshotId === groupVersion ? { aliases: [groupAlias] } : {}),
      counts: { mods: 0, supportedMods: 0, relations: 0, questions: 0, reviewNeeded: 0 } })) };
}
const historyCss = ".history-figure { display:block; width:120px; height:80px; fill:rgb(180, 20, 30); }";
function historyFixture() {
  const content = { text: "固定版本中的首段。", second: "固定版本中的第二段。", context: "固定图形上下文", shape: "square", graphic: true, reversed: false };
  return { links: [historyPath, pinnedRoute, editionRoute, ...groupRoutes], appendix: [],
    groups: { [groupVersion]: { version: groupVersion }, [currentGroupVersion]: { version: currentGroupVersion } },
    current: { ...content, text: "当前页首版。" },
    versions: { [oldVersion]: { ...content, version: oldVersion }, [newVersion]: { ...content, version: newVersion, text: "新固定版本的正文。" } } };
}
const shell = `
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Route, Routes, useSearchParams } from "react-router-dom";
import TopicPages from "./pages/TopicPages";
import { PageContentFeedback, PinnedPublicPage } from "./pages/PageContentFeedback";
import "./base.css";
import history from "./publication-history-fixture.json";
import "./publication-history-fixture.css";
function Topics() {
  const [index, setIndex] = useState();
  useEffect(() => { fetch("/word-reports/topics.json").then(r => r.json()).then(setIndex); }, []);
  return <TopicPages index={index}/>;
}
function HistoricalReader() {
  const [params, setParams] = useSearchParams();
  const content = history.versions[params.get("version")] ?? history.current;
  useEffect(() => { if (content.redirect) setParams({}, { replace: true }); }, [content, setParams]);
  if (content.error) return <article><h1>固定报告加载失败</h1><p role="alert">正文暂时不可用</p></article>;
  const paragraphs = [content.text, content.second];
  if (content.reversed) paragraphs.reverse();
  return <article data-public-reader-kind={content.missingIdentity ? undefined : "topic"}
    data-public-reader-id="pinned-acceptance" data-public-reader-version={content.version}>
    <h1>固定报告{params.has("edition") ? " · 独立旧版" : ""}</h1>
    <h2>{content.context}</h2>{paragraphs.map((text, i) => <p key={i}>{text}</p>)}
    {content.graphic && <svg className="history-figure" role="img" aria-label="固定版本图形" viewBox="0 0 120 80">
      <rect x="0" y="0" width={content.shape === "square" ? 120 : 60} height="80"/>
    </svg>}
    <details><summary>当前取材附录</summary>{history.appendix.map(text => <p key={text}>{text}</p>)}</details>
  </article>;
}
function GroupReader() {
  const [params] = useSearchParams();
  const [index, setIndex] = useState();
  useEffect(() => { fetch("/group-research/index.json").then(r => r.json()).then(setIndex).catch(() => setIndex(null)); }, []);
  const requested = params.get("snapshot") ?? index?.currentSnapshotId;
  const row = index?.snapshots.find(row => row.snapshotId === requested || row.aliases?.includes(requested));
  const loaded = row && history.groups[row.snapshotId];
  if (!row || row.withdrawn || !loaded || loaded.version !== row.snapshotId || history.groupError)
    return <article><h1>组内历史快照</h1><p role="alert">快照不可用</p></article>;
  return <article data-public-reader-kind="group" data-public-reader-id="/group-mods"
    data-public-reader-version={requested}><h1>组内历史快照</h1><p>经过目录身份核对的独立快照正文。</p></article>;
}
function Landing() {
  return <><h1>公开阅读</h1><nav>{history.links.map(path => <a key={path} href={"#" + path}>{path}</a>)}</nav></>;
}
createRoot(document.getElementById("root")).render(<HashRouter><main id="main-content"><Routes>
  <Route path="/topics/pinned-acceptance" element={<HistoricalReader/>}/>
  <Route path="/group-mods" element={<GroupReader/>}/>
  <Route path="/topics/:topicId" element={<Topics/>}/>
  <Route path="/feedback-source/:id" element={<PinnedPublicPage/>}/>
  <Route path="*" element={<Landing/>}/>
</Routes></main><PageContentFeedback/></HashRouter>);
`;

test("only explicit public report versions and group snapshots are pinned", () => {
  for (const value of [pinnedRoute, editionRoute, `/reports/2026-12-09?version=${oldVersion}`,
    `/group-mods?snapshot=${oldVersion}`, `/group-mods/adm?view=overview&snapshot=${oldVersion}`])
    assert.equal(isPinnedPublicRoute(value), true, value);
  for (const value of [historyPath, `${historyPath}?version=${oldVersion}`, `${historyPath}?view=analysis&version=${oldVersion}`,
    `/workbench?version=${oldVersion}`, `https://elsewhere.invalid${pinnedRoute}`, `//elsewhere.invalid${pinnedRoute}`,
    `/${"../"}topics/pinned-acceptance?view=report&version=${oldVersion}`, `${pinnedRoute}#fragment`,
    `/reports/latest?version=${oldVersion}`, `/reports?version=${oldVersion}`, `/group-mods?snapshot=latest`,
    `${pinnedRoute}&version=${oldVersion}`, `/group-mods?snapshot=${oldVersion}&snapshot=${newVersion}`,
    `/group-mods?snapshot=${oldVersion.toUpperCase()}`, `/group-mods?snapshot=${oldVersion.slice(1)}`])
    assert.equal(isPinnedPublicRoute(value), false, value);
});

test("previous publication accepts a first run but rejects partial, corrupt and malformed manifests", async () => {
  const dir = await mkdtemp(join(tmpdir(), "feedback-index-test-"));
  const folder = join(dir, "public/feedback-pages");
  const indexBytes = Buffer.from(JSON.stringify({ [pinnedRoute]: "c".repeat(64) }) + "\n");
  const receipt = { inputs: "d".repeat(64), index: sha256(indexBytes) };
  try {
    assert.deepEqual(await previousPublicIndex(dir), {});
    await mkdir(folder, { recursive: true });
    await writeFile(join(folder, "index.json"), indexBytes);
    await assert.rejects(previousPublicIndex(dir), /Incomplete previous/);
    await rm(join(folder, "index.json"));
    await writeFile(join(folder, "release.json"), JSON.stringify(receipt));
    await assert.rejects(previousPublicIndex(dir), /Incomplete previous/);
    await writeFile(join(folder, "index.json"), indexBytes);
    assert.deepEqual(await previousPublicIndex(dir), JSON.parse(indexBytes));
    await writeFile(join(folder, "index.json"), Buffer.concat([indexBytes, Buffer.from(" ")]));
    await assert.rejects(previousPublicIndex(dir), /does not match its receipt/);
    await writeFile(join(folder, "index.json"), indexBytes);
    await writeFile(join(folder, "release.json"), JSON.stringify({ ...receipt, inputs: "not-a-hash" }));
    await assert.rejects(previousPublicIndex(dir), /does not match its receipt/);
    for (const malformed of [[], null, 7, { [pinnedRoute]: "../../unsafe" }, { [pinnedRoute]: null }]) {
      const bytes = Buffer.from(JSON.stringify(malformed));
      await writeFile(join(folder, "index.json"), bytes);
      await writeFile(join(folder, "release.json"), JSON.stringify({ ...receipt, index: sha256(bytes) }));
      await assert.rejects(previousPublicIndex(dir), /Invalid previous public publication index/);
    }
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test("historical reuse distinguishes rendering noise, real content updates and incomplete captures", async t => {
  const dir = await mkdtemp(join(tmpdir(), "feedback-history-test-"));
  const folder = join(dir, "public/feedback-pages");
  // Unit data deliberately does not use a browser; the test below captures real PNGs.
  const mediaBytes = Buffer.from("archived-image-bytes");
  const media = sha256(mediaBytes), capturedMedia = sha256("new-renderer-pixels");
  const old = { page: "topics-pinned-acceptance", route: pinnedRoute, title: "固定报告", blocks: [
    { text: "首段原文", context: "章节" },
    { text: "图形", context: "章节", fingerprint: "e".repeat(64), media },
  ] };
  const bytes = Buffer.from(JSON.stringify(old) + "\n"), version = sha256(bytes);
  const edition = { ...old, route: editionRoute };
  const editionBytes = Buffer.from(JSON.stringify(edition) + "\n"), editionVersion = sha256(editionBytes);
  const index = { [pinnedRoute]: version, [editionRoute]: editionVersion };
  const captured = () => ({ ...structuredClone(old), blocks: old.blocks.map(block => block.media ? { ...block, media: capturedMedia } : { ...block }) });
  try {
    await mkdir(join(folder, "documents"), { recursive: true });
    await mkdir(join(folder, "media"));
    await writeFile(join(folder, "documents", version + ".json"), bytes);
    await writeFile(join(folder, "documents", editionVersion + ".json"), editionBytes);
    await writeFile(join(folder, "media", media + ".png"), mediaBytes);
    const indexBefore = structuredClone(index);
    const current = captured(), currentBefore = structuredClone(current);
    assert.equal(await preservedPublicVersion(current, index, dir), version);
    assert.deepEqual(current, currentBefore, "reuse must not edit the newly captured document or seed an image cache");
    assert.deepEqual(index, indexBefore);
    assert.equal(await preservedPublicVersion({ ...current, route: editionRoute }, index, dir), editionVersion);
    assert.equal(await preservedPublicVersion({ ...current, route: newPinnedRoute }, index, dir), null);
    assert.equal(await preservedPublicVersion({ ...current, route: historyPath }, { ...index, [historyPath]: version }, dir), null);

    for (const [name, mutate] of [
      ["title", value => { value.title += "变化"; }],
      ["source page", value => { value.page = "another-topic"; }],
      ["text", value => { value.blocks[0].text += "变化"; }],
      ["context", value => { value.blocks[0].context += "变化"; }],
      ["order", value => { value.blocks.reverse(); }],
      ["inserted block", value => { value.blocks.push({ text: "额外正文", context: "章节" }); }],
      ["fingerprint", value => { value.blocks[1].fingerprint = "f".repeat(64); }],
      ["external image URL", value => { value.blocks[1].imageUrl = "https://example.org/new.png"; }],
      ["image replaced by an explicit external URL", value => { delete value.blocks[1].media; value.blocks[1].imageUrl = "https://example.org/new.png"; }],
      ["removed graphic", value => { value.blocks.pop(); }],
      ["added media", value => { value.blocks[0].media = capturedMedia; }],
    ]) await t.test(name + " cannot be treated as rendering noise", async () => {
      const value = captured(); mutate(value);
      assert.equal(await preservedPublicVersion(value, index, dir), null, "real changes require a new archive");
    });
    // Different page metadata must not cause an unrelated archive to be reused.
    assert.equal(await preservedPublicVersion(current, { [pinnedRoute]: editionVersion }, dir), null);
    await t.test("missing image capture with unchanged graphic content fails closed", async () => {
      const value = captured(); delete value.blocks[1].media;
      await assert.rejects(preservedPublicVersion(value, index, dir), /Historical public image capture is incomplete/);
    });
    await t.test("an unrelated content update cannot hide a missing unchanged image", async () => {
      const value = captured();
      value.blocks[0].text += "合法正文修订";
      value.blocks[1].context = "合法章节调整";
      delete value.blocks[1].media;
      value.blocks.unshift({ text: "新附录说明", context: "动态取材" });
      await assert.rejects(preservedPublicVersion(value, index, dir), /Historical public image capture is incomplete/);
    });

    for (const [kind, path, original] of [
      ["document", join(folder, "documents", version + ".json"), bytes],
      ["image", join(folder, "media", media + ".png"), mediaBytes],
    ]) await t.test("missing or corrupt historical " + kind + " fails closed", async () => {
      await rm(path);
      await assert.rejects(preservedPublicVersion(captured(), index, dir), error => error.code === "ENOENT");
      await writeFile(path, "corrupt bytes");
      await assert.rejects(preservedPublicVersion(captured(), index, dir), /Historical public hash mismatch/);
      await writeFile(path, original);
    });
    assert.equal(await preservedPublicVersion(captured(), index, dir), version);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test("real publisher preserves pixels-only archives, accepts live content, and rejects incomplete sources", { timeout: 300000 }, async t => {
  const dir = await realpath(await mkdtemp(join(tmpdir(), "feedback-topic-test-")));
  let server, browser;
  async function write(path, value) {
    await mkdir(dirname(join(dir, path)), { recursive: true });
    await writeFile(join(dir, path), value);
  }
  const run = (script) => exec(process.execPath, ["scripts/" + script], { cwd: dir, timeout: 90000 });
  async function publish(description) {
    await write("public/word-reports/topics.json", JSON.stringify({ schemaVersion: 2, topics: [{
      id: "feedback-acceptance", title: "新专题验收", description, labels: {},
      coverage: { firstDay: "", lastDay: "", days: 0, prs: 0 },
      counts: { total: 0, byRepository: {} }, entries: [],
    }] }));
    await assert.rejects(run("check-public-pages.mjs"), /prepare:feedback/);
    await run("freeze-public-pages.mjs");
    await run("check-public-pages.mjs");
    return JSON.parse(await readFile(join(dir, "public/feedback-pages/index.json"), "utf8"))[route];
  }
  try {
    for (const path of ["src", "schemas", "public", "topics", "workloads", "data/group-research/inference-stage-mapping.v1.json", "index.html", "vite.config.ts", "package-lock.json", "package.json"])
      await cp(join(root, path), join(dir, path), { recursive: true,
        filter: path => !path.endsWith("feedback-pages") });
    await symlink(join(root, "node_modules"), join(dir, "node_modules"), "junction");
    await mkdir(join(dir, "scripts"));
    for (const file of ["freeze-public-pages.mjs", "check-public-pages.mjs", "check-public-reader-notes.mjs", "public-feedback-release.mjs", "local-file-upload-proxy.ts"])
      await cp(join(root, "scripts", file), join(dir, "scripts", file));
    await write("src/main.tsx", shell);
    await write("src/publication-history-fixture.json", JSON.stringify(historyFixture()));
    await write("src/publication-history-fixture.css", historyCss);
    await write("public/group-research/index.json", JSON.stringify(groupFixture()));
    await write("public/word-reports/catalog.json", JSON.stringify({ schemaVersion: 1, days: {} }));
    await write("public/word-reports/topics.json", JSON.stringify({ schemaVersion: 2, topics: [] }));
    await run("freeze-public-pages.mjs");
    await run("check-public-pages.mjs");
    const firstIndex = JSON.parse(await readFile(join(dir, "public/feedback-pages/index.json"), "utf8"));
    const oldGroupDocuments = new Map(await Promise.all(groupRoutes.map(async path => {
      assert.ok(firstIndex[path], "both canonical and alias routes must first be published");
      return [firstIndex[path], await readFile(join(dir, "public/feedback-pages/documents", firstIndex[path] + ".json"))];
    })));
    const document = async version => JSON.parse(await readFile(join(dir, "public/feedback-pages/documents", version + ".json"), "utf8"));
    const firstHistory = await document(firstIndex[pinnedRoute]);
    const originalMedia = firstHistory.blocks.find(block => block.media).media;
    const originalMediaBytes = await readFile(join(dir, "public/feedback-pages/media", originalMedia + ".png"));
    assert.notEqual(firstIndex[pinnedRoute], firstIndex[editionRoute], "edition is an independent historical URL");
    const original = "首版引文用于反馈验收。", edited = "修改后的正文同样可以选取。";
    const v1 = await publish(original);
    // A new asset directory is a publication input even when the topic keeps its URL.
    const drawing = "public/custom-topic-figures/chart.svg";
    await write(drawing, '<svg xmlns="http://www.w3.org/2000/svg"/>');
    await assert.rejects(run("check-public-pages.mjs"), /prepare:feedback/);
    await rm(join(dir, drawing));
    await run("check-public-pages.mjs");
    const material = "topics/slo-inference-execution/problems.json";
    const previous = await readFile(join(dir, material), "utf8");
    await write(material, previous + "\n");
    await assert.rejects(run("check-public-pages.mjs"), /prepare:feedback/);
    await write(material, previous);
    await run("check-public-pages.mjs");
    server = await createServer({ root: dir, base: "/", configFile: join(dir, "vite.config.ts"),
      define: { "import.meta.env.VITE_PUBLIC_SELECTION_PREVIEW": '"true"' },
      cacheDir: join(dir, ".vite-cache"),
      server: { host: "127.0.0.1", port: 0, strictPort: false, fs: { allow: [dir, join(root, "node_modules")] } }, logLevel: "error" });
    await server.listen();
    const origin = "http://127.0.0.1:" + server.httpServer.address().port;
    browser = await chromium.launch(process.env.FEEDBACK_CHROMIUM
      ? { executablePath: process.env.FEEDBACK_CHROMIUM } : process.platform === "win32" ? { channel: "msedge" } : {});
    const context = await browser.newContext();
    // This test verifies the copied versioned URL and its replay, not OS clipboard
    // permissions/focus. Keep it deterministic in headless Windows and Linux.
    await context.addInitScript(() => {
      let copied = "";
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async text => { copied = text; },
        readText: async () => copied,
      } });
    });
    await context.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    const page = await context.newPage();
    async function select(text, version, path = route, selector = "p.topic-detail-subtitle") {
      await page.goto(origin + "/#" + path);
      const paragraph = page.locator(selector).filter({ hasText: text }).first();
      await paragraph.waitFor();
      await paragraph.scrollIntoViewIfNeeded();
      await paragraph.evaluate(el => {
        const node = el.firstChild;
        getSelection().setBaseAndExtent(node, 0, node, node.length);
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
      });
      const trigger = page.getByRole("button", { name: "展开选文面板" });
      await trigger.waitFor();
      const before = await paragraph.boundingBox();
      assert.equal(await page.locator(".page-feedback-tools").count(), 0);
      // Narrow layouts require deliberate opening; the reader keeps its geometry.
      assert.equal(await page.getByRole("complementary", {name:"原文选取"}).count(), 0);
      await trigger.click();
      const tools = page.getByRole("complementary", { name: "原文选取" });
      assert.equal(await paragraph.boundingBox().then(box => box.width), before.width);
      assert.equal(await tools.locator("blockquote").textContent(), text);
      await tools.getByRole("button", { name: "复制选文链接" }).click();
      await tools.getByText("选文链接已复制").waitFor();
      const link = await page.evaluate(() => navigator.clipboard.readText());
      assert.ok(link.includes(version));
      return link;
    }
    const oldLink = await select(original, v1);
    await page.goto("about:blank");
    const updatedHistory = historyFixture();
    // The old two URLs lose all navigation links but remain independently pinned.
    updatedHistory.links = [historyPath, newPinnedRoute];
    updatedHistory.current.text = "当前页允许发布新正文。";
    await write("src/publication-history-fixture.json", JSON.stringify(updatedHistory));
    const updatedCss = historyCss.replace("180, 20, 30", "20, 40, 180");
    await write("src/publication-history-fixture.css", updatedCss);
    const v2 = await publish(edited);
    assert.notEqual(v1, v2);
    let latestIndexBytes = await readFile(join(dir, "public/feedback-pages/index.json"));
    let latestReceiptBytes = await readFile(join(dir, "public/feedback-pages/release.json"));
    const latestIndex = JSON.parse(latestIndexBytes);
    assert.equal(latestIndex[pinnedRoute], firstIndex[pinnedRoute]);
    assert.equal(latestIndex[editionRoute], firstIndex[editionRoute]);
    assert.notEqual(latestIndex[historyPath], firstIndex[historyPath]);
    const latestCurrent = await document(latestIndex[historyPath]);
    assert.ok(latestCurrent.blocks.some(block => block.text === updatedHistory.current.text));
    const currentMedia = latestCurrent.blocks.find(block => block.media).media;
    assert.notEqual(currentMedia, originalMedia, "the current renderer really produced different pixels");
    assert.ok(latestIndex[newPinnedRoute], "a new fixed version is still publishable");
    assert.ok((await document(latestIndex[newPinnedRoute])).blocks.some(block => block.text === updatedHistory.versions[newVersion].text));
    assert.deepEqual(await readFile(join(dir, "public/feedback-pages/media", originalMedia + ".png")), originalMediaBytes);
    await select(edited, v2);
    await page.goto(oldLink);
    await page.waitForFunction(quote => getSelection().toString() === quote, original);
    await page.goto(origin + "/#/feedback-source/topics-pinned-acceptance?version=" + firstIndex[pinnedRoute]);
    await page.getByRole("img", { name: "固定版本图形" }).waitFor();
    assert.ok((await page.getByRole("img", { name: "固定版本图形" }).getAttribute("src")).endsWith(originalMedia + ".png"));
    const oldPinnedText = updatedHistory.versions[oldVersion].text;
    const oldPinnedLink = await select(oldPinnedText, firstIndex[pinnedRoute],
      "/feedback-source/topics-pinned-acceptance?version=" + firstIndex[pinnedRoute], "p[data-report-pointer]");
    const firstHistoryBytes = await readFile(join(dir, "public/feedback-pages/documents", firstIndex[pinnedRoute] + ".json"));
    await page.goto("about:blank");

    let currentPinned = firstIndex[pinnedRoute];
    for (const [name, change] of [
      ["live appendix", value => { value.appendix = ["原有日报候选", "新纳入的候选仍待一手核验"]; }],
      ["report content and graphic", value => {
        Object.assign(value.versions[oldVersion], { text: "修订后的固定报告正文。", context: "修订后的章节", reversed: true, shape: "narrow" });
      }],
      ["graphic removal", value => { value.versions[oldVersion].graphic = false; }],
      ["graphic restoration", value => { value.versions[oldVersion].graphic = true; }],
    ]) await t.test("publishes " + name + " without overwriting the old archive", async () => {
      change(updatedHistory);
      await write("src/publication-history-fixture.json", JSON.stringify(updatedHistory));
      const result = await run("freeze-public-pages.mjs");
      await run("check-public-pages.mjs");
      latestIndexBytes = await readFile(join(dir, "public/feedback-pages/index.json"));
      latestReceiptBytes = await readFile(join(dir, "public/feedback-pages/release.json"));
      const published = JSON.parse(latestIndexBytes);
      assert.notEqual(published[pinnedRoute], currentPinned, "real content changes receive a new document hash");
      assert.ok(result.stdout.includes("Updated fixed-version page content: " + pinnedRoute + " " + currentPinned + " -> " + published[pinnedRoute]));
      currentPinned = published[pinnedRoute];
      const current = await document(currentPinned);
      assert.ok(current.blocks.some(block => block.text === updatedHistory.versions[oldVersion].text));
      for (const text of updatedHistory.appendix) assert.ok(current.blocks.some(block => block.text === text));
      assert.deepEqual(await readFile(join(dir, "public/feedback-pages/documents", firstIndex[pinnedRoute] + ".json")), firstHistoryBytes);
      assert.deepEqual(await readFile(join(dir, "public/feedback-pages/media", originalMedia + ".png")), originalMediaBytes);
    });
    await page.goto(oldPinnedLink);
    await page.waitForFunction(quote => getSelection().toString() === quote, oldPinnedText);
    assert.ok((await page.getByRole("img", { name: "固定版本图形" }).getAttribute("src")).endsWith(originalMedia + ".png"));
    await page.goto(oldLink);
    await page.waitForFunction(quote => getSelection().toString() === quote, original);
    await browser.close(); browser = undefined;
    await server.close(); server = undefined;

    const failures = [
      // Same SVG DOM/fingerprint, but the publisher's pixel bound refuses a new
      // media capture. Presence must not be normalized away as pixel noise.
      ["media missing", () => {}, updatedCss + ".history-figure { width:4000px; height:4000px; }", /Historical public image capture is incomplete/],
      ["media missing during a live appendix update", value => { value.appendix.push("额外合法候选不能掩盖旧图漏截图"); }, updatedCss + ".history-figure { width:4000px; height:4000px; }", /Historical public image capture is incomplete/],
      ["route redirect", value => { value.versions[oldVersion].redirect = true; }, updatedCss, /Historical public route redirected/],
      ["error page with a heading", value => { value.versions[oldVersion].error = true; }],
      ["missing loaded identity", value => { value.versions[oldVersion].missingIdentity = true; }],
      ["wrong loaded version", value => { value.versions[oldVersion].version = newVersion; }],
    ];
    for (const [name, change, css = updatedCss, error = /Historical public source is unavailable or has the wrong version/] of failures) await t.test("rejects historical " + name + " before replacing the publication", async () => {
      const changed = structuredClone(updatedHistory); change(changed);
      await write("src/publication-history-fixture.json", JSON.stringify(changed));
      await write("src/publication-history-fixture.css", css);
      await assert.rejects(run("freeze-public-pages.mjs"), error);
      assert.deepEqual(await readFile(join(dir, "public/feedback-pages/index.json")), latestIndexBytes);
      assert.deepEqual(await readFile(join(dir, "public/feedback-pages/release.json")), latestReceiptBytes);
    });
    await write("src/publication-history-fixture.json", JSON.stringify(updatedHistory));
    await write("src/publication-history-fixture.css", updatedCss);
    const publishedMedia = (await document(currentPinned)).blocks.find(block => block.media).media;
    for (const [name, path, error] of [
      ["document", "public/feedback-pages/documents/" + currentPinned + ".json", /Historical public hash mismatch/],
      ["image", "public/feedback-pages/media/" + publishedMedia + ".png", /Historical public hash mismatch/],
      ["receipt", "public/feedback-pages/release.json", /does not match its receipt/],
    ]) await t.test("rejects corrupt historical " + name + " without replacing publication files", async () => {
      const originalBytes = await readFile(join(dir, path));
      const corrupt = Buffer.from(name === "receipt" ? JSON.stringify({ inputs: "c".repeat(64), index: "d".repeat(64) }) : "corrupt archive bytes");
      try {
        // Avoid failing earlier at immutable(newCapture): independently prove
        // that reusing a historical image validates its original bytes.
        if (name === "image") await write("src/publication-history-fixture.css", updatedCss.replace("20, 40, 180", "20, 180, 40"));
        await write(path, corrupt);
        await assert.rejects(run("freeze-public-pages.mjs"), error);
        assert.deepEqual(await readFile(join(dir, "public/feedback-pages/index.json")), latestIndexBytes);
        assert.deepEqual(await readFile(join(dir, "public/feedback-pages/release.json")), name === "receipt" ? corrupt : latestReceiptBytes);
      } finally {
        await write(path, originalBytes);
        await write("src/publication-history-fixture.css", updatedCss);
      }
    });
    for (const kind of ["unlisted", "load failure"]) await t.test("does not mistake a group " + kind + " for an official withdrawal", async () => {
      const index = groupFixture(), content = structuredClone(updatedHistory);
      if (kind === "unlisted") index.snapshots = index.snapshots.filter(row => row.snapshotId !== groupVersion);
      else content.groupError = true;
      try {
        await write("public/group-research/index.json", JSON.stringify(index));
        await write("src/publication-history-fixture.json", JSON.stringify(content));
        await assert.rejects(run("freeze-public-pages.mjs"), /Historical public source is unavailable or has the wrong version/);
        assert.deepEqual(await readFile(join(dir, "public/feedback-pages/index.json")), latestIndexBytes);
        assert.deepEqual(await readFile(join(dir, "public/feedback-pages/release.json")), latestReceiptBytes);
      } finally {
        await write("public/group-research/index.json", JSON.stringify(groupFixture()));
        await write("src/publication-history-fixture.json", JSON.stringify(updatedHistory));
      }
    });
    await t.test("excludes officially withdrawn canonical and alias routes while retaining their archives", async () => {
      const index = groupFixture();
      Object.assign(index.snapshots[0], { withdrawn: true, bundlePath: null, bundleSha256: null });
      await write("public/group-research/index.json", JSON.stringify(index));
      // A stale navigation link must not re-admit an officially withdrawn page.
      await write("src/publication-history-fixture.json", JSON.stringify({ ...updatedHistory, links: [...updatedHistory.links, ...groupRoutes] }));
      const result = await run("freeze-public-pages.mjs");
      await run("check-public-pages.mjs");
      const published = JSON.parse(await readFile(join(dir, "public/feedback-pages/index.json")));
      for (const path of groupRoutes) {
        assert.equal(Object.hasOwn(published, path), false);
        assert.ok(result.stdout.includes("Excluded withdrawn public route: " + path + " " + firstIndex[path]));
        assert.ok(!result.stdout.includes("Capture " + path + "\n"), "withdrawn routes must not be captured as error pages");
      }
      assert.ok(result.stdout.includes("group-research/index.json marks this snapshot withdrawn; previous archive retained"));
      assert.equal(published[pinnedRoute], currentPinned, "withdrawal does not disturb other historical pages");
      for (const [version, bytes] of oldGroupDocuments)
        assert.deepEqual(await readFile(join(dir, "public/feedback-pages/documents", version + ".json")), bytes);
      assert.deepEqual(await readFile(join(dir, "public/feedback-pages/media", originalMedia + ".png")), originalMediaBytes);
    });
  } finally {
    await browser?.close();
    await server?.close();
    await rm(dir, { recursive: true, force: true });
  }
});
