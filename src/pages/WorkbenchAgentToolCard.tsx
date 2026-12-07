import { useState, type ReactNode } from "react";
import WorkbenchMemoryProposal from "./WorkbenchMemoryProposal";
import type { Study } from "./workbench-api";
import type { AgentThinkingPhase, AgentThinkingStatus, AgentUsageSummary, MemberRole, ResearchCard, ResearchDays, RetrievalTraceHit, WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { THINKING_PHASE_LABELS, RESEARCH_DAYS, normalizeResearchQuery, validResearchQuery, type AgentFailureRecord, type LocalResearchDraft } from "./workbench-agent-state";

export function ThinkingPhaseCard({ phase, status }: { phase: AgentThinkingPhase; status?: AgentThinkingStatus }) {
  if (!Object.hasOwn(THINKING_PHASE_LABELS, phase)) return null;
  return <details className="wb-agent-thinking-card"><summary role="status">{THINKING_PHASE_LABELS[phase]}{status === "completed" ? " · 已完成" : "…"}</summary></details>;
}
export function RetrievalTraceCard({ hits, sourceArchived, summary, onOpenReport }: {
  hits: RetrievalTraceHit[]; sourceArchived?: boolean; summary?: string; onOpenReport?: (id: string, sectionId?: string) => void;
}) {
  return <details className="wb-agent-retrieval-card" aria-label="检索来源"><summary>已检索 {hits.length} 条资料</summary>
    <p className="wb-agent-meta">检索相关性表示资料与查询的匹配程度，不代表事实准确性。</p>
    {summary && <p>{summary}</p>}
    {sourceArchived && <span className="wb-agent-archived-badge">原文已归档</span>}
    <ul>{hits.map((hit, index) => <li key={`${hit.resourceId}:${index}`}>
      <strong>{hit.title || "未命名来源"}</strong><p>{hit.sourcePath}</p>
      <p className="wb-agent-meta">模型 {hit.modelId || "未提供"} · 层级 {hit.level}</p>
      <span className="wb-agent-relevance-badge">检索相关性：{typeof hit.score === "number" && Number.isFinite(hit.score) ? hit.score.toFixed(3) : "未提供"}</span>
      {hit.sourceArchived && <span className="wb-agent-archived-badge">原文已归档</span>}
      <p>{hit.text}</p>
      {hit.reportId && onOpenReport && <button onClick={() => onOpenReport(hit.reportId!, hit.sectionId)}>查看来源章节</button>}
    </li>)}</ul>
  </details>;
}
export interface ResearchConfirmCardProps {
  card: ResearchCard | LocalResearchDraft; projects: Study[]; standalone: boolean; memberRole?: MemberRole;
  usage?: AgentUsageSummary | null; busy?: boolean; disabled?: boolean;
  onConfirm: (input: LocalResearchDraft) => void; onPrepare?: (input: LocalResearchDraft) => void; onCancel: () => void;
  onStart?: (input: LocalResearchDraft) => void;
}
export function ResearchConfirmCard({ card, projects, standalone, memberRole, usage, busy, disabled, onConfirm, onPrepare, onCancel, onStart }: ResearchConfirmCardProps) {
  const serverCard = "callId" in card ? card : undefined;
  const needsExplicitProject = standalone || !card.projectId;
  const [projectId, setProjectId] = useState(needsExplicitProject ? "" : card.projectId);
  const [query, setQuery] = useState(card.query), [days, setDays] = useState<ResearchDays>(card.days);
  const [chosen, setChosen] = useState(!needsExplicitProject);
  const queryValid = validResearchQuery(query), projectValid = projects.some(project => project.id === projectId);
  const quota = serverCard?.quota, track1 = usage?.track1;
  const remaining = quota?.remainingDaily ?? (track1 ? Math.max(0, track1.dailyGenerationLimit - track1.charged) : undefined);
  const readonly = memberRole === "viewer", input = { projectId, query: normalizeResearchQuery(query), days };
  const expired = serverCard && serverCard.confirmationExpiresAt * (serverCard.confirmationExpiresAt < 1e12 ? 1000 : 1) <= Date.now();
  const blocked = disabled || busy || readonly || !chosen || !projectValid || !queryValid;
  const changed = !!serverCard && (projectId !== serverCard.projectId || input.query !== serverCard.query || days !== serverCard.days);
  return <section className="wb-agent-research-confirmation" aria-label="深度研究确认"><h3>深度研究</h3>
    {needsExplicitProject && <p>请选择报告归属的目标项目。</p>}
    <label>目标项目<select aria-label="目标项目" value={projectId} disabled={busy || readonly} onChange={event => { setProjectId(event.target.value); setChosen(true); }}>
      <option value="">请选择目标项目</option>{projects.map(project => <option value={project.id} key={project.id}>{project.name}</option>)}
    </select></label>
    <label>研究问题<textarea aria-label="研究问题" value={query} disabled={busy || readonly} onChange={event => setQuery(event.target.value)} /></label>
    {!queryValid && <p role="status">请输入 2–120 个字符，且包含文字或数字。</p>}
    <label>时间范围<select aria-label="研究时间范围" value={days} disabled={busy || readonly} onChange={event => setDays(Number(event.target.value) as ResearchDays)}>
      {RESEARCH_DAYS.map(value => <option key={value} value={value}>{value} 天</option>)}</select></label>
    <p className="wb-agent-confirm-eta">预计需要十几分钟。点击开始研究后会消耗 1 次研究次数。</p>
    {(remaining === 0 || (quota && quota.remainingActive <= 0)) && <p role="status">当前请求次数较多，请稍后再试。</p>}
    {readonly && <p className="wb-agent-readonly-banner">当前账号为只读权限，不能发起研究。</p>}
    {expired && <p role="status">确认已过期，开始研究时将重新核对。</p>}
    {serverCard?.lastErrorCode && <p role="status">上次请求未能执行，请核对后重试。</p>}
    {changed && <p role="status">将按修改后的问题与范围开始研究。</p>}
    <div className="wb-agent-confirm-actions">
      {onStart ? <button className="wb-agent-primary" disabled={blocked || remaining === 0 || (quota && quota.remainingActive <= 0)} onClick={() => onStart(input)}>开始研究</button> : <>
        {onPrepare && (!serverCard || changed || expired) && <button disabled={blocked} onClick={() => onPrepare(input)}>准备确认卡</button>}
        <button className="wb-agent-primary" disabled={blocked || !serverCard || changed || expired || remaining === 0 || (quota && quota.remainingActive <= 0)} onClick={() => onConfirm(input)}>开始研究</button></>}
      <button className="wb-agent-cancel" disabled={busy} onClick={onCancel}>取消</button>
    </div>
  </section>;
}
const progressLabels: Record<string, string> = { queued: "排队中", searching: "搜索", synthesizing: "综合", supplementing: "补充检索", reviewing: "审阅", revising: "修订", rendering: "渲染", ready: "报告就绪", archived: "已归档", failed: "执行失败", deleted: "已删除", confirming: "正在确认研究状态", confirmed: "已确认，等待调度", rejected: "已取消研究草稿", expired: "确认已过期" };
export function ResearchProgressCard({ card, onOpenReport, onRefresh }: { card: ResearchCard; onOpenReport: (id: string) => void; onRefresh?: () => void }) {
  const reportedPhase = card.progressPhase || card.stage || card.jobStatus || card.status;
  const phase = /^supplementing(?:_\d+)?$/.test(reportedPhase) ? "supplementing" : reportedPhase;
  const reportId = card.jobId || card.reportId;
  return <section className="wb-agent-research-progress" aria-label="研究进度"><h3>{card.query}</h3>
    <p role="status">{Object.hasOwn(progressLabels, phase) ? progressLabels[phase] : "等待服务端更新进度"}</p>
    <ol className="wb-agent-progress-stages">{["searching", "synthesizing", "reviewing", "rendering"].map(stage => <li className="wb-agent-progress-stage" key={stage}
      aria-current={phase === stage ? "step" : undefined} data-state={card.stageHistory?.includes(stage) && phase !== stage ? "complete" : "pending"}>{progressLabels[stage]}</li>)}</ol>
    <div className="wb-agent-progress-badges">{(phase === "supplementing" || phase === "revising") && <span className="wb-agent-revision-badge">{progressLabels[phase]}</span>}
      {(card.reportArchived || phase === "archived") && <span className="wb-agent-archived-badge">原文已归档</span>}</div>
    {(card.errorCode || card.lastErrorCode) && <><p role="alert">报告生成暂时失败，请刷新查看任务状态。</p><details><summary>诊断详情</summary>{card.errorCode || card.lastErrorCode}</details></>}
    {card.reason && <p>{/[\u3400-\u9fff]/.test(card.reason) ? card.reason : "任务未能完成，请稍后重试。"}</p>}
    {reportId && (card.reportReady || phase === "ready" || card.jobStatus === "complete") && <button className="wb-agent-open-report" onClick={() => onOpenReport(reportId)}>打开报告</button>}
    {onRefresh && <button onClick={onRefresh}>刷新研究状态</button>}
  </section>;
}
export function AgentFailureCard({ failure, onResend, onRefresh, onDismiss, onRetrySupersede, onRetryUncertainTurn, disabled }: { failure: AgentFailureRecord; onResend?: () => void; onRefresh?: () => void; onDismiss?: () => void; onRetrySupersede?: () => void; onRetryUncertainTurn?: () => void; disabled?: boolean }) {
  const titles = { not_sent: "未提交，可重试", status_unknown: "已提交，正在确认", execution_failed: "失败", quota_exceeded: "达到使用上限" };
  const message = failure.category === "status_unknown" ? "已提交，正在确认状态。请先刷新查看结果，避免重复提交。" : failure.category === "quota_exceeded" ? "当前请求次数较多，请稍后再试。" : /[\u3400-\u9fff]/.test(failure.message) ? failure.message : "请求未能完成，请稍后重试。";
  return <section role="alert" className="wb-agent-failure-card" data-category={failure.category}><h3>{titles[failure.category]}</h3><p>{message}</p>
    {failure.category === "status_unknown" && <p>请求可能已被执行。请勿盲目重新发送，以免重复执行或重复计费；请先刷新查看状态。</p>}
    {failure.category === "not_sent" && <p>请求尚未进入执行，可明确重新发送。</p>}
    {failure.code === "site_budget_exhausted" ? <p>全站试用额度暂不可用，请稍后重试或联系管理员</p> : failure.category === "quota_exceeded" && <p>请稍后再试，或联系管理员。</p>}
    {failure.traceId && <details className="wb-agent-meta"><summary>诊断详情</summary><p>追踪编号：{failure.traceId}</p><p>{failure.code}</p></details>}
    {failure.retryAfterSeconds !== undefined && <p>建议等待 {failure.retryAfterSeconds} 秒后再操作。</p>}
    {failure.category !== "status_unknown" && failure.canResendDraft && onResend && <button disabled={disabled} onClick={onResend}>{failure.category === "not_sent" ? "重新发送" : "明确重试"}</button>}
    {onRefresh && <button disabled={disabled} onClick={onRefresh}>{failure.category === "status_unknown" ? "刷新状态" : "刷新查看状态"}</button>}
    {onDismiss && <button disabled={disabled} onClick={onDismiss}>{failure.operationKind === "turn" ? "我已核对会话记录，解除锁定" : "我已核对并关闭提示"}</button>}
    {onRetrySupersede && <button disabled={disabled} onClick={onRetrySupersede}>重新核对研究请求</button>}
    {onRetryUncertainTurn && <button disabled={disabled} onClick={onRetryUncertainTurn}>核实原请求</button>}
  </section>;
}
export function AgentMemoryProposalCard({ renderMemoryProposal, ...props }: WorkbenchMemoryProposalProps & { renderMemoryProposal?: (props: WorkbenchMemoryProposalProps) => ReactNode }) {
  return <div className="wb-agent-memory-proposal-slot">{renderMemoryProposal ? renderMemoryProposal(props) : <>
    <WorkbenchMemoryProposal {...props} onEditAndConfirm={props.version === undefined ? undefined : props.onEditAndConfirm} />
    {props.version === undefined && props.state === "proposed" && <span className="wb-agent-meta">编辑前请打开知识库读取最新版本。</span>}
  </>}</div>;
}
