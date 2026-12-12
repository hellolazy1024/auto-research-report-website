import WorkbenchSectionResearchUnavailable from "./WorkbenchSectionResearchUnavailable";
import { useId, useMemo, useRef, useState, type ReactNode } from "react";
import { type DerivedClaimProjection, type ReportSection, type ReportTocEntry, type SelectableReportBlock, type StructuredReportDocument } from "./workbench-report-model";
import {
  ReportMetadataSummary,
  ReportSourceChips,
  ReportUnresolvedSourceNotice,
  type ReportSectionActionTarget,
} from "./WorkbenchStructuredReport";
import { reportDisplayText, reportDisplayTitle, reportLabel } from "./workbench-report-presentation";
import { reportSourceMaterials } from "./workbench-report-sources";
import "./workbench-reader.css";

export interface WorkbenchReportOutlineProps {
  report: StructuredReportDocument;
  activeSectionPointer?: string | null;
  noteCountBySection?: Readonly<Record<string, number>>;
  canAskAgent?: boolean;
  canDeriveResearch?: boolean;
  initialFilters?: ReportOutlineFilters;
  onFiltersChange?: (filters: ReportOutlineFilters) => void;
  onJumpToSection?: (sectionPointer: string, blockPointer?: string) => void;
  onAskSection?: (target: ReportSectionActionTarget) => void;
  onDeriveResearch?: (target: ReportSectionActionTarget) => void;
  onOpenSectionNotes?: (sectionPointer: string) => void;
}

type OutlineFilter = "all" | "unresolved" | "gaps";
export type ReportOutlineFilters = { filter: OutlineFilter; query: string };
const DEFAULT_FILTERS: ReportOutlineFilters = { filter: "all", query: "" };
const FILTERS: readonly { value: OutlineFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "unresolved", label: "仅未解析来源 (unresolved)" },
  { value: "gaps", label: "仅空白与假设" },
];

function tocTarget(entry: ReportTocEntry): ReportSectionActionTarget {
  return { sectionId: entry.sectionId, title: entry.title, sourceIds: entry.sourceIds };
}

function claimTarget(claim: DerivedClaimProjection): ReportSectionActionTarget {
  return {
    sectionId: claim.sectionPointer,
    blockPointer: claim.pointer,
    title: claim.sectionTitle,
    excerpt: claim.text,
    sourceIds: claim.sources.map((source) => source.id),
  };
}

type OutlineActionProps = Pick<WorkbenchReportOutlineProps,
  "canAskAgent" | "canDeriveResearch" | "onJumpToSection" | "onAskSection" | "onDeriveResearch" | "onOpenSectionNotes"
>;

function OutlineActions({ target, noteCount, canAskAgent, canDeriveResearch, onJumpToSection, onAskSection, onDeriveResearch, onOpenSectionNotes }: OutlineActionProps & {
  target: ReportSectionActionTarget;
  noteCount?: number;
}) {
  return <div className="wb-outline-actions" role="group" aria-label={`${target.title} 操作`}>
    <button type="button" disabled={!onJumpToSection} onClick={() => {
      if (target.blockPointer === undefined) onJumpToSection?.(target.sectionId);
      else onJumpToSection?.(target.sectionId, target.blockPointer);
    }}>定位原文</button>
    {onAskSection && canAskAgent !== false && <button type="button" onClick={() => onAskSection(target)}>就这节提问</button>}
    {onDeriveResearch && canDeriveResearch !== false && <WorkbenchSectionResearchUnavailable />}
    {onOpenSectionNotes && <button type="button" onClick={() => onOpenSectionNotes(target.sectionId)}>关联笔记 ({noteCount ?? 0})</button>}
  </div>;
}

function hasExcerptText({ pointer, sectionPointer }: Pick<SelectableReportBlock, "pointer" | "sectionPointer">) {
  // The parser also indexes heading-only records so their sections remain navigable.
  return pointer === sectionPointer || !/\/(?:title|zhTitle|title_zh|label|name)$/u.test(pointer);
}

function OverviewExcerpt({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const excerptId = useId();
  const prefix = /^([\s\S]{120})[\s\S]/u.exec(text)?.[1];
  const preview = prefix ? prefix.trimEnd() + "…" : text;
  return <>
    <p id={excerptId} className="wb-outline-excerpt">{expanded ? text : preview}</p>
    {prefix && <button type="button" className="wb-outline-excerpt-toggle" aria-controls={excerptId}
      aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
      {expanded ? "收起摘录" : "展开完整摘录"}
    </button>}
  </>;
}

function ReportOverview({ report, onJumpToSection, onOpenFilters, onOpenDirectory }: Pick<WorkbenchReportOutlineProps, "report" | "onJumpToSection"> & {
  onOpenFilters: () => void;
  onOpenDirectory: () => void;
}) {
  const { summarySection, excerpt } = useMemo(() => {
    const claims = report.claims.filter(hasExcerptText);
    const summarySection = ["/tldr", "/summary", "/abstract"].find(pointer =>
      claims.some(claim => claim.sectionPointer === pointer));
    const bodySections = new Set(report.sections.map(section => section.pointer));
    const excerpt = claims.find(claim => summarySection
      ? claim.sectionPointer === summarySection
      : bodySections.has(claim.sectionPointer));
    return { summarySection, excerpt };
  }, [report.claims, report.sections]);
  const boundaries = report.singletonSections.flatMap(section => {
    if (!["/scopeSummary", "/limitations", "/coverage_notice", "/coverageNotice"].includes(section.pointer)) return [];
    const excerpts = section.paragraphs.filter(hasExcerptText);
    return excerpts.length ? [{ section, excerpts }] : [];
  });
  const openQuestion = report.gaps.find(gap => gap.question.trim());
  const excerptTarget = excerpt && claimTarget(excerpt);

  return <section className="wb-outline-overview" aria-label="核心发现与证据边界">
    <div className="wb-outline-overview-heading">
      <h2>{summarySection || !excerpt ? "核心发现" : "正文摘录"}</h2>
      <nav aria-label="要点页导航">
        <button type="button" onClick={onOpenDirectory}>目录</button>
        <button type="button" onClick={onOpenFilters}>筛选</button>
      </nav>
    </div>
    {!excerpt && <p>报告未提供摘要、结论或可摘录的正文，现有材料不足以概括主要发现。</p>}
    {!summarySection && excerpt && <p>报告未提供独立摘要或结论，以下摘录自正文。</p>}
    {excerpt && excerptTarget && <article className="wb-outline-claim" key={excerpt.claimId}>
      <OverviewExcerpt text={reportDisplayText(excerpt.text, report.blocksByPointer[excerpt.pointer].runs)} />
      {excerptTarget.sourceIds.length
        ? <ReportSourceChips report={report} sourceIds={excerptTarget.sourceIds} />
        : <p className="wb-muted">这段原文未标注来源。</p>}
      <OutlineActions target={{ ...excerptTarget, title: reportLabel(excerptTarget.title) }} onJumpToSection={onJumpToSection} />
    </article>}
    {(boundaries.length > 0 || openQuestion) && <div className="wb-outline-boundaries">
      <h3>证据边界与待验证问题</h3>
      {boundaries.map(({ section, excerpts }) => {
        const title = reportLabel(section.title);
        return <div key={section.pointer}>
          <h4>{title}</h4>
          {excerpts.map(block => <div key={block.pointer}>
            <OverviewExcerpt text={reportDisplayText(block.canonicalText, block.runs)} />
            <ReportSourceChips report={report} sourceIds={block.sourceIds} />
            <OutlineActions onJumpToSection={onJumpToSection}
              target={{ sectionId: block.sectionPointer, blockPointer: block.pointer, title, sourceIds: block.sourceIds }} />
          </div>)}
        </div>;
      })}
      {openQuestion && <div>
        <h4>待验证问题</h4>
        <OverviewExcerpt text={openQuestion.question} />
        <ReportSourceChips report={report} sourceIds={openQuestion.sourceIds} />
        <OutlineActions onJumpToSection={onJumpToSection} target={{
          sectionId: openQuestion.sectionPointer, blockPointer: openQuestion.blocks[0]?.pointer,
          title: "待验证问题", sourceIds: openQuestion.sourceIds,
        }} />
      </div>}
    </div>}
  </section>;
}

function SourceCounts({ report, sourceIds, materialUrls }: {
  report: StructuredReportDocument; sourceIds: readonly string[]; materialUrls?: readonly (string | null)[];
}) {
  const { materialCount, identifierCount, unresolvedIds } = reportSourceMaterials(report, sourceIds, materialUrls);
  return <>
    <span className="wb-retention-badge">独立材料 {materialCount}</span>
    <span className="wb-retention-badge">来源标识 {identifierCount}</span>
    <span className="wb-retention-badge">未解析来源 {unresolvedIds.length}</span>
  </>;
}

function OutlineSnapshot({ field, value }: { field: string; value: unknown }) {
  const [open, setOpen] = useState(false);
  const preview = useMemo(() => open ? JSON.stringify(value, null, 2) ?? "未提供" : null, [open, value]);
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{field}{Array.isArray(value) ? ` (${value.length})` : ""}</summary>
    {preview !== null && <pre className="wb-structured-block">{preview}</pre>}
  </details>;
}

export function WorkbenchReportOutline({
  report, activeSectionPointer, noteCountBySection, canAskAgent, canDeriveResearch,
  onJumpToSection, onAskSection, onDeriveResearch, onOpenSectionNotes, initialFilters, onFiltersChange,
}: WorkbenchReportOutlineProps) {
  const [{ filter, query }, setFilters] = useState(initialFilters ?? DEFAULT_FILTERS);
  function updateFilters(next: ReportOutlineFilters) {
    setFilters(next);
    onFiltersChange?.(next);
  }
  const searchId = useId();
  const searchRef = useRef<HTMLInputElement>(null);
  const directoryRef = useRef<HTMLHeadingElement>(null);
  const keyword = query.trim().toLocaleLowerCase();
  const sectionsByPointer = useMemo(() => new Map(report.sections.map(section => [section.pointer, section])), [report.sections]);
  const displayByPointer = useMemo(() => new Map(Object.entries(report.blocksByPointer).map(([pointer, block]) =>
    [pointer, reportDisplayText(block.canonicalText, block.runs)])), [report.blocksByPointer]);
  const materialUrlsBySection = new Map([
    ["/papers", report.papers.map(item => item.url)],
    ["/pullRequests", report.pullRequests.map(item => item.url)],
    ["/prProgress", report.prProgress.map(item => item.url)],
    ["/references", report.references.map(item => item.url)],
  ]);
  const subsectionText = (section: ReportSection): string => [section.title, section.pointer, ...section.sourceIds,
    ...section.sources.map(source => source.title),
    ...section.paragraphs.flatMap(block => [block.canonicalText, displayByPointer.get(block.pointer)]),
    ...section.subsections.map(subsectionText)].join("\n");
  const subsectionList = (sections: readonly ReportSection[]): ReactNode => {
    const visible = sections.filter(section => (!keyword || subsectionText(section).toLocaleLowerCase().includes(keyword))
      && (filter !== "unresolved" || section.sources.some(source => !source.resolved)));
    if (!visible.length) return null;
    return <ul className="wb-outline-toc" aria-label="子章节">{visible.map(section => <li key={section.pointer}>
      <button type="button" disabled={!onJumpToSection} onClick={() => onJumpToSection?.(section.pointer)}>{reportLabel(section.title)}</button>
      <details><summary>报告信息</summary><code>{section.pointer}</code></details>
      <ReportSourceChips report={report} sourceIds={section.sourceIds} />
      {subsectionList(section.subsections)}
    </li>)}</ul>;
  };
  const sectionTexts = useMemo(() => {
    const grouped = new Map<string, string[]>();
    for (const block of Object.values(report.blocksByPointer)) {
      const texts = grouped.get(block.sectionPointer) ?? [];
      texts.push(block.canonicalText);
      const display = displayByPointer.get(block.pointer);
      if (display !== undefined && display !== block.canonicalText) texts.push(display);
      grouped.set(block.sectionPointer, texts);
    }
    return grouped;
  }, [report.blocksByPointer, displayByPointer]);

  const visibleToc = report.toc.filter((entry) => {
    if (filter === "unresolved" && entry.unresolvedCount === 0) return false;
    if (filter === "gaps" && !entry.isHypothesis) return false;
    const section = sectionsByPointer.get(entry.sectionId);
    return !keyword || [entry.title, reportLabel(entry.title), entry.sectionId, section ? subsectionText(section) : "", ...entry.sourceIds, ...entry.sources.map((source) => source.title ?? ""), ...(sectionTexts.get(entry.sectionId) ?? [])]
      .join("\n").toLocaleLowerCase().includes(keyword);
  });
  const visibleClaims = report.claims.filter((claim) => {
    if (filter === "unresolved" && !claim.hasUnresolvedSources) return false;
    if (filter === "gaps" && !claim.isHypothesis) return false;
    return !keyword || [claim.text, displayByPointer.get(claim.pointer), claim.sectionTitle, reportLabel(claim.sectionTitle), claim.pointer,
      ...claim.sources.flatMap((source) => [source.id, source.title ?? ""])]
      .join("\n").toLocaleLowerCase().includes(keyword);
  });

  const actions: OutlineActionProps = { canAskAgent, canDeriveResearch, onJumpToSection, onAskSection, onDeriveResearch };
  const snapshots: readonly (readonly [string, unknown])[] = [
    ["taxonomy", report.taxonomy], ["gaps", report.gaps], ["prProgress", report.prProgress],
    ["papers", report.papers], ["pullRequests", report.pullRequests], ["coverage", report.coverage], ["review", report.review],
    ["references", report.references], ["limitations", report.limitations], ["methodology", report.methodology],
    ["abstract", report.abstract], ["researchQuestions", report.researchQuestions], ["sections", report.sections],
    ["intro", report.intro], ["summary", report.summary], ["tldr", report.tldr], ["scopeSummary", report.scopeSummary],
    ["candidateCoverage", report.candidateCoverage], ["coverageNotice", report.coverageNotice],
    ["additionalSingletons", report.additionalSingletons], ["additionalCollections", report.additionalCollections],
    ["singletonSections", report.singletonSections],
  ];

  return <section className="wb-outline-panel" aria-label="要点">
    <ReportOverview report={report} onJumpToSection={onJumpToSection}
      onOpenDirectory={() => directoryRef.current?.focus()}
      onOpenFilters={() => searchRef.current?.focus()} />
    <details className="wb-outline-metadata">
      <summary>报告信息与统计</summary>
      <p>{reportDisplayTitle(report.title, report.query)}</p>
      <p className="wb-structured-block"><strong>完整原始提问：</strong>{report.query ?? report.title}</p>
      {report.query && report.title !== report.query && <p className="wb-structured-block"><strong>归档标题：</strong>{report.title}</p>}
      <div className="wb-outline-actions" aria-label="报告指标">
        <span className="wb-retention-badge">目录章节 {report.toc.length}</span>
        <span className="wb-retention-badge">报告要点 {report.claims.length}</span>
        <SourceCounts report={report} sourceIds={[...Object.keys(report.knownSources), ...report.unresolvedSourceIds]}
          materialUrls={[...materialUrlsBySection.values()].flat()} />
      </div>
      <div className="wb-outline-actions" aria-label="报告元数据">
        {report.version !== undefined && <span className="wb-retention-badge">版本 {report.version}</span>}
        {report.asOf !== undefined && <span>asOf: {report.asOf}</span>}
        {report.day !== undefined && <span>day: {report.day}</span>}
        {report.edition !== undefined && <span>edition: {report.edition}</span>}
        {report.status !== undefined && <span>status: {report.status}</span>}
      </div>
      <ReportMetadataSummary report={report} />
      <ReportUnresolvedSourceNotice report={report} />
    </details>

    <div className="wb-note-editor" role="search" aria-label="筛选报告要点">
      <div className="wb-view-switch" role="group" aria-label="筛选范围">
        {FILTERS.map((option) => <button
          key={option.value}
          type="button"
          className="wb-view-switch-btn"
          aria-pressed={filter === option.value}
          onClick={() => updateFilters({ filter: option.value, query })}
        >{option.label}</button>)}
      </div>
      <label htmlFor={searchId}>搜索关键词或来源 ID</label>
      <input id={searchId} ref={searchRef} type="search" value={query} placeholder="关键词 / 来源 ID"
        onChange={event => updateFilters({ filter, query: event.target.value })} />
    </div>

    <section aria-label="目录（TOC）">
      <h3 ref={directoryRef} tabIndex={-1}>目录（TOC）</h3>
      <p role="status">显示 {visibleToc.length} / {report.toc.length} 个章节</p>
      <ol className="wb-outline-toc">
        {visibleToc.map((entry) => {
          const noteCount = noteCountBySection?.[entry.sectionId] ?? 0;
          const isActive = activeSectionPointer === entry.sectionId || (activeSectionPointer != null && report.blocksByPointer[activeSectionPointer]?.sectionPointer === entry.sectionId);
          return <li key={entry.sectionId} className="wb-outline-claim" aria-current={isActive ? "location" : undefined}>
            <h4>{reportLabel(entry.title)}</h4>
            <details><summary>报告信息</summary><code>{entry.sectionId}</code></details>
            <div className="wb-outline-actions">
              <span className="wb-retention-badge">条目 {entry.itemCount}</span>
              <SourceCounts report={report} sourceIds={entry.sourceIds} materialUrls={materialUrlsBySection.get(entry.sectionId)} />
              <span className="wb-retention-badge">关联笔记 ({noteCount})</span>
              {entry.isHypothesis && <span className="wb-badge-hypothesis">假设/空白</span>}
            </div>
            <ReportSourceChips report={report} sourceIds={entry.sourceIds} />
            <OutlineActions {...actions} target={tocTarget(entry)} noteCount={noteCount} onOpenSectionNotes={onOpenSectionNotes} />
            {subsectionList(sectionsByPointer.get(entry.sectionId)?.subsections ?? [])}
          </li>;
        })}
      </ol>
      {visibleToc.length === 0 && <p>没有符合筛选条件的目录条目。</p>}
    </section>

    <section aria-label="报告要点">
      <h3>报告要点</h3>
      <p className="wb-reader-archived" role="note">以下要点整理自报告正文，未核对的来源已单独标注。</p>
      <p role="status">显示 {visibleClaims.length} / {report.claims.length} 条要点</p>
      {visibleClaims.map((claim) => <article className="wb-outline-claim" key={claim.claimId}>
        <div className="wb-outline-actions">
          <span className="wb-badge-projection">报告要点</span>
          {claim.isHypothesis && <span className="wb-badge-hypothesis">假设 / 研究空白</span>}
        </div>
        <h4>{claim.sectionTitle}</h4>
        <details><summary>报告信息</summary><code>{claim.pointer}</code></details>
        <p>{displayByPointer.get(claim.pointer)}</p>
        <ReportSourceChips report={report} sourceIds={claim.sources.map((source) => source.id)} />
        <OutlineActions {...actions} target={claimTarget(claim)} />
      </article>)}
      {visibleClaims.length === 0 && <p>没有符合筛选条件的要点。</p>}
    </section>

    <section aria-label="报告结构化目录快览">
      <h3>报告结构化目录快览</h3>
      {snapshots.map(([field, value]) => <OutlineSnapshot key={field} field={field} value={value} />)}
    </section>
  </section>;
}

export default WorkbenchReportOutline;
