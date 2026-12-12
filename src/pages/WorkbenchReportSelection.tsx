import { useEffect, useState } from "react";
import { isValidJsonPointer } from "./workbench-report-model";
import type { StructuredReportDocument } from "./workbench-report-model";
import "./workbench-reader.css";

export function codePointLength(text: string): number {
  let length = 0;
  for (const _point of text) length++;
  return length;
}
export function utf16OffsetToCodePointOffset(text: string, utf16Offset: number): number {
  if (typeof text !== "string" || !Number.isInteger(utf16Offset) || utf16Offset < 0 || utf16Offset > text.length) throw new RangeError("Invalid UTF-16 offset");
  if (utf16Offset > 0 && utf16Offset < text.length) {
    const previous = text.charCodeAt(utf16Offset - 1);
    const current = text.charCodeAt(utf16Offset);
    if (previous >= 0xd800 && previous <= 0xdbff && current >= 0xdc00 && current <= 0xdfff) throw new RangeError("Offset splits a surrogate pair");
  }
  return codePointLength(text.slice(0, utf16Offset));
}
export function codePointOffsetToUtf16Offset(text: string, codePointOffset: number): number {
  if (!Number.isInteger(codePointOffset) || codePointOffset < 0) throw new RangeError("Invalid code point offset");
  let points = 0;
  let units = 0;
  for (const point of text) {
    if (points === codePointOffset) return units;
    units += point.length;
    points++;
  }
  if (points === codePointOffset) return units;
  throw new RangeError("Invalid code point offset");
}
export function sliceByCodePoints(text: string, start: number, end: number): string {
  if (end < start) throw new RangeError("Invalid code point range");
  return text.slice(codePointOffsetToUtf16Offset(text, start), codePointOffsetToUtf16Offset(text, end));
}

export interface TextQuoteSelector {
  type: "TextQuoteSelector";
  exact: string;
  prefix?: string;
  suffix?: string;
}
export interface TextPositionSelector {
  type: "TextPositionSelector";
  start: number;
  end: number;
}
export type HighlightSelector = TextQuoteSelector | TextPositionSelector;
export type HighlightColor = "yellow" | "green" | "blue" | "pink" | "purple" | "none";

/** The server counts Unicode code points, and rejects unpaired surrogates. */
function selectorString(value: unknown, minimum: number, maximum: number): asserts value is string {
  if (typeof value !== "string") throw new TypeError("Invalid selector text");
  let count = 0;
  for (const point of value) {
    const code = point.charCodeAt(0);
    if (point.length === 1 && code >= 0xd800 && code <= 0xdfff) throw new TypeError("Invalid Unicode in selector");
    if (++count > maximum) throw new RangeError("Selector text exceeds its limit");
  }
  if (count < minimum) throw new RangeError("Selector text is empty");
}
export function normalizeSelectors(selectors: readonly HighlightSelector[]): HighlightSelector[] {
  if (!Array.isArray(selectors) || selectors.length < 1 || selectors.length > 2) throw new TypeError("Expected one or two selectors");
  let quote: TextQuoteSelector | undefined;
  let position: TextPositionSelector | undefined;
  for (const selector of selectors) {
    if (!selector || typeof selector !== "object" || Array.isArray(selector)) throw new TypeError("Invalid selector");
    if (selector.type === "TextQuoteSelector") {
      if (quote) throw new TypeError("Duplicate selector type");
      if (Object.keys(selector).some((key) => !["type", "exact", "prefix", "suffix"].includes(key))) throw new TypeError("Unknown quote selector field");
      selectorString(selector.exact, 1, 20000);
      if (Object.hasOwn(selector, "prefix")) selectorString(selector.prefix, 0, 512);
      if (Object.hasOwn(selector, "suffix")) selectorString(selector.suffix, 0, 512);
      quote = { type: "TextQuoteSelector", exact: selector.exact, ...(selector.prefix !== undefined ? { prefix: selector.prefix } : {}), ...(selector.suffix !== undefined ? { suffix: selector.suffix } : {}) };
    } else if (selector.type === "TextPositionSelector") {
      if (position) throw new TypeError("Duplicate selector type");
      if (Object.keys(selector).some((key) => !["type", "start", "end"].includes(key))) throw new TypeError("Unknown position selector field");
      if (!Number.isSafeInteger(selector.start) || !Number.isSafeInteger(selector.end) || selector.start < 0 || selector.end <= selector.start) throw new RangeError("Invalid selector position");
      position = { type: "TextPositionSelector", start: selector.start, end: selector.end };
    } else throw new TypeError("Unknown selector type");
  }
  return [...(quote ? [quote] : []), ...(position ? [position] : [])];
}
export function buildSelectionSelectors(blockText: string, startUtf16: number, endUtf16: number, contextCodePoints = 32): [TextQuoteSelector, TextPositionSelector] {
  const start = utf16OffsetToCodePointOffset(blockText, startUtf16);
  const end = utf16OffsetToCodePointOffset(blockText, endUtf16);
  if (!Number.isSafeInteger(contextCodePoints) || contextCodePoints < 0) throw new RangeError("Invalid context length");
  const context = Math.min(contextCodePoints, 512);
  const quote: TextQuoteSelector = {
    type: "TextQuoteSelector", exact: blockText.slice(startUtf16, endUtf16),
    prefix: sliceByCodePoints(blockText, Math.max(0, start - context), start),
    suffix: sliceByCodePoints(blockText, end, Math.min(codePointLength(blockText), end + context)),
  };
  return normalizeSelectors([quote, { type: "TextPositionSelector", start, end }]) as [TextQuoteSelector, TextPositionSelector];
}

const ANCHOR_PREFIX = "wb-sel:v1?";
const MAX_ANCHOR_LENGTH = 1000;
export interface DecodedReportSelectionAnchor {
  blockPointer: string;
  position?: TextPositionSelector;
  prefix?: string;
  suffix?: string;
}
export function encodeReportSelectionAnchor(blockPointer: string, selectors: readonly HighlightSelector[]): string {
  if (!isValidJsonPointer(blockPointer)) throw new TypeError("Invalid block JSON Pointer");
  const normalized = normalizeSelectors(selectors);
  const position = normalized.find((selector): selector is TextPositionSelector => selector.type === "TextPositionSelector");
  if (!position) throw new TypeError("A report selection anchor requires a position");
  const pointerPart = `${ANCHOR_PREFIX}ptr=${encodeURIComponent(blockPointer)}`;
  const base = `${pointerPart}&s=${position.start}&e=${position.end}`;
  // Persist positions only. Quote context is report content and must not survive
  // the report's retention window inside user-authored note metadata.
  if (base.length <= MAX_ANCHOR_LENGTH) return base;
  // An oversized pointer cannot round-trip within the backend limit. Keep a
  // safely encoded prefix WITHOUT offsets so decoding fails closed. Truncating
  // a numeric end offset or returning a different valid pointer could misattach.
  let encodedPointer = "";
  for (const point of blockPointer) {
    const encoded = encodeURIComponent(point);
    if (ANCHOR_PREFIX.length + 4 + encodedPointer.length + encoded.length > MAX_ANCHOR_LENGTH) break;
    encodedPointer += encoded;
  }
  return `${ANCHOR_PREFIX}ptr=${encodedPointer}`;
}
export function decodeReportSelectionAnchor(anchor: string): DecodedReportSelectionAnchor | null {
  if (typeof anchor !== "string" || !anchor || codePointLength(anchor) > MAX_ANCHOR_LENGTH) return null;
  try {
    selectorString(anchor, 1, MAX_ANCHOR_LENGTH);
    if (!anchor.startsWith("wb-sel:")) return { blockPointer: anchor };
    if (!anchor.startsWith(ANCHOR_PREFIX)) return null;
    const params = new Map<string, string>();
    for (const part of anchor.slice(ANCHOR_PREFIX.length).split("&")) {
      const separator = part.indexOf("=");
      if (separator < 0) return null;
      const key = part.slice(0, separator);
      if (!["ptr", "s", "e", "pre", "suf"].includes(key) || params.has(key)) return null;
      params.set(key, decodeURIComponent(part.slice(separator + 1)));
    }
    const blockPointer = params.get("ptr");
    const start = params.get("s");
    const end = params.get("e");
    if (blockPointer === undefined || !isValidJsonPointer(blockPointer) || start === undefined || end === undefined || !/^(0|[1-9]\d*)$/.test(start) || !/^(0|[1-9]\d*)$/.test(end)) return null;
    const position: TextPositionSelector = { type: "TextPositionSelector", start: Number(start), end: Number(end) };
    normalizeSelectors([position]);
    const prefix = params.get("pre");
    const suffix = params.get("suf");
    if (prefix !== undefined) selectorString(prefix, 0, 512);
    if (suffix !== undefined) selectorString(suffix, 0, 512);
    return { blockPointer, position, ...(prefix !== undefined ? { prefix } : {}), ...(suffix !== undefined ? { suffix } : {}) };
  } catch { return null; }
}
export function isJsonPointerWithinScope(pointer: string | undefined, scopePointer: string): boolean {
  return typeof pointer === "string" && (pointer === scopePointer || pointer.startsWith(`${scopePointer}/`));
}
export function ancestorJsonPointers(pointer: string): string[] {
  if (!pointer || !isValidJsonPointer(pointer)) return [];
  const ancestors: string[] = [];
  // /sections is a collection, not an L2 section. Keep escaped tokens intact.
  for (let scope = pointer; scope && scope !== "/sections"; scope = scope.slice(0, scope.lastIndexOf("/"))) ancestors.push(scope);
  return ancestors;
}
export function noteMatchesSectionScope(note: { target?: { sectionId?: string; anchor?: string } }, scopePointer: string): boolean {
  const blockPointer = note.target?.anchor ? decodeReportSelectionAnchor(note.target.anchor)?.blockPointer : undefined;
  return isJsonPointerWithinScope(blockPointer, scopePointer) || isJsonPointerWithinScope(note.target?.sectionId, scopePointer);
}
export interface ReportTargetPayload {
  reportId: string;
  reportVersion?: string;
  sectionId: string;
  anchor: string;
  title?: string;
}
// This write grammar deliberately excludes dictionary keys supplied by report
// content. Keep aligned with note_targets.py and the integration mock.
const REPORT_ROOTS = new Set(("abstract researchQuestions intro summary tldr scopeSummary limitations methodology "
  + "coverage_notice coverageNotice baselineR3SupplementNote sections chapters taxonomy gaps "
  + "prProgress papers pullRequests references evidenceDetails hotspots insights featuredPrs "
  + "baselineUpdates nextWatchlist allTrackedPrs pendingEvidence").split(" "));
const REPORT_SEGMENTS = new Set([...REPORT_ROOTS, ...("subsections paragraphs blocks text content runs items children title zhTitle title_zh "
  + "headline label name authors triage relevance reason problem approach tradeoff description "
  + "observation question validation status optimization effects_and_limits repository number "
  + "body findings evidence conclusion conclusions recommendations details analysis results "
  + "methods motivation contribution contributions limitations_and_future_work inclusionCriteria exclusionCriteria").split(" ")]);
const LEGACY_LOCATIONS = new Map([["section-one", "/sections/0"], ["paragraph-one", "/sections/0/paragraphs/0"],
  ["methods", "/methodology"], ["retrieval-evaluation", "/methodology"]]);
export function reportLocationForWrite(value: string): string | null {
  const location = value.startsWith("#") ? value.slice(1) : value;
  if (LEGACY_LOCATIONS.has(location)) return LEGACY_LOCATIONS.get(location)!;
  if (REPORT_ROOTS.has(location)) return `/${location}`;
  if (location === "" || location === "/") return "/";
  const parts = location.split("/");
  if (location.length <= 1000 && parts[0] === "" && REPORT_ROOTS.has(parts[1])
    && parts.slice(2).every(part => REPORT_SEGMENTS.has(part) || /^(?:0|[1-9][0-9]{0,15})(?![\s\S])/.test(part))) return location;
  return /^(?:sec|section|p|paragraph|blk|block|chapter|paper)-[0-9]{1,16}(?![\s\S])/.test(location) ? location : null;
}
/** Write parsing validates only retained positions; discarded context is opaque. */
function decodeReportSelectionForWrite(anchor: string): DecodedReportSelectionAnchor | null {
  if (!anchor.startsWith(ANCHOR_PREFIX) || codePointLength(anchor) > MAX_ANCHOR_LENGTH) return null;
  try {
    const params = new Map<string, string>();
    for (const part of anchor.slice(ANCHOR_PREFIX.length).split("&")) {
      const separator = part.indexOf("=");
      const rawKey = separator < 0 ? part : part.slice(0, separator);
      let key: string;
      try { key = decodeURIComponent(rawKey); } catch { continue; }
      if (!["ptr", "s", "e"].includes(key)) continue;
      if (separator < 0 || params.has(key)) return null;
      params.set(key, decodeURIComponent(part.slice(separator + 1)));
    }
    const pointer = params.get("ptr");
    const start = params.get("s");
    const end = params.get("e");
    if (pointer === undefined || (pointer !== "" && (!pointer.startsWith("/") || reportLocationForWrite(pointer) !== pointer))
      || start === undefined || end === undefined || !/^(?:0|[1-9][0-9]{0,15})(?![\s\S])/.test(start) || !/^(?:0|[1-9][0-9]{0,15})(?![\s\S])/.test(end)) return null;
    const position: TextPositionSelector = { type: "TextPositionSelector", start: Number(start), end: Number(end) };
    normalizeSelectors([position]);
    if (`${ANCHOR_PREFIX}ptr=${encodeURIComponent(pointer || "/")}&s=${start}&e=${end}`.length > MAX_ANCHOR_LENGTH) return null;
    return { blockPointer: pointer || "/", position };
  } catch { return null; }
}
export function normalizeReportTargetForWrite(target: ReportTargetPayload, report?: StructuredReportDocument | null, archived = false): ReportTargetPayload {
  const resolve = (location: string) => {
    const structural = reportLocationForWrite(location);
    if (structural) return structural;
    const matches = report?.toc.filter(entry => entry.anchor === location) ?? [];
    return matches.length === 1 ? reportLocationForWrite(matches[0].sectionId) : null;
  };
  const sectionId = resolve(target.sectionId) || "/";
  let anchor = sectionId;
  if (!archived) {
    const decoded = target.anchor.startsWith("wb-sel:") ? decodeReportSelectionForWrite(target.anchor) : { blockPointer: target.anchor };
    const blockPointer = decoded && resolve(decoded.blockPointer);
    if (blockPointer) anchor = decoded?.position && blockPointer.startsWith("/")
      ? encodeReportSelectionAnchor(blockPointer, [decoded.position]) : blockPointer;
  }
  return { ...target, sectionId, anchor };
}
export function buildReportTargetPayload(params: {
  reportId: string;
  reportVersion?: string;
  sectionId: string;
  blockPointer: string;
  selectors: readonly HighlightSelector[];
  title?: string;
}): ReportTargetPayload {
  return {
    reportId: params.reportId,
    ...(params.reportVersion ? { reportVersion: params.reportVersion } : {}),
    sectionId: params.sectionId,
    anchor: encodeReportSelectionAnchor(params.blockPointer, params.selectors),
    ...(params.title ? { title: params.title } : {}),
  };
}

export type HighlightResolution =
  | { status: "matched"; blockPointer: string; startCodePoint: number; endCodePoint: number; startUtf16: number; endUtf16: number; exact: string }
  | { status: "archived_redacted"; reason: "no_highlight_text" }
  | { status: "orphaned"; reason: "version_mismatch" | "missing_block" | "invalid_selector" | "position_mismatch" | "quote_mismatch" | "ambiguous_quote" };
export function resolveHighlightInBlock(params: {
  blockPointer: string;
  blockText: string | undefined;
  highlightText: string;
  selectors?: readonly HighlightSelector[];
  anchor?: string;
  noteReportVersion?: string;
  currentReportVersion?: string;
}): HighlightResolution {
  const { blockPointer, blockText, highlightText } = params;
  if (!highlightText.trim()) return { status: "archived_redacted", reason: "no_highlight_text" };
  if (blockText === undefined) return { status: "orphaned", reason: "missing_block" };
  let selectors: HighlightSelector[];
  try {
    if (params.selectors !== undefined) selectors = normalizeSelectors(params.selectors);
    else {
      const anchor = params.anchor === undefined ? null : decodeReportSelectionAnchor(params.anchor);
      if (!anchor || anchor.blockPointer !== blockPointer) return { status: "orphaned", reason: "invalid_selector" };
      selectors = normalizeSelectors([
        { type: "TextQuoteSelector", exact: highlightText, ...(anchor.prefix !== undefined ? { prefix: anchor.prefix } : {}), ...(anchor.suffix !== undefined ? { suffix: anchor.suffix } : {}) },
        ...(anchor.position ? [anchor.position] : []),
      ]);
    }
  } catch { return { status: "orphaned", reason: "invalid_selector" }; }
  const quote = selectors.find((selector): selector is TextQuoteSelector => selector.type === "TextQuoteSelector");
  const position = selectors.find((selector): selector is TextPositionSelector => selector.type === "TextPositionSelector");
  const versionChanged = !!(params.noteReportVersion && params.currentReportVersion && params.noteReportVersion !== params.currentReportVersion);
  if (versionChanged) return { status: "orphaned", reason: "version_mismatch" };
  const orphaned = (reason: "position_mismatch" | "quote_mismatch" | "ambiguous_quote"): HighlightResolution => ({ status: "orphaned", reason: versionChanged ? "version_mismatch" : reason });
  const contextMatches = (startUtf16: number, endUtf16: number) =>
    (!quote?.prefix || blockText.slice(0, startUtf16).endsWith(quote.prefix)) &&
    (!quote?.suffix || blockText.slice(endUtf16).startsWith(quote.suffix));
  const matched = (start: number, end: number): HighlightResolution => ({ status: "matched", blockPointer, startCodePoint: start, endCodePoint: end, startUtf16: codePointOffsetToUtf16Offset(blockText, start), endUtf16: codePointOffsetToUtf16Offset(blockText, end), exact: sliceByCodePoints(blockText, start, end) });
  if (position) {
    if (position.end > codePointLength(blockText)) return orphaned("position_mismatch");
    const actual = sliceByCodePoints(blockText, position.start, position.end);
    if (actual !== (quote?.exact ?? highlightText)) return orphaned("position_mismatch");
    if (!contextMatches(codePointOffsetToUtf16Offset(blockText, position.start), codePointOffsetToUtf16Offset(blockText, position.end))) return orphaned("quote_mismatch");
    return matched(position.start, position.end);
  }
  if (!quote) return { status: "orphaned", reason: "invalid_selector" };
  // Across revisions a quote alone cannot verify the original position.
  if (versionChanged) return { status: "orphaned", reason: "version_mismatch" };
  let uniqueMatch: { start: number; end: number } | undefined;
  let from = 0;
  while (from <= blockText.length - quote.exact.length) {
    const start = blockText.indexOf(quote.exact, from);
    if (start < 0) break;
    const end = start + quote.exact.length;
    if (contextMatches(start, end)) {
      try {
        const candidate = { start: utf16OffsetToCodePointOffset(blockText, start), end: utf16OffsetToCodePointOffset(blockText, end) };
        if (uniqueMatch) return orphaned("ambiguous_quote");
        uniqueMatch = candidate;
      } catch { /* A boundary inside a surrogate pair is never a match. */ }
    }
    from = start + 1; // Include overlapping occurrences; never select the first arbitrarily.
  }
  return uniqueMatch ? matched(uniqueMatch.start, uniqueMatch.end) : orphaned("quote_mismatch");
}

export interface CapturedReportSelection {
  sectionPointer: string;
  blockPointer: string;
  sectionTitle: string;
  exact: string;
  selectors: [TextQuoteSelector, TextPositionSelector];
  anchor: string;
  startCodePoint: number;
  endCodePoint: number;
}
function elementFor(node: Node): Element | null {
  return node.nodeType === 1 ? node as Element : node.parentElement;
}
/** DOM contract: each block's text nodes and data-report-canonical-text spans
 * concatenate to canonicalText exactly (including newlines). Translated spans
 * retain the original range; other UI labels/chips must be ignored.
 * Nested formatting and highlight marks do not change the text coordinate space.
 */
export function captureDomSelection(container: HTMLElement | null, selection?: Selection | null): CapturedReportSelection | null {
  if (!container) return null;
  try {
    const selected = selection ?? container.ownerDocument.defaultView?.getSelection();
    if (!selected || selected.isCollapsed || selected.rangeCount !== 1) return null;
    const range = selected.getRangeAt(0);
    if (range.collapsed) return null;
    const startElement = elementFor(range.startContainer);
    const endElement = elementFor(range.endContainer);
    const block = startElement?.closest("[data-report-pointer]");
    if (!block || block !== endElement?.closest("[data-report-pointer]") || !container.contains(block)) return null;
    if (startElement?.closest('[data-selection-ignore="true"]') || endElement?.closest('[data-selection-ignore="true"]')) return null;
    // Nested selectable blocks have a separate canonical coordinate space.
    if (block.querySelector("[data-report-pointer]")) return null;
    const blockPointer = block.getAttribute("data-report-pointer");
    if (blockPointer === null || !isValidJsonPointer(blockPointer)) return null;
    const parts: string[] = [];
    let length = 0;
    let startUtf16: number | undefined;
    let endUtf16: number | undefined;
    const walk = (node: Node) => {
      if (node.nodeType === 1 && (node as Element).getAttribute("data-selection-ignore") === "true") return;
      const canonical = node.nodeType === 1 ? (node as Element).getAttribute("data-report-canonical-text") : null;
      if (canonical !== null) {
        // Only a positive text overlap selects the atomic canonical label.
        // Touching its end/start maps to that boundary without including it.
        const startsInside = node.contains(range.startContainer), endsInside = node.contains(range.endContainer);
        if (startsInside || endsInside) {
          const overlap = container.ownerDocument.createRange();
          overlap.selectNodeContents(node);
          if (startsInside) overlap.setStart(range.startContainer, range.startOffset);
          if (endsInside) overlap.setEnd(range.endContainer, range.endOffset);
          const hasOverlap = overlap.toString().length > 0;
          if (startsInside) startUtf16 = length + (hasOverlap ? 0 : canonical.length);
          if (endsInside) endUtf16 = length + (hasOverlap ? canonical.length : 0);
        }
        parts.push(canonical); length += canonical.length;
        return;
      }
      if (node.nodeType === 3) {
        const text = (node as Text).data;
        if (node === range.startContainer) startUtf16 = length + range.startOffset;
        if (node === range.endContainer) endUtf16 = length + range.endOffset;
        parts.push(text);
        length += text.length;
        return;
      }
      if (node.nodeType !== 1) return;
      // Element offsets address child-node boundaries, including ignored nodes.
      for (let i = 0; i <= node.childNodes.length; i++) {
        if (node === range.startContainer && range.startOffset === i) startUtf16 = length;
        if (node === range.endContainer && range.endOffset === i) endUtf16 = length;
        if (i < node.childNodes.length) walk(node.childNodes[i]);
      }
    };
    walk(block);
    if (startUtf16 === undefined || endUtf16 === undefined || endUtf16 <= startUtf16) return null;
    const blockText = parts.join("");
    const selectors = buildSelectionSelectors(blockText, startUtf16, endUtf16);
    if (!selectors[0].exact.trim()) return null;
    const section = block.closest("[data-section-pointer], [data-report-section-pointer]");
    // A nested subsection is a visual heading, while the selectable block's
    // explicit section is the authoritative backend L2 branch for note counts.
    const sectionPointer = block.getAttribute("data-report-section")
      ?? (section && container.contains(section) ? section.getAttribute("data-section-pointer") ?? section.getAttribute("data-report-section-pointer") ?? blockPointer : blockPointer);
    if (!isValidJsonPointer(sectionPointer)) return null;
    const sectionTitle = block.getAttribute("data-section-title") ?? block.getAttribute("data-report-section-title") ?? section?.getAttribute("data-section-title") ?? section?.getAttribute("data-report-section-title") ?? "";
    const anchor = encodeReportSelectionAnchor(blockPointer, selectors);
    // Very long pointers are encoded as an intentionally unresolvable prefix.
    // Do not offer note creation for such a DOM selection.
    if (decodeReportSelectionAnchor(anchor)?.blockPointer !== blockPointer) return null;
    return { sectionPointer, blockPointer, sectionTitle, exact: selectors[0].exact, selectors, anchor, startCodePoint: selectors[1].start, endCodePoint: selectors[1].end };
  } catch { return null; }
}

export interface WorkbenchReportSelectionProps {
  selection: CapturedReportSelection | null;
  canWrite: boolean;
  archived?: boolean;
  busy?: boolean;
  onCreateNote?: (selection: CapturedReportSelection, color: HighlightColor, openEditor: boolean) => void;
  onAskAgent?: (selection: CapturedReportSelection) => void;
  onDismiss: () => void;
  onIntentChange?: () => void;
}
const COLORS = [
  { value: "yellow", label: "黄色" }, { value: "green", label: "绿色" }, { value: "blue", label: "蓝色" },
  { value: "pink", label: "粉色" }, { value: "purple", label: "紫色" },
] as const;
export function WorkbenchReportSelection({ selection, canWrite, archived = false, busy = false, onCreateNote, onAskAgent, onDismiss, onIntentChange }: WorkbenchReportSelectionProps) {
  const [color, setColor] = useState<HighlightColor>("yellow");
  useEffect(() => {
    if (!selection) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onIntentChange?.(); onDismiss(); }
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  }, [selection, onDismiss, onIntentChange]);
  if (!selection) return null;
  const points = Array.from(selection.exact);
  const preview = points.slice(0, 96).join("") + (points.length > 96 ? "…" : "");
  return <div className="wb-selection-toolbar" role="toolbar" aria-label="划词操作" aria-busy={busy} data-selection-ignore="true">
    <p className="wb-selection-preview" aria-label="已选文字">{preview}</p>
    {canWrite && !archived && <>
      <div className="wb-selection-colors" role="group" aria-label="高亮颜色">
        {COLORS.map((option) => <button key={option.value} type="button" className="wb-selection-swatch" aria-label={option.label} aria-pressed={color === option.value} disabled={busy} onClick={() => { if (color !== option.value) onIntentChange?.(); setColor(option.value); }}>
          <span className={`wb-selection-color-dot wb-hl-${option.value}`} aria-hidden="true">{color === option.value ? "✓" : ""}</span>
        </button>)}
      </div>
      <button type="button" className="wb-primary" disabled={busy || !onCreateNote} onClick={() => onCreateNote?.(selection, color, true)}>记笔记</button>
      <button type="button" disabled={busy || !onCreateNote} onClick={() => onCreateNote?.(selection, color, false)}>仅高亮</button>
    </>}
    {onAskAgent && <button type="button" disabled={busy} onClick={() => onAskAgent(selection)}>就这段提问</button>}
    <button type="button" onClick={() => { onIntentChange?.(); onDismiss(); }}>取消</button>
  </div>;
}
export default WorkbenchReportSelection;
