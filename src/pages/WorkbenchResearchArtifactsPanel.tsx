import { useId, useLayoutEffect, useState, type ReactNode } from "react";
import WorkbenchProjectEvidencePanel, { type ProjectEvidencePanelProps } from "./WorkbenchProjectEvidencePanel";
import { WorkbenchMechanismMatrix } from "./WorkbenchMechanismMatrix";
import { WorkbenchFalsifiableCard } from "./WorkbenchFalsifiableCard";
import { WorkbenchSkillRunPanel } from "./WorkbenchSkillRunPanel";
import { createProjectEpochGuard, type ProjectEpochToken, type SkillRunInvalidation, type WorkbenchSkillRunsApi } from "./workbench-skill-runs-api";
import type { FalsifiableJudgmentCard, MechanismMatrixEntry, ProjectEvidenceItem, WriteJudgment } from "./workbench-research-contracts";
import "./workbench-research-artifacts.css";

export type ResearchArtifactsScope = { projectId: string; authzEpoch: string | number; revocationEpoch?: string | number };
/** The host must stamp async data with the scope that originally requested it. */
export type ResearchArtifactsData = ResearchArtifactsScope & {
  evidence: readonly ProjectEvidenceItem[];
  judgments: readonly FalsifiableJudgmentCard[];
  matrix: readonly MechanismMatrixEntry[];
  runIds: readonly string[];
};
export type ResearchArtifactsSlotContext = ResearchArtifactsScope & { epoch: ProjectEpochToken };
export type WorkbenchResearchArtifactsPanelProps = ResearchArtifactsScope & {
  data?: ResearchArtifactsData;
  skillRunsApi: WorkbenchSkillRunsApi;
  canWrite?: boolean;
  renderReportPanel?: (context: ResearchArtifactsSlotContext) => ReactNode;
  renderMarkdown?: (markdown: string) => ReactNode;
  renderNotesAndArtifacts?: (context: ResearchArtifactsSlotContext) => ReactNode;
  evidenceActions?: Pick<ProjectEvidencePanelProps, "onRemove"> & Partial<Pick<ProjectEvidencePanelProps, "onRetry" | "onLoadMore" | "hasMore" | "loading" | "error">>;
  judgmentActions?: {
    onSave: (card: FalsifiableJudgmentCard, input: WriteJudgment, expectedRevision: number) => Promise<unknown>;
    onDelete: (card: FalsifiableJudgmentCard, expectedRevision: number) => Promise<unknown>;
  };
  onInvalidated?: (notice: SkillRunInvalidation) => void;
  activeTab?: ResearchArtifactsTab;
  onTabChange?: (tab: ResearchArtifactsTab) => void;
  renderEvidenceTools?: () => ReactNode;
  renderJudgmentTools?: () => ReactNode;
  status?: ReactNode;
};
const tabs = ["报告", "证据篮子", "机制矩阵与探新卡", "Skill 产物与运行"] as const;
export type ResearchArtifactsTab = (typeof tabs)[number];
export function WorkbenchResearchArtifactsPanel(props: WorkbenchResearchArtifactsPanelProps) {
  return <ArtifactsPanel key={JSON.stringify([props.projectId, props.authzEpoch, props.revocationEpoch ?? 0])} {...props} />;
}
function ArtifactsPanel({ projectId, authzEpoch, revocationEpoch = 0, data, skillRunsApi, canWrite = false,
  renderReportPanel, renderMarkdown, renderNotesAndArtifacts, evidenceActions, judgmentActions, onInvalidated,
  activeTab, onTabChange, renderEvidenceTools, renderJudgmentTools, status }: WorkbenchResearchArtifactsPanelProps) {
  const [localTab, setLocalTab] = useState<ResearchArtifactsTab>("报告");
  const tab = activeTab ?? localTab;
  const setTab = (next: ResearchArtifactsTab) => { setLocalTab(next); onTabChange?.(next); };
  const [view, setView] = useState<"matrix" | "cards">("matrix");
  const [kind, setKind] = useState<ProjectEvidencePanelProps["kind"]>("all");
  const [erased, setErased] = useState(false), [guard] = useState(createProjectEpochGuard);
  const id = useId();
  useLayoutEffect(() => () => guard.advance(), [guard]);
  const matches = !erased && data?.projectId === projectId && data.authzEpoch === authzEpoch && (data.revocationEpoch ?? 0) === revocationEpoch;
  const evidence = matches ? data.evidence.filter(item => item.projectId === projectId) : [];
  const judgments = matches ? data.judgments.filter(card => card.projectId === projectId) : [];
  const currentJudgments = judgments.filter(card => !judgments.some(other => other.id === card.id && other.revision > card.revision));
  // A matrix has no projectId on the wire: join it only to this project's current cards.
  const matrix = matches ? data.matrix.filter(entry => judgments.some(card => card.id === entry.judgmentId && card.revision === entry.judgmentRevision)
    && evidence.some(item => item.id === entry.evidenceId)) : [];
  const context: ResearchArtifactsSlotContext = { projectId, authzEpoch, revocationEpoch, epoch: guard.capture() };
  function erase(notice: SkillRunInvalidation) { guard.advance(); setErased(true); onInvalidated?.(notice); }
  const unavailable = async () => { throw new Error("Read-only view"); };
  return <aside className="wb-research-artifacts" aria-label="项目科研产物" data-project-id={projectId}>
    <div className="wb-research-tabs" role="tablist" aria-label="科研产物导航">{tabs.map((label, index) => <button
      key={label} type="button" role="tab" id={`${id}-tab-${index}`} aria-controls={`${id}-panel-${index}`}
      aria-selected={tab === label} tabIndex={tab === label ? 0 : -1} onClick={() => setTab(label)}
      onKeyDown={event => {
        const next = event.key === "ArrowRight" ? (index + 1) % tabs.length : event.key === "ArrowLeft" ? (index + tabs.length - 1) % tabs.length
          : event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : -1;
        if (next >= 0) { event.preventDefault(); setTab(tabs[next]); document.getElementById(`${id}-tab-${next}`)?.focus(); }
      }}>{label}</button>)}</div>
    {status}
    {!matches ? <p role="status">{erased ? "访问已撤销，已清除产物正文与草稿预览。" : "正在等待当前项目的授权数据。"}</p> : tabs.map((label, index) => <div key={label}
      className="wb-research-tabpanel" role="tabpanel" data-report-panel={index === 0} id={`${id}-panel-${index}`} aria-labelledby={`${id}-tab-${index}`} hidden={tab !== label}>
      {label === "报告" && (renderReportPanel?.(context) ?? <p>暂无报告，请从项目中选择报告。</p>)}
      {label === "证据篮子" && <>{renderEvidenceTools?.()}<WorkbenchProjectEvidencePanel projectId={projectId} items={evidence} kind={kind}
        {...evidenceActions} canWrite={canWrite && !!evidenceActions} onKindChange={setKind} onRemove={evidenceActions?.onRemove ?? unavailable} /></>}
      {label === "机制矩阵与探新卡" && <>
        {renderJudgmentTools?.()}
        <div className="wb-research-actions" role="group" aria-label="判断数据视图">
          <button type="button" aria-pressed={view === "matrix"} onClick={() => setView("matrix")}>机制矩阵</button>
          <button type="button" aria-pressed={view === "cards"} onClick={() => setView("cards")}>探新卡</button>
        </div>
        {view === "matrix" ? <WorkbenchMechanismMatrix entries={matrix} /> : currentJudgments.map(card => <WorkbenchFalsifiableCard key={`${card.id}:${card.revision}`}
          card={card} evidence={evidence} history={judgments} readOnly={!canWrite || !judgmentActions}
          onSave={(input, revision) => judgmentActions?.onSave(card, input, revision) ?? unavailable()}
          onDelete={revision => judgmentActions?.onDelete(card, revision) ?? unavailable()} />)}
        {view === "cards" && !judgments.length && <p>暂无当前项目的探新卡。</p>}
      </>}
      {label === "Skill 产物与运行" && <>
        <WorkbenchSkillRunPanel projectId={projectId} authzEpoch={authzEpoch} revocationEpoch={revocationEpoch}
          runIds={data.runIds} api={skillRunsApi} canWrite={canWrite} renderMarkdown={renderMarkdown} onInvalidated={erase} />
        <section className="wb-research-notes" aria-label="笔记与产物查看">{renderNotesAndArtifacts?.(context) ?? <p>选择笔记或产物后在此查看。</p>}</section>
      </>}
    </div>)}
  </aside>;
}
