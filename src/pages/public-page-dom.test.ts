// @vitest-environment jsdom
import { afterEach, expect, it } from "vitest";
import { feedbackGraphicAt, matchPageRange, pageBlocks, publicPageRoute } from "./public-page-dom";
import { encodePublicAnchor, publicSelectionPath } from "./public-content-source";
import { safeNextPath } from "./workbench-navigation";

afterEach(() => document.body.replaceChildren());
it("keeps table coordinates, linked prose, and evidence text while excluding inputs", () => {
  document.body.innerHTML =
    '<main><h1>研究</h1><p>见<a href="/">原文</a></p><table><caption>吞吐</caption><thead><tr><th>配置</th><th>速率</th></tr></thead><tbody><tr><td>GPU</td><td>80</td></tr></tbody></table><input value="私有输入"><div data-page-feedback>草稿</div></main>';
  const rows = pageBlocks(document.querySelector("main")!);
  expect(rows.map((b) => b.text)).toContain("见原文");
  expect(rows.at(-1)).toMatchObject({ text: "80", context: "吞吐 · GPU · 速率" });
  expect(rows.map((b) => b.text).join("")).not.toMatch(/私有输入|草稿/);
});
it("refuses ambiguity and reordered or skipped intermediate blocks", () => {
  const el = document.createElement("p");
  const rows = ["重复", "中间", "重复"].map((text) => ({ text, context: "标题", nodes: [], element: el }));
  expect(matchPageRange(rows, 0, 2, rows)).toBe(0);
  expect(matchPageRange([rows[0]], 0, 0, rows)).toBe(-1);
  expect(matchPageRange([rows[0], rows[2]], 0, 1, rows)).toBe(-1);
});
it("keeps public evidence views distinct and excludes private routes", () => {
  expect(publicPageRoute("#/topics/aclgraph?view=analysis&problem=p6&utm_source=x")).toBe(
    "/topics/aclgraph?view=analysis&problem=p6",
  );
  expect(publicPageRoute("#/topics/aclgraph?view=analysis&panel=materials&q=%2323481&kind=pr")).toBe(
    "/topics/aclgraph?view=analysis&panel=materials&q=%2323481&kind=pr",
  );
  expect(publicPageRoute("#/topics/aclgraph?problem=p1&view=analysis&card=A&utm_source=x")).toBe(
    "/topics/aclgraph?view=analysis&card=A&problem=p1",
  );
  const pipeline = "/topics/pipeline-reordering?view=analysis&problem=operator-state";
  expect(publicPageRoute(pipeline)).toBe(pipeline);
  for (const p of [
    "/feedback",
    "/research",
    "/research/archives",
    "/login",
    "/feedback-source/home",
    "//external.org",
  ])
    expect(publicPageRoute(p)).toBeNull();
  const path = publicSelectionPath({
    dailyReportId: "page:home@" + "a".repeat(64),
    anchor: encodePublicAnchor("/blocks/1", 0, 3),
  });
  expect(safeNextPath(path)).toBe(path);
});

it("selects a read-only SVG through its hit-testing layer", () => {
  document.body.innerHTML = '<figure><svg role="img"></svg><span>中心标签</span></figure>';
  const svg = document.querySelector("svg")!;
  svg.getBoundingClientRect = () => new DOMRect(5, 5, 100, 100);
  const target = document.querySelector("span")!;
  expect(feedbackGraphicAt(target, new MouseEvent("pointerup", { clientX: 12, clientY: 20 }))).toBe(svg);
  expect(feedbackGraphicAt(target, new MouseEvent("pointerup", { clientX: 200, clientY: 200 }))).toBeNull();
});
