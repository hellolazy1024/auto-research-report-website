import { useId, useMemo, useState, type ReactNode } from "react";
import { type DerivedClaimProjection, type ReportSection, type ReportTocEntry, type StructuredReportDocument } from "./workbench-report-model";
import {
  ReportMetadataSummary,
  ReportSourceChips,
  ReportUnresolvedSourceNotice,
  type ReportSectionActionTarget,
} from "./WorkbenchStructuredReport";
import "./workbench-reader.css";

export interface WorkbenchReportOutlineProps {
  report: StructuredReportDocument;
  activeSectionPointer?: string | null;
  noteCountBySection?: Readonly<Record<string, number>>;
  canAskAgent?: boolean;
  canDeriveResearch?: boolean;
  onJumpToSection?: (sectionPointer: string, blockPointer?: string) => void;
  onAskSection?: (target: ReportSectionActionTarget) => void;
  onDeriveResearch?: (target: ReportSectionActionTarget) => void;
  onOpenSectionNotes?: (sectionPointer: string) => void;
}

type OutlineFilter = "all" | "unresolved" | "gaps";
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
    {onAskSection && canAskAgent !== false && <button type="button" onClick={() => onAskSection(target)}>向 Agent 追问此节</button>}
    {onDeriveResearch && canDeriveResearch !== false && <button type="button" onClick={() => onDeriveResearch(target)}>衍生子调研</button>}
    {onOpenSectionNotes && <button type="button" onClick={() => onOpenSectionNotes(target.sectionId)}>关联笔记 ({noteCount ?? 0})</button>}
  </div>;
}

export function WorkbenchReportOutline({
  report, activeSectionPointer, noteCountBySection, canAskAgent, canDeriveResearch,
  onJumpToSection, onAskSection, onDeriveResearch, onOpenSectionNotes,
}: WorkbenchReportOutlineProps) {
  const [filter, setFilter] = useState<OutlineFilter>("all");
  const [query, setQuery] = useState("");
  const searchId = useId();
  const keyword = query.trim().toLocaleLowerCase();
  const sectionsByPointer = useMemo(() => new Map(report.sections.map(section => [section.pointer, section])), [report.sections]);
  const subsectionText = (section: ReportSection): string => [section.title, section.pointer, ...section.sourceIds,
    ...section.paragraphs.map(block => block.canonicalText), ...section.subsections.map(subsectionText)].join("\n");
  const subsectionList = (sections: readonly ReportSection[]): ReactNode => {
    const visible = sections.filter(section => (!keyword || subsectionText(section).toLocaleLowerCase().includes(keyword))
      && (filter !== "unresolved" || section.sources.some(source => !source.resolved)));
    if (!visible.length) return null;
    return <ul className="wb-outline-toc" aria-label="子章节">{visible.map(section => <li key={section.pointer}>
      <button type="button" disabled={!onJumpToSection} onClick={() => onJumpToSection?.(section.pointer)}>{section.title}</button>
      <p><code>{section.pointer}</code></p>
      <ReportSourceChips report={report} sourceIds={section.sourceIds} />
      {subsectionList(section.subsections)}
    </li>)}</ul>;
  };
  const sectionTexts = useMemo(() => {
    const grouped = new Map<string, string[]>();
    for (const block of Object.values(report.blocksByPointer)) {
      const texts = grouped.get(block.sectionPointer) ?? [];
      texts.push(block.canonicalText);
      grouped.set(block.sectionPointer, texts);
    }
    return grouped;
  }, [report.blocksByPointer]);

  const visibleToc = report.toc.filter((entry) => {
    if (filter === "unresolved" && entry.unresolvedCount === 0) return false;
    if (filter === "gaps" && !entry.isHypothesis) return false;
    const section = sectionsByPointer.get(entry.sectionId);
    return !keyword || [entry.title, entry.sectionId, section ? subsectionText(section) : "", ...entry.sourceIds, ...entry.sources.map((source) => source.title ?? ""), ...(sectionTexts.get(entry.sectionId) ?? [])]
      .join("\n").toLocaleLowerCase().includes(keyword);
  });
  const visibleClaims = report.claims.filter((claim) => {
    if (filter === "unresolved" && !claim.hasUnresolvedSources) return false;
    if (filter === "gaps" && !claim.isHypothesis) return false;
    return !keyword || [claim.text, claim.sectionTitle, claim.pointer, ...claim.sources.flatMap((source) => [source.id, source.title ?? ""])]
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

  return <section className="wb-outline-panel" aria-label="大纲与 Claims">
    <header>
      <h2>大纲与 Claims</h2>
      <p>{report.title}</p>
      <div className="wb-outline-actions" aria-label="报告指标">
        <span className="wb-retention-badge">目录章节 {report.toc.length}</span>
        <span className="wb-retention-badge">派生 Claims {report.claims.length}</span>
        <span className="wb-retention-badge">目录来源 {Object.keys(report.knownSources).length}</span>
        <span className="wb-retention-badge">未解析来源 {report.unresolvedSourceIds.length}</span>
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
    </header>

    <div className="wb-note-editor" role="search" aria-label="筛选目录与 Claims">
      <div className="wb-view-switch" role="group" aria-label="筛选范围">
        {FILTERS.map((option) => <button
          key={option.value}
          type="button"
          className="wb-view-switch-btn"
          aria-pressed={filter === option.value}
          onClick={() => setFilter(option.value)}
        >{option.label}</button>)}
      </div>
      <label htmlFor={searchId}>搜索关键词或来源 ID</label>
      <input id={searchId} type="search" value={query} placeholder="关键词 / source ID" onChange={(event) => setQuery(event.target.value)} />
    </div>

    <section aria-label="目录（TOC）">
      <h3>目录（TOC）</h3>
      <p role="status">显示 {visibleToc.length} / {report.toc.length} 个章节</p>
      <ol className="wb-outline-toc">
        {visibleToc.map((entry) => {
          const noteCount = noteCountBySection?.[entry.sectionId] ?? 0;
          const isActive = activeSectionPointer === entry.sectionId || (activeSectionPointer != null && report.blocksByPointer[activeSectionPointer]?.sectionPointer === entry.sectionId);
          return <li key={entry.sectionId} className="wb-outline-claim" aria-current={isActive ? "location" : undefined}>
            <h4>{entry.title}</h4>
            <p><code>{entry.sectionId}</code></p>
            <div className="wb-outline-actions">
              <span className="wb-retention-badge">条目 {entry.itemCount}</span>
              <span className="wb-retention-badge">来源 {entry.sourceIds.length}</span>
              <span className="wb-retention-badge">关联笔记 ({noteCount})</span>
              {entry.unresolvedCount > 0 && <span className="wb-source-chip wb-source-chip-unresolved">unresolved ({entry.unresolvedCount})</span>}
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

    <section aria-label="派生 Claims 投影">
      <h3>派生 Claims 投影</h3>
      <p className="wb-reader-archived" role="note">派生阅读投影：以下条目由报告段落与结构化字段确定性投影生成，逐字保留 sourceIds；未在报告文献/PR 目录中登记的编号明确标记为 unresolved，绝不编造来源。</p>
      <p role="status">显示 {visibleClaims.length} / {report.claims.length} 条 Claims</p>
      {visibleClaims.map((claim) => <article className="wb-outline-claim" key={claim.claimId}>
        <div className="wb-outline-actions">
          <span className="wb-badge-projection">{claim.projectionBadge}</span>
          {claim.isHypothesis && <span className="wb-badge-hypothesis">假设 / 研究空白</span>}
        </div>
        <h4>{claim.sectionTitle}</h4>
        <p><code>{claim.pointer}</code></p>
        <p>{claim.text}</p>
        <ReportSourceChips report={report} sourceIds={claim.sources.map((source) => source.id)} />
        <OutlineActions {...actions} target={claimTarget(claim)} />
      </article>)}
      {visibleClaims.length === 0 && <p>没有符合筛选条件的 Claims。</p>}
    </section>

    <section aria-label="报告结构化目录快览">
      <h3>报告结构化目录快览</h3>
      {snapshots.map(([field, value]) => <details key={field}>
        <summary>{field}{Array.isArray(value) ? ` (${value.length})` : ""}</summary>
        <pre className="wb-structured-block">{value === undefined ? "未提供" : JSON.stringify(value, null, 2)}</pre>
      </details>)}
    </section>
  </section>;
}

export default WorkbenchReportOutline;
