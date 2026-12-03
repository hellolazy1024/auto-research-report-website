import type { ReactNode } from "react";
import type { MemberRole, ResearchCard, WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { isTurnStreaming, type AgentFailureRecord, type AgentWorkspaceState, type LocalResearchDraft } from "./workbench-agent-state";
import WorkbenchAgentMessage from "./WorkbenchAgentMessage";
import { AgentFailureCard, AgentMemoryProposalCard, ResearchConfirmCard, ResearchProgressCard, RetrievalTraceCard, ThinkingPhaseCard } from "./WorkbenchAgentToolCard";
import { formatNusd } from "./WorkbenchAgentUsage";

export interface WorkbenchAgentConversationProps {
  state: AgentWorkspaceState; memberRole?: MemberRole; disabled?: boolean; busy?: boolean; legacyContext?: string;
  hidden?: boolean; onOpenReport: (id: string, sectionId?: string) => void; onToggleReader: () => void;
  onToggleDrawer: () => void; onMemory: () => void; onCancelTurn: () => void; onRefresh: () => void; onResend?: () => void;
  onDismissFailure?: (failure: AgentFailureRecord) => void; onRefreshFailure: (failure: AgentFailureRecord) => void;
  onRetrySupersede: (failure: AgentFailureRecord) => void; recoveryBusy?: boolean;
  onRetryUncertainTurn: (sessionId: string) => void;
  onPrepareResearch: (draft: LocalResearchDraft, card?: ResearchCard) => void;
  onConfirmResearch: (card: ResearchCard, draft: LocalResearchDraft) => void; onRejectResearch: (card?: ResearchCard) => void;
  onRefreshResearch: (callId: string) => void;
  memoryProposalProps: (proposal: NonNullable<AgentWorkspaceState["activeTurn"]>["memoryProposals"][number]) => WorkbenchMemoryProposalProps;
  renderMemoryProposal?: (props: WorkbenchMemoryProposalProps) => ReactNode;
}
export default function WorkbenchAgentConversation(props: WorkbenchAgentConversationProps) {
  const { state } = props, turn = state.activeTurn, streaming = isTurnStreaming(turn);
  const project = state.projects.find(item => item.id === state.activeProjectId), standalone = state.sessionDetail ? state.sessionDetail.studyId === null : state.activeProjectId === null;
  const merged = !!turn && state.sessionDetail?.messages.some(message => message.role === "assistant" && message.turnId === turn.turnId);
  return <>
    <header className="wb-agent-heading" hidden={props.hidden}><div>
      <span className="wb-agent-meta">{project?.name || (state.activeProjectId ? "项目对话" : "独立会话")}</span>
      <h2>{state.sessionDetail?.title || "新对话"}</h2>
      <button onClick={props.onMemory}>{state.sessionDetail?.memoryMode === "auto_commit_with_undo" ? "自动内化可撤销" : "确认后写入"}</button>
      {props.legacyContext && <p className="wb-agent-meta">{props.legacyContext}</p>}
    </div><div className="wb-agent-actions">
      <button className="wb-agent-drawer-toggle" aria-controls="wb-agent-sidebar" onClick={props.onToggleDrawer}>项目与对话</button>
      <button aria-controls="wb-agent-reader" aria-expanded={state.reader.open} onClick={props.onToggleReader}>{state.reader.open ? "收起报告栏" : "打开报告栏"}</button>
      {streaming && <button className="wb-agent-cancel-execution" onClick={props.onCancelTurn}>取消当前执行</button>}
    </div></header>
    <div className="wb-message-history" hidden={props.hidden} tabIndex={0} aria-label="对话记录">
      {state.sessionLoading && <p role="status">正在读取对话…</p>}
      {state.sessionError && <p role="alert">{state.sessionError}<button onClick={props.onRefresh}>重新读取对话</button></p>}
      {!state.sessionLoading && !state.sessionDetail?.messages.length && !turn && <div className="wb-agent-welcome"><h2 className="wb-agent-title">从一个研究问题开始</h2><p>选择项目以隔离知识范围，或开启独立会话。输入 @ 选择技能或引用。</p></div>}
      <div className="wb-agent-messages">{state.sessionDetail?.messages.map(message => <WorkbenchAgentMessage key={message.messageId} message={message} onOpenReport={props.onOpenReport} />)}</div>
      {turn && <div className="wb-agent-live-turn" aria-label="当前执行">
        {turn.streamState === "connecting" && <p role="status">正在连接执行流…</p>}
        {turn.streamState === "reconnecting" && <div className="wb-agent-stream-warning" role="status">连接中断，正在按已接收事件恢复当前执行。请勿重复发送。</div>}
        {turn.resumeUnavailable && <div className="wb-agent-stream-warning" data-code="resume_unavailable" role="alert">stream_resume_unavailable：事件已无法续接。执行状态未知，请刷新查看状态；不会自动重发。</div>}
        {turn.thinkingPhase && <ThinkingPhaseCard phase={turn.thinkingPhase} status={turn.thinkingStatus} />}
        {turn.toolCalls.map(call => <div key={call.callId}>
          {(call.hits || call.resultSummary) && <RetrievalTraceCard hits={call.hits || []} sourceArchived={call.sourceArchived} summary={call.resultSummary} onOpenReport={props.onOpenReport} />}
          {call.tool === "research_query" && call.status === "pending_confirmation" && !state.researchCards.some(card => card.callId === call.callId) && <div role="status">研究查询等待确认。<button onClick={() => props.onRefreshResearch(call.callId)}>读取研究确认卡</button></div>}
        </div>)}
        {!merged && (turn.streamingBody || turn.citations.length > 0) && <WorkbenchAgentMessage streaming={streaming} onOpenReport={props.onOpenReport}
          message={{ messageId: turn.messageId || `${turn.turnId}:live`, turnId: turn.turnId, sessionId: turn.sessionId, role: "assistant", body: turn.streamingBody, sourceRefs: [], createdAt: "", citations: turn.citations }} />}
        {turn.memoryProposals.map(proposal => <AgentMemoryProposalCard key={proposal.proposalId} {...props.memoryProposalProps(proposal)} renderMemoryProposal={props.renderMemoryProposal} />)}
        {turn.usageRecords.length > 0 && <p className="wb-agent-meta">本轮已结算：{turn.usageRecords.reduce((total, item) => total + item.tokens, 0)} tokens · {formatNusd(turn.usageRecords.reduce((total, item) => total + item.costNusd, 0))} USD</p>}
        {turn.terminalStatus && <p role="status">{turn.terminalStatus === "completed" ? "执行完成" : turn.terminalStatus === "cancelled" ? "执行已取消" : "执行失败"} · {turn.settlementState === "settled" ? "已结算" : "等待结算"}</p>}
        {turn.failure && <AgentFailureCard failure={turn.failure} onRefresh={props.onRefresh} />}
      </div>}
      {Object.values(state.pendingFailures).map(failure => <AgentFailureCard key={failure.key} failure={failure} onResend={props.onResend}
        onRefresh={() => props.onRefreshFailure(failure)} disabled={props.recoveryBusy}
        onRetryUncertainTurn={failure.operationKind === "turn" && failure.category === "status_unknown" && failure.sessionId && !failure.inspected && !streaming
          ? () => props.onRetryUncertainTurn(failure.sessionId!) : undefined}
        onDismiss={failure.inspected && (failure.operationKind !== "turn" || !streaming) ? () => props.onDismissFailure?.(failure) : undefined}
        onRetrySupersede={failure.operationKind === "research_supersede" ? () => props.onRetrySupersede(failure) : undefined} />)}
      {state.researchCardsLoading && <p role="status">正在读取研究任务…</p>}{state.researchCardsError && <p role="alert">{state.researchCardsError}</p>}
      {state.researchCards.map(card => card.status === "pending_confirmation" ? <ResearchConfirmCard key={`${card.callId}:${card.draftVersion}`} card={card} projects={state.projects} standalone={standalone} memberRole={props.memberRole}
        disabled={props.disabled || Object.values(state.pendingFailures).some(failure => failure.callId === card.callId && (failure.category === "status_unknown" || failure.operationKind === "research_supersede"))} busy={props.busy} usage={state.usage} onPrepare={input => props.onPrepareResearch(input, card)} onConfirm={input => props.onConfirmResearch(card, input)} onCancel={() => props.onRejectResearch(card)} />
        : <ResearchProgressCard key={card.callId} card={card} onOpenReport={props.onOpenReport} onRefresh={() => props.onRefreshResearch(card.callId)} />)}
      {state.localDraftResearchCard && <ResearchConfirmCard key={`${state.localDraftResearchCard.projectId}:${state.localDraftResearchCard.query}:${state.localDraftResearchCard.days}`} card={state.localDraftResearchCard} projects={state.projects} standalone={standalone} memberRole={props.memberRole} disabled={props.disabled} busy={props.busy}
        usage={state.usage} onPrepare={props.onPrepareResearch} onConfirm={() => undefined} onCancel={() => props.onRejectResearch()} />}
    </div>
  </>;
}
