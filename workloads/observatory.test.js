// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { expect, it, vi } from "vitest";
import { renderObservatory } from "./observatory.js";

const dataDir = "public/workload-data";
const catalog = JSON.parse(readFileSync(dataDir + "/catalog.json", "utf8"));
const markup = readFileSync("workloads/index.html", "utf8");
const batches = [
  ["SWE-bench Pro", "a36947b06a3b47a92bb6", "cache_read_tokens", "client_wall_ns"],
  ["HLE", "c109bc41a3f8975d4042", "client_wall_ns", "formatted_prompt_bytes"],
  ["FrontierScience", "c4c2ffe74c440d19f782", "decode_ns", "decode_tokens"],
  ["TerminalBench", "eae922fe166b529de2e5", "client_wall_ns", "decode_ns"],
];

function readBundle(id) {
  return JSON.parse(gunzipSync(readFileSync(dataDir + "/" + id + ".json.gz")));
}

function captureFor(id, left, right) {
  const graph = { ...readBundle("baseline"), ...readBundle(id) };
  const record = catalog.captures.find(entry => entry.id === id);
  graph.website = {
    ...graph.website, display_catalog: catalog.display_catalog, capture_metadata: record,
    capture_id: id, capture_revision: record.revision, source_labels: record.source_labels,
  };
  const unit = graph.within_class_analysis.units[0];
  const pair = unit.pairs.find(entry => entry.left === left && entry.right === right);
  return { graph, unit, pair };
}

function showPair(graph, unit, pair) {
  document.body.innerHTML = new DOMParser().parseFromString(markup, "text/html").body.innerHTML;
  vi.stubGlobal("CSS", { escape: value => value });
  Element.prototype.scrollIntoView = vi.fn();
  renderObservatory(graph, catalog);
  for (const [id, value] of [
    ["batch-unit", unit.unit_id],
    ["association-mode", pair.within_class ? "within" : "cross"],
    ["within-role", pair.left_role],
    ["within-scope", "all"],
  ]) {
    const select = document.getElementById(id);
    if (select.value !== value) {
      select.value = value;
      select.dispatchEvent(new Event("change"));
    }
  }
  const cell = [...document.querySelectorAll(".association-matrix button")]
    .find(button => button.dataset.left === pair.left && button.dataset.right === pair.right);
  cell.click();
  return document.getElementById("within-pair-detail");
}

it.each(batches)("renders the public %s gzip without missing-field placeholders", { timeout: 30000 }, (_name, id, left, right) => {
  const { graph, unit, pair } = captureFor(id, left, right);
  const panel = showPair(graph, unit, pair);
  expect(panel.querySelector(".pair-summary").textContent)
    .toContain("配对 " + pair.n + "/" + pair.total_rows + " 条 · ρ " + pair.rho.toFixed(3));
  expect(panel.textContent).toContain("只有共同记录进入关联统计");
  expect(panel.textContent).toContain("统计使用全部 " + pair.n + " 条配对记录");
  const scatter = panel.querySelector('svg[aria-label="对齐样本联合散点图"]');
  expect(scatter.textContent).toContain("(ms)");
  expect(scatter.querySelector("circle title").textContent)
    .toBe("X " + pair.points[0].x + " · Y " + pair.points[0].y);
  const evidence = panel.querySelector(".association-evidence");
  evidence.querySelector("summary").click();
  expect(evidence.open).toBe(true);
  expect(evidence.textContent).toContain("公开版本未包含原件引用。");
  expect(evidence.textContent).not.toContain("配对证据指纹");
  expect(evidence.querySelectorAll("ul")).toHaveLength(0);
  const blockRows = [...evidence.querySelectorAll("p")].map(row => row.textContent)
    .filter(row => row.startsWith("n="));
  expect(pair.block_associations.length).toBeGreaterThan(0);
  expect(blockRows).toEqual(pair.block_associations.map(block =>
    "n=" + block.n + " · ρ=" + (block.rho == null ? "不可计算" : block.rho.toFixed(3))));
  expect(document.body.textContent).not.toContain("undefined");
  for (const title of document.querySelectorAll("svg title")) {
    expect(title.textContent).not.toContain("undefined");
  }
});

it("renders a fingerprint, block name and available original references when supplied", () => {
  const [, id, left, right] = batches[2];
  const { graph, unit, pair } = captureFor(id, left, right);
  delete graph.bundle_display;
  pair.evidence_sha256 = "a".repeat(64);
  pair.block_associations[0].block_id = "fixture-block";
  const [first, second] = pair.points;
  Object.assign(first, { sample_id: "fixture-sample", x_evidence: "fixture-x", y_evidence: "fixture-y" });
  second.y_evidence = "fixture-y-only";

  const panel = showPair(graph, unit, pair);
  const evidence = panel.querySelector(".association-evidence");
  evidence.querySelector("summary").click();
  expect(evidence.textContent).toContain("配对证据指纹：" + pair.evidence_sha256);
  expect(evidence.textContent).toContain("fixture-block · n=" + pair.block_associations[0].n);
  expect([...evidence.querySelectorAll("li")].map(row => row.textContent))
    .toEqual(["fixture-sample → fixture-x / fixture-y", "fixture-y-only"]);
  expect(evidence.textContent).not.toContain("公开版本未包含原件引用。");
  expect([...panel.querySelectorAll("circle title")].slice(0, 2).map(title => title.textContent))
    .toEqual(["样本 fixture-sample · X " + first.x + " · Y " + first.y + "\nfixture-x\nfixture-y",
      "X " + second.x + " · Y " + second.y + "\nfixture-y-only"]);
});
