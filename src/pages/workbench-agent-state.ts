import { agentCitationIdentity, messageParagraphs, updateAgentParagraph, type AgentLiveParagraph } from "./workbench-agent-paragraphs";
import type { Job, Study } from "./workbench-api";
import type { ContentFailure } from "./WorkbenchContentState";
import { AGENT_SKILL_LABELS, type ComposerSkill } from "./workbench-agent-skills";
import { feedbackLookupPage, type FeedbackLookupPage, type FeedbackLookupArguments } from "./agent-feedback-results";
import { noteLookupPage, type NoteLookupArguments, type NoteLookupPage } from "./agent-note-results";
import {
  AgentApiError, agentTurnErrorMessage, classifyAgentFailure as classifyContractFailure,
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
  use_reports: true, use_notes: true, use_global_memory: true, use_public_daily: true,
};
export function researchReportAvailability(card: ResearchCard) {
  const phase = card.progressPhase || card.stage || card.jobStatus || card.status;
  const archived = card.reportArchived || phase === "archived" || (!!card.userReadableUntil && Date.parse(card.userReadableUntil) <= Date.now());
  const deleted = card.status === "deleted" || phase === "deleted";
  const complete = !archived && !deleted && (card.reportReady === true || phase === "ready" || card.jobStatus === "complete");
  const readableId = complete && card.reportReady !== false ? card.jobId || card.reportId : undefined;
  return { phase, archived, deleted, complete, readableId };
}
export const RESEARCH_DAYS: readonly ResearchDays[] = [7, 30, 90, 180, 365];
export const SKILL_LABELS: Partial<Record<AgentSkillName, string>> = {
  research_query: AGENT_SKILL_LABELS.research_query, decompose_report: AGENT_SKILL_LABELS.decompose_report,
  compare_reports: AGENT_SKILL_LABELS.compare_reports, note_lookup: AGENT_SKILL_LABELS.note_lookup,
  auto_retrieval: "自动检索", public_daily_search: "检索公开资料", feedback_lookup: "查询我的反馈",
};
export interface AgentFailureRecord {
  key: string; inspected?: boolean; authoritativeUnavailable?: boolean;
  category: AgentFailureCategory; code: string; message: string; retryable: boolean;
  traceId?: string; retryAfterSeconds?: number; canResendDraft: boolean;
  operationKind?: "turn" | "research_confirm" | "research_reject" | "research_draft" | "research_supersede";
  callId?: string; sessionId?: string; idempotencyKey?: string;
  requestedSkill?: AgentSkillName | null;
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
  notePage?: NoteLookupPage; feedbackPage?: FeedbackLookupPage;
  callId: string; tool: AgentSkillName; status: "started" | "pending_confirmation" | "completed";
  hits?: RetrievalTraceHit[]; sourceArchived?: boolean; confirmationHash?: string; argumentsDigest?: string;
  projectId?: string; query?: string; days?: ResearchDays; confirmationExpiresAt?: number; resultSummary?: string;
}
// Public search and automatic retrieval wrap the same evidence at different paths.
function retrievalHits(result: Record<string, unknown>): RetrievalTraceHit[] | undefined {
  const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
  const groups = [result, ...(Array.isArray(result.sources) ? result.sources.flatMap(source => record(source) && record(source.data) ? [source.data] : []) : [])];
  const arrays = groups.flatMap(group => [group.hits, group.results].filter(Array.isArray));
  if (!arrays.length) return;
  const seen = new Set<string>();
  return arrays.flat().filter(record).flatMap(hit => {
    const text = (key: string) => typeof hit[key] === "string" ? hit[key] as string : "";
    const [id, sourceId, reportId, title, url, reportUrl] = ["resourceId", "sourceId", "reportId", "title", "url", "reportUrl"].map(key => text(key).trim());
    // Text or a score alone does not identify a source. Empty objects are not hits.
    if (![id, sourceId, reportId, title, url, reportUrl].some(Boolean)) return [];
    const key = id ? JSON.stringify(["id", id]) : JSON.stringify(["source", sourceId, reportId, title, url, reportUrl, text("sourcePath").trim(), text("day").trim()]);
    if (seen.has(key)) return [];
    seen.add(key);
    return [{ resourceId: id || `retrieval:${key}`, text: text("text"), sourceId,
      sourceArchived: hit.sourceArchived === true, score: typeof hit.score === "number" && Number.isFinite(hit.score) ? hit.score : null,
      modelId: text("modelId") || null, sourcePath: text("sourcePath"), title,
      level: typeof hit.level === "number" ? hit.level : 0,
      ...(typeof hit.reportId === "string" ? { reportId: hit.reportId } : {}),
      ...(typeof hit.sectionId === "string" ? { sectionId: hit.sectionId } : {}),
      ...(typeof hit.url === "string" ? { url: hit.url } : {}),
      ...(typeof hit.fileId === "string" && typeof hit.parseVersion === "string" && typeof hit.locationId === "string"
        ? { fileId: hit.fileId, parseVersion: hit.parseVersion, locationId: hit.locationId } : {}),
    }];
  });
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
  streamingBody: string; citations: AgentCitation[]; paragraphs?: AgentLiveParagraph[]; toolCalls: AgentToolCallState[];
  memoryProposals: AgentTurnMemoryProposal[]; usageRecords: AgentSSEPayloads["usage.recorded"][];
  terminalStatus?: "completed" | "cancelled" | "failed"; settlementState?: AgentSettlementState;
  resumeUnavailable?: boolean; replayIncomplete?: boolean; failure?: AgentFailureRecord;
  streamRecoveryPending?: boolean; // SSE error on a handle that can still reconnect.
}
export interface AgentWorkspaceState {
  projects: Study[]; projectsLoading: boolean; projectsError: string; collapsedProjectIds: ReadonlySet<string>;
  sessions: AgentSession[]; sessionsLoading: boolean; sessionsError: string; searchQuery: string;
  activeProjectId: string | null; activeSessionId: string | null;
  sessionDetail: AgentSessionDetail | null; sessionLoading: boolean; sessionError: string;
  turnsPageLoading: boolean; turnsPageError: string;
  sessionFailure?: ContentFailure;
  projectSettingsById: Record<string, ProjectKnowledgeSettings>; settingsLoading: boolean; settingsSaving: boolean; settingsError: string;
  usage: AgentUsageSummary | null; usageError: string;
  researchCards: ResearchCard[]; researchCardsLoading: boolean; researchCardsError: string;
  activeTurn: AgentLiveTurn | null; pendingFailures: Record<string, AgentFailureRecord>; localDraftResearchCard?: LocalResearchDraft | null;
  composer: { excludedFileIds?: string[]; text: string; selectedSkill: ComposerSkill | null; references: StructuredReferenceChip[]; noteLookup?: NoteLookupArguments; feedbackLookup?: FeedbackLookupArguments };
  composerPage: string;
  parkedDrafts: { projectId: string | null; page: string; composer: AgentWorkspaceState["composer"] }[];
  localDraftComposer?: AgentWorkspaceState["composer"];
  researchComposerSources: Record<string, { sessionId: string; snapshot: AgentWorkspaceState["composer"] }>;
  reader: { open: boolean; fullscreen: boolean; mobilePane: "chat" | "reader"; jobId?: string; tab: ReportPanelTab;
    sectionId?: string; job?: Job; error?: string | ContentFailure; loading: boolean; projectJobsStatus?: "loading" | "ready" | "error"; projectJobs: Job[]; knownSections: StructuredReferenceChip[] };
  memoryDrawerOpen: boolean; drawerOpen: boolean; authClearedNotice?: string;
}
export function createInitialAgentWorkspaceState(): AgentWorkspaceState {
  return {
    projects: [], projectsLoading: false, projectsError: "", collapsedProjectIds: new Set(),
    sessions: [], sessionsLoading: false, sessionsError: "", searchQuery: "", activeProjectId: null, activeSessionId: null,
    sessionDetail: null, sessionLoading: false, sessionError: "", turnsPageLoading: false, turnsPageError: "", projectSettingsById: {}, settingsLoading: false, settingsSaving: false, settingsError: "",
    usage: null, usageError: "", researchCards: [], researchCardsLoading: false, researchCardsError: "", activeTurn: null,
    pendingFailures: {}, localDraftResearchCard: null, composer: { text: "", selectedSkill: null, references: [] }, composerPage: "project", parkedDrafts: [], researchComposerSources: {},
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
export function hasComposerDraft(composer: AgentWorkspaceState["composer"]): boolean {
  return !!(composer.text || composer.selectedSkill || composer.references.length || composer.excludedFileIds?.length);
}
export type AgentWorkspaceAction =
  | { type: "RESET_ALL" }
  | { type: "PATCH"; patch: Partial<AgentWorkspaceState> }
  | { type: "COMPOSER"; patch: Partial<AgentWorkspaceState["composer"]> }
  | { type: "BIND_RESEARCH_COMPOSER"; callId: string; sessionId: string; snapshot: AgentWorkspaceState["composer"] }
  | { type: "RELEASE_RESEARCH_COMPOSER_SOURCE"; callId: string }
  | { type: "CLEAR_SUBMITTED_COMPOSER"; callId: string; sessionId: string }
  | { type: "READER"; patch: Partial<AgentWorkspaceState["reader"]> }
  | { type: "SELECT_PROJECT"; projectId: string | null; legacyConversationId?: string }
  | { type: "SELECT_SESSION"; sessionId: string; projectId: string | null }
  | { type: "START_NEW_SESSION"; projectId: string | null }
  | { type: "MOVE_SESSION_DRAFT"; sessionId: string; projectId: string | null }
  | { type: "FORGET_DRAFTS"; projectId: string }
  | { type: "FORGET_DRAFTS"; sessionId: string }
  | { type: "TOGGLE_PROJECT"; projectId: string }
  | { type: "ADD_REFERENCE"; reference: StructuredReferenceChip }
  | { type: "TURN_START"; turn: Pick<AgentTurn, "turnId" | "sessionId" | "state"> & Partial<AgentTurn>; userMessage?: AgentMessage }
  | { type: "TURN_STATUS"; turn: AgentTurn }
  | { type: "SESSION_DETAIL"; detail: AgentSessionDetail }
  | { type: "SESSION_TURNS_PAGE"; detail: AgentSessionDetail; cursor: string }
  | { type: "SSE_EVENT"; event: AgentSSEEvent }
  | { type: "STREAM_STATE"; turnId: string; streamState: AgentLiveTurn["streamState"] }
  | { type: "TURN_FAILURE"; turnId?: string; failure: AgentFailureRecord }
  | { type: "SET_FAILURE"; failure: AgentFailureRecord }
  | { type: "CLEAR_FAILURE"; key: string }
  | { type: "CLEAR_TRANSIENT_FAILURES" }
  | { type: "SCRUB_MEMORY"; memoryId: string; permanent: boolean }
  | { type: "UPSERT_RESEARCH_CARD"; card: ResearchCard }
  | { type: "MEMORY_CHANGED"; memory: AgentMemoryItem };

function selectContext(state: AgentWorkspaceState, projectId: string | null, sessionId: string | null, composerPage = "project"): AgentWorkspaceState {
  // Only the active context's input is rendered. Park other drafts in this login's memory.
  const departing = state.activeSessionId ? `session:${state.activeSessionId}` : state.composerPage;
  const arriving = sessionId ? `session:${sessionId}` : composerPage;
  const parkedDrafts = [...state.parkedDrafts];
  if (hasComposerDraft(state.composer)) {
    parkedDrafts.push({ projectId: state.activeProjectId, page: departing, composer: state.composer });
  }
  const index = parkedDrafts.findIndex(draft => draft.projectId === projectId && draft.page === arriving);
  const composer = index < 0 ? { text: "", references: [], selectedSkill: null } : parkedDrafts.splice(index, 1)[0].composer;
  return { ...state, activeProjectId: projectId, activeSessionId: sessionId, sessionDetail: null,
    sessionLoading: false, sessionError: "", turnsPageLoading: false, turnsPageError: "", sessionFailure: undefined, activeTurn: null, pendingFailures: {}, localDraftResearchCard: null,
    researchCards: [], researchCardsLoading: false, researchCardsError: "", composer, composerPage, parkedDrafts,
    localDraftComposer: undefined, researchComposerSources: {},
    settingsLoading: false, settingsSaving: false, settingsError: "", memoryDrawerOpen: false, drawerOpen: false,
    reader: projectId !== state.activeProjectId ? createInitialAgentWorkspaceState().reader : state.reader };
}
function endLiveProgress(turn: AgentLiveTurn): AgentLiveTurn {
  // Progress is ephemeral; keep evidence and independent confirmation prompts.
  return { ...turn, thinkingPhase: undefined, thinkingStatus: undefined,
    toolCalls: turn.toolCalls.filter(call => call.status !== "started") };
}
function finalizeTurn(state: AgentWorkspaceState, turn: AgentLiveTurn, at: string): AgentWorkspaceState {
  turn = endLiveProgress(turn);
  const detail = state.sessionDetail;
  if (turn.terminalStatus !== "completed" || !detail || detail.sessionId !== turn.sessionId || turn.replayIncomplete || !turn.streamingBody.trim()
    || detail.messages.some(message => message.messageId === turn.messageId || (message.turnId === turn.turnId && message.role === "assistant"))) return { ...state, activeTurn: turn };
  const message: AgentMessage = { messageId: turn.messageId || `${turn.turnId}:assistant`, turnId: turn.turnId,
    sessionId: turn.sessionId, role: "assistant", body: turn.streamingBody, sourceRefs: [], citations: turn.citations, ...(turn.paragraphs !== undefined ? { paragraphs: messageParagraphs(turn.paragraphs) } : {}), createdAt: at };
  return { ...state, activeTurn: turn, sessionDetail: { ...detail, messages: [...detail.messages, message] } };
}
export function turnContentUnavailable(receipt?: Partial<AgentTurn> | null, needsReplay = true): boolean {
  return !!receipt && (!!receipt.referencesUnavailable
    || ["unauthenticated", "authz_stale", "forbidden", "not_found", "stream_resume_unavailable"].includes(receipt.errorCode || "")
    || (needsReplay && (receipt.replayStartSeq ?? 1) > 1));
}
function turnStatus(state: AgentWorkspaceState, receipt: AgentTurn): AgentWorkspaceState {
  if (receipt.sessionId !== state.activeSessionId) return state;
  if (state.activeTurn?.turnId === receipt.turnId && turnContentUnavailable(receipt)) state = { ...state, activeTurn: {
    ...state.activeTurn, streamingBody: "", citations: [], paragraphs: undefined, toolCalls: [], replayIncomplete: true,
  } };
  if (!state.sessionDetail) return state;
  const detail = state.sessionDetail;
  const turns = [...(detail.turns || []).filter(item => item.turnId !== receipt.turnId), receipt];
  const active = state.activeTurn;
  const terminal = ["completed", "failed", "cancelled"].includes(receipt.state) ? receipt.state as NonNullable<AgentLiveTurn["terminalStatus"]> : undefined;
  const messages = detail.messages.map(message => message.role === "user" && message.turnId === receipt.turnId
    ? { ...message, requestedSkill: message.sourceRedacted ? null : receipt.requestedSkill === undefined ? message.requestedSkill : receipt.requestedSkill } : message);
  return { ...state, sessionDetail: { ...detail, messages, turns }, activeTurn: active?.turnId !== receipt.turnId ? active : {
    ...(terminal ? endLiveProgress(active) : active), settlementState: receipt.settlementState,
    ...(terminal ? { terminalStatus: terminal, streamState: terminal, resumeUnavailable: false, streamRecoveryPending: false,
      failure: terminal === "completed" ? undefined : { key: `turn:${receipt.turnId}`, category: "execution_failed", code: receipt.errorCode || (terminal === "cancelled" ? "cancelled" : "internal_error"),
        message: agentTurnErrorMessage(receipt.errorCode || (terminal === "cancelled" ? "cancelled" : "internal_error")), retryable: receipt.retryable, canResendDraft: false } } : {}),
  } };
}
function reduceEvent(state: AgentWorkspaceState, event: AgentSSEEvent): AgentWorkspaceState {
  const active = state.activeTurn;
  if (!active || active.turnId !== event.turnId || active.sessionId !== state.activeSessionId || active.terminalStatus
    || (event.event === "turn.started" && event.payload.sessionId !== active.sessionId)
    || !Number.isSafeInteger(event.seq) || event.seq <= active.lastSeq) return state;
  const turn = { ...active, lastSeq: event.seq, lastEventId: event.id };
  // A journal gap means deltas are a suffix, never a complete answer.
  if (event.seq > active.lastSeq + 1) { turn.replayIncomplete = true; if (turn.paragraphs === undefined) { turn.streamingBody = ""; turn.citations = []; } }
  switch (event.event) {
    case "turn.started":
      { const receipt = state.sessionDetail?.turns?.find(item => item.turnId === turn.turnId);
        if (receipt) state = turnStatus(state, { ...receipt, state: "running" }); }
      turn.messageId = event.payload.messageId; break;
    case "thinking.delta": {
      // Suppress buffered activity after an error, but still consume its cursor.
      if (!isTurnStreaming(turn)) break;
      const { phase, status } = event.payload;
      if (Object.hasOwn(THINKING_PHASE_LABELS, phase) && ["started", "in_progress", "completed"].includes(status)) {
        turn.thinkingPhase = phase; turn.thinkingStatus = status;
      }
      break;
    }
    case "message.delta": {
      if (turn.replayIncomplete || typeof event.payload.text !== "string") break;
      const { paragraphIndex, text } = event.payload;
      turn.messageId = event.payload.messageId;
      if (paragraphIndex === undefined) { if (turn.paragraphs === undefined) turn.streamingBody += text; }
      else if (Number.isSafeInteger(paragraphIndex) && paragraphIndex >= 0) {
        turn.paragraphs = updateAgentParagraph(turn.paragraphs, paragraphIndex, paragraph => ({ ...paragraph,
          text: paragraph.text + (!paragraph.started && paragraphIndex > 0 && text.startsWith("\n\n") ? text.slice(2) : text),
          started: paragraph.started || text.length > 0,
        }));
        turn.streamingBody = turn.paragraphs.map(paragraph => paragraph.text).join("\n\n");
      }
      break;
    }
    case "citation.attached": {
      if (turn.replayIncomplete) break;
      const { paragraphIndex, ...citation } = event.payload;
      if (paragraphIndex === undefined) {
        const key = citation.citationId || citation.resourceId || citation.url;
        if (turn.paragraphs === undefined && key && !turn.citations.some(item => (item.citationId || item.resourceId || item.url) === key)) turn.citations = [...turn.citations, citation];
      } else if (Number.isSafeInteger(paragraphIndex) && paragraphIndex >= 0) {
        turn.paragraphs = updateAgentParagraph(turn.paragraphs, paragraphIndex, paragraph => {
          const key = agentCitationIdentity(citation);
          return !key || paragraph.citations.some(item => agentCitationIdentity(item) === key) ? paragraph : { ...paragraph, citations: [...paragraph.citations, citation] };
        });
      }
      break;
    }
    case "tool.called": {
      if (!isTurnStreaming(turn) && event.payload.status === "started") break;
      const previous = turn.toolCalls.find(call => call.callId === event.payload.callId);
      const call = { ...previous, ...event.payload };
      turn.toolCalls = previous ? turn.toolCalls.map(item => item.callId === call.callId ? call : item) : [...turn.toolCalls, call];
      break;
    }
    case "tool.result": {
      const payload = event.payload;
      turn.toolCalls = turn.toolCalls.map(call => call.callId === payload.callId ? { ...call, status: payload.status,
        notePage: call.tool === "note_lookup" ? noteLookupPage(payload.result) : undefined,
        feedbackPage: call.tool === "feedback_lookup" ? feedbackLookupPage(payload.result) : undefined,
        hits: retrievalHits(payload.result) ?? call.hits,
        sourceArchived: payload.sourceArchived || payload.result.sourceArchived,
        resultSummary: typeof payload.result.summary === "string" ? payload.result.summary : typeof payload.result.resultSummary === "string" ? payload.result.resultSummary : undefined } : call);
      break;
    }
    case "memory.proposed": break; // Legacy wire event: never retain proposal text.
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
      if (p.code === "local_file_context_too_large" && !hasComposerDraft(state.composer)) {
        const user = state.sessionDetail?.messages.find(message => message.turnId === turn.turnId && message.role === "user" && !message.sourceRedacted);
        const receipt = state.sessionDetail?.turns?.find(receipt => receipt.turnId === turn.turnId);
        if (user) state = { ...state, composer: { text: user.body, selectedSkill: user.requestedSkill ?? receipt?.requestedSkill ?? null,
          references: [...(user.references || receipt?.references || [])], excludedFileIds: [...(receipt?.excludedFileIds || [])] } };
      }
      turn.failure = agentFailure(new AgentApiError(p.code === "local_file_context_too_large" ? agentTurnErrorMessage(p.code) : p.message, p.code, 500, { retryable: p.retryable, traceId: p.traceId }), { write: false });
      if (p.code === "stream_resume_unavailable") { turn.resumeUnavailable = true; turn.replayIncomplete = true; if (turn.paragraphs === undefined) { turn.streamingBody = ""; turn.citations = []; } turn.streamState = "failed"; turn.toolCalls = turn.toolCalls.map(call => ({ ...call, notePage: undefined, feedbackPage: undefined })); }
      // An SSE error pauses activity; the same SDK handle can still reconnect.
      // Transport failures clear this flag and require a fresh connection.
      return { ...state, activeTurn: endLiveProgress({ ...turn, streamState: "failed",
        streamRecoveryPending: !turn.resumeUnavailable && (isTurnStreaming(active) || !!active.streamRecoveryPending) }) };
    }
    case "turn.completed":
      turn.terminalStatus = event.payload.status; turn.settlementState = event.payload.settlementState; turn.streamState = event.payload.status;
      turn.streamRecoveryPending = false;
      const receipt = state.sessionDetail?.turns?.find(item => item.turnId === turn.turnId);
      const finalized = finalizeTurn(state, turn, event.at);
      return receipt ? turnStatus(finalized, { ...receipt, state: event.payload.status, settlementState: event.payload.settlementState,
        lastEventId: event.id, completedAt: event.at, errorCode: turn.failure?.code || (event.payload.status === "cancelled" ? "cancelled" : receipt.errorCode), retryable: false, retryInput: null }) : finalized;
  }
  return { ...state, activeTurn: turn };
}
function releaseResearchComposerSource(state: AgentWorkspaceState, callId: string): AgentWorkspaceState {
  if (!state.researchComposerSources[callId]) return state;
  const researchComposerSources = { ...state.researchComposerSources }; delete researchComposerSources[callId];
  return { ...state, researchComposerSources };
}
function releaseTerminalResearchComposerSources(state: AgentWorkspaceState, cards: readonly ResearchCard[]): AgentWorkspaceState {
  let next = state;
  // Pending/confirming cards and cards absent from a snapshot retain their source for a retry.
  for (const card of cards) {
    if (["confirmed", "rejected", "expired", "deleted"].includes(card.status)) next = releaseResearchComposerSource(next, card.callId);
  }
  return next;
}
export function agentWorkspaceReducer(state: AgentWorkspaceState, action: AgentWorkspaceAction): AgentWorkspaceState {
  switch (action.type) {
    case "RESET_ALL": return createInitialAgentWorkspaceState();
    case "PATCH": {
      const next = { ...state, ...action.patch };
      return action.patch.researchCards ? releaseTerminalResearchComposerSources(next, action.patch.researchCards) : next;
    }
    case "COMPOSER": return { ...state, composer: { ...state.composer, noteLookup: undefined,
      feedbackLookup: state.composer.selectedSkill === "feedback_lookup" && (action.patch.selectedSkill === undefined || action.patch.selectedSkill === "feedback_lookup") && state.composer.feedbackLookup ? { ...state.composer.feedbackLookup, offset: 0 } : undefined, ...action.patch } };
    case "BIND_RESEARCH_COMPOSER": return action.sessionId !== state.activeSessionId ? state : { ...state,
      researchComposerSources: { ...state.researchComposerSources, [action.callId]: { sessionId: action.sessionId, snapshot: action.snapshot } } };
    case "RELEASE_RESEARCH_COMPOSER_SOURCE": return releaseResearchComposerSource(state, action.callId);
    case "CLEAR_SUBMITTED_COMPOSER": {
      const source = state.researchComposerSources[action.callId];
      if (!source || source.sessionId !== action.sessionId || action.sessionId !== state.activeSessionId) return state;
      const researchComposerSources = { ...state.researchComposerSources }; delete researchComposerSources[action.callId];
      return { ...state, researchComposerSources,
        composer: state.composer === source.snapshot ? { text: "", selectedSkill: null, references: [] } : state.composer };
    }
    case "READER": return { ...state, reader: { ...state.reader, ...action.patch } };
    case "SELECT_PROJECT": return selectContext(state, action.projectId, null, action.legacyConversationId ? `legacy:${action.legacyConversationId}` : "project");
    case "SELECT_SESSION": return selectContext(state, action.projectId, action.sessionId);
    case "START_NEW_SESSION": return selectContext(state, action.projectId, null, "new");
    case "MOVE_SESSION_DRAFT": {
      const page = `session:${action.sessionId}`;
      if (state.activeSessionId === action.sessionId) {
        const next = selectContext(state, action.projectId, action.sessionId);
        return { ...next, composer: state.composer, parkedDrafts: next.parkedDrafts.filter(draft => draft.page !== page) };
      }
      return { ...state, parkedDrafts: state.parkedDrafts.map(draft =>
        draft.page === page ? { ...draft, projectId: action.projectId } : draft) };
    }
    case "FORGET_DRAFTS": return { ...state, parkedDrafts: state.parkedDrafts.filter(draft => "sessionId" in action
      ? draft.page !== `session:${action.sessionId}` : draft.projectId !== action.projectId) };
    case "TOGGLE_PROJECT": {
      const ids = new Set(state.collapsedProjectIds); if (ids.has(action.projectId)) ids.delete(action.projectId); else ids.add(action.projectId);
      return { ...state, collapsedProjectIds: ids };
    }
    case "ADD_REFERENCE":
      if (action.reference.studyId && action.reference.studyId !== state.activeProjectId) return state;
      return { ...state, composer: { ...state.composer, noteLookup: undefined, feedbackLookup: undefined, references: upsertReference(state.composer.references, action.reference) } };
    case "SESSION_DETAIL": {
      if (action.detail.sessionId !== state.activeSessionId || action.detail.studyId !== state.activeProjectId) return state;
      const turns = action.detail.turns || [];
      const messages = action.detail.messages.map(message => {
        const receipt = turns.find(turn => turn.userMessageId === message.messageId || (!turn.userMessageId && turn.turnId === message.turnId));
        return receipt && message.role === "user" ? { ...message, requestedSkill: message.sourceRedacted ? null : receipt.requestedSkill === undefined ? message.requestedSkill : receipt.requestedSkill, references: message.sourceRedacted ? [] : receipt.references } : message;
      });
      let next = { ...state, turnsPageLoading: false, turnsPageError: "", sessionDetail: { ...action.detail, messages, turns, turnsNextCursor: action.detail.turnsNextCursor ?? null } };
      for (const receipt of action.detail.turns || []) next = turnStatus(next, receipt) as typeof next;
      const receipt = turns.find(turn => turn.turnId === next.activeTurn?.turnId);
      const keepDraft = next.activeTurn?.terminalStatus === "failed" && !next.activeTurn.replayIncomplete
        && !turnContentUnavailable(receipt || { errorCode: next.activeTurn.failure?.code })
        && !messages.some(message => message.turnId === next.activeTurn?.turnId && (message.role === "assistant" || message.sourceRedacted));
      if (next.activeTurn && (next.activeTurn.terminalStatus || receipt?.referencesUnavailable)) next = { ...next, activeTurn: {
        ...next.activeTurn, streamingBody: keepDraft ? next.activeTurn.streamingBody : "", citations: keepDraft ? next.activeTurn.citations : [],
        paragraphs: keepDraft ? next.activeTurn.paragraphs : undefined,
        toolCalls: next.activeTurn.terminalStatus === "completed" && !next.activeTurn.replayIncomplete
          && !receipt?.referencesUnavailable && !messages.some(message => message.turnId === next.activeTurn?.turnId && message.sourceRedacted)
          ? next.activeTurn.toolCalls.filter(call => call.notePage || call.feedbackPage).map(call => ({ ...call, hits: undefined, resultSummary: undefined }))
          : [],
        ...(receipt?.referencesUnavailable ? { replayIncomplete: true } : {}),
      } };
      return next;
    }
    case "SESSION_TURNS_PAGE": {
      const detail = state.sessionDetail;
      if (!detail || action.detail.sessionId !== state.activeSessionId || action.detail.studyId !== state.activeProjectId
        || detail.turnsNextCursor !== action.cursor) return state;
      const turns = [...new Map([...(detail.turns || []), ...(action.detail.turns || [])].map(turn => [turn.turnId, turn])).values()];
      const messages = detail.messages.map(message => {
        const receipt = action.detail.turns?.find(turn => turn.userMessageId === message.messageId || (!turn.userMessageId && turn.turnId === message.turnId));
        return receipt && message.role === "user" ? { ...message, requestedSkill: message.sourceRedacted ? null : receipt.requestedSkill === undefined ? message.requestedSkill : receipt.requestedSkill, references: message.sourceRedacted ? [] : receipt.references } : message;
      });
      return { ...state, turnsPageLoading: false, turnsPageError: "", sessionDetail: { ...detail, messages, turns, turnsNextCursor: action.detail.turnsNextCursor ?? null } };
    }
    case "TURN_STATUS": return turnStatus(state, action.turn);
    case "TURN_START": {
      if (action.turn.sessionId !== state.activeSessionId) return state;
      const receipt: AgentTurn = { errorCode: null, retryable: false, settlementState: "pending", lastEventId: null,
        eventsUrl: `/api/agent/turns/${action.turn.turnId}/events`, createdAt: "", completedAt: null, userMessageId: null,
        references: [], referencesUnavailable: false, replayStartSeq: 1, retryInput: null, ...action.turn };
      const message = action.userMessage, detail = state.sessionDetail;
      const terminal = ["completed", "failed", "cancelled"].includes(action.turn.state) ? action.turn.state as NonNullable<AgentLiveTurn["terminalStatus"]> : undefined;
      return turnStatus({ ...state,
        sessionDetail: message && detail && !detail.messages.some(item => item.messageId === message.messageId)
          ? { ...detail, messages: [...detail.messages, message] } : detail,
        activeTurn: { turnId: action.turn.turnId, sessionId: action.turn.sessionId, messageId: "", streamState: terminal || "connecting", terminalStatus: terminal,
          replayIncomplete: receipt.replayStartSeq > 1 || receipt.referencesUnavailable,
          lastEventId: null, lastSeq: 0, streamingBody: "", citations: [], toolCalls: [], memoryProposals: [], usageRecords: [] } }, receipt);
    }
    case "SSE_EVENT": return reduceEvent(state, action.event);
    case "STREAM_STATE": {
      const turn = state.activeTurn;
      if (!turn || turn.turnId !== action.turnId || turn.terminalStatus) return state;
      if (!isTurnStreaming(turn) && action.streamState !== "connecting"
        && !["failed", "cancelled", "completed"].includes(action.streamState)
        && !(turn.streamRecoveryPending && action.streamState === "reconnecting")) return state;
      const next = { ...turn, streamState: action.streamState, streamRecoveryPending: false,
        ...(["connecting", "connected"].includes(action.streamState) ? { failure: undefined } : {}) };
      return { ...state, activeTurn: isTurnStreaming(next) ? next : endLiveProgress(next) };
    }
    case "TURN_FAILURE":
      return action.turnId && state.activeTurn?.turnId === action.turnId && !state.activeTurn.terminalStatus
        ? { ...state, activeTurn: endLiveProgress({ ...state.activeTurn, streamState: "failed", streamRecoveryPending: false, failure: action.failure,
          resumeUnavailable: action.failure.code === "stream_resume_unavailable",
          ...(action.failure.code === "stream_resume_unavailable" ? { replayIncomplete: true, ...(state.activeTurn.paragraphs === undefined ? { streamingBody: "", citations: [] } : {}) } : {}) }) }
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
    case "UPSERT_RESEARCH_CARD": {
      if (action.card.sessionId !== state.activeSessionId) return state;
      const next = { ...state, researchCards: [...state.researchCards.filter(card => card.callId !== action.card.callId), action.card] };
      return releaseTerminalResearchComposerSources(next, [action.card]);
    }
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
