import type { Job, Study } from "./workbench-api";
import {
  AgentApiError, classifyAgentFailure as classifyContractFailure,
  type AgentCitation, type AgentFailureCategory, type AgentMemoryItem, type AgentMemoryType,
  type AgentMessage, type AgentSession, type AgentSessionDetail, type AgentSettlementState,
  type AgentSkillName, type AgentSSEEvent, type AgentSSEPayloads, type AgentThinkingPhase,
  type AgentThinkingStatus, type AgentTurn, type AgentUsageSummary, type ProjectKnowledgeSettings,
  type ReportPanelTab, type ResearchCard, type ResearchDays, type RetrievalTraceHit, type StructuredReferenceChip,
} from "./workbench-agent-contracts";

export const THINKING_PHASE_LABELS: Record<AgentThinkingPhase, string> = {
  planning: "规划研究步骤", searching: "搜索相关资料", retrieving: "检索知识来源",
  synthesizing: "综合研究材料", verifying: "核对来源与结论", finalizing: "整理回答",
};
export const DEFAULT_PROJECT_SETTINGS: ProjectKnowledgeSettings = {
  use_reports: true, use_notes: true, use_global_memory: false, use_public_daily: true,
};
export const RESEARCH_DAYS: readonly ResearchDays[] = [7, 30, 90, 180, 365];
export const SKILL_LABELS: Partial<Record<AgentSkillName, string>> = {
  research_query: "研究查询", decompose_report: "拆解报告", compare_reports: "跨报告对比", note_lookup: "检索笔记",
};
export interface AgentFailureRecord {
  key: string; inspected?: boolean; authoritativeUnavailable?: boolean;
  category: AgentFailureCategory; code: string; message: string; retryable: boolean;
  traceId?: string; retryAfterSeconds?: number; canResendDraft: boolean;
  operationKind?: "turn" | "research_confirm" | "research_reject" | "research_draft" | "research_supersede";
  callId?: string; sessionId?: string; idempotencyKey?: string;
}
export function classifyAgentFailure(status: number, code: string, options: { dispatched?: boolean; write?: boolean } = {}): AgentFailureCategory {
  if (code.startsWith("daily_limit") || code === "active_job_limit") return "quota_exceeded";
  if (options.write && (status === 408 || ["timeout", "request_timeout"].includes(code))) return "status_unknown";
  return classifyContractFailure(status, code, options);
}
export function agentFailure(error: unknown, options: { dispatched?: boolean; write?: boolean } = { write: true }): AgentFailureRecord {
  const failure = error instanceof AgentApiError ? error : new AgentApiError("网络请求未能确认，请刷新查看状态。", "network_error", 0, options);
  const explicit = failure.code.startsWith("daily_limit") || ["quota_exceeded", "active_job_limit", "internal_error", "tool_failed", "provider_unavailable", "execution_failed", "stream_resume_unavailable"].includes(failure.code);
  const category = failure.failureCategory === "status_unknown" ? "status_unknown" : explicit || (options.write && failure.status === 408)
    ? classifyAgentFailure(failure.status, failure.code, options) : failure.failureCategory;
  return { key: "general", category, code: failure.code, message: failure.message, retryable: category !== "status_unknown" && failure.retryable,
    traceId: failure.traceId, retryAfterSeconds: failure.retryAfterSeconds,
    canResendDraft: category === "not_sent" };
}
export interface LocalResearchDraft { projectId: string; query: string; days: ResearchDays; estimatedDurationBasis?: string | null; }
export function normalizeResearchQuery(query: string): string { return query.normalize("NFKC").replace(/\s+/gu, " ").trim(); }
export function validResearchQuery(query: string): boolean {
  const normalized = normalizeResearchQuery(query), length = [...normalized].length;
  return length >= 2 && length <= 120 && /[\p{L}\p{N}]/u.test(normalized) && !/\p{Cc}/u.test(normalized);
}
export interface AgentToolCallState {
  callId: string; tool: AgentSkillName; status: "started" | "pending_confirmation" | "completed";
  hits?: RetrievalTraceHit[]; sourceArchived?: boolean; confirmationHash?: string; argumentsDigest?: string;
  projectId?: string; query?: string; days?: ResearchDays; confirmationExpiresAt?: number; resultSummary?: string;
}
export interface AgentTurnMemoryProposal {
  proposalId: string; memoryId: string; body: string; state: "proposed" | "confirmed" | "retracted" | "updated";
  version?: number; memoryType?: AgentMemoryType; sourceRefs?: string[]; autoCommitted?: boolean;
  unavailable?: boolean; conflict?: boolean;
}
export interface AgentLiveTurn {
  turnId: string; sessionId: string; messageId: string;
  streamState: "connecting" | "connected" | "reconnecting" | "completed" | "cancelled" | "failed";
  lastEventId: string | null; lastSeq: number; thinkingPhase?: AgentThinkingPhase; thinkingStatus?: AgentThinkingStatus;
  streamingBody: string; citations: AgentCitation[]; toolCalls: AgentToolCallState[];
  memoryProposals: AgentTurnMemoryProposal[]; usageRecords: AgentSSEPayloads["usage.recorded"][];
  terminalStatus?: "completed" | "cancelled" | "failed"; settlementState?: AgentSettlementState;
  resumeUnavailable?: boolean; failure?: AgentFailureRecord;
}
export interface AgentWorkspaceState {
  projects: Study[]; projectsLoading: boolean; projectsError: string; collapsedProjectIds: ReadonlySet<string>;
  sessions: AgentSession[]; sessionsLoading: boolean; sessionsError: string; searchQuery: string;
  activeProjectId: string | null; activeSessionId: string | null;
  sessionDetail: AgentSessionDetail | null; sessionLoading: boolean; sessionError: string;
  projectSettingsById: Record<string, ProjectKnowledgeSettings>; settingsLoading: boolean; settingsSaving: boolean; settingsError: string;
  usage: AgentUsageSummary | null; usageError: string;
  researchCards: ResearchCard[]; researchCardsLoading: boolean; researchCardsError: string;
  activeTurn: AgentLiveTurn | null; pendingFailures: Record<string, AgentFailureRecord>; localDraftResearchCard?: LocalResearchDraft | null;
  composer: { text: string; selectedSkill: AgentSkillName | null; references: StructuredReferenceChip[] };
  reader: { open: boolean; fullscreen: boolean; mobilePane: "chat" | "reader"; jobId?: string; tab: ReportPanelTab;
    sectionId?: string; job?: Job; error?: string; loading: boolean; projectJobs: Job[]; knownSections: StructuredReferenceChip[] };
  memoryDrawerOpen: boolean; drawerOpen: boolean; authClearedNotice?: string;
}
export function createInitialAgentWorkspaceState(): AgentWorkspaceState {
  return {
    projects: [], projectsLoading: false, projectsError: "", collapsedProjectIds: new Set(),
    sessions: [], sessionsLoading: false, sessionsError: "", searchQuery: "", activeProjectId: null, activeSessionId: null,
    sessionDetail: null, sessionLoading: false, sessionError: "", projectSettingsById: {}, settingsLoading: false, settingsSaving: false, settingsError: "",
    usage: null, usageError: "", researchCards: [], researchCardsLoading: false, researchCardsError: "", activeTurn: null,
    pendingFailures: {}, localDraftResearchCard: null, composer: { text: "", selectedSkill: null, references: [] },
    reader: { open: false, fullscreen: false, mobilePane: "chat", tab: "original", loading: false, projectJobs: [], knownSections: [] },
    memoryDrawerOpen: false, drawerOpen: false,
  };
}
export function upsertReference(references: StructuredReferenceChip[], reference: StructuredReferenceChip): StructuredReferenceChip[] {
  return [...references.filter(item => item.id !== reference.id), { ...reference }];
}
export function isTurnStreaming(turn: AgentLiveTurn | null): boolean {
  return !!turn && !turn.terminalStatus && ["connecting", "connected", "reconnecting"].includes(turn.streamState);
}
export type AgentWorkspaceAction =
  | { type: "RESET_ALL" }
  | { type: "PATCH"; patch: Partial<AgentWorkspaceState> }
  | { type: "COMPOSER"; patch: Partial<AgentWorkspaceState["composer"]> }
  | { type: "READER"; patch: Partial<AgentWorkspaceState["reader"]> }
  | { type: "SELECT_PROJECT"; projectId: string | null }
  | { type: "SELECT_SESSION"; sessionId: string; projectId: string | null }
  | { type: "START_NEW_SESSION"; projectId: string | null }
  | { type: "TOGGLE_PROJECT"; projectId: string }
  | { type: "ADD_REFERENCE"; reference: StructuredReferenceChip }
  | { type: "TURN_START"; turn: AgentTurn; userMessage?: AgentMessage }
  | { type: "SSE_EVENT"; event: AgentSSEEvent }
  | { type: "STREAM_STATE"; turnId: string; streamState: AgentLiveTurn["streamState"] }
  | { type: "TURN_FAILURE"; turnId?: string; failure: AgentFailureRecord }
  | { type: "SET_FAILURE"; failure: AgentFailureRecord }
  | { type: "CLEAR_FAILURE"; key: string }
  | { type: "CLEAR_TRANSIENT_FAILURES" }
  | { type: "SCRUB_MEMORY"; memoryId: string; permanent: boolean }
  | { type: "UPSERT_RESEARCH_CARD"; card: ResearchCard }
  | { type: "MEMORY_CHANGED"; memory: AgentMemoryItem };

function selectContext(state: AgentWorkspaceState, projectId: string | null, sessionId: string | null): AgentWorkspaceState {
  // Clear before any network request starts. A standalone session is its own context.
  return { ...state, activeProjectId: projectId, activeSessionId: sessionId, sessionDetail: null,
    sessionLoading: false, sessionError: "", activeTurn: null, pendingFailures: {}, localDraftResearchCard: null,
    researchCards: [], researchCardsLoading: false, researchCardsError: "", composer: { text: "", references: [], selectedSkill: null },
    settingsLoading: false, settingsSaving: false, settingsError: "", memoryDrawerOpen: false, drawerOpen: false,
    reader: projectId !== state.activeProjectId ? createInitialAgentWorkspaceState().reader : state.reader };
}
function finalizeTurn(state: AgentWorkspaceState, turn: AgentLiveTurn, at: string): AgentWorkspaceState {
  const detail = state.sessionDetail;
  if (!detail || detail.sessionId !== turn.sessionId || !turn.streamingBody.trim()
    || detail.messages.some(message => message.messageId === turn.messageId || (message.turnId === turn.turnId && message.role === "assistant"))) return { ...state, activeTurn: turn };
  const message: AgentMessage = { messageId: turn.messageId || `${turn.turnId}:assistant`, turnId: turn.turnId,
    sessionId: turn.sessionId, role: "assistant", body: turn.streamingBody, sourceRefs: [], citations: turn.citations, createdAt: at };
  return { ...state, activeTurn: turn, sessionDetail: { ...detail, messages: [...detail.messages, message] } };
}
function reduceEvent(state: AgentWorkspaceState, event: AgentSSEEvent): AgentWorkspaceState {
  const active = state.activeTurn;
  if (!active || active.turnId !== event.turnId || active.sessionId !== state.activeSessionId || active.terminalStatus
    || !Number.isSafeInteger(event.seq) || event.seq <= active.lastSeq) return state;
  const turn = { ...active, lastSeq: event.seq, lastEventId: event.id };
  switch (event.event) {
    case "turn.started":
      if (event.payload.sessionId !== turn.sessionId) return state;
      turn.messageId = event.payload.messageId; break;
    case "thinking.delta": {
      const { phase, status } = event.payload;
      if (Object.hasOwn(THINKING_PHASE_LABELS, phase) && ["started", "in_progress", "completed"].includes(status)) {
        turn.thinkingPhase = phase; turn.thinkingStatus = status;
      }
      break;
    }
    case "message.delta":
      if (typeof event.payload.text === "string") { turn.streamingBody += event.payload.text; turn.messageId = event.payload.messageId; }
      break;
    case "citation.attached": {
      const citation = event.payload, key = citation.citationId || citation.resourceId || citation.url;
      if (key && !turn.citations.some(item => (item.citationId || item.resourceId || item.url) === key)) turn.citations = [...turn.citations, citation];
      break;
    }
    case "tool.called": {
      const previous = turn.toolCalls.find(call => call.callId === event.payload.callId);
      const call = { ...previous, ...event.payload };
      turn.toolCalls = previous ? turn.toolCalls.map(item => item.callId === call.callId ? call : item) : [...turn.toolCalls, call];
      break;
    }
    case "tool.result": {
      const payload = event.payload;
      turn.toolCalls = turn.toolCalls.map(call => call.callId === payload.callId ? { ...call, status: payload.status,
        hits: Array.isArray(payload.result.hits) ? payload.result.hits.map(hit => ({ ...hit })) : call.hits,
        sourceArchived: payload.sourceArchived || payload.result.sourceArchived,
        resultSummary: typeof payload.result.summary === "string" ? payload.result.summary : typeof payload.result.resultSummary === "string" ? payload.result.resultSummary : undefined } : call);
      break;
    }
    case "memory.proposed": {
      const payload = event.payload;
      if (!turn.memoryProposals.some(item => item.proposalId === payload.proposalId)) turn.memoryProposals = [...turn.memoryProposals,
        { ...payload, memoryId: payload.proposalId, state: "proposed" }];
      break;
    }
    case "memory.updated": {
      const { memoryId, version, operation } = event.payload;
      const previous = turn.memoryProposals.find(item => item.memoryId === memoryId || item.proposalId === memoryId);
      // Retraction is irreversible; late events/hydration must never restore private content.
      if (previous?.state === "retracted" || previous?.unavailable || (operation !== "retracted" && previous?.version !== undefined
        && (previous.version > version || (previous.conflict && previous.version >= version)))) break;
      const proposal: AgentTurnMemoryProposal = { ...previous, proposalId: previous?.proposalId || memoryId, memoryId,
        body: previous?.body || "", version: Math.max(previous?.version || 0, version), state: operation === "created" ? "confirmed" : operation,
        autoCommitted: previous?.autoCommitted || operation === "created", conflict: false,
        ...(operation === "retracted" ? { body: "", sourceRefs: [] } : {}) };
      turn.memoryProposals = previous ? turn.memoryProposals.map(item => item === previous ? proposal : item) : [...turn.memoryProposals, proposal];
      break;
    }
    case "usage.recorded":
      if (!turn.usageRecords.some(item => item.usageId === event.payload.usageId)) turn.usageRecords = [...turn.usageRecords, event.payload];
      break;
    case "error": {
      const p = event.payload;
      turn.failure = agentFailure(new AgentApiError(p.message, p.code, 500, { retryable: p.retryable, traceId: p.traceId }), { write: false });
      if (p.code === "stream_resume_unavailable") { turn.resumeUnavailable = true; turn.streamState = "failed"; }
      break;
    }
    case "turn.completed":
      turn.terminalStatus = event.payload.status; turn.settlementState = event.payload.settlementState; turn.streamState = event.payload.status;
      return finalizeTurn(state, turn, event.at);
  }
  return { ...state, activeTurn: turn };
}
export function agentWorkspaceReducer(state: AgentWorkspaceState, action: AgentWorkspaceAction): AgentWorkspaceState {
  switch (action.type) {
    case "RESET_ALL": return createInitialAgentWorkspaceState();
    case "PATCH": return { ...state, ...action.patch };
    case "COMPOSER": return { ...state, composer: { ...state.composer, ...action.patch } };
    case "READER": return { ...state, reader: { ...state.reader, ...action.patch } };
    case "SELECT_PROJECT": return selectContext(state, action.projectId, null);
    case "SELECT_SESSION": return selectContext(state, action.projectId, action.sessionId);
    case "START_NEW_SESSION": return selectContext(state, action.projectId, null);
    case "TOGGLE_PROJECT": {
      const ids = new Set(state.collapsedProjectIds); if (ids.has(action.projectId)) ids.delete(action.projectId); else ids.add(action.projectId);
      return { ...state, collapsedProjectIds: ids };
    }
    case "ADD_REFERENCE":
      if (action.reference.studyId && action.reference.studyId !== state.activeProjectId) return state;
      return { ...state, composer: { ...state.composer, references: upsertReference(state.composer.references, action.reference) } };
    case "TURN_START": {
      if (action.turn.sessionId !== state.activeSessionId) return state;
      const message = action.userMessage, detail = state.sessionDetail;
      return { ...state,
        sessionDetail: message && detail && !detail.messages.some(item => item.messageId === message.messageId)
          ? { ...detail, messages: [...detail.messages, message] } : detail,
        activeTurn: { turnId: action.turn.turnId, sessionId: action.turn.sessionId, messageId: "", streamState: "connecting",
          lastEventId: null, lastSeq: 0, streamingBody: "", citations: [], toolCalls: [], memoryProposals: [], usageRecords: [] } };
    }
    case "SSE_EVENT": return reduceEvent(state, action.event);
    case "STREAM_STATE":
      return state.activeTurn?.turnId === action.turnId && !state.activeTurn.terminalStatus
        ? { ...state, activeTurn: { ...state.activeTurn, streamState: action.streamState } } : state;
    case "TURN_FAILURE":
      return action.turnId && state.activeTurn?.turnId === action.turnId && !state.activeTurn.terminalStatus
        ? { ...state, activeTurn: { ...state.activeTurn, streamState: "failed", failure: action.failure,
          resumeUnavailable: action.failure.code === "stream_resume_unavailable" } }
        : action.turnId ? state : { ...state, pendingFailures: { ...state.pendingFailures, [action.failure.key]: action.failure } };
    case "SET_FAILURE": return { ...state, pendingFailures: { ...state.pendingFailures, [action.failure.key]: action.failure } };
    case "CLEAR_FAILURE": {
      const pendingFailures = { ...state.pendingFailures }; delete pendingFailures[action.key];
      return { ...state, pendingFailures };
    }
    case "CLEAR_TRANSIENT_FAILURES": return { ...state, pendingFailures: Object.fromEntries(Object.entries(state.pendingFailures)
      .filter(([, failure]) => failure.category === "status_unknown" || failure.operationKind === "research_supersede")) };
    case "SCRUB_MEMORY": return !state.activeTurn ? state : { ...state, activeTurn: { ...state.activeTurn,
      memoryProposals: state.activeTurn.memoryProposals.map(item => item.memoryId !== action.memoryId ? item : { ...item,
        body: "", sourceRefs: [], ...(action.permanent ? { state: "retracted" as const, unavailable: true } : { conflict: true }) }) } };
    case "UPSERT_RESEARCH_CARD":
      if (action.card.sessionId !== state.activeSessionId) return state;
      return { ...state, researchCards: [...state.researchCards.filter(card => card.callId !== action.card.callId), action.card] };
    case "MEMORY_CHANGED": {
      const retracted = action.memory.state === "retracted" || action.memory.status === "retracted" || action.memory.deletedAt != null;
      return !state.activeTurn ? state : { ...state, activeTurn: { ...state.activeTurn,
        memoryProposals: state.activeTurn.memoryProposals.map(item => item.memoryId === action.memory.memoryId
          && item.state !== "retracted" && !item.unavailable && action.memory.sessionId === state.activeTurn!.sessionId
          && (retracted || item.version === undefined || (item.conflict ? action.memory.version > item.version : action.memory.version >= item.version))
          ? { ...item, body: retracted ? "" : action.memory.body, sourceRefs: retracted ? [] : action.memory.sourceRefs,
            version: action.memory.version, state: retracted ? "retracted" : action.memory.status, memoryType: action.memory.memoryType, conflict: false } : item) } };
    }
  }
}
