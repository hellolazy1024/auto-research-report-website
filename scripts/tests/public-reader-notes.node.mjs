import assert from "node:assert/strict";
import { cp, mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";
import { assertPublicText, checkPublicReaderNotes } from "../check-public-reader-notes.mjs";
import { isInternalReview } from "../../src/pages/public-reader-note-policy.mjs";
import { readerInputs, sha256 } from "../public-feedback-release.mjs";

const repository = fileURLToPath(new URL("../../", import.meta.url));
const contract = JSON.parse(await readFile(new URL("../../docs/contracts/public-reader-notes/cases.json", import.meta.url), "utf8"));

test("CI uses the browser predicate for the entire cross-language contract", () => {
  for (const row of contract.cases) {
    assert.equal(isInternalReview(row.text), row.internal, row.id);
    if (row.internal) assert.throws(() => assertPublicText(row.text, row.id), /Internal review queue/, row.id);
    else assert.doesNotThrow(() => assertPublicText(row.text, row.id), row.id);
  }
});

test("production npm lifecycle wiring always runs the strict gate", async () => {
  const pkg = JSON.parse(await readFile(join(repository, "package.json"), "utf8"));
  assert.match(pkg.scripts.prebuild, /^node scripts\/check-public-pages\.mjs\b/);
  assert.match(pkg.scripts["test:scripts"], /node --test scripts\/tests\/public-reader-notes\.node\.mjs\b/);
});

test("future 2026-12-10 dirty artifacts fail real gate, prebuild and test:scripts processes", { timeout: 120000 }, async () => {
  const root = await mkdtemp(join(tmpdir(), "future-public-notes-"));
  const json = async (path, value) => {
    await mkdir(dirname(join(root, path)), { recursive: true });
    await writeFile(join(root, path), JSON.stringify(value) + "\n");
  };
  const day = "2026-12-10", version = "b".repeat(64), reportPath = `word-reports/${day}/${version}/report.json`;
  const published = JSON.parse(await readFile(join(repository, "public/word-reports/catalog.json"), "utf8")).days["2026-12-09"];
  const source = published.versions.find(row => row.sha256 === published.current);
  // Use a complete, already validated Report with real bodies and source links;
  // only its date/version and the deliberately polluted public field differ.
  const report = JSON.parse(await readFile(join(repository, "public/word-reports", source.path), "utf8"));
  const figureSource = report.sections.find(section => section.figure).figure;
  report.day = day; report.sha256 = version;
  report.intro = [[{ text: "来源 https://example.org/needs_revision-guide" }]];
  report.warnings = [];
  report.sections.find(section => section.figure).figure = `${day}/${version}/flow.png`;
  const routes = ["/", "/reports", "/topics", "/contributors", "/group-mods", `/reports/${day}`, `/reports/${day}?version=${version}`];
  const snapshot = { page: "reports-" + day, route: `/reports/${day}`, title: "未来日报", blocks: [{ text: "正文来源 https://arxiv.org/abs/2612.11762 https://github.com/example/repo", context: "未来日报" }] };
  async function seal() {
    await json("public/" + reportPath, report);
    const index = {};
    for (const route of routes) {
      const doc = route === snapshot.route ? snapshot : { ...snapshot, route,
        page: route.split("?")[0].slice(1).replaceAll("/", "-") || "home",
        blocks: [{ text: "干净原文", context: "标题" }] };
      const raw = JSON.stringify(doc) + "\n", digest = sha256(raw);
      await writeFile(join(root, "public/feedback-pages/documents", digest + ".json"), raw);
      index[route] = digest;
    }
    const indexRaw = JSON.stringify(index) + "\n";
    await writeFile(join(root, "public/feedback-pages/index.json"), indexRaw);
    // Keep hashes and the release receipt valid: only the new text predicate
    // may cause a negative exit, never an unrelated stale-receipt failure.
    await json("public/feedback-pages/release.json", { inputs: await readerInputs(root), index: sha256(indexRaw) });
  }
  const run = args => {
    const result = spawnSync(process.execPath, args, { cwd: root, encoding: "utf8", timeout: 20000,
      env: { ...process.env, npm_config_offline: "true", npm_config_update_notifier: "false", NO_COLOR: "1" } });
    assert.ifError(result.error);
    return { status: result.status, output: result.stdout + result.stderr };
  };
  const npm = [process.env.npm_execpath, join(dirname(process.execPath), "node_modules/npm/bin/npm-cli.js"),
    join(dirname(process.execPath), "../lib/node_modules/npm/bin/npm-cli.js")].find(path => path && existsSync(path));
  assert.ok(npm, "The same npm CLI used by this project must be available");
  try {
    for (const path of ["src/pages", "schemas", "topics", "scripts", "data/group-research", "public/feedback-pages/documents"])
      await mkdir(join(root, path), { recursive: true });
    for (const path of ["scripts/check-public-pages.mjs", "scripts/check-public-reader-notes.mjs", "scripts/public-feedback-release.mjs", "src/pages/public-reader-note-policy.mjs"])
      await cp(join(repository, path), join(root, path));
    for (const path of ["index.html", "vite.config.ts", "package-lock.json", "scripts/freeze-public-pages.mjs", "data/group-research/inference-stage-mapping.v1.json"])
      await writeFile(join(root, path), "fixture\n");
    await json("package.json", { type: "module", scripts: {
      "test:scripts": "node scripts/check-public-reader-notes.mjs",
      prebuild: "node scripts/check-public-pages.mjs",
      build: "node -e \"console.log('BUILD_REACHED')\"",
    } });
    await json("public/word-reports/catalog.json", { schemaVersion: 1, days: { [day]: { current: version, versions: [{ sha256: version, path: `${day}/${version}/report.json`, counts: report.counts }] } } });
    await json("public/word-reports/topics.json", { topics: [] });
    await mkdir(join(root, "public/word-reports", day, version), { recursive: true });
    await cp(join(repository, "public/word-reports", figureSource), join(root, "public/word-reports", day, version, "flow.png"));
    await seal();
    for (const script of ["check-public-reader-notes.mjs", "check-public-pages.mjs"])
      assert.equal(run(["scripts/" + script]).status, 0, script + " clean control");
    for (const command of ["test:scripts", "build"]) {
      const result = run([npm, "run", command]);
      assert.equal(result.status, 0, command + " clean control");
      if (command === "build") assert.match(result.output, /BUILD_REACHED\r?\n/);
    }
    const probes = contract.cases.filter(row => ["audit-checklist", "audit-pending", "audit-zero-width", "standalone-revision", "github-identity", "arxiv-identity"].includes(row.id));
    for (const row of probes) {
      for (const surface of ["intro", "warnings", "blocks"]) {
        report.intro[0][0].text = "干净读者说明"; report.warnings = []; snapshot.blocks[0].text = "正文";
        if (surface === "intro") report.intro[0][0].text = row.text;
        if (surface === "warnings") report.warnings = [row.text];
        if (surface === "blocks") snapshot.blocks[0].text = row.text;
        await seal();
        for (const script of ["check-public-reader-notes.mjs", "check-public-pages.mjs"]) {
          const result = run(["scripts/" + script]);
          assert.notEqual(result.status, 0, row.id + " " + surface + " " + script);
          assert.match(result.output, /Internal review queue/, "must fail for polluted text");
        }
      }
      // Execute npm lifecycle commands too, with the same production gate entry
      // points. A dirty frozen block must stop prebuild before build is reached.
      for (const command of ["test:scripts", "build"]) {
        const result = run([npm, "run", command]);
        assert.notEqual(result.status, 0, row.id + " npm " + command);
        assert.match(result.output, /Internal review queue/);
        assert.doesNotMatch(result.output, /BUILD_REACHED\n/);
      }
    }
  } finally { await rm(root, { recursive: true, force: true }); }
});

test("public artifact gate rejects queue codes, including wrapped labels", () => {
  for (const text of ["待人工审稿签字", "待人工审稿：id", "待人工审稿: id", "待人工\n审稿 \n：id",
    "upstream_alert_unresolved", "claim_not_supported", "reader_receipt_missing"])
    assert.throws(() => assertPublicText(text, "fixture"), /Internal review queue/);
  assert.doesNotThrow(() => assertPublicText("系统标记待核对 https://arxiv.org/abs/2612.11762 https://github.com/vllm-project/vllm/pull/123", "body"));
});

test("public artifact gate checks current intros, warnings and indexed frozen blocks", async () => {
  const root = await mkdtemp(join(tmpdir(), "public-notes-gate-"));
  const base = pathToFileURL(root + "/");
  const json = async (path, value) => {
    await writeFile(join(root, path), JSON.stringify(value));
  };
  try {
    await mkdir(join(root, "word-reports/day/version"), { recursive: true });
    await mkdir(join(root, "feedback-pages/documents"), { recursive: true });
    await json("word-reports/catalog.json", { days: { day: { current: "version", versions: [{ sha256: "version", path: "day/version/report.json" }] } } });
    await json("feedback-pages/index.json", { "/reports/day": "snapshot" });
    const report = { intro: [[{ text: "本期共 1 条更新。" }]], warnings: [] };
    const doc = { route: "/reports/day", blocks: [{ text: "正文", context: "标题" }] };
    const save = async () => {
      await json("word-reports/day/version/report.json", report);
      await json("feedback-pages/documents/snapshot.json", doc);
    };
    await save();
    assert.deepEqual(await checkPublicReaderNotes(base), { reports: 1, documents: 1 });
    report.intro[0][0].text = "待人工审稿：private-id";
    await save();
    await assert.rejects(checkPublicReaderNotes(base), /intro\/0/);
    report.intro[0][0].text = "干净说明";
    report.warnings.push("claim_not_supported:private-id");
    await save();
    await assert.rejects(checkPublicReaderNotes(base), /warnings\/0/);
    report.warnings = [];
    doc.blocks[0].text = "reader_receipt_missing:private-id";
    await save();
    await assert.rejects(checkPublicReaderNotes(base), /blocks\/0/);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("checked-in current daily reports and every indexed public snapshot are clean", async () => {
  await checkPublicReaderNotes();
});
