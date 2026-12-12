import type { Report } from "./report-preview-data";
import type { ResearchReport } from "./topic-report";
import { codePointLength, encodeReportSelectionAnchor, sliceByCodePoints } from "./WorkbenchReportSelection";

import { paragraphAt, paragraphOffset, paragraphRange, paragraphText } from "./public-selection-dom";
import { publicDailyIntro } from "./public-reader-notes";

export const PUBLIC_PROJECTION = "public-text-v1";
const HASH = /^[a-f0-9]{64}$/;
export type PublicSource = { kind: "daily" | "topic" | "page"; id: string; version: string; surface?: "analysis" };
export type PublicTarget = { dailyReportId: string; anchor: string; title?: string };
export type PublicSelection = { source: PublicSource; target: PublicTarget; highlightText: string; blockPointer: string; endBlockPointer?: string; start: number; end: number };
export type PublicProjection = ReadonlyMap<string, string>;
type Part = { text: string; url?: string };
export type ParsedPublicRow =
  | { kind: "labeled"; tag: string; tone: "problem" | "method" | "effect"; parts: Part[] }
  | { kind: "source"; parts: Part[] }
  | { kind: "plain"; parts: Part[] };

// Keep the explicit whitespace set identical to public_content_source.py.
const SPACE = "[\\u0009-\\u000d\\u0020\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]*";
export function parsePublicEntryParagraph(parts: Part[]): ParsedPublicRow {
  const first = parts[0];
  if (!first || first.url) return { kind: "plain", parts };
  const rules = [
    ["问题|背景与问题", "问题", "problem"],
    ["优化方法|核心方法|方法", "方法", "method"],
    ["效果与边界|实验与边界|效果", "边界", "effect"],
    ["来源|参考来源", "", "source"],
  ] as const;
  for (const [labels, tag, tone] of rules) {
    const match = first.text.match(new RegExp(`^(${labels})[：:]${SPACE}`));
    if (!match) continue;
    const text = first.text.slice(match[0].length);
    const rest = text ? [{ ...first, text }, ...parts.slice(1)] : parts.slice(1);
    return tone === "source" ? { kind: "source", parts: rest } : { kind: "labeled", tag, tone, parts: rest };
  }
  return { kind: "plain", parts };
}
export function projectDaily(report: Report): PublicProjection {
  const blocks = new Map<string, string>();
  publicDailyIntro(report).forEach(({ parts, index }) => blocks.set(`/intro/${index}`, parts.map(p => p.text).join("")));
  report.sections.forEach((section, s) => section.blocks.forEach((block, b) => {
    const ptr = `/sections/${s}/blocks/${b}`;
    if (block.kind === "paragraph") blocks.set(`${ptr}/parts`, block.parts.map(p => p.text).join(""));
    if (block.kind === "entry") {
      const rows = block.paragraphs.map((parts, index) => ({ index, row: parsePublicEntryParagraph(parts) }));
      // Match the reader's body followed by its original-source footer.
      for (const { index, row } of [...rows.filter(r => r.row.kind !== "source"), ...rows.filter(r => r.row.kind === "source")]) {
        blocks.set(`${ptr}/paragraphs/${index}`, row.parts.map(v => v.text).join(""));
      }
    }
  }));
  return blocks;
}
export function projectTopic(report: ResearchReport): PublicProjection {
  const blocks = new Map<string, string>([["/abstract", report.abstract]]);
  report.sections.forEach((section, s) => {
    section.paragraphs.forEach((text, p) => blocks.set(`/sections/${s}/paragraphs/${p}`, text));
    section.subsections?.forEach((sub, b) => sub.paragraphs.forEach((text, p) => blocks.set(`/sections/${s}/subsections/${b}/paragraphs/${p}`, text)));
    if (section.conclusion) blocks.set(`/sections/${s}/conclusion`, section.conclusion);
  });
  report.limitations.forEach((text, i) => blocks.set(`/limitations/${i}`, text));
  return blocks;
}
export function sourceIdentity(source: PublicSource): string {
  const identity = `${source.kind}:${source.id}@${source.version}`;
  if (!parseSourceIdentity(identity)) throw new Error("无效的公开内容版本");
  return identity;
}
export function parseSourceIdentity(identity: string): PublicSource | null {
  const match = /^(daily|topic|page):([a-z0-9-]+)@([a-f0-9]{64})$/.exec(identity);
  if (!match || match[0] !== identity || identity.length > 300) return null;
  const [, kind, id, version] = match;
  if (kind === "daily") {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(id) || Number(id.slice(0, 4)) < 1 || !Number.isFinite(Date.parse(`${id}T00:00:00Z`))
      || new Date(`${id}T00:00:00Z`).toISOString().slice(0, 10) !== id) return null;
  } else if (!/^[a-z0-9][a-z0-9-]*$/.test(id)) return null;
  return { kind: kind as PublicSource["kind"], id, version };
}
export function encodePublicAnchor(pointer: string, start: number, end: number, endPointer?: string): string {
  const anchor = endPointer && endPointer !== pointer
    ? `pub-sel:v2?ptr=${encodeURIComponent(pointer)}&s=${start}&to=${encodeURIComponent(endPointer)}&e=${end}`
    : encodeReportSelectionAnchor(pointer, [{ type: "TextPositionSelector", start, end }]).replace("wb-sel:v1?", "pub-sel:v1?");
  if (!decodePublicAnchor(anchor)) throw new Error("选区位置过长或不受支持");
  return anchor;
}

export function decodePublicAnchor(anchor: string): { pointer: string; start: number; end: number; endPointer?: string } | null {
  if (anchor.length > 1000) return null;
  const match = /^pub-sel:v1\?ptr=([^&]+)&s=(0|[1-9]\d*)&e=([1-9]\d*)$/.exec(anchor)
    ?? /^pub-sel:v2\?ptr=([^&]+)&s=(0|[1-9]\d*)&to=([^&]+)&e=(0|[1-9]\d*)$/.exec(anchor);
  if (!match || match[0] !== anchor) return null;
  try {
    const multi = match.length === 5;
    const pointers = (multi ? [match[1], match[3]] : [match[1]]).map(encoded => {
      const value = decodeURIComponent(encoded);
      return /^\/(?:[A-Za-z]+|0|[1-9]\d*)(?:\/(?:[A-Za-z]+|0|[1-9]\d*))*$/.test(value) && encodeURIComponent(value) === encoded ? value : "";
    });
    const start = Number(match[2]), end = Number(match[multi ? 4 : 3]);
    if (pointers.includes("") || !Number.isSafeInteger(start) || !Number.isSafeInteger(end)
        || (multi ? pointers[0] === pointers[1] : start >= end)) return null;
    return { pointer: pointers[0], start, end, ...(multi ? {endPointer: pointers[1]} : {}) };
  } catch { return null; }
}

export function selectionKeys(blocks: PublicProjection, first: string, last = first): string[] {
  if (first === last) return blocks.has(first) ? [first] : [];
  const keys = Array.from(blocks.keys());
  const a = keys.indexOf(first), b = keys.indexOf(last);
  return a >= 0 && b > a ? keys.slice(a, b + 1) : [];
}

export function resolvePublicSelection(source: PublicSource, blocks: PublicProjection, target: PublicTarget, exact?: string): PublicSelection {
  if (target.dailyReportId !== sourceIdentity(source)) throw new Error("原文版本不一致，请打开记录对应版本");
  const position = decodePublicAnchor(target.anchor);
  if (!position) throw new Error("原文位置无效");
  const {pointer, endPointer, start, end} = position;
  const keys = selectionKeys(blocks, pointer, endPointer);
  if (!keys.length || start > codePointLength(blocks.get(pointer)!) || end > codePointLength(blocks.get(endPointer ?? pointer)!)) {
    throw new Error("原文位置不存在或超出范围");
  }
  const highlightText = keys.map((key, index) => {
    const text = blocks.get(key)!;
    return sliceByCodePoints(text, index === 0 ? start : 0, index === keys.length - 1 ? end : codePointLength(text));
  }).join("\n");
  if (codePointLength(highlightText) > 20000) throw new Error("每条反馈最多选取 20000 个字符，请缩短选区");
  if (!highlightText.trim()) throw new Error("请选择包含正文的文字");
  if (exact !== undefined && highlightText !== exact) throw new Error("所选文字与原文不一致");
  return { source, target, highlightText, blockPointer: pointer, ...(endPointer ? {endBlockPointer: endPointer} : {}), start, end };
}

export function capturePublicSelection(container: HTMLElement, source: PublicSource, blocks: PublicProjection, selection?: Selection | null): PublicSelection | null {
  const native = selection ?? container.ownerDocument.defaultView?.getSelection();
  if (!native || native.isCollapsed || native.rangeCount !== 1) return null;
  // Range normalizes backward drags into document order.
  const range = native.getRangeAt(0);
  const first = paragraphAt(range.startContainer), last = paragraphAt(range.endContainer);
  if (!first || !last || !container.contains(first) || !container.contains(last)) return null;
  const pointer = first.dataset.reportPointer!, endPointer = last.dataset.reportPointer!;
  const keys = selectionKeys(blocks, pointer, endPointer);
  if (!keys.length) return null;
  if (first !== last && Array.from(container.querySelectorAll("[data-selection-barrier]")).some(el => range.intersectsNode(el))) {
    throw new Error("选区经过尚未接入的材料，请在连续的分析正文内选取");
  }
  const nodes = paragraphRange(container, pointer, endPointer);
  if (nodes.length !== keys.length || nodes.some((node, i) => node.dataset.reportPointer !== keys[i]
      || (keys.length > 1 && (node.closest("[hidden], details:not([open])") || node.checkVisibility?.() === false)))) {
    throw new Error("选区中有隐藏正文，请展开段落或清除筛选后重新选择");
  }
  if (nodes.some((node,i) => node.querySelector("[data-report-pointer]") || paragraphText(node) !== blocks.get(keys[i]))) throw new Error("页面正文与固定版本不一致，暂不能选取");
  const start = paragraphOffset(first, range.startContainer, range.startOffset, blocks.get(pointer)!);
  const end = paragraphOffset(last, range.endContainer, range.endOffset, blocks.get(endPointer)!);
  if (first === last && start >= end) return null;
  const anchor = encodePublicAnchor(pointer, start, end, endPointer);
  return resolvePublicSelection(source, blocks, { dailyReportId: sourceIdentity(source), anchor });
}
export function publicSelectionPath(target: PublicTarget): string {
  const source = parseSourceIdentity(target.dailyReportId);
  const position = decodePublicAnchor(target.anchor);
  if (!source || !position || !HASH.test(source.version)) throw new Error("无效的原文位置");
  const query = new URLSearchParams({ version: source.version, selection: target.anchor });
  if (source.kind === "page") return `/feedback-source/${source.id}?${query}`;
  if (source.kind === "topic") query.set("view", position.pointer.startsWith("/analysis/") ? "analysis-source" : "report");
  return `/${source.kind === "daily" ? "reports" : "topics"}/${source.id}?${query}`;
}
