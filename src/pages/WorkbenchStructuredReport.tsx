import WorkbenchSectionResearchUnavailable from "./WorkbenchSectionResearchUnavailable";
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
import { reportDisplayReplacements, reportDisplayTitle, reportLabel } from "./workbench-report-presentation";
import { reportMaterialKey, reportSourceMaterials } from "./workbench-report-sources";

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
  scrollToActiveSection?: boolean;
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
export function ReportSourceChips({ report, sourceIds, materialUrl, contextTitle }: {
  report: StructuredReportDocument;
  sourceIds: readonly string[];
  materialUrl?: string | null;
  contextTitle?: string;
}) {
  const { materials, unresolvedIds } = reportSourceMaterials(report, sourceIds);
  const fallbackUrl = sanitizeHttpUrl(materialUrl);
  const fallbackKey = reportMaterialKey(fallbackUrl, "");
  if (!materials.length && !unresolvedIds.length && !fallbackUrl) return null;
  return <div aria-label="来源" data-selection-ignore="true">
    {materials.map(({ key, records }) => {
      const [primary] = records;
      const safeUrl = sanitizeHttpUrl(records.find(record => record.url)?.url) ?? (key === fallbackKey ? fallbackUrl : null);
      const label = primary.title === contextTitle ? primary.id : `${primary.id} · ${primary.title}`;
      return <div className="wb-source-material" key={key}>
        {safeUrl
          ? <a className="wb-source-chip" href={safeUrl} target="_blank" rel="noopener noreferrer">{label}</a>
          : <span className="wb-source-chip">{label}</span>}
        {records.length > 1 && <details>
          <summary>来源标识（{records.length}）</summary>
          <ul>{records.map(record => <li key={record.id}>
            <span>{record.id}</span>{record.url && <span className="wb-source-record-url">{record.url}</span>}
          </li>)}</ul>
        </details>}
      </div>;
    })}
    {unresolvedIds.map(id => <span key={id} className="wb-source-chip wb-source-chip-unresolved">{id} · 来源待核对</span>)}
    {fallbackUrl && !materials.some(material => material.key === fallbackKey) &&
      <a className="wb-source-chip" href={fallbackUrl} target="_blank" rel="noopener noreferrer">打开材料</a>}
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

function CanonicalReportBlock({ report, block, heading, highlights, activeNoteId, onSelectHighlight }: {
  report: StructuredReportDocument;
  block: ReportTextBlock;
  heading?: string;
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

  const headingEnd = heading?.length ?? 0;
  const replacements = reportDisplayReplacements(text, canonical.runs).filter(part => part.start >= headingEnd);
  const boundaries = new Set([0, text.length]);
  if (headingEnd) boundaries.add(headingEnd);
  for (const replacement of replacements) { boundaries.add(replacement.start); boundaries.add(replacement.end); }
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
  // Localized labels are atomic display spans backed by their original text.
  // Keep legacy note coordinates, including notes that selected part of a key.
  const offsets = [...boundaries].filter(offset => !replacements.some(part => offset > part.start && offset < part.end)).sort((a, b) => a - b);
  const headingSlices: ReactNode[] = [];
  const slices: ReactNode[] = [];
  let runIndex = 0;
  for (let index = 0; index < offsets.length - 1; index++) {
    const start = offsets[index];
    const end = offsets[index + 1];
    const output = end <= headingEnd ? headingSlices : slices;
    while (runIndex < runs.length && runs[runIndex].end <= start) runIndex++;
    const run = runs[runIndex]?.start <= start ? runs[runIndex].run : undefined;
    const replacement = replacements.find(part => part.start === start && part.end === end);
    const content = replacement
      ? <span data-report-canonical-text={text.slice(start, end)}>{replacement.text}</span>
      : styledText(text.slice(start, end), run);
    const covering = matches.filter((match) => replacement ? match.start < end && match.end > start : match.start <= start && match.end >= end);
    const isActiveNote = (note: StructuredReportHighlightInput) => activeNoteId != null && (note.id === activeNoteId || note.externalNoteId === activeNoteId);
    const primary = covering.find(({ note }) => isActiveNote(note))?.note ?? covering[0]?.note;
    if (!primary) {
      output.push(<span key={start}>{content}</span>);
      continue;
    }
    const isActive = isActiveNote(primary);
    output.push(<mark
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
  >{heading && <h3>{headingSlices}</h3>}{slices}</div>;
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
      {onDeriveResearch && <WorkbenchSectionResearchUnavailable />}
      {onOpenSectionNotes && <button type="button" onClick={() => onOpenSectionNotes(target.sectionId)}>关联笔记 ({noteCount})</button>}
    </div>}
    {children}
  </section>;
}

type FieldRow = readonly [label: string, value: string | number | null | undefined];
type ReaderItem = { block: ReportCollectionItem; fields: readonly FieldRow[]; badge?: string; url?: string | null };
type ReaderCollection = { pointer: string; fallbackTitle: string; items: ReaderItem[] };

function referenceMaterials(report: StructuredReportDocument, items: readonly ReaderItem[]) {
  const groups = new Map<string, ReaderItem[]>();
  for (const item of items) {
    const record = item.block.id ? report.knownSources[item.block.id] : undefined;
    const key = reportMaterialKey(item.url, item.block.pointer, record?.githubPullRequestId);
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return [...groups.values()];
}

function ItemFields({ fields, url, rawText }: { fields: readonly FieldRow[]; url?: string | null; rawText?: string }) {
  const present = [...fields, ["url", url] as const].filter(([, value]) => value !== undefined && value !== null && value !== "");
  return <div data-selection-ignore="true">
    {(present.length > 0 || rawText) && <details>
      <summary>结构化字段</summary>
      <dl>{present.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="wb-structured-block">{value}</dd></div>)}</dl>
      {rawText && <pre className="wb-structured-block">{rawText}</pre>}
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
  report, highlights, activeSectionPointer, scrollToActiveSection = true, activeNoteId, canWriteNotes, archived = false, noteBusy = false,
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
    if (!container || activeSectionPointer == null || !scrollToActiveSection) return;
    // Compare attributes directly, so arbitrary JSON Pointer tokens never become CSS selectors.
    const anchor = [...container.querySelectorAll<HTMLElement>("[data-report-section-anchor]")]
      .find((element) => element.getAttribute("data-report-section-anchor") === activeSectionPointer);
    const block = anchor ?? [...container.querySelectorAll<HTMLElement>("[data-report-pointer]")]
      .find((element) => element.getAttribute("data-report-pointer") === activeSectionPointer);
    if (typeof block?.scrollIntoView === "function") block.scrollIntoView({ block: "start" });
  }, [activeSectionPointer, report.reportId, report.version, scrollToActiveSection]);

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

  const blockView = (block: ReportTextBlock, heading?: string) => <CanonicalReportBlock
    report={report}
    block={block}
    heading={heading}
    highlights={highlightsByPointer.get(block.pointer)}
    activeNoteId={activeNoteId}
    onSelectHighlight={onSelectHighlight}
  />;

  const sectionFrame = (pointer: string, title: string, blocks: readonly ReportTextBlock[], children: ReactNode, sourceIds?: readonly string[], headingLevel = 2) => {
    const entry = report.toc.find((item) => item.sectionId === pointer);
    const text = blocks.map((block) => report.blocksByPointer[block.pointer]?.canonicalText ?? "").filter(Boolean).join("\n");
    const target: ReportSectionActionTarget = {
      sectionId: pointer,
      title: reportLabel(entry?.title ?? title),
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
  const sectionView = (section: ReportSection, headingLevel = 2): ReactNode => {
    const fields = section.paragraphs.filter(block => section.pointer === "/methodology" || block.runs.some(run => run.field));
    return sectionFrame(section.pointer, section.title, sectionBlocks(section), <>
      <ReportSourceChips report={report} sourceIds={section.sourceIds} />
      {section.paragraphs.map(block => <div key={block.pointer}>
        {blockView(block)}<ReportSourceChips report={report} sourceIds={block.sourceIds} />
      </div>)}
      {section.subsections.map(child => sectionView(child, headingLevel + 1))}
      {fields.length > 0 && <details data-selection-ignore="true"><summary>结构化字段</summary>
        <pre className="wb-structured-block">{fields.map(block => block.canonicalText).join("\n")}</pre>
      </details>}
    </>, section.sourceIds, headingLevel);
  };

  const collections: ReaderCollection[] = [
    { pointer: "/taxonomy", fallbackTitle: "Taxonomy", items: report.taxonomy.map((block) => ({ block, fields: [
      ["problem", block.problem], ["approach", block.approach], ["tradeoff", block.tradeoff], ["description", block.description],
    ] })) },
    { pointer: "/gaps", fallbackTitle: "Research Gaps", items: report.gaps.map((block) => ({ block,
      badge: block.gapKind === "hypothesis" || block.status === "待验证假设" ? "假设（未证实）" : "研究空白",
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
  const supportingPointers = new Set(["/methodology", "/limitations", "/coverage_notice", "/coverageNotice"]);
  const collectionOrder = ["/taxonomy", "/prProgress", "/pullRequests", "/papers", "/gaps"];
  const orderedCollections = collections.filter(group => group.pointer !== "/references").sort((a, b) => {
    const rank = (pointer: string) => { const index = collectionOrder.indexOf(pointer); return index < 0 ? collectionOrder.length : index; };
    return rank(a.pointer) - rank(b.pointer);
  });
  const collectionView = ({ pointer, fallbackTitle, items }: ReaderCollection) => {
    const groups = pointer === "/references" ? referenceMaterials(report, items) : items.map(item => [item]);
    return items.length > 0 && sectionFrame(pointer, fallbackTitle, items.map(({ block }) => block), <>
      {groups.map(group => {
        const [primary] = group;
        const firstBlock = primary.block.blocks[0];
        const titleAsHeading = firstBlock?.canonicalText.startsWith(`${primary.block.title}\n`);
        return <article className="wb-outline-claim" key={primary.block.pointer}>
          {!titleAsHeading && <h3 data-selection-ignore="true">{primary.block.title}</h3>}
          {primary.badge && <span className="wb-badge-hypothesis" data-selection-ignore="true">{primary.badge}</span>}
          {group.flatMap(({ block }) => block.blocks.map(leaf =>
            <div key={leaf.pointer}>{blockView(leaf, titleAsHeading && leaf === firstBlock ? primary.block.title : undefined)}</div>))}
          <ReportSourceChips report={report} sourceIds={group.flatMap(({ block }) => block.sourceIds)}
            materialUrl={group.find(item => item.url)?.url} contextTitle={primary.block.title} />
          {group.map(({ block, fields, url }) => <ItemFields key={block.pointer} fields={fields} url={url} rawText={block.canonicalText} />)}
        </article>;
      })}
    </>);
  };
  const sparseMaterials = [
    ...report.singletonSections.filter(section => section.paragraphs.some(block => block.canonicalText.trim())).map(section => reportLabel(section.title)),
    ...collections.filter(group => group.items.length > 0).map(group => reportLabel(group.fallbackTitle)),
  ];
  const sparseNotice = sparseMaterials.length
    ? `本报告未提供摘要或完整章节，当前包含${sparseMaterials.join("、")}。请结合材料与局限阅读。`
    : "本报告暂无可阅读内容，未提供摘要、章节或其他材料。";

  return <article
    ref={containerRef}
    className="wb-structured-report"
    aria-label="结构化报告"
    onMouseUp={captureSelection}
    onKeyUp={(event) => { if (event.key !== "Escape") captureSelection(event); }}
  >
    <header>
      <h1 data-selection-ignore="true">{reportDisplayTitle(report.title, report.query)}</h1>
      {!report.abstract && !report.sections.length && <aside className="wb-reader-archived" role="status" data-selection-ignore="true">{sparseNotice}</aside>}
      <details data-selection-ignore="true"><summary>报告信息</summary>
      <p className="wb-structured-block"><strong>完整原始提问：</strong>{report.query ?? report.title}</p>
      {report.query && report.title !== report.query && <p className="wb-structured-block"><strong>归档标题：</strong>{report.title}</p>}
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
    {report.singletonSections.filter(section => !supportingPointers.has(section.pointer)).map(section => sectionView(section))}
    {report.sections.map(section => sectionView(section))}
    {orderedCollections.map(collectionView)}
    {["/methodology", "/limitations", "/coverage_notice", "/coverageNotice"].flatMap(pointer => report.singletonSections.filter(section => section.pointer === pointer)).map(section => sectionView(section))}
    {collections.filter(group => group.pointer === "/references").map(collectionView)}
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
