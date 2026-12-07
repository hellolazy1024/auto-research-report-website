import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type SyntheticEvent } from "react";
import {
  sanitizeHttpUrl,
  type ReportCollectionItem,
  type ReportSection,
  type ReportTextBlock,
  type ReportTextRun,
  type StructuredReportDocument,
} from "./workbench-report-model";
import {
  captureDomSelection,
  decodeReportSelectionAnchor,
  resolveHighlightInBlock,
  WorkbenchReportSelection,
  type CapturedReportSelection,
  type HighlightColor,
  type HighlightSelector,
} from "./WorkbenchReportSelection";
import "./workbench-reader.css";

export type ReportSectionActionTarget = {
  sectionId: string;
  blockPointer?: string;
  title: string;
  excerpt?: string;
  sourceIds: readonly string[];
};

export type StructuredReportHighlightInput = {
  id: string;
  externalNoteId?: string;
  color: HighlightColor;
  highlightText: string;
  noteMarkdown?: string;
  sectionId?: string;
  anchor?: string;
  reportVersion?: string;
  selectors?: readonly HighlightSelector[];
};

export interface WorkbenchStructuredReportProps {
  report: StructuredReportDocument;
  highlights?: readonly StructuredReportHighlightInput[];
  activeSectionPointer?: string | null;
  activeNoteId?: string | null;
  canWriteNotes: boolean;
  archived?: boolean;
  noteBusy?: boolean;
  noteCountBySection?: Readonly<Record<string, number>>;
  onSelectHighlight?: (noteId: string) => void;
  onCreateHighlight?: (selection: CapturedReportSelection, color: HighlightColor, openEditor: boolean) => void;
  onSelectionDismiss?: () => void;
  onSelectionIntentReset?: () => void;
  onAskSection?: (target: ReportSectionActionTarget) => void;
  onAskSelection?: (selection: CapturedReportSelection) => void;
  onDeriveResearch?: (target: ReportSectionActionTarget) => void;
  onOpenSectionNotes?: (sectionPointer: string) => void;
}

/** Catalog membership is the sole authority for resolving a verbatim source ID. */
export function ReportSourceChips({ report, sourceIds }: {
  report: StructuredReportDocument;
  sourceIds: readonly string[];
}) {
  if (!sourceIds.length) return null;
  return <div aria-label="来源" data-selection-ignore="true">
    {sourceIds.map((id, index) => {
      const source = Object.hasOwn(report.knownSources, id) ? report.knownSources[id] : undefined;
      const safeUrl = sanitizeHttpUrl(source?.url);
      const label = source ? `${id} · ${source.title}` : `${id} · 来源待核对`;
      const className = `wb-source-chip${source ? "" : " wb-source-chip-unresolved"}`;
      return safeUrl
        ? <a key={`${index}:${id}`} className={className} href={safeUrl} target="_blank" rel="noopener noreferrer">{label}</a>
        : <span key={`${index}:${id}`} className={className}>{label}</span>;
    })}
  </div>;
}

export function ReportUnresolvedSourceNotice({ report }: { report: StructuredReportDocument }) {
  if (!report.unresolvedSourceIds.length) return null;
  return <aside className="wb-reader-archived" role="alert" data-selection-ignore="true">
    <strong>来源待核对</strong>
    <p>以下编号未在报告的文献 / PR / 参考资料目录中登记：</p>
    <ul>{report.unresolvedSourceIds.map((id, index) => <li key={`${index}:${id}`}><code>{id}</code></li>)}</ul>
  </aside>;
}

export function ReportMetadataSummary({ report, includeCoverageNotice = true }: {
  report: StructuredReportDocument;
  includeCoverageNotice?: boolean;
}) {
  const entries = [
    ["覆盖情况（coverage）", report.coverage],
    ["候选覆盖（candidateCoverage）", report.candidateCoverage],
    ["审阅情况（review）", report.review],
  ] as const;
  return <div aria-label="覆盖与审阅摘要" data-selection-ignore="true">
    <dl>{entries.map(([label, value]) => value === undefined ? null : <div key={label}>
      <dt>{label}</dt>
      <dd className="wb-structured-block">{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</dd>
    </div>)}</dl>
    {includeCoverageNotice && report.coverageNotice && <p className="wb-structured-block">{report.coverageNotice.canonicalText}</p>}
  </div>;
}

function excerptOf(text: string): string {
  const points = Array.from(text);
  return points.slice(0, 240).join("") + (points.length > 240 ? "…" : "");
}

type MatchedHighlight = { note: StructuredReportHighlightInput; start: number; end: number };
type RunRange = { run: ReportTextRun; start: number; end: number };

function styledText(text: string, run?: ReportTextRun): ReactNode {
  if (!run) return text;
  let content: ReactNode = text;
  if (run.code) content = <code>{content}</code>;
  if (run.italic) content = <em>{content}</em>;
  if (run.bold) content = <strong>{content}</strong>;
  const safeUrl = sanitizeHttpUrl(run.url ?? run.href);
  return safeUrl ? <a href={safeUrl} target="_blank" rel="noopener noreferrer">{content}</a> : content;
}

function CanonicalReportBlock({ report, block, highlights, activeNoteId, onSelectHighlight }: {
  report: StructuredReportDocument;
  block: ReportTextBlock;
  highlights?: readonly StructuredReportHighlightInput[];
  activeNoteId?: string | null;
  onSelectHighlight?: (noteId: string) => void;
}) {
  const canonical = report.blocksByPointer[block.pointer];
  if (!canonical) return null;
  const text = canonical.canonicalText;
  const matches: MatchedHighlight[] = [];
  for (const note of highlights ?? []) {
    const resolution = resolveHighlightInBlock({
      blockPointer: canonical.pointer,
      blockText: text,
      highlightText: note.highlightText,
      selectors: note.selectors,
      anchor: note.anchor,
      noteReportVersion: note.reportVersion,
      currentReportVersion: report.version,
    });
    if (resolution.status === "matched") matches.push({ note, start: resolution.startUtf16, end: resolution.endUtf16 });
  }

  const boundaries = new Set([0, text.length]);
  for (const match of matches) { boundaries.add(match.start); boundaries.add(match.end); }
  const runs: RunRange[] = [];
  if (block.runs.map((run) => run.text).join("") === text) {
    let offset = 0;
    for (const run of block.runs) {
      const end = offset + run.text.length;
      if (end > offset) runs.push({ run, start: offset, end });
      boundaries.add(offset);
      boundaries.add(end);
      offset = end;
    }
  }

  // One partition for both annotations and formatting: no duplicated text nodes,
  // even where highlights overlap or cross a rich-text run boundary.
  const offsets = [...boundaries].sort((a, b) => a - b);
  const slices: ReactNode[] = [];
  let runIndex = 0;
  for (let index = 0; index < offsets.length - 1; index++) {
    const start = offsets[index];
    const end = offsets[index + 1];
    while (runIndex < runs.length && runs[runIndex].end <= start) runIndex++;
    const run = runs[runIndex]?.start <= start ? runs[runIndex].run : undefined;
    const content = styledText(text.slice(start, end), run);
    const covering = matches.filter((match) => match.start <= start && match.end >= end);
    const isActiveNote = (note: StructuredReportHighlightInput) => activeNoteId != null && (note.id === activeNoteId || note.externalNoteId === activeNoteId);
    const primary = covering.find(({ note }) => isActiveNote(note))?.note ?? covering[0]?.note;
    if (!primary) {
      slices.push(<span key={start}>{content}</span>);
      continue;
    }
    const isActive = isActiveNote(primary);
    slices.push(<mark
      key={start}
      className={`wb-hl wb-hl-${primary.color}${isActive ? " wb-hl-active" : ""}`}
      data-note-id={primary.id}
      data-note-ids={JSON.stringify(covering.map(({ note }) => note.id))}
      tabIndex={0}
      role="button"
      aria-pressed={isActive}
      aria-label={`打开高亮笔记：${excerptOf(primary.highlightText)}${covering.length > 1 ? `（此处有 ${covering.length} 条高亮）` : ""}`}
      onClick={() => onSelectHighlight?.(primary.id)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          event.stopPropagation();
          onSelectHighlight?.(primary.id);
        }
      }}
    >{content}</mark>);
  }
  return <div
    className="wb-structured-block"
    data-report-pointer={canonical.pointer}
    data-report-section={canonical.sectionPointer}
    data-report-section-title={canonical.sectionTitle}
  >{slices}</div>;
}

type SectionCallbacks = Pick<WorkbenchStructuredReportProps, "onAskSection" | "onDeriveResearch" | "onOpenSectionNotes">;

function ReportSectionFrame({ target, active, noteCount, children, headingLevel = 2, onAskSection, onDeriveResearch, onOpenSectionNotes }: SectionCallbacks & {
  target: ReportSectionActionTarget;
  active: boolean;
  noteCount: number;
  children: ReactNode;
  headingLevel?: number;
}) {
  const Heading = `h${Math.min(6, headingLevel)}` as "h2" | "h3" | "h4" | "h5" | "h6";
  return <section
    className="wb-structured-section"
    aria-label={target.title}
    data-section-pointer={target.sectionId}
    data-report-section-anchor={target.sectionId}
    data-report-section-title={target.title}
    data-active={active || undefined}
  >
    <Heading data-selection-ignore="true">{target.title}</Heading>
    {(onAskSection || onDeriveResearch || onOpenSectionNotes) && <div className="wb-outline-actions" role="group" aria-label={`${target.title} 操作`} data-selection-ignore="true">
      {onAskSection && <button type="button" onClick={() => onAskSection(target)}>就这节提问</button>}
      {onDeriveResearch && <button type="button" onClick={() => onDeriveResearch(target)}>基于此节再做深度研究</button>}
      {onOpenSectionNotes && <button type="button" onClick={() => onOpenSectionNotes(target.sectionId)}>关联笔记 ({noteCount})</button>}
    </div>}
    {children}
  </section>;
}

type FieldRow = readonly [label: string, value: string | number | null | undefined];
type ReaderItem = { block: ReportCollectionItem; fields: readonly FieldRow[]; badge?: string; url?: string | null };
type ReaderCollection = { pointer: string; fallbackTitle: string; items: ReaderItem[] };

function ItemFields({ fields, url }: { fields: readonly FieldRow[]; url?: string | null }) {
  const present = fields.filter(([, value]) => value !== undefined && value !== null && value !== "");
  const safeUrl = sanitizeHttpUrl(url);
  return <div data-selection-ignore="true">
    {safeUrl && <p><a href={safeUrl} target="_blank" rel="noopener noreferrer">{safeUrl}</a></p>}
    {present.length > 0 && <details>
      <summary>结构化字段</summary>
      <dl>{present.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="wb-structured-block">{value}</dd></div>)}</dl>
    </details>}
  </div>;
}

function clearOwnedDomSelection(container: HTMLElement | null) {
  if (!container) return;
  try {
    const selection = container.ownerDocument.defaultView?.getSelection();
    if (selection && (container.contains(selection.anchorNode) || container.contains(selection.focusNode))) selection.removeAllRanges();
  } catch { /* A detached document may no longer expose its selection. */ }
}

type ReaderSelection = {
  reportId: string;
  version?: string;
  archived: boolean;
  value: CapturedReportSelection;
};

export function WorkbenchStructuredReport({
  report, highlights, activeSectionPointer, activeNoteId, canWriteNotes, archived = false, noteBusy = false,
  noteCountBySection, onSelectHighlight, onCreateHighlight, onSelectionDismiss, onSelectionIntentReset, onAskSection, onAskSelection, onDeriveResearch, onOpenSectionNotes,
}: WorkbenchStructuredReportProps) {
  const containerRef = useRef<HTMLElement>(null);
  const [captured, setCaptured] = useState<ReaderSelection | null>(null);
  const selectionIntent = useRef<string | null>(null);
  const intentReset = useRef(onSelectionIntentReset);
  intentReset.current = onSelectionIntentReset;
  const selection = captured?.reportId === report.reportId && captured.version === report.version && captured.archived === archived ? captured.value : null;
  const highlightsByPointer = useMemo(() => {
    const grouped = new Map<string, StructuredReportHighlightInput[]>();
    for (const note of highlights ?? []) {
      const decoded = note.anchor === undefined ? null : decodeReportSelectionAnchor(note.anchor);
      // An explicit leaf anchor takes precedence over a section-wide fallback.
      const pointer = decoded?.blockPointer ?? note.sectionId;
      if (pointer === undefined) continue;
      const notes = grouped.get(pointer) ?? [];
      notes.push(note);
      grouped.set(pointer, notes);
    }
    return grouped;
  }, [highlights]);

  const dismissSelection = useCallback(() => {
    selectionIntent.current = null;
    setCaptured(null);
    clearOwnedDomSelection(containerRef.current);
    onSelectionDismiss?.();
  }, [onSelectionDismiss]);

  useLayoutEffect(() => {
    const container = containerRef.current;
    selectionIntent.current = null;
    intentReset.current?.();
    setCaptured(null);
    clearOwnedDomSelection(container);
    // Clear before React detaches the DOM; browsers otherwise retarget the range
    // to an ancestor, losing the evidence that this reader owned the selection.
    return () => clearOwnedDomSelection(container);
  }, [report.reportId, report.version, archived]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || activeSectionPointer == null) return;
    // Compare attributes directly, so arbitrary JSON Pointer tokens never become CSS selectors.
    const anchor = [...container.querySelectorAll<HTMLElement>("[data-report-section-anchor]")]
      .find((element) => element.getAttribute("data-report-section-anchor") === activeSectionPointer);
    const block = anchor ?? [...container.querySelectorAll<HTMLElement>("[data-report-pointer]")]
      .find((element) => element.getAttribute("data-report-pointer") === activeSectionPointer);
    if (typeof block?.scrollIntoView === "function") block.scrollIntoView({ block: "start" });
  }, [activeSectionPointer, report.reportId, report.version]);

  const updateSelection = useCallback(() => {
    const value = captureDomSelection(containerRef.current);
    const intent = value ? JSON.stringify([value.blockPointer, value.startCodePoint, value.endCodePoint, value.exact]) : null;
    if (intent !== selectionIntent.current) intentReset.current?.();
    selectionIntent.current = intent;
    setCaptured(value ? { reportId: report.reportId, version: report.version, archived, value } : null);
  }, [report.reportId, report.version, archived]);

  useEffect(() => {
    const document = containerRef.current?.ownerDocument;
    document?.addEventListener("selectionchange", updateSelection);
    return () => document?.removeEventListener("selectionchange", updateSelection);
  }, [updateSelection]);

  const captureSelection = (event: SyntheticEvent<HTMLElement>) => {
    const target = event.target as Node;
    const element = target.nodeType === 1 ? target as Element : target.parentElement;
    if (element?.closest('[data-selection-ignore="true"]')) return;
    updateSelection();
  };

  const blockView = (block: ReportTextBlock) => <CanonicalReportBlock
    report={report}
    block={block}
    highlights={highlightsByPointer.get(block.pointer)}
    activeNoteId={activeNoteId}
    onSelectHighlight={onSelectHighlight}
  />;

  const sectionFrame = (pointer: string, title: string, blocks: readonly ReportTextBlock[], children: ReactNode, sourceIds?: readonly string[], headingLevel = 2) => {
    const entry = report.toc.find((item) => item.sectionId === pointer);
    const text = blocks.map((block) => report.blocksByPointer[block.pointer]?.canonicalText ?? "").filter(Boolean).join("\n");
    const target: ReportSectionActionTarget = {
      sectionId: pointer,
      title: entry?.title ?? title,
      excerpt: text ? excerptOf(text) : undefined,
      sourceIds: sourceIds ?? entry?.sourceIds ?? [...new Set(blocks.flatMap((block) => block.sourceIds))],
    };
    return <ReportSectionFrame
      key={pointer}
      target={target}
      active={activeSectionPointer === pointer}
      noteCount={noteCountBySection?.[pointer] ?? 0}
      headingLevel={headingLevel}
      onAskSection={onAskSection}
      onDeriveResearch={onDeriveResearch}
      onOpenSectionNotes={onOpenSectionNotes}
    >{children}</ReportSectionFrame>;
  };

  const sectionBlocks = (section: ReportSection): ReportTextBlock[] => [...section.paragraphs, ...section.subsections.flatMap(sectionBlocks)];
  const sectionView = (section: ReportSection, headingLevel = 2): ReactNode => sectionFrame(section.pointer, section.title, sectionBlocks(section), <>
    <ReportSourceChips report={report} sourceIds={section.sourceIds} />
    {section.paragraphs.map(block => <div key={block.pointer}>
      {blockView(block)}<ReportSourceChips report={report} sourceIds={block.sourceIds} />
    </div>)}
    {section.subsections.map(child => sectionView(child, headingLevel + 1))}
  </>, section.sourceIds, headingLevel);

  const collections: ReaderCollection[] = [
    { pointer: "/taxonomy", fallbackTitle: "Taxonomy", items: report.taxonomy.map((block) => ({ block, fields: [
      ["problem", block.problem], ["approach", block.approach], ["tradeoff", block.tradeoff], ["description", block.description],
    ] })) },
    { pointer: "/gaps", fallbackTitle: "Research Gaps", items: report.gaps.map((block) => ({ block,
      badge: block.gapKind === "hypothesis" ? "假设（未证实）" : "研究空白",
      fields: [["title", block.title], ["observation", block.observation], ["question", block.question], ["validation", block.validation], ["description", block.description], ["status", block.status]],
    })) },
    { pointer: "/prProgress", fallbackTitle: "PR Progress", items: report.prProgress.map((block) => ({ block, url: block.url, fields: [
      ["sourceId", block.sourceId], ["title", block.title], ["problem", block.problem], ["optimization", block.optimization],
      ["effects_and_limits", block.effects_and_limits], ["description", block.description], ["repository", block.repository], ["number", block.number],
    ] })) },
    { pointer: "/papers", fallbackTitle: "Papers", items: report.papers.map((block) => ({ block, url: block.url, fields: [
      ["title", block.title], ["zhTitle", block.zhTitle], ["authors", block.authors.join(", ")], ["abstract", block.abstract],
      ["venue", block.venue], ["year", block.year], ["triage.relevance", block.triage?.relevance], ["triage.reason", block.triage?.reason],
    ] })) },
    { pointer: "/pullRequests", fallbackTitle: "Pull Requests", items: report.pullRequests.map((block) => ({ block, url: block.url, fields: [
      ["id", block.id], ["repository", block.repository], ["number", block.number], ["title", block.title], ["status", block.status], ["summary", block.summary], ["body", block.body],
    ] })) },
    { pointer: "/references", fallbackTitle: "References", items: report.references.map((block) => ({ block, url: block.url, fields: [
      ["id", block.id], ["title", block.title], ["authors", block.authors.join(", ")], ["year", block.year], ["kind", block.referenceKind],
    ] })) },
    ...Object.entries(report.additionalCollections).map(([field, items]) => ({
      pointer: `/${field}`, fallbackTitle: field, items: items.map((block) => ({ block, fields: [["id", block.id]] as FieldRow[] })),
    })),
  ];

  return <article
    ref={containerRef}
    className="wb-structured-report"
    aria-label="结构化报告"
    onMouseUp={captureSelection}
    onKeyUp={(event) => { if (event.key !== "Escape") captureSelection(event); }}
  >
    <header>
      <h1 data-selection-ignore="true">{report.title}</h1>
      <details data-selection-ignore="true"><summary>报告信息</summary>
      <div className="wb-outline-actions" data-selection-ignore="true">
        {report.version !== undefined && <span className="wb-retention-badge">版本 {report.version}</span>}
        {report.asOf !== undefined && <span>asOf: {report.asOf}</span>}
        {report.day !== undefined && <span>day: {report.day}</span>}
        {report.edition !== undefined && <span>edition: {report.edition}</span>}
        {report.status !== undefined && <span>status: {report.status}</span>}
      </div>
      <ReportMetadataSummary report={report} includeCoverageNotice={false} />
      </details>
      <ReportUnresolvedSourceNotice report={report} />
    </header>
    {report.singletonSections.map(section => sectionView(section))}
    {report.sections.map(section => sectionView(section))}
    {collections.map(({ pointer, fallbackTitle, items }) => items.length > 0 && sectionFrame(pointer, fallbackTitle, items.map(({ block }) => block), <>
      {items.map(({ block, fields, badge, url }) => <article className="wb-outline-claim" key={block.pointer}>
        <h3 data-selection-ignore="true">{block.title}</h3>
        {badge && <span className="wb-badge-hypothesis" data-selection-ignore="true">{badge}</span>}
        {block.blocks.map(leaf => <div key={leaf.pointer}>{blockView(leaf)}</div>)}
        <ReportSourceChips report={report} sourceIds={block.sourceIds} />
        <ItemFields fields={fields} url={url} />
      </article>)}
    </>))}
    {selection && <WorkbenchReportSelection
      onIntentChange={onSelectionIntentReset}
      selection={selection}
      canWrite={canWriteNotes}
      archived={archived}
      busy={noteBusy}
      onCreateNote={onCreateHighlight}
      onAskAgent={onAskSelection}
      onDismiss={dismissSelection}
    />}
  </article>;
}

export default WorkbenchStructuredReport;
