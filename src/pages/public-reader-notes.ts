import type { Report } from "./report-preview-data";
import type { PageDocument } from "./public-page-dom";
import { isInternalReview } from "./public-reader-note-policy.mjs";

export { isInternalReview } from "./public-reader-note-policy.mjs";
export function cleanReaderNote(text: string): string | null {
  return isInternalReview(text) ? null : text.trim() || null;
}
export function readerSummary(total: number, papers: number, pending: boolean): string {
  return `本期共 ${total} 条更新，含 ${papers} 篇论文${pending ? "；部分条目仍待核对。" : "。"}`;
}

export function publicDailyIntro(report: Report) {
  const intro = report.intro.map((parts, index) => ({ parts, index }));
  const texts = intro.map(row => row.parts.map(p => p.text).join(""));
  // Preserve short legacy text and its selection pointers. A contaminated note
  // or an oversized masthead is replaced in full with body-derived counts.
  if (texts.length && texts.every(text => cleanReaderNote(text)) && texts.join("").length <= 280) return intro;
  const entries = report.sections.flatMap(section => section.blocks.filter(block => block.kind === "entry"));
  const papers = entries.filter(entry => entry.number.startsWith("P")).length;
  const pending = report.pipelineStatus === "complete_with_pending" || entries.some(entry => entry.needsReview);
  return [{ index: 0, parts: [{ text: readerSummary(entries.length, papers, pending) }] }];
}

/** Guard historical frozen documents after hash verification, keeping pointers stable. */
export function publicPinnedBlocks(doc: PageDocument) {
  const daily = /^\/reports\/\d{4}-\d{2}-\d{2}(?:\?|$)/.test(doc.route);
  const dirtyHeader = daily && doc.blocks.some(b => b.context === doc.title && isInternalReview(b.text));
  const numbers = new Set(doc.blocks.map(b => b.text).filter(text => /^[VAP]\d+$/.test(text)));
  const papers = [...numbers].filter(number => number.startsWith("P")).length;
  const pending = doc.blocks.some(b => b.text.includes("待核对") || isInternalReview(b.text));
  return doc.blocks.flatMap((block, index) => {
    if (dirtyHeader && block.context === doc.title && block.text === "工程 PR 从 vLLM 与 vLLM Ascend 两仓北京时间当日合入的条目中筛选。") return [];
    if (isInternalReview(block.context)) return [];
    if (cleanReaderNote(block.text)) return [{ block, index }];
    // Never filter ordinary body links or the per-entry review badges.
    return daily && block.context === doc.title
      ? [{ block: { ...block, text: readerSummary(numbers.size, papers, pending) }, index }]
      : [];
  });
}
