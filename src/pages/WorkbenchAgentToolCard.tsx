import { useState, type ReactNode } from "react";
import WorkbenchMemoryProposal from "./WorkbenchMemoryProposal";
import type { Study } from "./workbench-api";
import type { AgentThinkingPhase, AgentThinkingStatus, AgentUsageSummary, MemberRole, ResearchCard, ResearchDays, RetrievalTraceHit, WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { THINKING_PHASE_LABELS, RESEARCH_DAYS, normalizeResearchQuery, validResearchQuery, type AgentFailureRecord, type LocalResearchDraft } from "./workbench-agent-state";

export function ThinkingPhaseCard({ phase, status }: { phase: AgentThinkingPhase; status?: AgentThinkingStatus }) {
  if (!Object.hasOwn(THINKING_PHASE_LABELS, phase)) return null;
  return <div className="wb-agent-thinking-card" role="status">{THINKING_PHASE_LABELS[phase]}{status === "completed" ? " · 已完成" : "…"}</div>;
}
export function RetrievalTraceCard({ hits, sourceArchived, summary, onOpenReport }: {
  hits: RetrievalTraceHit[]; sourceArchived?: boolean; summary?: string; onOpenReport?: (id: string, sectionId?: string) => void;
}) {
  return <section className="wb-agent-retrieval-card" aria-label="检索来源"><h3>检索来源</h3>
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
  </section>;
}
export interface ResearchConfirmCardProps {
  card: ResearchCard | LocalResearchDraft; projects: Study[]; standalone: boolean; memberRole?: MemberRole;
  usage?: AgentUsageSummary | null; busy?: boolean; disabled?: boolean;
  onConfirm: (input: LocalResearchDraft) => void; onPrepare?: (input: LocalResearchDraft) => void; onCancel: () => void;
}
export function ResearchConfirmCard({ card, projects, standalone, memberRole, usage, busy, disabled, onConfirm, onPrepare, onCancel }: ResearchConfirmCardProps) {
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
  return <section className="wb-agent-research-confirmation" aria-label="研究查询确认"><h3>@研究查询 · {serverCard ? "等待确认" : "本地草稿"}</h3>
    {needsExplicitProject && <p>独立会话须先显式选择目标项目，绝不静默归属</p>}
    <label>目标项目<select aria-label="目标项目" value={projectId} disabled={busy || readonly} onChange={event => { setProjectId(event.target.value); setChosen(true); }}>
      <option value="">请选择目标项目</option>{projects.map(project => <option value={project.id} key={project.id}>{project.name}</option>)}
    </select></label>
    <label>研究问题<textarea aria-label="研究问题" value={query} disabled={busy || readonly} onChange={event => setQuery(event.target.value)} /></label>
    {!queryValid && <p role="status">请输入 2–120 个字符，且包含文字或数字。</p>}
    <label>时间范围<select aria-label="研究时间范围" value={days} disabled={busy || readonly} onChange={event => setDays(Number(event.target.value) as ResearchDays)}>
      {RESEARCH_DAYS.map(value => <option key={value} value={value}>{value} 天</option>)}</select></label>
    <div className="wb-agent-confirm-quota"><p>Track 1 剩余每日额度：{remaining ?? "待确认"}</p>
      <p>活跃任务 {quota?.active ?? track1?.active ?? "—"} / {quota?.activeJobLimit ?? track1?.activeJobLimit ?? "—"}</p>
      <p>北京时间日界 (Asia/Shanghai) · 重置时间 {quota?.resetsAt ?? track1?.resetsAt ?? "待确认"}</p></div>
    <p className="wb-agent-confirm-eta">预计耗时依据：{card.estimatedDurationBasis || "尚无可靠估计"}</p>
    {readonly && <p className="wb-agent-readonly-banner">Viewer 角色为只读权限，不可发起研究。</p>}
    {expired && <p role="status">确认凭证已过期，请重新准备确认卡。</p>}
    {serverCard?.lastErrorCode && <p role="status">上次确认已回退：{serverCard.lastErrorCode}。核对后可再次明确确认。</p>}
    {changed && <p role="status">研究参数已修改，请重新准备确认卡后确认。</p>}
    {!serverCard && <p>本地草稿尚未提交。准备确认卡不会消耗研究额度。</p>}
    <div className="wb-agent-confirm-actions">
      {onPrepare && (!serverCard || changed || expired) && <button disabled={blocked} onClick={() => onPrepare(input)}>准备确认卡</button>}
      <button className="wb-agent-primary" disabled={blocked || !serverCard || changed || expired || remaining === 0 || (quota && quota.remainingActive <= 0)} onClick={() => onConfirm(input)}>确认并消耗 1 次研究额度</button>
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
    {(card.errorCode || card.lastErrorCode) && <p role="alert">{card.errorCode || card.lastErrorCode} · {card.retryable ? "可在核实状态后显式重试" : "请刷新查看任务状态"}</p>}
    {card.reason && <p>{card.reason}</p>}
    {reportId && (card.reportReady || phase === "ready" || card.jobStatus === "complete") && <button className="wb-agent-open-report" onClick={() => onOpenReport(reportId)}>打开报告</button>}
    {onRefresh && <button onClick={onRefresh}>刷新研究状态</button>}
  </section>;
}
export function AgentFailureCard({ failure, onResend, onRefresh, onDismiss, onRetrySupersede, onRetryUncertainTurn, disabled }: { failure: AgentFailureRecord; onResend?: () => void; onRefresh?: () => void; onDismiss?: () => void; onRetrySupersede?: () => void; onRetryUncertainTurn?: () => void; disabled?: boolean }) {
  const titles = { not_sent: "未发送", status_unknown: "状态未知", execution_failed: "执行失败", quota_exceeded: "额度不足" };
  return <section role="alert" className="wb-agent-failure-card" data-category={failure.category}><h3>{titles[failure.category]}</h3><p>{failure.message}</p>
    {failure.category === "status_unknown" && <p>请求可能已被执行。请勿盲目重新发送，以免重复执行或重复计费；请先刷新查看状态。</p>}
    {failure.category === "not_sent" && <p>请求尚未进入执行，可明确重新发送。</p>}
    {failure.category === "quota_exceeded" && <p>请等待额度重置或联系管理员调整限额。Track 1 按北京时间 (Asia/Shanghai) 日界重置；Track 2 按 UTC 日界重置。</p>}
    {failure.traceId && <p className="wb-agent-meta">追踪编号：{failure.traceId}</p>}
    {failure.retryAfterSeconds !== undefined && <p>建议等待 {failure.retryAfterSeconds} 秒后再操作。</p>}
    {failure.category !== "status_unknown" && failure.canResendDraft && onResend && <button disabled={disabled} onClick={onResend}>{failure.category === "not_sent" ? "重新发送" : "明确重试"}</button>}
    {onRefresh && <button disabled={disabled} onClick={onRefresh}>{failure.category === "status_unknown" ? "刷新状态" : "刷新查看状态"}</button>}
    {onDismiss && <button disabled={disabled} onClick={onDismiss}>{failure.operationKind === "turn" ? "我已核对会话记录，解除锁定" : "我已核对并关闭提示"}</button>}
    {onRetrySupersede && <button disabled={disabled} onClick={onRetrySupersede}>重试作废旧草案</button>}
    {onRetryUncertainTurn && <button disabled={disabled} onClick={onRetryUncertainTurn}>用原幂等键重试原请求</button>}
  </section>;
}
export function AgentMemoryProposalCard({ renderMemoryProposal, ...props }: WorkbenchMemoryProposalProps & { renderMemoryProposal?: (props: WorkbenchMemoryProposalProps) => ReactNode }) {
  return <div className="wb-agent-memory-proposal-slot">{renderMemoryProposal ? renderMemoryProposal(props) : <>
    <WorkbenchMemoryProposal {...props} onEditAndConfirm={props.version === undefined ? undefined : props.onEditAndConfirm} />
    {props.version === undefined && props.state === "proposed" && <span className="wb-agent-meta">编辑前请打开知识库读取最新版本。</span>}
  </>}</div>;
}
