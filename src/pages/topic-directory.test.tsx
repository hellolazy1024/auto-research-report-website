import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import actualIndex from "../../public/word-reports/topics.json";
import TopicPages, { type Topic, type TopicIndex } from "./TopicPages";

const index = actualIndex as unknown as TopicIndex;
const acl = index.topics.find(topic => topic.id === "aclgraph")!;

function renderDirectory(topics: Topic[], schemaVersion: TopicIndex["schemaVersion"] = 2) {
  const html = renderToStaticMarkup(
    <MemoryRouter initialEntries={["/topics"]}>
      <Routes><Route path="/topics" element={<TopicPages index={{ schemaVersion, topics }} />} /></Routes>
    </MemoryRouter>,
  );
  return [...html.matchAll(/<li class="topic-directory-card">[\s\S]*?<\/li>/g)].map(([card]) => card);
}

describe("technical topic directory", () => {
  it("appends PD disaggregation after existing published topics without reordering them", () => {
    const cards = renderDirectory(index.topics);
    const ids = index.topics.map(topic => topic.id);
    expect(ids).toEqual(["aclgraph", "speculative-decoding", "distributed-inference-control-plane", "inference-diagnosis", "slo-inference-execution", "kv-quantization", "distributed-parallel-optimization", "pd-disaggregation", "operator-optimization"]);
    const indexedCards = cards.filter(card => !card.includes('href="/topics/pipeline-reordering"'));
    ids.forEach((id, position) => expect(indexedCards[position]).toContain(`href="/topics/${id}"`));
    const parallelCard = cards.find(card => card.includes('href="/topics/distributed-parallel-optimization"'));
    expect(parallelCard).toContain("SGLang <strong>1</strong>");
    expect(parallelCard).toContain("vLLM <strong>1</strong>");
    expect(parallelCard).toContain("vLLM Ascend <strong>2</strong>");
  });
  it("renders every published topic with the same evidence and section slots", () => {
    const cards = renderDirectory(index.topics);
    const paths = [
      "/topics/aclgraph?view=analysis",
      "/topics/inference-diagnosis?view=analysis",
      "/topics/distributed-parallel-optimization?view=analysis",
      "/topics/slo-inference-execution?view=analysis",
      "/topics/speculative-decoding?view=analysis",
      "/topics/distributed-inference-control-plane?view=instances",
      "/topics/kv-quantization?view=analysis",
      "/topics/pd-disaggregation?view=analysis",
      "/topics/operator-optimization?view=analysis",
      "/topics/pipeline-reordering?view=analysis",
    ];
    expect(cards).toHaveLength(index.topics.length + 1);
    expect(cards.join("")).not.toContain("/topics/kv-cache");
    for (const path of paths) {
      const card = cards.find(html => html.includes('href="' + path + '"'));
      expect(card).toBeDefined();
      expect(card).toContain('class="topic-directory-evidence"');
      expect(card).toContain('class="topic-section-links"');
    }
  });

  it.each([1, 2] as const)("keeps engineering entry points for schema %i", schemaVersion => {
    const [card] = renderDirectory(
      [{ ...acl, id: "engineering", academicPaper: undefined, report: schemaVersion === 1 ? acl.report : undefined }],
      schemaVersion,
    );
    expect(card).toContain('href="/topics/engineering"');
    expect(card).toContain('href="/topics/engineering?focus=routes"');
    expect(card).toContain('href="/topics/engineering?focus=evidence"');
    expect(card).toContain('class="topic-directory-evidence"');
  });

  it("appends operator optimization after the existing topics", () => {
    const cards = renderDirectory(index.topics);
    const expectedPaths = [
      "/topics/aclgraph",
      "/topics/speculative-decoding",
      "/topics/distributed-inference-control-plane",
      "/topics/pipeline-reordering",
      "/topics/operator-optimization",
    ];
    const positions = expectedPaths.map(path => cards.findIndex(card => card.includes(`href="${path}"`)));
    expect(positions[0]).toBeGreaterThanOrEqual(0);
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
    expect(positions.at(-1)).toBe(cards.length - 1);
    expect(cards.at(-1)).toContain('href="/topics/operator-optimization?view=analysis"');
  });

  it.each([
    ["", "大模型推理为什么需要优化算子？"],
    ["?view=analysis&problem=shared-prefix-hbm-reads", "共享前缀 KV 如何在算子内减少重复读取？"],
  ])("opens the operator optimization route with %s", (search, heading) => {
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={[`/topics/operator-optimization${search}`]}>
        <Routes><Route path="/topics/:topicId" element={<TopicPages index={index} />} /></Routes>
      </MemoryRouter>,
    );
    expect(html).toContain("<h1>算子优化</h1>");
    expect(html).toContain(heading);
    expect(html).toContain('href="/topics"');
    if (search) expect(html).toContain('id="problem-shared-prefix-hbm-reads"');
  });

  it.each([
    ["hydragen", "§4.2 · 图 4"],
    ["vllm-remove-cascade", "#61126 · Overview / Validation"],
    ["flashattention-io", "§3.2 · 图 2 左图及图注"],
  ])("opens operator evidence from its card link: %s", (card, source) => {
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={[`/topics/operator-optimization?view=analysis&card=${card}`]}>
        <Routes><Route path="/topics/:topicId" element={<TopicPages index={index} />} /></Routes>
      </MemoryRouter>,
    );
    expect(html).toContain('role="dialog"');
    expect(html).toContain(source);
  });

  it("keeps the date, question and reading link for a generic dynamic report", () => {
    const [card] = renderDirectory([{ ...acl, id: "dynamic-review", academicPaper: undefined }]);
    expect(card).toContain(acl.report!.title);
    expect(card).toContain('dateTime="' + acl.report!.asOf + '"');
    expect(card).toContain(acl.report!.researchQuestions[0]);
    expect(card).toMatch(/href="\/topics\/dynamic-review"[^>]*>阅读报告<\/a>/);
    expect(card).toContain('class="topic-directory-evidence"');
  });

  it("keeps the paper preview and renders invalid manuscript metadata without a broken link", () => {
    const paper = acl.academicPaper!;
    const id = "academic-review";
    const remap = (path: string) => path.replace("/aclgraph/", "/" + id + "/");
    const academicPaper = {
      ...paper,
      manifestPath: remap(paper.manifestPath),
      assets: Object.fromEntries(Object.entries(paper.assets).map(([key, asset]) =>
        [key, { ...asset, path: remap(asset.path) }],
      )) as typeof paper.assets,
    };
    const [card, invalidCard] = renderDirectory([
      { ...acl, id, academicPaper },
      { ...acl, id: "invalid-paper", academicPaper: { ...academicPaper, version: "invalid" } },
    ]);
    expect(card).toContain(academicPaper.title);
    expect(card).toMatch(/href="\/topics\/academic-review"[^>]*>阅读论文全文<\/a>/);
    expect(card).toContain('class="topic-directory-evidence"');
    expect(invalidCard).toContain("论文版本元数据无效");
    expect(invalidCard).not.toContain("href=");
  });
});
