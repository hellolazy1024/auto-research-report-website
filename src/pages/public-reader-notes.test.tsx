// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import archived from "../../public/word-reports/2026-12-09/0d2e3327157c7430a30f35b95fe0c2ed2ed22a829106be14a575df36c003fe95/report.json";
import frozen from "../../public/feedback-pages/documents/86c6b70c66a8177dc6350c77f1e4e025a81761ee0a505b6bffa465bc7454e10f.json";
import DailyReportReader from "./DailyReportReader";
import { PinnedPublicPage } from "./PageContentFeedback";
import { projectDaily } from "./public-content-source";
import { cleanReaderNote, isInternalReview, publicDailyIntro, publicPinnedBlocks } from "./public-reader-notes";
import * as pageDom from "./public-page-dom";
import type { Report } from "./report-preview-data";
import contract from "../../docs/contracts/public-reader-notes/cases.json";

const original = archived as Report;
const summary = "本期共 38 条更新，含 10 篇论文；部分条目仍待核对。";
beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each(contract.cases)("matches the shared policy and public projection: $id", row => {
  expect(isInternalReview(row.text)).toBe(row.internal);
  expect(cleanReaderNote(row.text)).toBe(row.internal ? null : row.text);
  const report = { ...original, intro: [[{ text: row.text }]] };
  expect(projectDaily(report).get("/intro/0")).toBe(row.internal ? summary : row.text);
});

it.each(contract.cases.filter(row => row.id.startsWith("audit-")))("renders the audit probe safely: $id", row => {
  const report = { ...original, intro: [[{ text: row.text }]] };
  const version = { sha256: report.sha256, path: "unused", counts: report.counts };
  const catalog = { schemaVersion: 1 as const, days: { [report.day]: { current: report.sha256, versions: [version] } } };
  const { container } = render(<MemoryRouter><DailyReportReader catalog={catalog} days={[report.day]} day={report.day} version={version} result={{ data: report }}/></MemoryRouter>);
  expect(container.querySelector(".reader-intro-deck")?.textContent).toBe(row.internal ? summary : row.text);
  expect(container.querySelectorAll(".reader-entry-card")).toHaveLength(38);
  expect(container.querySelectorAll(".entry-warn-chip")).toHaveLength(20);
});

it.each(["待人工审稿签字", "待人工审稿：secret", "待 人工\n审稿 \n: secret", "upstream_alert_unresolved",
  "claim_not_supported", "reader_receipt_missing", "needs_revision", "github: pull : repo#1", "arxiv:2612.11762@v1"])("rejects the entire note containing %s", marker => {
  expect(cleanReaderNote("前导说明\n\n" + marker)).toBeNull();
});

it("preserves safe notes and legal source links", () => {
  const note = "正常说明。".repeat(40) + "完整内容";
  expect(note).toHaveLength(204);
  expect(cleanReaderNote(note)).toBe(note);
  expect(isInternalReview("https://arxiv.org/abs/2612.11762v1 https://github.com/vllm-project/vllm/pull/123")).toBe(false);
});

it("projects a contaminated Report using actual body counts without mutating entries or review state", () => {
  const before = JSON.stringify(original);
  const projection = projectDaily(original);
  expect([...projection].filter(([pointer]) => pointer.startsWith("/intro/"))).toEqual([["/intro/0", summary]]);
  expect([...projection.values()].some(isInternalReview)).toBe(false);
  expect(original.counts).toEqual({ upstream: 17, ascend: 11, papers: 10 });
  const entries = original.sections.flatMap(s => s.blocks.filter(b => b.kind === "entry"));
  expect(entries).toHaveLength(38);
  expect(entries.filter(e => e.needsReview)).toHaveLength(20);
  const fakeCounts = { ...original, counts: { upstream: 999, ascend: 999, papers: 999 } };
  expect(publicDailyIntro(fakeCounts)[0].parts[0].text).toBe(summary);
  expect(JSON.stringify(original)).toBe(before);
});

it.each(["/reports/2026-12-09", `/reports/2026-12-09?version=${original.sha256}`])("guards the reader masthead and warnings for %s", route => {
  const report: Report = { ...original, warnings: ["claim_not_supported:secret-id", "来源仍待核对。"] };
  const version = { sha256: report.sha256, path: "unused", counts: report.counts };
  const catalog = { schemaVersion: 1 as const, days: { [report.day]: { current: report.sha256, versions: [version] } } };
  const { container } = render(<MemoryRouter initialEntries={[route]}><DailyReportReader catalog={catalog} days={[report.day]} day={report.day} version={version} result={{ data: report }}/></MemoryRouter>);
  expect(container.querySelector(".reader-intro-deck")?.textContent).toBe(summary);
  expect(isInternalReview(container.textContent ?? "")).toBe(false);
  expect(screen.getByText("来源仍待核对。")).toBeTruthy();
  expect(container.querySelectorAll(".reader-entry-card")).toHaveLength(38);
  expect(container.querySelectorAll(".entry-warn-chip")).toHaveLength(20);
  const expectedLinks = report.sections.flatMap(s => s.blocks.flatMap(b => b.kind === "entry" ? b.paragraphs.flatMap(parts => parts.filter(p => p.url).map(p => p.url)) : []));
  const renderedLinks = [...container.querySelectorAll(".reader-entry-card a[href]")].map(a => a.getAttribute("href"));
  for (const link of expectedLinks) expect(renderedLinks).toContain(link);
  expect(expectedLinks.some(link => link?.includes("arxiv.org"))).toBe(true);
  expect(expectedLinks.some(link => link?.includes("github.com"))).toBe(true);
  expect(report.publicationStatus).toBe("reviewed");
  expect(report.pipelineStatus).toBe("complete_with_pending");
});

it("guards an old hash-verified frozen reading entry without changing its stored bytes or selection pointers", async () => {
  const version = "c".repeat(64);
  vi.spyOn(pageDom, "byteHash").mockResolvedValue(version);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(frozen))));
  const before = JSON.stringify(frozen);
  const { container } = render(<MemoryRouter initialEntries={[`/feedback-source/${frozen.page}?version=${version}`]}><Routes>
    <Route path="/feedback-source/:id" element={<PinnedPublicPage/>}/>
  </Routes></MemoryRouter>);
  await screen.findByText(summary);
  expect(isInternalReview(container.textContent ?? "")).toBe(false);
  expect(container.querySelector('[data-report-pointer="/blocks/4"]')?.textContent).toBe(summary);
  expect(container.querySelector('[data-report-pointer="/blocks/3"]')).toBeNull();
  const bodyBefore = frozen.blocks.filter(b => /^[VAP]\d+$/.test(b.text));
  expect(bodyBefore).toHaveLength(38);
  for (const entry of bodyBefore) expect(screen.getByText(entry.text)).toBeTruthy();
  expect(publicPinnedBlocks(frozen).filter(({ block }) => block.text === "系统标记待核对")).toHaveLength(20);
  expect(JSON.stringify(frozen)).toBe(before);
});
