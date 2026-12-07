import { memo, useEffect, useState, type ReactNode } from "react";
import { ArrowUpRight, BookOpen, Menu, PanelRightClose, PanelRightOpen, Sparkles } from "lucide-react";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";
import WorkbenchContentState from "./WorkbenchContentState";
import type { AgentMessage, MemberRole, ResearchCard, WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { isTurnStreaming, type AgentFailureRecord, type AgentWorkspaceState, type LocalResearchDraft } from "./workbench-agent-state";
import WorkbenchAgentMessage from "./WorkbenchAgentMessage";
import { AgentFailureCard, ResearchConfirmCard, ResearchProgressCard, RetrievalTraceCard, ThinkingPhaseCard } from "./WorkbenchAgentToolCard";

export interface WorkbenchAgentConversationProps {
  state: AgentWorkspaceState; memberRole?: MemberRole; disabled?: boolean; busy?: boolean; legacyContext?: string;
  hidden?: boolean; onOpenReport: (id: string, sectionId?: string) => void; onToggleReader: () => void;
  readerOpen?: boolean; onExample: (text: string) => void;
  knowledgeCount: number; onAvailableSources: () => void; onRenameTitle: (title: string) => Promise<void>;
  onToggleDrawer: () => void; onRefresh: () => void; onResend?: () => void;
  onDismissFailure?: (failure: AgentFailureRecord) => void; onRefreshFailure: (failure: AgentFailureRecord) => void;
  onRetrySupersede: (failure: AgentFailureRecord) => void; recoveryBusy?: boolean;
  onRetryUncertainTurn: (sessionId: string) => void;
  onPrepareResearch: (draft: LocalResearchDraft, card?: ResearchCard) => void;
  onConfirmResearch: (card: ResearchCard, draft: LocalResearchDraft) => void; onRejectResearch: (card?: ResearchCard) => void;
  onRefreshResearch: (callId: string) => void;
  onStartResearch: (draft: LocalResearchDraft, card?: ResearchCard) => void;
  memoryProposalProps: (proposal: NonNullable<AgentWorkspaceState["activeTurn"]>["memoryProposals"][number]) => WorkbenchMemoryProposalProps;
  renderMemoryProposal?: (props: WorkbenchMemoryProposalProps) => ReactNode;
}
// Draft edits, streamed deltas and pane widths do not change authoritative history.
const HistoricalMessages = memo(function HistoricalMessages({ messages, onOpenReport }: {
  messages?: AgentMessage[]; onOpenReport: WorkbenchAgentConversationProps["onOpenReport"];
}) {
  return <div className="wb-agent-messages">{messages?.map(message => <WorkbenchAgentMessage key={message.messageId} message={message} onOpenReport={onOpenReport} />)}</div>;
});

export default function WorkbenchAgentConversation(props: WorkbenchAgentConversationProps) {
  const { state } = props, turn = state.activeTurn, streaming = isTurnStreaming(turn);
  const [rename, setRename] = useState<string | null>(null);
  useEffect(() => setRename(null), [state.activeSessionId]);
  const project = state.projects.find(item => item.id === state.activeProjectId), standalone = state.sessionDetail ? state.sessionDetail.studyId === null : state.activeProjectId === null;
  const merged = !!turn && state.sessionDetail?.messages.some(message => message.role === "assistant" && message.turnId === turn.turnId);
  return <>
    <header className="wb-agent-heading" hidden={props.hidden}><button className="wb-agent-icon-button wb-agent-drawer-toggle" aria-label="打开项目与对话" title="打开项目与对话" aria-controls="wb-agent-sidebar" onClick={props.onToggleDrawer}><Menu size={18} aria-hidden="true" /></button><div className="wb-agent-breadcrumb">
      <span className="wb-agent-meta">{project?.name || (state.activeProjectId ? "项目" : "未归入项目")}</span>
      <span aria-hidden="true" className="wb-agent-meta">/</span>
      <h2><button className="wb-agent-title-edit" aria-label="重命名当前对话" title="重命名对话" disabled={!state.sessionDetail || props.disabled || props.memberRole === "viewer"} onClick={() => setRename(state.sessionDetail?.title || "新对话")}>{state.sessionDetail?.title || "新对话"}</button></h2>
      {props.legacyContext && <p className="wb-agent-meta">{props.legacyContext}</p>}
    </div><div className="wb-agent-actions">
      <button className="wb-agent-sources-chip" onClick={props.onAvailableSources} title="设置本项目回答时可参考的资料" aria-haspopup="dialog"><BookOpen size={14} aria-hidden="true" />可用资料 {props.knowledgeCount}/4</button>
      <button className="wb-agent-icon-button" aria-label={props.readerOpen ? "收起报告栏" : "打开报告栏"} title={props.readerOpen ? "收起报告栏" : "打开报告栏"} aria-controls="wb-agent-reader" aria-expanded={props.readerOpen} onClick={props.onToggleReader}>{props.readerOpen ? <PanelRightClose size={18} aria-hidden="true" /> : <PanelRightOpen size={18} aria-hidden="true" />}</button>
    </div></header>
    {rename !== null && <WorkbenchAgentDialog title="重命名对话" onClose={() => setRename(null)}><form onSubmit={event => { event.preventDefault(); if (rename.trim()) void props.onRenameTitle(rename.trim()).then(() => setRename(null)); }}><label>对话名称<input value={rename} maxLength={120} onChange={event => setRename(event.target.value)} /></label><div className="wb-agent-dialog-actions"><button type="button" onClick={() => setRename(null)}>取消</button><button className="wb-agent-primary" disabled={!rename.trim()}>保存名称</button></div></form></WorkbenchAgentDialog>}
    <div className="wb-message-history" hidden={props.hidden} tabIndex={0} aria-label="对话记录">
      {state.sessionLoading && <p role="status">正在读取对话…</p>}
      {state.sessionFailure ? <WorkbenchContentState failure={state.sessionFailure} onRetry={props.onRefresh} retryLabel="重新读取对话" /> : state.sessionError && <p role="alert">{/[\u3400-\u9fff]/.test(state.sessionError) ? state.sessionError : "加载失败，请稍后重试"}<button onClick={props.onRefresh}>重新读取对话</button></p>}
      {!state.sessionLoading && !state.sessionDetail?.messages.length && !turn && <div className="wb-agent-welcome"><span className="wb-agent-welcome-icon"><Sparkles size={25} aria-hidden="true" /></span><h2 className="wb-agent-title">从一个研究问题开始</h2><p>普通提问几秒出答案；需要长篇报告时用「深度研究」。</p>
        <div className="wb-agent-examples">{["总结本项目最新报告的关键结论", "@深度研究 探索一个新的研究方向", "对比两份报告的主要发现", "从我的笔记中寻找研究线索"].map(text => <button type="button" key={text} disabled={props.disabled || props.memberRole === "viewer"} onClick={() => props.onExample(text)}><span>{text}</span><ArrowUpRight size={15} aria-hidden="true" /></button>)}</div>
        <span className="wb-agent-meta">点击示例填入输入框，由你决定何时发送</span>
      </div>}
      <HistoricalMessages messages={state.sessionDetail?.messages} onOpenReport={props.onOpenReport} />
      {turn && <div className="wb-agent-live-turn" aria-label="当前执行">
        {turn.streamState === "connecting" && <p role="status">正在连接助手…</p>}
        {turn.streamState === "reconnecting" && <div className="wb-agent-stream-warning" role="status">连接中断，正在按已接收事件恢复当前执行。请勿重复发送。</div>}
        {turn.resumeUnavailable && <div className="wb-agent-stream-warning" data-code="resume_unavailable" role="alert">已提交，正在确认状态。连接暂时无法恢复，请刷新查看结果；不会自动重复提交。</div>}
        {turn.thinkingPhase && <ThinkingPhaseCard phase={turn.thinkingPhase} status={turn.thinkingStatus} />}
        {turn.toolCalls.map(call => <div key={call.callId}>
          {(call.hits || call.resultSummary) && <RetrievalTraceCard hits={call.hits || []} sourceArchived={call.sourceArchived} summary={call.resultSummary} onOpenReport={props.onOpenReport} />}
          {call.tool === "research_query" && call.status === "pending_confirmation" && !state.researchCards.some(card => card.callId === call.callId) && <div role="status">深度研究等待确认。<button onClick={() => props.onRefreshResearch(call.callId)}>查看研究请求</button></div>}
        </div>)}
        {!merged && (turn.streamingBody || turn.citations.length > 0) && <WorkbenchAgentMessage streaming={streaming} onOpenReport={props.onOpenReport}
          message={{ messageId: turn.messageId || `${turn.turnId}:live`, turnId: turn.turnId, sessionId: turn.sessionId, role: "assistant", body: turn.streamingBody, sourceRefs: [], createdAt: "", citations: turn.citations }} />}
        {turn.terminalStatus && <p role="status">{turn.terminalStatus === "completed" ? "回答完成" : turn.terminalStatus === "cancelled" ? "已取消" : "回答失败"}</p>}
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
        disabled={props.disabled || Object.values(state.pendingFailures).some(failure => failure.operationKind === "research_supersede" || (failure.callId === card.callId && failure.category === "status_unknown"))} busy={props.busy} usage={state.usage} onStart={input => props.onStartResearch(input, card)} onPrepare={input => props.onPrepareResearch(input, card)} onConfirm={input => props.onConfirmResearch(card, input)} onCancel={() => props.onRejectResearch(card)} />
        : <ResearchProgressCard key={card.callId} card={card} onOpenReport={props.onOpenReport} onRefresh={() => props.onRefreshResearch(card.callId)} />)}
      {state.localDraftResearchCard && <ResearchConfirmCard key={`${state.localDraftResearchCard.projectId}:${state.localDraftResearchCard.query}:${state.localDraftResearchCard.days}`} card={state.localDraftResearchCard} projects={state.projects} standalone={standalone} memberRole={props.memberRole} disabled={props.disabled} busy={props.busy}
        usage={state.usage} onStart={draft => props.onStartResearch(draft)} onPrepare={props.onPrepareResearch} onConfirm={() => undefined} onCancel={() => props.onRejectResearch()} />}
    </div>
  </>;
}
