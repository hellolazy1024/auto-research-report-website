import test from "node:test";
import assert from "node:assert/strict";
import { readFile, writeFile, mkdtemp, mkdir, rm, access, symlink } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { normalizePrIdentity, indexDailyReport, buildCommunityCorpus, writeCommunityCorpus,
  canonicalStringify, sha256 } from "../lib/community-corpus.mjs";

const root = process.cwd();
const clock = "2026-11-26T08:00:00.000Z";
const id = (number, repo = "example/engine") => "github:" + repo + "#" + number;
const url = (number, repo = "example/engine") => "https://github.com/" + repo + "/pull/" + number;
const entry = (number, options = {}) => ({ kind: "entry", number: "V" + number,
  title: "PR " + number, workId: id(number),
  paragraphs: [[{ text: "问题：原始输入与效果条件保持完整。" }], [{ text: "来源", url: url(number) }]], ...options });
const report = (entries, day = "2026-11-01", version = "current") => ({
  schemaVersion: 1, day, sha256: version, sections: [{ key: "decode", title: "解码", blocks: entries }]
});
const pr = (number, options = {}) => ({ id: id(number), kind: "pr", decision: "included",
  title: "Material " + number, url: url(number), topics: ["reuse"], ...options });
async function put(directory, file, value) {
  await mkdir(path.dirname(path.join(directory, file)), { recursive: true });
  await writeFile(path.join(directory, file), typeof value === "string" ? value : JSON.stringify(value));
}
async function fixture(t, topicSources = [], extraPolicy = {}) {
  const directory = await mkdtemp(path.join(os.tmpdir(), "community-corpus-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const policy = { schemaVersion: 1, rulesVersion: "test/1", scope: "isolated fixture",
    daily: { catalog: "public/word-reports/catalog.json", flowIndex: "public/word-reports/flow-index.json",
      versionPolicy: "catalog_current_only" }, topicSources, exclusions: [], ...extraPolicy };
  await put(directory, "data/group-research/corpus-sources.json", policy);
  await put(directory, "public/word-reports/catalog.json", { schemaVersion: 1, days: {
    "2026-11-01": { current: "current", versions: [
      { sha256: "old", path: "2026-11-01/old/report.json" },
      { sha256: "current", path: "2026-11-01/current/report.json" }] }
  } });
  await put(directory, "public/word-reports/2026-11-01/current/report.json", report([entry(1)]));
  await put(directory, "public/word-reports/2026-11-01/old/report.json", report([entry(900)], "2026-11-01", "old"));
  await put(directory, "public/word-reports/flow-index.json", { schemaVersion: 1,
    entries: [{ day: "2026-11-01", version: "current", number: "V1", workId: id(1) }] });
  return { directory, policy, build: options => buildCommunityCorpus({ root: directory, generatedAt: clock, ...options }) };
}
const descriptor = (adapter, filename = adapter) => ({
  id: adapter, adapter, path: "materials/" + filename + ".json", include: ["fixture whitelist"], boundary: "explicit"
});

test("full GitHub identity normalizes URL variants; identical numbers in different repositories stay distinct", () => {
  const expected = { workId: "github:example/engine#12", repository: "example/engine", number: 12, url: url(12) };
  for (const value of ["github:Example/Engine#12", url(12), url(12) + "?diff=split#discussion_r1",
    url(12) + "/files", url(12) + "/commits/abcd", url(12) + ".patch", "http://GITHUB.COM/Example/Engine/pull/12/"]) {
    assert.deepEqual(normalizePrIdentity(value), expected);
  }
  assert.notEqual(normalizePrIdentity(id(12, "example/other")).workId, expected.workId);
  for (const value of ["#12", "vllm#12", "paper:arxiv:1234.56789", url(0), id("01"),
    "https://api.github.com/repos/example/engine/pulls/12", "https://github.com/example/engine/issues/12",
    "https://github.com/example/engine/blob/12/file.py", "https://github.com/example/engine/tree/12",
    "https://github.com/example/engine/commit/12", "https://github.com.evil.test/example/engine/pull/12",
    "https://user:secret@github.com/example/engine/pull/12", url(12) + "/not-a-pr-view",
    "github:example/engine#9007199254740992"]) assert.equal(normalizePrIdentity(value), null, value);
});

test("a declared main PR keeps an explicitly linked prerequisite separate, with exact original text and pointers", () => {
  const raw = entry(65103, { number: "V17", paragraphs: [
    [{ text: "问题：扫描开销。" }], [{ text: "优化方法：复用归一化。" }],
    [{ text: "在前置 #65102 的 707.5 微秒上继续减少。（" },
      { text: "主体 #65103", url: url(65103) }, { text: "、" }, { text: "前置 #65102", url: url(65102) }, { text: "）" }]
  ] });
  const result = indexDailyReport(report([raw]), { sourceFile: "daily/report.json", day: "2026-11-01", version: "current" });
  assert.equal(result.counts.entryOccurrences, 1);
  assert.equal(result.counts.mainOccurrences, 1);
  assert.equal(result.counts.explicitPrLinkOccurrences, 2);
  const main = result.records.find(row => row.observation.role === "daily_main");
  const dependency = result.records.find(row => row.identity.number === 65102);
  assert.equal(main.identity.number, 65103);
  assert.equal(dependency.observation.role, "daily_reference");
  assert.equal(dependency.observation.referenceKind, "prerequisite");
  assert.equal(dependency.observation.mainWorkId, id(65103));
  assert.equal(dependency.observation.jsonPointer, "/sections/0/blocks/0/paragraphs/2/3/url");
  assert.deepEqual(main.observation.raw, raw);
  assert.equal(main.observation.text, "问题：扫描开销。\n\n优化方法：复用归一化。\n\n在前置 #65102 的 707.5 微秒上继续减少。（主体 #65103、前置 #65102）");
  assert.equal(new URL("https://local.test" + dependency.observation.href).searchParams.get("section"), "V17");
});

test("multi-PR entries keep all declared identities; ambiguous unlabelled links do not become arbitrary mains", () => {
  const multi = entry(11, { workIds: [id(12)], paragraphs: [[{ text: "主一", url: url(11) },
    { text: "主二", url: url(12) }, { text: "对照 #13", url: url(13) }]] });
  const projected = indexDailyReport(report([multi]), { sourceFile: "a.json", day: "2026-11-01", version: "current" });
  assert.equal(projected.counts.entryOccurrences, 1);
  assert.equal(projected.counts.mainOccurrences, 2);
  assert.equal(projected.records.find(row => row.identity.number === 13).observation.referenceKind, "comparison");
  const ambiguous = { ...multi };
  delete ambiguous.workId; delete ambiguous.workIds;
  const uncertain = indexDailyReport(report([ambiguous]), { sourceFile: "a.json", day: "2026-11-01", version: "current" });
  assert.equal(uncertain.counts.mainOccurrences, 0);
  assert.equal(uncertain.records.length, 3);
  assert.ok(uncertain.records.every(row => row.observation.role === "daily_reference"));
  assert.equal(uncertain.notes[0].kind, "ambiguous_main_identity");
  const single = entry(14); delete single.workId;
  const inferred = indexDailyReport(report([single]), { sourceFile: "a.json", day: "2026-11-01", version: "current" });
  assert.equal(inferred.records[0].identity.workId, id(14));
  assert.equal(inferred.notes[0].kind, "main_inferred_from_single_link");
});

test("catalog current versions define intake; old versions, unrelated JSON and papers do not enter PR counts", async t => {
  const f = await fixture(t);
  const papers = { kind: "entry", number: "P1", title: "独立论文", workId: "paper:arxiv:2601.00001",
    paragraphs: [[{ text: "论文", url: "https://arxiv.org/abs/2601.00001" },
      { text: "代码", url: "https://github.com/example/engine/blob/main/paper.md" }]] };
  const current = report([entry(1), papers]);
  current.sections[0].blocks.push({ kind: "paragraph", parts: [{ text: "来源示意", url: "https://github.com/example/engine/issues/91" }] });
  await put(f.directory, "public/word-reports/2026-11-01/current/report.json", current);
  await put(f.directory, "materials/unlisted.json", { entries: [pr(901)] });
  const built = await f.build();
  assert.deepEqual(built.works.works.map(row => row.workId), [id(1)]);
  assert.equal(built.manifest.counts.dailyPaperEntryOccurrences, 1);
  assert.equal(built.manifest.currentReports[0].excludedVersions, 1);
  assert.ok(!built.manifest.inputs.some(input => /old\/report|unlisted/.test(input.path)));
  assert.equal(built.manifest.flowCheck.status, "matched");
});

test("missing/duplicate current pointers, version mismatches, synthetic reports and escaped paths fail before output", async t => {
  const f = await fixture(t);
  const catalogPath = "public/word-reports/catalog.json";
  const catalog = JSON.parse(await readFile(path.join(f.directory, catalogPath), "utf8"));
  catalog.days["2026-11-01"].current = "missing";
  await put(f.directory, catalogPath, catalog);
  await assert.rejects(f.build(), /exactly one version/);
  catalog.days["2026-11-01"].current = "current";
  catalog.days["2026-11-01"].versions.push(catalog.days["2026-11-01"].versions[1]);
  await put(f.directory, catalogPath, catalog);
  await assert.rejects(f.build(), /exactly one version/);
  catalog.days["2026-11-01"].versions.pop();
  catalog.days["2026-11-01"].versions[1].path = "../outside.json";
  await put(f.directory, catalogPath, catalog);
  await assert.rejects(f.build(), /repository-relative/);
  catalog.days["2026-11-01"].versions[1].path = "2026-11-01/current/report.json";
  await put(f.directory, catalogPath, catalog);
  await put(f.directory, "public/word-reports/2026-11-01/current/report.json", report([entry(1)], "2026-11-02", "current"));
  await assert.rejects(f.build(), /identity\/version mismatch/);
  await put(f.directory, "public/word-reports/2026-11-01/current/report.json", { ...report([entry(1)]), synthetic: true });
  await assert.rejects(f.build(), /Synthetic/);
  await assert.rejects(access(path.join(f.directory, ".qa")));
});

test("topic intake excludes superseded ACL archives and keeps PR references separate from papers and documentation", async t => {
  const source = { ...descriptor("topic_index"), excludeTopicIds: ["aclgraph"] };
  const f = await fixture(t, [source]);
  await put(f.directory, source.path, { topics: [
    { id: "aclgraph", entries: [pr(98, { workId: id(98) })],
      report: { references: [pr(99)], pendingEvidence: [pr(100)] } },
    { id: "speculative-decoding", entries: [pr(15, { workId: id(15), day: "2026-11-01", version: "current", number: "A1" })],
      report: { version: "frozen-topic-version", asOf: "2026-11-18", references: [
        { id: "E1", kind: "pr", title: "PR", url: url(16) },
        { id: "D1", kind: "documentation", title: "Code", url: "https://github.com/example/engine/blob/main/a" },
        { id: "P1", kind: "paper", title: "Paper", url: url(96) },
        { id: "E2", kind: "pr", title: "Issue miscitation", url: "https://github.com/example/engine/issues/97" }
      ], evidenceDetails: [{ id: "E1-detail", mechanism: "机制正文", sourceIds: ["E1"] }] } }
  ] });
  const built = await f.build(), works = new Map(built.works.works.map(work => [work.workId, work]));
  assert.deepEqual([...works.keys()].sort(), [1, 15, 16].map(n => id(n)).sort());
  assert.equal(built.manifest.counts.topicNewPRs, 2);
  assert.equal(built.diagnostics.sources.find(row => row.adapter === "topic_index").excluded.superseded_aclgraph, 1);
  assert.ok(works.get(id(16)).observations.some(row => row.text.includes("机制正文")));
  assert.ok(works.get(id(16)).observations.every(row => row.topicReportVersion === "frozen-topic-version" && row.topicReportAsOf === "2026-11-18"));
  assert.ok(works.get(id(16)).observations.every(row => row.href.startsWith("/topics/speculative-decoding?view=report&edition=2026-11-18") && !row.href.includes("legacy=1")));
  assert.equal(built.diagnostics.notes.find(row => row.kind === "non_pr_reference_url").url,
    "https://github.com/example/engine/issues/97");
});

async function aclAnalysisFixture(t, withRuntime = false) {
  const sources = ["1-2", "3-4", "5-6"].map(range => ({ ...descriptor("aclgraph_analysis", range),
    id: "aclgraph-analysis-" + range, path: "src/pages/aclgraph-data/problems-" + range + ".json" }));
  const problems = Array.from({ length: 6 }, (_, pi) => ({
    id: pi === 0 ? "p 1/&?" : "p" + (pi + 1), index: pi + 1, slug: "problem-" + (pi + 1),
    title: "问题正文 " + pi, shortTitle: "短标题 " + pi, priorityBadge: "高优先级",
    gap: { background: "背景痛点 " + pi, existingLimitations: "既有局限 " + pi,
      researchOpportunity: "研究机会 " + pi, keyTakeaway: "关键判断 " + pi },
    papers: Array.from({ length: 4 }, (_, ci) => ({ id: "paper-" + pi + "-" + ci,
      kind: "paper", title: "论文不成为PR", url: url(8000 + pi * 4 + ci), prId: id(8000 + pi * 4 + ci) })),
    prs: Array.from({ length: 4 }, (_, ci) => {
      const number = 100 + pi * 2 + Math.floor(ci / 2), repository = ci % 2 ? "example/other" : "example/engine";
      return { id: "card " + pi + "/" + ci + "&?", kind: "pr", prId: id(number, repository),
        repository, number, url: url(number, repository), title: "Original PR " + number,
        displayTitle: "图重放卡片", state: "open", summaryLine: "卡片摘要",
        problem: "PR 问题正文 " + pi, optimization: "优化方法 " + ci,
        effectsAndLimits: { resultSummary: "结果及条件", experimentalConditions: "配对实验条件", limitations: "适用边界" },
        evidenceRefs: [{ refId: "E1", section: "实验", quoteExcerpt: "原文证据摘录", metrics: ["仅局部测量"], sourceUrl: url(9000 + pi) }] };
    }),
    archive147: [pr(9999)],
  }));
  const chunks = [problems.slice(0, 2), problems.slice(2, 4), problems.slice(4, 6)];
  const runtime = { entryPoint: "src/TopicPages.tsx", indexLoader: "src/Loader.tsx", indexRequest: "topics.json",
    staticJson: sources.map(source => source.path), globs: [] };
  const f = await fixture(t, sources, withRuntime ? { runtime } : {});
  const imports = sources.map(source => 'import "./pages/aclgraph-data/' + path.posix.basename(source.path) + '";').join("\n");
  if (withRuntime) {
    await put(f.directory, runtime.entryPoint, imports);
    await put(f.directory, runtime.indexLoader, 'const data = useJson("topics.json");');
  }
  for (let i = 0; i < chunks.length; i++) await put(f.directory, sources[i].path, chunks[i]);
  return { ...f, sources, problems, chunks, imports };
}

test("ACL analysis extracts 24 full PR identities across three chunks, preserving context without admitting papers or comparison URLs", async t => {
  const f = await aclAnalysisFixture(t);
  const original = f.problems[0].prs[0];
  f.chunks[2][1].prs.push({ ...original, id: "duplicate card /?" });
  await put(f.directory, f.sources[2].path, f.chunks[2]);
  const built = await f.build();
  assert.equal(built.manifest.counts.topicUniquePRs, 24);
  assert.equal(built.manifest.counts.topicObservations, 25);
  const diagnostics = built.diagnostics.sources.filter(source => source.adapter === "aclgraph_analysis");
  assert.equal(diagnostics.length, 3);
  assert.equal(diagnostics.reduce((sum, source) => sum + source.excluded.paper, 0), 24);
  const works = new Map(built.works.works.map(work => [work.workId, work]));
  assert.equal(works.get(original.prId).observations.length, 2);
  assert.ok(works.has(id(original.number, "example/other")), "same number in another repository remains distinct");
  for (const number of [8000, 8001, 9000, 9001, 9999]) assert.ok(!works.has(id(number)));
  const observation = works.get(original.prId).observations.find(row => row.sourceFile === f.sources[0].path);
  const problem = f.problems[0];
  const problemContext = Object.fromEntries(["id", "index", "slug", "title", "shortTitle", "priorityBadge", "gap"].map(key => [key, problem[key]]));
  assert.deepEqual(observation.raw, { ...original, problemContext });
  assert.equal(observation.jsonPointer, "/0/prs/0");
  assert.equal(observation.sourceFile, f.sources[0].path);
  assert.equal(observation.topicId, "aclgraph");
  for (const text of [original.problem, original.optimization, ...Object.values(original.effectsAndLimits),
    original.evidenceRefs[0].quoteExcerpt, original.evidenceRefs[0].sourceUrl,
    problem.title, ...Object.values(problem.gap)]) assert.ok(observation.text.includes(text), text);
  const href = "/topics/aclgraph?" + new URLSearchParams({ view: "analysis", problem: problem.id, card: original.id });
  assert.equal(observation.href, href);
  assert.ok(href.includes("%2F") && href.includes("%26") && href.includes("%3F"));
  const params = new URL("https://local.test" + href).searchParams;
  assert.equal(params.get("problem"), problem.id);
  assert.equal(params.get("card"), original.id);
  for (const work of works.values()) for (const row of work.observations.filter(row => row.topicId === "aclgraph")) {
    for (const field of ["topicReportVersion", "topicReportAsOf", "version", "observedAt"]) assert.ok(!Object.hasOwn(row, field), field);
    assert.equal(row.prVersion.state, "open");
    assert.ok(row.href.startsWith("/topics/aclgraph?view=analysis&problem="));
  }
});

test("ACL analysis rejects malformed chunks and missing, invalid, or conflicting explicit identities", async t => {
  const f = await aclAnalysisFixture(t);
  await put(f.directory, f.sources[0].path, { problems: f.chunks[0] });
  await assert.rejects(f.build(), /Expected ACL Graph analysis problem array/);
  const original = f.problems[0].prs[0];
  const cases = [
    { prId: id(999) }, { repository: "example/different" }, { number: 999 },
    { url: url(999) }, { url: url(original.number, "example/different") },
    { prId: "#100" }, { prId: "" }, { url: "javascript:alert(1)" },
    { url: "https://name:secret@github.com/example/engine/pull/100" },
    { repository: undefined }, { number: undefined }, { number: "100" }, { number: 1.5 }, { number: 0 },
    { prId: undefined, repository: undefined, number: undefined, url: undefined },
  ];
  for (const changes of cases) {
    f.problems[0].prs[0] = { ...original, ...changes };
    await put(f.directory, f.sources[0].path, f.chunks[0]);
    await assert.rejects(f.build(), /ACL Graph PR (identity|identities|repository)/, JSON.stringify(changes));
  }
});

test("generic topic-index report links stay clean while preserving report versions and pending evidence", async t => {
  const source = descriptor("topic_index"), f = await fixture(t, [source]);
  await put(f.directory, source.path, { topics: [{ id: "engineering-fixture", report: {
    version: "frozen", asOf: "2026-11-18", references: [{ ...pr(25), kind: "pr" }], pendingEvidence: [pr(26)] } }] });
  const built = await f.build();
  const rows = built.works.works.flatMap(work => work.observations).filter(row => row.topicId === "engineering-fixture");
  assert.equal(rows.length, 2);
  assert.ok(rows.every(row => row.href.startsWith("/topics/engineering-fixture?view=report") && !/legacy=|edition=/.test(row.href)));
  assert.ok(rows.every(row => row.topicReportVersion === "frozen" && row.topicReportAsOf === "2026-11-18"));
  assert.ok(rows.some(row => row.referenceKind === "pending_evidence"));
});

test("missing or extra ACL analysis chunk imports, whitelist entries, and adapters reject boundary drift", async t => {
  const f = await aclAnalysisFixture(t, true);
  assert.equal((await f.build()).diagnostics.runtimeImportGraph.staticJson.length, 3);
  await put(f.directory, "src/TopicPages.tsx", f.imports.split("\n").slice(0, 2).join("\n"));
  await assert.rejects(f.build(), /Runtime JSON whitelist drift/);
  await put(f.directory, "src/pages/aclgraph-data/problems-7-8.json", []);
  await put(f.directory, "src/TopicPages.tsx", f.imports + '\nimport "./pages/aclgraph-data/problems-7-8.json";');
  await assert.rejects(f.build(), /Runtime JSON whitelist drift/);
  await put(f.directory, "src/TopicPages.tsx", f.imports);
  const policyPath = "data/group-research/corpus-sources.json";
  await put(f.directory, policyPath, { ...f.policy, runtime: { ...f.policy.runtime, staticJson: f.policy.runtime.staticJson.slice(0, 2) } });
  await assert.rejects(f.build(), /Runtime JSON whitelist drift/);
  await put(f.directory, policyPath, { ...f.policy, runtime: { ...f.policy.runtime, staticJson: [...f.policy.runtime.staticJson, "src/pages/aclgraph-data/problems-7-8.json"] } });
  await assert.rejects(f.build(), /Runtime JSON whitelist drift/);
  await put(f.directory, policyPath, { ...f.policy, topicSources: f.sources.slice(0, 2) });
  await assert.rejects(f.build(), /Runtime JSON lacks a source adapter/);
  await put(f.directory, policyPath, { ...f.policy, topicSources: [...f.sources,
    { ...descriptor("aclgraph_analysis", "extra"), path: "src/pages/aclgraph-data/problems-7-8.json" }] });
  await assert.rejects(f.build(), /not consumed by a declared runtime import/);
});

test("repository identity conflicts inside a typed PR record cannot silently merge different works", async t => {
  const source = descriptor("topic_index"), f = await fixture(t, [source]);
  await put(f.directory, source.path, { topics: [{ id: "engineering", entries: [pr(10, { workId: id(10), url: url(10, "example/different") })] }] });
  await assert.rejects(f.build(), /Conflicting PR identities/);
});

test("repeated daily observations and topic copies merge by full identity while retaining all source records", async t => {
  const source = descriptor("topic_index"), f = await fixture(t, [source]);
  const catalog = JSON.parse(await readFile(path.join(f.directory, "public/word-reports/catalog.json"), "utf8"));
  catalog.days["2026-11-02"] = { current: "later", versions: [{ sha256: "later", path: "2026-11-02/later/report.json" }] };
  await put(f.directory, "public/word-reports/catalog.json", catalog);
  await put(f.directory, "public/word-reports/2026-11-02/later/report.json", report([entry(1)], "2026-11-02", "later"));
  await put(f.directory, source.path, { topics: [{ id: "engineering", entries: [pr(1), pr(1, { id: id(1, "example/other"), url: url(1, "example/other") })] }] });
  const built = await f.build(), one = built.works.works.find(work => work.workId === id(1));
  assert.equal(one.observations.length, 3);
  assert.equal(new Set(one.observations.map(row => row.id)).size, 3);
  assert.equal(built.manifest.counts.dailyMainOccurrences, 2);
  assert.equal(built.manifest.counts.dailyMainUniquePRs, 1);
  assert.equal(built.manifest.counts.totalUniquePRs, 2);
  assert.equal(built.manifest.periodEnd, "2026-11-02");
  assert.equal(built.manifest.flowCheck.missingMainOccurrencesFromFlow.length, 1);
});

test("flow is a version-aware cross-check and cannot introduce a stale or duplicate extra PR", async t => {
  const f = await fixture(t);
  const row = { day: "2026-11-01", version: "current", number: "V1", workId: id(1) };
  await put(f.directory, "public/word-reports/flow-index.json", { schemaVersion: 1, entries: [
    row, row, { ...row, version: "old", workId: id(999) }
  ] });
  const built = await f.build();
  assert.equal(built.manifest.counts.flowOccurrences, 3);
  assert.equal(built.manifest.counts.flowCurrentOccurrences, 2);
  assert.equal(built.manifest.counts.flowStaleOccurrences, 1);
  assert.equal(built.manifest.counts.flowDuplicateOccurrences, 1);
  assert.deepEqual(built.works.works.map(work => work.workId), [id(1)]);
  assert.equal(built.manifest.flowCheck.status, "differences");
});

async function runtimeFixture(t) {
  const source = descriptor("topic_index");
  const runtime = { entryPoint: "src/TopicPages.tsx", indexLoader: "src/Loader.tsx", indexRequest: "topics.json",
    staticJson: [source.path], globs: [{ module: "src/weekly.ts", pattern: "../weekly/*.json",
      directory: "weekly", suffix: ".json", adapter: "specdec_weekly", selection: "all direct imported editions" }] };
  const f = await fixture(t, [source], { runtime });
  await put(f.directory, source.path, { topics: [{ id: "engineering", entries: [pr(10)] }] });
  await put(f.directory, "src/TopicPages.tsx",
    'import data from "../materials/topic_index.json";\nimport type X from "../unused.json";\nimport { type Y } from "../unused-two.json";\nexport * from "./weekly";\n');
  await put(f.directory, "src/Loader.tsx", 'const value = useJson("topics.json");\n');
  await put(f.directory, "src/weekly.ts",
    'const files = import.meta.glob<Edition>("../weekly/*.json", { eager: true, import: "default" });\n');
  await put(f.directory, "weekly/2026-11-01.json", { id: "2026-11-01", sources: [
    pr(20, { workId: id(20), number: "V20" })], stories: [], otherGroups: [], tracking: [], synthesis: [] });
  await put(f.directory, "weekly/2026-11-08.json", { id: "2026-11-08", sources: [
    pr(20, { workId: id(20), number: "V20", headSha: "later" })], stories: [], otherGroups: [], tracking: [], synthesis: [] });
  await put(f.directory, "weekly/draft/ignored.json", { sources: [pr(99)] });
  await put(f.directory, "unused.json", { entries: [pr(98)] });
  return f;
}

test("actual runtime imports and exact nonrecursive glob define the topic source boundary; type-only imports are ignored", async t => {
  const f = await runtimeFixture(t), built = await f.build();
  assert.deepEqual(built.diagnostics.runtimeImportGraph.staticJson, ["materials/topic_index.json"]);
  assert.deepEqual(built.works.works.map(work => work.workId).sort(), [id(1), id(10), id(20)].sort());
  assert.equal(built.works.works.find(work => work.workId === id(20)).observations.length, 2);
  assert.equal(built.manifest.sourceWhitelist.filter(source => source.adapter === "specdec_weekly").length, 2);
  assert.ok(!built.manifest.inputs.some(input => /unused|draft/.test(input.path)));
  await put(f.directory, "src/TopicPages.tsx", 'import data from "../materials/topic_index.json";\nimport "../new.json";\nexport * from "./weekly";\n');
  await put(f.directory, "new.json", { entries: [pr(97)] });
  await assert.rejects(f.build(), /Runtime JSON whitelist drift/);
});

test("an added runtime glob or removed topic-index loader requires a reviewed policy update", async t => {
  const f = await runtimeFixture(t);
  await put(f.directory, "src/weekly.ts", 'const files=import.meta.glob("../weekly/**/*.json");\n');
  await assert.rejects(f.build(), /glob whitelist drift/);
  await put(f.directory, "src/weekly.ts", 'const files=import.meta.glob("../weekly/*.json");\n');
  await put(f.directory, "src/Loader.tsx", "const value = null;\n");
  await assert.rejects(f.build(), /no longer requested/);
});

test("corpusId ignores generation time and unadmitted files, but changes with an admitted input hash", async t => {
  const f = await fixture(t);
  const first = await f.build(), second = await f.build({ generatedAt: "2026-11-27T09:00:00.000Z" });
  assert.equal(first.manifest.corpusId, second.manifest.corpusId);
  assert.deepEqual(first.works, second.works);
  assert.notEqual(first.manifest.generatedAt, second.manifest.generatedAt);
  await put(f.directory, "public/word-reports/2026-11-01/old/report.json", report([entry(901)], "2026-11-01", "old"));
  assert.equal((await f.build()).manifest.corpusId, first.manifest.corpusId);
  const changed = report([entry(1, { title: "真实输入修订" })]);
  await put(f.directory, "public/word-reports/2026-11-01/current/report.json", changed);
  const third = await f.build();
  assert.notEqual(third.manifest.corpusId, first.manifest.corpusId);
  assert.notEqual(third.manifest.inputs.find(input => input.role === "current_daily_report").sha256,
    first.manifest.inputs.find(input => input.role === "current_daily_report").sha256);
});

test("full text publication is restricted to .qa, with verifiable output hashes and no public or symlink escape", async t => {
  const f = await fixture(t), built = await f.build();
  await writeCommunityCorpus(built, { root: f.directory, out: ".qa/corpus" });
  const works = await readFile(path.join(f.directory, ".qa/corpus/works.json"));
  const diagnostics = await readFile(path.join(f.directory, ".qa/corpus/diagnostics.json"));
  const manifest = JSON.parse(await readFile(path.join(f.directory, ".qa/corpus/manifest.json"), "utf8"));
  assert.equal(sha256(works), manifest.worksSha256);
  assert.equal(sha256(diagnostics), manifest.diagnosticsSha256);
  assert.equal(JSON.parse(works).corpusId, manifest.corpusId);
  await assert.rejects(writeCommunityCorpus(built, { root: f.directory, out: "public/corpus" }), /under repository .qa/);
  await put(f.directory, "outside/placeholder", "");
  await symlink(path.join(f.directory, "outside"), path.join(f.directory, ".qa/link"), process.platform === "win32" ? "junction" : "dir");
  await assert.rejects(writeCommunityCorpus(built, { root: f.directory, out: ".qa/link" }), /symlink escapes/);
  await assert.rejects(access(path.join(f.directory, "outside/works.json")));
});

test("stable serialization is independent of object insertion order and matches JSON omission rules", () => {
  assert.equal(canonicalStringify({ b: 2, a: 1, missing: undefined }), '{"a":1,"b":2}');
  assert.equal(canonicalStringify({ b: { d: 4, c: 3 }, a: 1 }), canonicalStringify({ a: 1, b: { c: 3, d: 4 } }));
});

test("wrapped problem analysis keeps its own topic links and explicit PR pointers", async t => {
  const source = { ...descriptor("problem_analysis"), topicId: "pipeline-reordering" };
  const fx = await fixture(t, [source]);
  await put(fx.directory, source.path, { provenance: { note: "prototype" }, problems: [{
    id: "microbatch", title: "微批重叠", gap: { researchOpportunity: "待验证" },
    papers: [{ title: "paper", url: url(999) }],
    prs: [{ id: "pr-example-44", prId: id(44), repository: "example/engine", number: 44,
      url: url(44), title: "overlap", optimization: "preserve dependency", evidenceRefs: [{ sourceUrl: url(888) }] }],
  }] });
  const built = await fx.build();
  const work = built.works.works.find(row => row.workId === id(44));
  assert.ok(work);
  const observation = work.observations[0];
  assert.equal(observation.topicId, "pipeline-reordering");
  assert.equal(observation.jsonPointer, "/problems/0/prs/0");
  assert.equal(observation.href, "/topics/pipeline-reordering?view=analysis&problem=microbatch&card=pr-example-44");
  assert.ok(!built.works.works.some(row => [id(888), id(999)].includes(row.workId)));
});

test("real current site corpus retains the known PR sources and prerequisite without asserting frozen totals", async () => {
  const built = await buildCommunityCorpus({ root, generatedAt: clock });
  for (const range of ["1-2", "3-4", "5-6"]) assert.ok(built.diagnostics.runtimeImportGraph.staticJson.includes("src/pages/aclgraph-data/problems-" + range + ".json"));
  assert.ok(!built.diagnostics.runtimeImportGraph.staticJson.includes("src/pages/aclgraph-dynamic-report.json"));
  assert.ok(!built.diagnostics.runtimeImportGraph.globs.some(glob => glob.module === "src/pages/specdec-weekly.ts"));
  assert.ok(!built.manifest.inputs.some(input => input.path.startsWith("topics/speculative-decoding/weekly/") || input.path.startsWith("public/word-reports/topic-reports/speculative-decoding/")));
  for (const work of built.works.works) for (const row of work.observations)
    assert.ok(!/legacy=1|\/topics\/(?:aclgraph|speculative-decoding)\?view=(report|paper)/.test(row.href), row.href);
  const { counts } = built.manifest;
  assert.equal(built.manifest.flowCheck.status, "matched");
  assert.equal(counts.dailyMainOccurrences, counts.flowCurrentOccurrences);
  assert.equal(counts.totalUniquePRs, counts.dailyAllUniquePRs + counts.topicNewPRs);
  assert.equal(counts.totalUniquePRs, built.works.works.length);
  assert.equal(counts.totalObservations, built.works.works.reduce((sum, work) => sum + work.observations.length, 0));
  const works = new Map(built.works.works.map(work => [work.workId, work]));
  const slo = works.get("github:vllm-project/vllm-ascend#20242");
  assert.ok(slo?.observations.some(row => row.role === "topic" && row.topicId === "slo-inference-execution"
    && row.href === "/topics/slo-inference-execution?view=analysis&problem=graph-padding&card=pr-20242"));
  for (const number of [54136, 55809, 70837, 63096]) {
    const work = works.get("github:vllm-project/vllm#" + number);
    assert.ok(work.observations.some(row => row.topicId === "inference-diagnosis"
      && row.href.includes("/topics/inference-diagnosis?view=analysis")
      && row.href.includes("card=pr-" + number)));
  }
  for (const identity of ["github:vllm-project/vllm#66027", "github:vllm-project/vllm-ascend#22983", "github:vllm-project/vllm-ascend#23597", "github:sgl-project/sglang#47574"]) {
    const observations = works.get(identity)?.observations.filter(row => row.topicId === "distributed-parallel-optimization");
    assert.equal(observations?.length, 1, "one assembled topic observation for " + identity);
    assert.match(observations[0].href, /^\/topics\/distributed-parallel-optimization\?view=analysis&problem=.+&card=.+/);
    assert.equal(observations[0].sourceFile, "src/pages/distributed-parallel-data/problems.json");
  }
  assert.ok(built.diagnostics.runtimeImportGraph.staticJson.includes("src/pages/distributed-parallel-data/problems.json"));
  for (const name of ["questions", "papers", "prs"]) {
    assert.ok(!built.manifest.inputs.some(input => input.path === `src/pages/distributed-parallel-data/${name}.json`));
  }
  const dependency = works.get("github:vllm-project/vllm#65102");
  const source = dependency.observations.find(row => row.day === "2026-11-02" && row.entryNumber === "V17" && row.role === "daily_reference");
  assert.equal(source.mainWorkId, "github:vllm-project/vllm#65103");
  assert.equal(source.referenceKind, "prerequisite");
  assert.ok(!dependency.observations.some(row => row.role === "daily_main"));
  const publishedTopics = new Set(JSON.parse(await readFile(path.join(root, "public/word-reports/topics.json"), "utf8")).topics.map(topic => topic.id));
  assert.ok(built.diagnostics.runtimeImportGraph.staticJson.includes("src/pages/pipeline-reordering-data.json"));
  publishedTopics.add("pipeline-reordering"); // Static topic is routed directly by TopicPages.
  for (const work of built.works.works) for (const observation of work.observations)
    if (observation.role === "topic") assert.ok(publishedTopics.has(observation.topicId), observation.href);
  for (const range of ["1-2", "3-4", "5-6"])
    assert.ok(built.manifest.inputs.some(input => input.path === "src/pages/aclgraph-data/problems-" + range + ".json"));
  assert.ok(built.manifest.inputs.every(input => !path.isAbsolute(input.path) && /^[a-f0-9]{64}$/.test(input.sha256)));
  assert.ok(built.works.works.every(work => work.repository.includes("/") && work.observations.every(row => row.href.startsWith("/"))));
});
