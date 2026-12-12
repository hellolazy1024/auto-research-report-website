import type { LocalFileAnchor } from "./workbench-local-files-types";
import { useState, type ReactNode } from "react";
import WorkbenchMemoryProposal from "./WorkbenchMemoryProposal";
import { AgentSkillBadge } from "./WorkbenchAgentMessage";
import type { NoteLookupPage } from "./agent-note-results";
import type { Study } from "./workbench-api";
import type { AgentThinkingPhase, AgentThinkingStatus, AgentUsageSummary, MemberRole, ResearchCard, ResearchDays, RetrievalTraceHit, WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { THINKING_PHASE_LABELS, RESEARCH_DAYS, researchReportAvailability, normalizeResearchQuery, validResearchQuery, type AgentFailureRecord, type LocalResearchDraft } from "./workbench-agent-state";
import { parseResearchQuality, researchQualityCopy, researchReasonLabel, researchRequirementLabel, researchTitle } from "./workbench-quality";

export function ThinkingPhaseCard({ phase, status }: { phase: AgentThinkingPhase; status?: AgentThinkingStatus }) {
  if (!Object.hasOwn(THINKING_PHASE_LABELS, phase)) return null;
  return <details className="wb-agent-thinking-card"><summary role="status">{THINKING_PHASE_LABELS[phase]}{status === "completed" ? " · 已完成" : "…"}</summary></details>;
}
export function RetrievalTraceCard({ hits, sourceArchived, summary, onOpenReport, onOpenLocalFile }: {
  hits?: RetrievalTraceHit[]; onOpenLocalFile?: (anchor: LocalFileAnchor) => void; sourceArchived?: boolean; summary?: string; onOpenReport?: (id: string, sectionId?: string) => void;
}) {
  return <details className="wb-agent-retrieval-card" aria-label="检索来源"><summary>{hits ? `已检索 ${hits.length} 条资料` : "检索结果待确认"}</summary>
    <p className="wb-agent-meta">检索相关性表示资料与查询的匹配程度，不代表事实准确性。</p>
    {summary && <p>{summary}</p>}
    {sourceArchived && <span className="wb-agent-archived-badge">原文已归档</span>}
    <ul>{hits?.map((hit, index) => <li key={`${hit.resourceId}:${index}`}>
      <strong>{hit.title || "未命名来源"}</strong><p>{hit.sourcePath}</p>
      <p className="wb-agent-meta">模型 {hit.modelId || "未提供"} · 层级 {hit.level}</p>
      <span className="wb-agent-relevance-badge">检索相关性：{typeof hit.score === "number" && Number.isFinite(hit.score) ? hit.score.toFixed(3) : "未提供"}</span>
      {hit.sourceArchived && <span className="wb-agent-archived-badge">原文已归档</span>}
      <p>{hit.text}</p>
      {hit.fileId && hit.parseVersion && hit.locationId && onOpenLocalFile && <button onClick={() => onOpenLocalFile(hit as LocalFileAnchor)}>查看文件原文</button>}
      {hit.reportId && onOpenReport && <button onClick={() => onOpenReport(hit.reportId!, hit.sectionId)}>查看来源章节</button>}
    </li>)}</ul>
  </details>;
}
export function NoteLookupCard({ page, disabled, onNext, onReference }: {
  page: NoteLookupPage; disabled?: boolean; onNext?: () => void; onReference?: (id: string) => void;
}) {
  return <section className="wb-agent-retrieval-card" aria-label="本人笔记检索结果">
    <h3>本页匹配 {page.returnedNotes} 条笔记</h3>
    <p className="wb-agent-meta">本页已检查 {page.scannedNotes} 条候选；页数和结果会随笔记更新而变化。</p>
    {!page.notes.length && <p>{page.hasMore ? "本页没有匹配，仍有笔记尚未检索。" : "本次查询未找到更多匹配笔记。"}</p>}
    <ul>{page.notes.map(note => <li key={note.noteId}>
      <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{note.note_markdown || "（此笔记没有补充文字）"}</p>
      {note.sourceArchived ? <p>原文已归档，仅展示保留的本人笔记。</p> : note.highlight_text && <blockquote style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{note.highlight_text}</blockquote>}
      {note.textTruncated && <p className="wb-agent-meta">内容较长，本次仅展示部分文本。</p>}
      {onReference && <button disabled={disabled} onClick={() => onReference(note.noteId)}>引用这条笔记提问</button>}
    </li>)}</ul>
    {page.hasMore && onNext && <button disabled={disabled} onClick={onNext}>准备检索下一页</button>}
    {page.hasMore && <p className="wb-agent-meta">继续检索会准备新的提问，点击发送后才执行。</p>}
  </section>;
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
  return <section className="wb-agent-research-confirmation" aria-label="深度研究确认" data-call-id={serverCard?.callId}><h3>深度研究</h3>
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
const progressLabels: Record<string, string> = { queued: "排队中", searching: "搜索", synthesizing: "综合", supplementing: "补充检索", reviewing: "审阅", revising: "修订", rendering: "渲染", ready: "研究文件已生成", archived: "已归档", failed: "执行失败", deleted: "已删除", confirming: "正在确认研究状态", confirmed: "已确认，等待调度", rejected: "已取消研究草稿", expired: "确认已过期" };
export function ResearchProgressCard({ card, onOpenReport, onRefresh }: { card: ResearchCard; onOpenReport: (id: string) => void; onRefresh?: () => void }) {
  const { phase: reportedPhase, archived, deleted, complete, readableId } = researchReportAvailability(card);
  const phase = /^supplementing(?:_\d+)?$/.test(reportedPhase) ? "supplementing" : reportedPhase;
  const quality = parseResearchQuality(card), copy = researchQualityCopy[quality.qualityStatus];
  const title = researchTitle(card.title, card.query);
  const [draft, setDraft] = useState<{ query: string; days: ResearchDays; action: string } | null>(null);
  return <section className="wb-agent-research-progress" aria-label="研究进度" data-call-id={card.callId} tabIndex={-1} data-quality={complete ? quality.qualityStatus : undefined}><h3 style={{ overflowWrap: "anywhere" }}>{title}</h3>
    <AgentSkillBadge skill={card.toolName} />
    {title !== card.query && <details><summary>完整原提问</summary><p style={{ overflowWrap: "anywhere" }}>{card.query}</p></details>}
    <p role="status">{archived ? "已归档" : deleted ? "已删除" : complete ? copy.status : Object.hasOwn(progressLabels, phase) ? progressLabels[phase] : "等待服务端更新进度"}</p>
    {complete && <div aria-label="研究质量">
      <p>{copy.description}</p>
      {quality.bodyProduced === false && <p>本次未形成有证据支持的实质正文。</p>}
      {quality.missingRequirements.length > 0 && <div role="note" aria-label="未回答项与缺项"><strong>未回答项与缺项</strong><ul>{quality.missingRequirements.map(code => <li key={code}>{researchRequirementLabel(code)}</li>)}</ul></div>}
      {quality.reasonCodes.length > 0 && <div aria-label="研究限制与停止原因"><strong>研究限制与停止原因</strong><ul>{quality.reasonCodes.map(code => <li key={code}>{researchReasonLabel(code)}</li>)}</ul></div>}
      {Object.keys(quality.evidence).length > 0 && <p className="wb-agent-meta">检索到论文 {quality.evidence.papersRetrieved} 篇 · 已核查阅读 {quality.evidence.papersRead} 篇 · 直接来源 {quality.evidence.directSources} 项 · 间接参考 {quality.evidence.relatedSources} 项</p>}
    </div>}
    <ol className="wb-agent-progress-stages">{["searching", "synthesizing", "reviewing", "rendering"].map(stage => <li className="wb-agent-progress-stage" key={stage}
      aria-current={phase === stage ? "step" : undefined} data-state={card.stageHistory?.includes(stage) && phase !== stage ? "complete" : "pending"}>{progressLabels[stage]}</li>)}</ol>
    <div className="wb-agent-progress-badges">{(phase === "supplementing" || phase === "revising") && <span className="wb-agent-revision-badge">{progressLabels[phase]}</span>}
      {(card.reportArchived || phase === "archived") && <span className="wb-agent-archived-badge">原文已归档</span>}</div>
    {(card.errorCode || card.lastErrorCode) && <><p role="alert">报告生成暂时失败，请刷新查看任务状态。</p><details><summary>诊断详情</summary>{card.errorCode || card.lastErrorCode}</details></>}
    {card.reason && <p>{/[\u3400-\u9fff]/.test(card.reason) ? card.reason : "任务未能完成，请稍后重试。"}</p>}
    {readableId && <button className="wb-agent-open-report" onClick={() => onOpenReport(readableId)}>{copy.open}</button>}
    {complete && quality.nextActions.length > 0 && <div aria-label="后续研究建议"><p>后续建议（仅准备草稿）</p>{quality.nextActions.map(item => <button key={item.action} onClick={() => setDraft({ query: card.query,
      days: item.action === "expand_days" ? RESEARCH_DAYS.find(days => days > card.days) ?? 365 : card.days, action: item.action })}>{item.label}</button>)}</div>}
    {complete && draft && <section aria-label="新研究草稿"><h4>新研究草稿</h4>
      <p>{draft.action === "expand_days" ? "已为草稿扩大时间范围，请核对。" : draft.action === "retry_later" ? "建议稍后再手动发起新研究。" : "请围绕缺项调整检索词，保留需要回答的问题。"}</p>
      <label>草稿研究问题<textarea aria-label="草稿研究问题" value={draft.query} onChange={event => setDraft({ ...draft, query: event.target.value })} /></label>
      <label>草稿时间范围<select aria-label="草稿时间范围" value={draft.days} onChange={event => setDraft({ ...draft, days: Number(event.target.value) as ResearchDays })}>{RESEARCH_DAYS.map(days => <option key={days} value={days}>{days} 天</option>)}</select></label>
      {!validResearchQuery(draft.query) && <p>请将草稿问题调整为 2–120 个字符。</p>}
      <p>编辑后将草稿复制到研究输入框，再手动开始新研究。此处不会提交或消耗次数。</p>
      <button onClick={() => setDraft(null)}>关闭草稿</button>
    </section>}
    {onRefresh && <button onClick={onRefresh}>刷新研究状态</button>}
  </section>;
}
export function AgentFailureCard({ failure, onResend, onRefresh, onDismiss, onRetrySupersede, onRetryUncertainTurn, disabled }: { failure: AgentFailureRecord; onResend?: () => void; onRefresh?: () => void; onDismiss?: () => void; onRetrySupersede?: () => void; onRetryUncertainTurn?: () => void; disabled?: boolean }) {
  const titles = { not_sent: "未提交，可重试", status_unknown: "已提交，正在确认", execution_failed: "失败", quota_exceeded: "达到使用上限" };
  const message = failure.category === "status_unknown" ? "已提交，正在确认状态。请先刷新查看结果，避免重复提交。" : failure.category === "quota_exceeded" ? "当前请求次数较多，请稍后再试。" : /[\u3400-\u9fff]/.test(failure.message) ? failure.message : "请求未能完成，请稍后重试。";
  return <section role="alert" className="wb-agent-failure-card" data-category={failure.category} data-failure-key={failure.key}><h3>{titles[failure.category]}</h3><p>{message}</p>
    <AgentSkillBadge skill={failure.requestedSkill} />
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
