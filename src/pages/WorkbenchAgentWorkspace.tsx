import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react";
import { FileText, Maximize2, Minimize2, X } from "lucide-react";
import { WorkbenchError, errorMessage, validId, type Job, type Session, type Study, type WorkbenchApi } from "./workbench-api";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import { WorkbenchAgentStreamClient, type AgentTurnStreamHandle } from "./workbench-agent-stream";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { WorkbenchMemoryApi } from "./workbench-memory-api";
import {
  AgentApiError, createAgentAuthProvider, isAgentAbortError,
  type AgentMemoryItem, type AgentSession, type AgentTurn, type CreateAgentTurnInput, type MemoryClientLike, type NotesClientLike,
  type ProjectKnowledgeSettings, type ResearchCard, type StructuredReferenceChip,
  type WorkbenchMemoryPanelProps, type WorkbenchMemoryProposalProps, type WorkbenchReportPanelAgentProps,
} from "./workbench-agent-contracts";
import {
  agentFailure, agentWorkspaceReducer, createInitialAgentWorkspaceState, DEFAULT_PROJECT_SETTINGS, isTurnStreaming, normalizeResearchQuery,
  upsertReference, validResearchQuery, type AgentWorkspaceAction, type LocalResearchDraft, type AgentTurnMemoryProposal, type AgentFailureRecord,
} from "./workbench-agent-state";
import { parseAgentResearchParams, researchPath, validSectionParam } from "./workbench-navigation";
import WorkbenchWorkspaceResize, { useAgentReaderWidth, useAgentSidebarWidth } from "./WorkbenchWorkspaceResize";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import WorkbenchReportOverview from "./WorkbenchReportOverview";
import WorkbenchAgentSessionList from "./WorkbenchAgentSessionList";
import WorkbenchAgentConversation from "./WorkbenchAgentConversation";
import WorkbenchAgentComposer from "./WorkbenchAgentComposer";
import WorkbenchMemoryPanel from "./WorkbenchMemoryPanel";
import { contentFailure, localizedRequestMessage, type ContentFailure } from "./WorkbenchContentState";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";
import WorkbenchAgentProjectSettings from "./WorkbenchAgentProjectSettings";
import WorkbenchProjectReports from "./WorkbenchProjectReports";

export interface WorkbenchAgentReportSlotProps {
  api: WorkbenchApi; available: boolean; job?: Job; jobId?: string; jobs: Job[]; error?: string | ContentFailure; context: string;
  deleted?: boolean; onClose: () => void; onSelect?: (jobId: string) => void; onRetry?: () => void; onCopy?: () => void;
  agent: WorkbenchReportPanelAgentProps;
  onFullscreen?: () => void; readerFullscreen?: boolean;
}
export interface WorkbenchAgentWorkspaceProps {
  api: WorkbenchApi; session: Session; available: boolean; researchSearch: string; onNavigate: (path: string) => void;
  onArchives: () => void; deletedReports: ReadonlySet<string>; onReportDeleted: (id: string) => void;
  onClearMemory?: (listener: () => void) => () => void; notifyAuthRejected?: (error: WorkbenchError) => void;
  agentApi?: WorkbenchAgentApi; streamClient?: WorkbenchAgentStreamClient; notesApi?: NotesClientLike; memoryApi?: MemoryClientLike;
  renderReportPanel?: (props: WorkbenchAgentReportSlotProps) => ReactNode;
  renderMemoryPanel?: (props: WorkbenchMemoryPanelProps) => ReactNode;
  renderMemoryProposal?: (props: WorkbenchMemoryProposalProps) => ReactNode;
}
function authLoss(error: unknown): error is AgentApiError | WorkbenchError {
  return (error instanceof AgentApiError || error instanceof WorkbenchError)
    && (error.status === 401 || error.status === 403 || error.code === "authz_stale" || (error instanceof AgentApiError && error.authLost));
}
function clearClient(client: object) { const clear = (client as { clear?: () => void }).clear; if (typeof clear === "function") clear.call(client); }
function abortError() { return new DOMException("Aborted", "AbortError"); }
interface PendingTurnOperation {
  idempotencyKey: string; sessionId: string; baselineTurnIds: ReadonlySet<string>; requestFingerprint: string;
  input: CreateAgentTurnInput; checkedTerminalTurnIds: Set<string>;
  failure: AgentFailureRecord;
}

export default function WorkbenchAgentWorkspace(props: WorkbenchAgentWorkspaceProps) {
  return <AgentWorkspaceSession key={`${props.session.member.user_id}:${props.session.member.authz_version}`} {...props} />;
}
function AgentWorkspaceSession(props: WorkbenchAgentWorkspaceProps) {
  const { api, session } = props;
  const [state, reactDispatch] = useReducer(agentWorkspaceReducer, undefined, createInitialAgentWorkspaceState);
  const current = useRef(state), propsRef = useRef(props); current.current = state; propsRef.current = props;
  const alive = useRef(true), cleared = useRef(false), generation = useRef(0), contextEpoch = useRef(0);
  const readerEpoch = useRef(0);
  const controllers = useRef(new Map<AbortController, boolean>()), activeHandle = useRef<AgentTurnStreamHandle | null>(null);
  const authLostRef = useRef<(error: AgentApiError | WorkbenchError) => void>(() => undefined);
  const authNotified = useRef(false), routeConversation = useRef<string | undefined>(undefined);
  const writeLock = useRef(false), [busy, setBusy] = useState(false), [revision, setRevision] = useState(0);
  const readVersions = useRef({ usage: 0, index: 0, detail: 0, cards: 0, cardList: 0 });
  const cardReads = useRef(new Map<string, number>());
  // Keep uncertain writes (and their original keys) in memory across session navigation.
  const pendingTurnOpRef = useRef(new Map<string, PendingTurnOperation>());
  const unresolvedBySessionRef = useRef(new Map<string, Record<string, AgentFailureRecord>>());
  const deadMemoryIdsRef = useRef(new Set<string>());
  const memoryHydrationEpochRef = useRef(new Map<string, number>());
  const supersededCards = useRef(new Set<string>());
  const [confirmedSupersedes, setConfirmedSupersedes] = useState<Record<string, string>>({});
  const [reconciling, setReconciling] = useState(false);
  const [overviewDismissed, setOverviewDismissed] = useState(false);
  const [focusRequest, setFocusRequest] = useState(0);
  const [legacyContext, setLegacyContext] = useState("");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [composerNotice, setComposerNotice] = useState("");
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth);
  const [defaultReaderOpen, setDefaultReaderOpen] = useState(() => window.innerWidth >= 1440);
  const readerRef = useRef<HTMLElement>(null);
  const splitRef = useRef<HTMLDivElement>(null), textareaRef = useRef<HTMLTextAreaElement>(null);
  const sidebarRef = useRef<HTMLElement>(null), memoryDrawerRef = useRef<HTMLDivElement>(null), memoryBackdropRef = useRef<HTMLButtonElement>(null);
  const memoryReturnFocusRef = useRef<HTMLElement | null>(null);
  const sidebarWidth = useAgentSidebarWidth(), readerWidth = useAgentReaderWidth();
  useEffect(() => {
    const resize = () => { setViewportWidth(window.innerWidth); if (window.innerWidth >= 1024) dispatch({ type: "PATCH", patch: { drawerOpen: false } }); };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const params = useMemo(() => parseAgentResearchParams(props.researchSearch), [props.researchSearch]);
  const dispatch = useCallback((action: AgentWorkspaceAction) => {
    if (cleared.current && action.type !== "RESET_ALL" && !(action.type === "PATCH" && action.patch.authClearedNotice)) return;
    let next = agentWorkspaceReducer(current.current, action);
    if (["SELECT_SESSION", "SELECT_PROJECT", "START_NEW_SESSION"].includes(action.type) && next.activeSessionId) {
      const pending = pendingTurnOpRef.current.get(next.activeSessionId);
      next = { ...next, pendingFailures: { ...(pending ? { [pending.failure.key]: pending.failure } : {}),
        ...unresolvedBySessionRef.current.get(next.activeSessionId) } };
    }
    if (next.activeSessionId) unresolvedBySessionRef.current.set(next.activeSessionId, Object.fromEntries(Object.entries(next.pendingFailures)
      .filter(([, failure]) => failure.category === "status_unknown" || failure.operationKind === "research_supersede")));
    if (next.activeTurn) next = { ...next, activeTurn: { ...next.activeTurn, memoryProposals: next.activeTurn.memoryProposals.map(item =>
      deadMemoryIdsRef.current.has(item.memoryId) ? { ...item, body: "", sourceRefs: [], state: "retracted", unavailable: true } : item) } };
    if (next.activeProjectId !== current.current.activeProjectId || next.activeSessionId !== current.current.activeSessionId
      || next.reader.jobId !== current.current.reader.jobId) readerEpoch.current++;
    current.current = next;
    if (alive.current) reactDispatch({ type: "PATCH", patch: next });
  }, []);
  const auth = useMemo(() => createAgentAuthProvider(api, error => authLostRef.current(error)), [api]);
  const agentApi = useMemo(() => props.agentApi ?? new WorkbenchAgentApi(auth), [props.agentApi, auth]);
  const streamClient = useMemo(() => props.streamClient ?? new WorkbenchAgentStreamClient(auth), [props.streamClient, auth]);
  const rawNotesApi = useMemo(() => props.notesApi ?? new WorkbenchNotesApi(auth), [props.notesApi, auth]);
  const rawMemoryApi = useMemo(() => props.memoryApi ?? new WorkbenchMemoryApi(auth), [props.memoryApi, auth]);

  // Guard even injected clients: aborting transport alone does not fence late promises.
  const request = useCallback(async <T,>(work: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal, contextual = true): Promise<T> => {
    if (!alive.current || cleared.current) throw abortError();
    const epoch = generation.current, context = contextEpoch.current, controller = new AbortController();
    const abort = () => controller.abort(); controllers.current.set(controller, contextual);
    if (signal?.aborted) abort(); else signal?.addEventListener("abort", abort, { once: true });
    const check = () => { if (controller.signal.aborted || !alive.current || cleared.current || epoch !== generation.current || (contextual && context !== contextEpoch.current)) throw abortError(); };
    try { check(); const result = await work(controller.signal); check(); return result; }
    catch (error) {
      if (epoch === generation.current && !cleared.current && authLoss(error)) authLostRef.current(error);
      check(); throw error;
    } finally { signal?.removeEventListener("abort", abort); controllers.current.delete(controller); }
  }, []);
  // A retained Track C client must not start new work in a different context.
  const renderedContext = contextEpoch.current, renderedGeneration = generation.current;
  const contextCurrent = useCallback(() => alive.current && !cleared.current
    && renderedContext === contextEpoch.current && renderedGeneration === generation.current, [renderedContext, renderedGeneration]);
  const contextRequest = useCallback(<T,>(work: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal, write = false): Promise<T> => {
    if (!contextCurrent()) return Promise.reject(abortError());
    if (!propsRef.current.available || (write && !canWrite())) return Promise.reject(new AgentApiError("当前为只读状态，无法修改私人知识。", "readonly", 400, { dispatched: false }));
    return request(work, signal).then(result => { if (!contextCurrent()) throw abortError(); return result; });
  }, [contextCurrent, request]);
  // The existing reader/catalog own their fetches. Apply the same revocation
  // fence to those reads without changing the shared Track 1 reader or SDK.
  const renderedReader = readerEpoch.current;
  const readerApi = useMemo(() => {
    const read = <T,>(work: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal) => {
      const check = () => { if (readerEpoch.current !== renderedReader) throw abortError(); };
      return request(async next => { check(); const result = await work(next); check(); return result; }, signal, false);
    };
    const guarded = {
      report: (...args: Parameters<WorkbenchApi["report"]>) => read(signal => api.report(args[0], args[1], args[2], signal), args[3]),
      ownerReport: (...args: Parameters<WorkbenchApi["ownerReport"]>) => read(signal => api.ownerReport(args[0], signal), args[1]),
      ownerReports: (...args: Parameters<WorkbenchApi["ownerReports"]>) => read(signal => api.ownerReports(args[0], signal), args[1]),
    };
    return new Proxy(api, { get(target, key) {
      if (Object.hasOwn(guarded, key)) return guarded[key as keyof typeof guarded];
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    } });
  }, [api, request, renderedReader]);
  // These wrappers also cover calls initiated by independently composed Track C panels.
  const notesApi = useMemo<NotesClientLike>(() => {
    const read = <T,>(work: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal, write = false) => contextRequest(async next => {
      if (readerEpoch.current !== renderedReader) throw abortError();
      const result = await work(next);
      if (readerEpoch.current !== renderedReader) throw abortError();
      return result;
    }, signal, write);
    return {
      listItems: (params, signal) => read(next => rawNotesApi.listItems(params, next), signal),
      getItem: (id, app, signal) => read(next => rawNotesApi.getItem(id, app, next), signal),
      upsertItem: (event, options) => read(signal => rawNotesApi.upsertItem(event, { ...options, signal }), options.signal, true),
      deleteItem: (params, options) => read(signal => rawNotesApi.deleteItem(params, { ...options, signal }), options.signal),
    };
  }, [rawNotesApi, contextRequest, renderedReader]);
  // Observe permanent removal before the contextual fence can replace a late
  // response with AbortError. Tombstones belong to the owner/auth scope.
  const memoryAction = useCallback((id: string, work: (signal: AbortSignal) => Promise<AgentMemoryItem>, signal?: AbortSignal, write = false) => {
    const authGen = generation.current;
    return contextRequest(async next => {
      try { return await work(next); }
      catch (error) {
        if (!cleared.current && authGen === generation.current && error instanceof AgentApiError && [404, 410].includes(error.status)) {
          deadMemoryIdsRef.current.add(id);
          memoryHydrationEpochRef.current.set(id, (memoryHydrationEpochRef.current.get(id) || 0) + 1);
          dispatch({ type: "SCRUB_MEMORY", memoryId: id, permanent: true });
        }
        throw error;
      }
    }, signal, write);
  }, [contextRequest, dispatch]);
  const memoryApi = useMemo<MemoryClientLike>(() => ({
    getMemory: rawMemoryApi.getMemory ? (id, signal) => memoryAction(id, next => rawMemoryApi.getMemory!(id, next), signal) : undefined,
    listMemories: (params, signal) => contextRequest(next => rawMemoryApi.listMemories(params, next), signal),
    confirmMemory: (id, signal) => memoryAction(id, next => rawMemoryApi.confirmMemory(id, next), signal, true),
    editMemory: (id, input, signal) => memoryAction(id, next => rawMemoryApi.editMemory(id, input, next), signal, true),
    rejectMemory: (id, signal) => memoryAction(id, next => rawMemoryApi.rejectMemory(id, next), signal),
    undoMemory: (id, signal) => memoryAction(id, next => rawMemoryApi.undoMemory(id, next), signal),
    deleteMemory: (id, signal) => memoryAction(id, next => rawMemoryApi.deleteMemory(id, next), signal),
    setSessionMemoryMode: (id, input, signal) => contextRequest(next => rawMemoryApi.setSessionMemoryMode(id, input, next), signal, input.memoryMode !== "confirm_first"),
  }), [rawMemoryApi, contextRequest, memoryAction]);
  const wipeAllMemory = useCallback(() => {
    // Logout clears consumers before starting its revocation request. A later
    // unmount must not cancel that new request by clearing the shared API twice.
    if (cleared.current) return;
    cleared.current = true; generation.current++; contextEpoch.current++;
    for (const controller of controllers.current.keys()) controller.abort(); controllers.current.clear();
    // Every cleanup runs even if an injected client's clear method throws.
    for (const clear of [() => activeHandle.current?.abort(), () => streamClient.clear(), () => agentApi.clear(),
      () => clearClient(rawNotesApi), () => clearClient(rawMemoryApi), () => api.cancelPending()]) {
      try { clear(); } catch { /* Continue wiping the remaining private consumers. */ }
    }
    activeHandle.current = null; writeLock.current = false;
    pendingTurnOpRef.current.clear(); supersededCards.current.clear();
    if (alive.current) setConfirmedSupersedes({});
    unresolvedBySessionRef.current.clear(); deadMemoryIdsRef.current.clear(); memoryHydrationEpochRef.current.clear();
    routeConversation.current = undefined;
    readVersions.current = { usage: 0, index: 0, detail: 0, cards: 0, cardList: 0 }; cardReads.current.clear();
    dispatch({ type: "RESET_ALL" });
    if (alive.current) { setBusy(false); setReconciling(false); setOverviewDismissed(false); setFocusRequest(0); setLegacyContext(""); dispatch({ type: "PATCH", patch: { authClearedNotice: "私人工作区已清空，请重新确认登录状态。" } }); }
  }, [api, agentApi, streamClient, rawNotesApi, rawMemoryApi, dispatch]);
  authLostRef.current = error => {
    if (!alive.current) return;
    if (!cleared.current) wipeAllMemory();
    if (!authNotified.current) {
      authNotified.current = true;
      propsRef.current.notifyAuthRejected?.(new WorkbenchError(error.message, error.code, error.status));
    }
  };
  useEffect(() => {
    alive.current = true; cleared.current = false; authNotified.current = false;
    dispatch({ type: "RESET_ALL" });
    const unsubscribe = props.onClearMemory?.(wipeAllMemory);
    return () => { unsubscribe?.(); alive.current = false; wipeAllMemory(); };
  }, [props.onClearMemory, wipeAllMemory, dispatch]);

  const contextChange = useCallback(() => {
    contextEpoch.current++;
    cardReads.current.clear();
    activeHandle.current?.abort(); activeHandle.current = null; streamClient.clear();
    for (const [controller, contextual] of controllers.current) if (contextual) { controller.abort(); controllers.current.delete(controller); }
    writeLock.current = false; setBusy(false); setReconciling(false); setFocusRequest(0);
  }, [streamClient]);
  const showReadError = useCallback((error: unknown, patch: (message: string) => AgentWorkspaceAction) => {
    if (!cleared.current && !isAgentAbortError(error)) dispatch(patch(localizedRequestMessage(error)));
  }, [dispatch]);
  const loadUsage = useCallback(async () => {
    const version = ++readVersions.current.usage;
    try { const usage = await request(signal => agentApi.getUsage(signal), undefined, false); if (version === readVersions.current.usage) dispatch({ type: "PATCH", patch: { usage, usageError: "" } }); }
    catch (error) { if (version === readVersions.current.usage) showReadError(error, message => ({ type: "PATCH", patch: { usageError: message } })); }
  }, [request, agentApi, dispatch, showReadError]);
  const loadIndex = useCallback(async () => {
    if (cleared.current) return;
    const version = ++readVersions.current.index;
    const publish = (action: AgentWorkspaceAction) => { if (version === readVersions.current.index) dispatch(action); };
    dispatch({ type: "PATCH", patch: { projectsLoading: true, sessionsLoading: true, projectsError: "", sessionsError: "" } });
    await Promise.all([
      request(async signal => {
        const rows = new Map<string, Study>(); let offset = 0;
        for (;;) { const page = await api.studies(offset, "", signal); const before = rows.size;
          page.items.forEach(item => rows.set(item.id, item)); offset += page.items.length;
          if (signal.aborted) throw abortError(); if (offset >= page.total || !page.items.length || before === rows.size) return [...rows.values()]; }
      }, undefined, false).then(projects => publish({ type: "PATCH", patch: { projects, projectsLoading: false } }))
        .catch(error => { if (version === readVersions.current.index) showReadError(error, message => ({ type: "PATCH", patch: { projectsError: message, projectsLoading: false } })); }),
      request(async signal => {
        const rows = new Map<string, AgentSession>(); let offset = 0;
        for (;;) { const page = await agentApi.listSessions({ limit: 100, offset }, signal); const before = rows.size;
          page.sessions.forEach(item => rows.set(item.sessionId, item)); offset += page.sessions.length;
          if (signal.aborted) throw abortError();
          if (!page.sessions.length || rows.size === before || page.hasMore === false || (page.total !== undefined ? offset >= page.total : !page.hasMore)) return [...rows.values()]; }
      }, undefined, false).then(sessions => publish({ type: "PATCH", patch: { sessions, sessionsLoading: false } }))
        .catch(error => { if (version === readVersions.current.index) showReadError(error, message => ({ type: "PATCH", patch: { sessionsError: message, sessionsLoading: false } })); }),
    ]);
  }, [api, agentApi, request, dispatch, showReadError]);
  const readCards = useCallback(async (id: string, signal?: AbortSignal) => {
    const version = ++readVersions.current.cardList, mutation = readVersions.current.cards;
    const result = await request(next => agentApi.listSessionResearchCards(id, next), signal);
    return version === readVersions.current.cardList && mutation === readVersions.current.cards
      ? { ...result, cards: result.cards.filter(card => !supersededCards.current.has(card.callId)) } : undefined;
  }, [agentApi, request]);
  useEffect(() => { if (props.available && !cleared.current) { void loadIndex(); void loadUsage(); } }, [props.available, loadIndex, loadUsage]);

  // URL changes within a report never reset chat state or remount the composer.
  useEffect(() => {
    if (cleared.current) return;
    const projectId = params.projectId || params.legacyStudyId || null, sessionId = params.sessionId || null;
    const selected = current.current;
    if (routeConversation.current !== params.legacyConversationId || selected.activeSessionId !== sessionId || (!sessionId && selected.activeProjectId !== projectId)
      || (projectId && selected.activeProjectId !== projectId)) {
      contextChange();
      dispatch(sessionId ? { type: "SELECT_SESSION", sessionId, projectId: projectId || selected.sessions.find(item => item.sessionId === sessionId)?.studyId || null }
        : { type: "SELECT_PROJECT", projectId });
    }
    routeConversation.current = params.legacyConversationId;
    setLegacyContext(params.legacyConversationId ? `历史对话 ${params.legacyConversationId}` : params.legacyStudyId ? "历史项目研究" : "");
    if (params.legacyConversationId) dispatch({ type: "PATCH", patch: { sessionLoading: true } });
  }, [params.projectId, params.sessionId, params.legacyStudyId, params.legacyConversationId, contextChange, dispatch]);
  useEffect(() => {
    if (cleared.current) return;
    if (!params.jobId) {
      // Closing a pane removes the URL coordinate, but retains the mounted
      // report and its scroll position until the project context changes.
      dispatch({ type: "READER", patch: { open: false, fullscreen: false, mobilePane: "chat" } });
      return;
    }
    const changed = current.current.reader.jobId !== params.jobId;
    dispatch({ type: "READER", patch: { jobId: params.jobId, open: !!params.jobId,
      tab: params.tab, sectionId: params.section, ...(changed ? { job: undefined, error: undefined, loading: !!params.jobId, knownSections: [], mobilePane: params.jobId ? "reader" : "chat" } : {}),
      ...(!params.jobId ? { fullscreen: false, mobilePane: "chat" } : {}) } });
  }, [params.jobId, params.tab, params.section, params.projectId, params.sessionId, params.legacyStudyId, params.legacyConversationId, dispatch]);

  useEffect(() => {
    if (!state.activeSessionId || !props.available || cleared.current) return;
    const id = state.activeSessionId, controller = new AbortController();
    const pending = pendingTurnOpRef.current.get(id);
    if (pending && !current.current.pendingFailures[pending.failure.key]) dispatch({ type: "SET_FAILURE", failure: pending.failure });
    // Locally created sessions already have an empty authoritative detail. Do not
    // race an initial GET against the first turn and overwrite its user message.
    if (current.current.sessionDetail?.sessionId === id) return;
    dispatch({ type: "PATCH", patch: { sessionLoading: true, sessionError: "", sessionFailure: undefined, researchCardsLoading: true, researchCardsError: "" } });
    void request(signal => agentApi.getSession(id, signal), controller.signal).then(async detail => {
      if (current.current.activeSessionId !== id) return;
      if (params.projectId && detail.studyId !== params.projectId) throw new AgentApiError("会话与项目不匹配。", "context_mismatch", 400);
      if (current.current.activeProjectId !== detail.studyId) {
        const reader = current.current.reader;
        dispatch({ type: "SELECT_SESSION", sessionId: id, projectId: detail.studyId });
        dispatch({ type: "READER", patch: { ...reader, projectJobs: [] } });
      }
      dispatch({ type: "PATCH", patch: { sessionDetail: detail, sessionLoading: false } });
      try {
        const result = await readCards(id, controller.signal);
        if (result && current.current.activeSessionId === id) dispatch({ type: "PATCH", patch: { researchCards: result.cards.filter(card => card.sessionId === id), researchCardsLoading: false } });
      } catch (error) { showReadError(error, message => ({ type: "PATCH", patch: { researchCardsLoading: false, researchCardsError: message } })); }
    }).catch(error => showReadError(error, message => ({ type: "PATCH", patch: { sessionLoading: false, researchCardsLoading: false, sessionError: message, sessionFailure: contentFailure(error) } })));
    return () => controller.abort();
  }, [state.activeSessionId, props.available, params.projectId, agentApi, request, readCards, dispatch, showReadError]);
  useEffect(() => {
    if (!params.legacyConversationId || !props.available || cleared.current) return;
    const controller = new AbortController();
    void request(signal => api.conversation(params.legacyConversationId!, signal), controller.signal).then(conversation => {
      if (conversation.projectId !== current.current.activeProjectId) {
        const reader = current.current.reader;
        dispatch({ type: "SELECT_PROJECT", projectId: conversation.projectId });
        dispatch({ type: "READER", patch: { ...reader, projectJobs: [] } });
      }
      setLegacyContext(`历史对话：${conversation.name} · ${conversation.projectId ? "项目研究" : "独立研究"}`);
      dispatch({ type: "PATCH", patch: { sessionLoading: false } });
    }).catch(error => showReadError(error, message => ({ type: "PATCH", patch: { sessionLoading: false, sessionError: message } })));
    return () => controller.abort();
  }, [params.legacyConversationId, props.available, api, request, dispatch, showReadError]);
  useEffect(() => {
    const id = state.activeProjectId;
    if (!id || !props.available || cleared.current) return;
    const controller = new AbortController();
    dispatch({ type: "PATCH", patch: { settingsLoading: true, settingsError: "" } });
    void request(signal => agentApi.getProjectSettings(id, signal), controller.signal).then(settings => dispatch({ type: "PATCH", patch: {
      projectSettingsById: { ...current.current.projectSettingsById, [id]: settings }, settingsLoading: false,
    } })).catch(error => showReadError(error, message => ({ type: "PATCH", patch: { settingsLoading: false, settingsError: message } })));
    void request(async signal => {
      const rows = new Map<string, Job>(); let offset = 0;
      for (;;) { const page = await api.jobs(id, offset, signal), before = rows.size;
        page.items.forEach(job => rows.set(job.id, job)); offset += page.items.length;
        if (signal.aborted) throw abortError(); if (offset >= page.total || !page.items.length || before === rows.size) return [...rows.values()]; }
    }, controller.signal).then(projectJobs => dispatch({ type: "READER", patch: { projectJobs } }))
      .catch(error => showReadError(error, () => ({ type: "READER", patch: { error: contentFailure(error) } })));
    return () => controller.abort();
  }, [state.activeProjectId, renderedContext, props.available, agentApi, api, request, dispatch, showReadError, revision]);
  useEffect(() => {
    const id = state.reader.jobId;
    if (!id || !props.available || cleared.current || props.deletedReports.has(id)) return;
    const controller = new AbortController();
    dispatch({ type: "READER", patch: { loading: true, error: undefined } });
    void request(signal => params.legacyStudyId ? api.job(params.legacyStudyId, id, signal) : api.ownerReport(id, signal), controller.signal)
      .then(job => { if (current.current.reader.jobId === id) dispatch({ type: "READER", patch: { job, loading: false } }); })
      .catch(error => showReadError(error, () => ({ type: "READER", patch: { job: undefined, loading: false, error: contentFailure(error) } })));
    return () => controller.abort();
  }, [state.reader.jobId, renderedContext, props.available, params.legacyStudyId, props.deletedReports, revision, api, request, dispatch, showReadError]);

  const pathForReader = useCallback((patch: { jobId?: string; tab?: string; sectionId?: string }, close = false) => {
    const selected = current.current, route = parseAgentResearchParams(propsRef.current.researchSearch), query = new URLSearchParams();
    if (route.legacyConversationId && !selected.activeSessionId) query.set("conversation", route.legacyConversationId);
    else if (route.legacyStudyId && !selected.activeSessionId) query.set("study", route.legacyStudyId);
    else { if (selected.activeProjectId) query.set("project", selected.activeProjectId); if (selected.activeSessionId) query.set("session", selected.activeSessionId); }
    if (route.overview || !query.size) query.set("view", "reports");
    const jobId = close ? undefined : patch.jobId ?? selected.reader.jobId;
    if (jobId) {
      const changed = patch.jobId && patch.jobId !== selected.reader.jobId;
      query.set("job", jobId); query.set("tab", patch.tab ?? (changed ? "original" : selected.reader.tab));
      const section = patch.sectionId !== undefined ? patch.sectionId : changed ? "" : selected.reader.sectionId;
      if (section) query.set("section", section);
    }
    return researchPath(query.toString());
  }, []);
  function navigateContext(projectId: string | null, sessionId?: string) {
    const query = new URLSearchParams(); if (projectId) query.set("project", projectId); if (sessionId) query.set("session", sessionId);
    propsRef.current.onNavigate(researchPath(query.toString()));
  }
  function selectProject(projectId: string | null) {
    contextChange(); dispatch({ type: "SELECT_PROJECT", projectId }); navigateContext(projectId);
  }
  function selectSession(item: AgentSession) {
    contextChange(); dispatch({ type: "SELECT_SESSION", projectId: item.studyId, sessionId: item.sessionId }); navigateContext(item.studyId, item.sessionId);
  }
  const openReport = useCallback((id: string, sectionId?: string) => {
    if (!validId(id) || (sectionId && !validSectionParam(sectionId)) || cleared.current) return;
    const selected = current.current;
    const jobId = selected.reader.projectJobs.find(job => job.id === id || job.reportId === id)?.id || id;
    const changed = selected.reader.jobId !== jobId, tab = changed ? "original" : selected.reader.tab;
    dispatch({ type: "READER", patch: { jobId, open: true, mobilePane: "reader", tab, sectionId: sectionId || undefined,
      ...(changed ? { job: undefined, error: undefined, loading: true, knownSections: [] } : {}) } });
    propsRef.current.onNavigate(pathForReader({ jobId, tab, sectionId: sectionId ?? "" }));
  }, [dispatch, pathForReader]);
  function closeReader() {
    setDefaultReaderOpen(false);
    dispatch({ type: "READER", patch: { open: false, fullscreen: false, mobilePane: "chat" } });
    propsRef.current.onNavigate(pathForReader({}, true));
    textareaRef.current?.focus();
  }
  function focusComposer() {
    if (viewportWidth < 1280) { setDefaultReaderOpen(false); dispatch({ type: "READER", patch: { open: false } }); }
    dispatch({ type: "READER", patch: { fullscreen: false, mobilePane: "chat" } });
    setFocusRequest(value => value + 1);
  }
  useEffect(() => { if (!params.overview || !params.jobId) setOverviewDismissed(false); }, [params.overview, params.jobId]);
  useEffect(() => {
    if (!focusRequest || (params.overview && !overviewDismissed) || state.sessionLoading || busy || reconciling) return;
    const frame = requestAnimationFrame(() => {
      if (!cleared.current && alive.current) textareaRef.current?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [focusRequest, params.overview, overviewDismissed, state.sessionLoading, busy, reconciling]);
  const canWrite = () => propsRef.current.available && propsRef.current.session.member.role !== "viewer" && !cleared.current;
  async function perform(work: (signal: AbortSignal) => Promise<void>, onError?: (error: unknown) => void) {
    if (!canWrite() || writeLock.current) return;
    const epoch = generation.current, context = contextEpoch.current;
    let operationSignal: AbortSignal | undefined;
    writeLock.current = true; setBusy(true);
    dispatch({ type: "CLEAR_TRANSIENT_FAILURES" });
    try { await request(signal => { operationSignal = signal; return work(signal); }); }
    catch (error) {
      if (!operationSignal?.aborted && !cleared.current && epoch === generation.current && context === contextEpoch.current) {
        if (isAgentAbortError(error)) error = new AgentApiError("请求在传输过程中意外中断，状态未知，请刷新会话状态确认。", "network_aborted", 0, { write: true, failureCategory: "status_unknown" });
        if (onError) onError(error); else dispatch({ type: "SET_FAILURE", failure: { ...agentFailure(error), key: `general:${crypto.randomUUID()}`, canResendDraft: false } });
      }
    } finally { if (epoch === generation.current && context === contextEpoch.current) { writeLock.current = false; if (alive.current) setBusy(false); } }
  }
  async function ensureSession(signal: AbortSignal, navigate = true) {
    const selected = current.current;
    if (selected.activeSessionId) {
      if (selected.sessionDetail?.sessionId !== selected.activeSessionId || selected.sessionDetail.studyId !== selected.activeProjectId)
        throw new AgentApiError("请先重新读取并确认当前项目的对话。", "context_mismatch", 400, { dispatched: false });
      return selected.activeSessionId;
    }
    const item = await request(next => agentApi.createSession({ studyId: selected.activeProjectId, title: "新对话", memoryMode: "confirm_first" }, next), signal);
    dispatch({ type: "PATCH", patch: { activeSessionId: item.sessionId, sessions: [...current.current.sessions, item], sessionDetail: { ...item, messages: [] } } });
    void loadIndex();
    if (navigate) {
      const query = new URLSearchParams(); if (item.studyId) query.set("project", item.studyId); query.set("session", item.sessionId);
      const reader = current.current.reader;
      if (reader.open && reader.jobId) { query.set("job", reader.jobId); query.set("tab", reader.tab); if (reader.sectionId) query.set("section", reader.sectionId); }
      propsRef.current.onNavigate(researchPath(query.toString()));
    }
    return item.sessionId;
  }
  async function startNewSession(projectId: string | null) {
    if (!canWrite()) return;
    contextChange(); dispatch({ type: "START_NEW_SESSION", projectId }); navigateContext(projectId);
    await perform(async signal => { await ensureSession(signal); });
  }
  async function updateSettings(patch: Partial<ProjectKnowledgeSettings>) {
    const id = current.current.activeProjectId;
    if (!id || !canWrite() || writeLock.current) return;
    dispatch({ type: "PATCH", patch: { settingsSaving: true, settingsError: "" } });
    await perform(async signal => {
      const settings = await request(next => agentApi.updateProjectSettings(id, patch, next), signal);
      dispatch({ type: "PATCH", patch: { projectSettingsById: { ...current.current.projectSettingsById, [id]: settings }, settingsSaving: false } });
    }, error => dispatch({ type: "PATCH", patch: { settingsSaving: false, settingsError: errorMessage(error) } }));
  }
  async function refreshResearch(callId: string) {
    if (writeLock.current || supersededCards.current.has(callId)) return;
    if (Object.values(current.current.pendingFailures).some(failure => failure.callId === callId)) { await refreshStatus(); return; }
    const version = (cardReads.current.get(callId) || 0) + 1, mutation = readVersions.current.cards;
    cardReads.current.set(callId, version);
    try {
      const card = await request(signal => agentApi.getToolCall(callId, signal));
      if (version === cardReads.current.get(callId) && mutation === readVersions.current.cards && !supersededCards.current.has(callId)) {
        readVersions.current.cardList++; dispatch({ type: "UPSERT_RESEARCH_CARD", card });
      }
    }
    catch (error) { showReadError(error, message => ({ type: "PATCH", patch: { researchCardsError: message } })); }
  }
  function resolveFailure(failure: AgentFailureRecord) {
    if (current.current.pendingFailures[failure.key] !== failure) return;
    if (failure.operationKind === "turn" && failure.sessionId) pendingTurnOpRef.current.delete(failure.sessionId);
    dispatch({ type: "CLEAR_FAILURE", key: failure.key });
  }
  async function refreshStatus(failureKey?: string) {
    if (!propsRef.current.available || cleared.current || writeLock.current) return;
    const selected = current.current, version = ++readVersions.current.detail, epoch = generation.current, context = contextEpoch.current;
    const failures = Object.values(selected.pendingFailures).filter(failure => !failureKey || failure.key === failureKey);
    writeLock.current = true; setReconciling(true);
    for (const failure of failures) dispatch({ type: "SET_FAILURE", failure: { ...failure, inspected: false } });
    setRevision(value => value + 1); void loadIndex();
    try {
      const usageVersion = ++readVersions.current.usage;
      const usage = await request(signal => agentApi.getUsage(signal));
      if (usageVersion === readVersions.current.usage) dispatch({ type: "PATCH", patch: { usage, usageError: "" } });
      if (selected.activeTurn) {
        try {
          const receipt = await request(signal => agentApi.getTurn(selected.activeTurn!.turnId, signal));
          const turn = current.current.activeTurn;
          if (turn?.turnId === receipt.turnId && ["completed", "cancelled", "failed"].includes(receipt.state)) {
            const status = receipt.state as "completed" | "cancelled" | "failed";
            dispatch({ type: "PATCH", patch: { activeTurn: { ...turn, terminalStatus: status, streamState: status, settlementState: receipt.settlementState, failure: undefined, resumeUnavailable: false } } });
          }
        } catch (error) {
          if (cleared.current || context !== contextEpoch.current) throw error;
          showReadError(error, message => ({ type: "PATCH", patch: { sessionError: message } }));
        }
      }
      if (selected.activeSessionId) {
        const detail = await request(signal => agentApi.getSession(selected.activeSessionId!, signal));
        if (version !== readVersions.current.detail || current.current.activeTurn?.turnId !== selected.activeTurn?.turnId) return;
        const projectId = parseAgentResearchParams(propsRef.current.researchSearch).projectId;
        if ((projectId && detail.studyId !== projectId) || (selected.sessionDetail && detail.studyId !== selected.activeProjectId))
          throw new AgentApiError("会话与项目不匹配。", "context_mismatch", 400);
        if (current.current.activeProjectId !== detail.studyId) {
          contextChange(); dispatch({ type: "SELECT_SESSION", sessionId: detail.sessionId, projectId: detail.studyId });
          return;
        }
        // Preserve terminal messages missing from a snapshot started before SSE.
        const messages = [...detail.messages];
        for (const message of current.current.sessionDetail?.messages || []) {
          if (message.turnId === current.current.activeTurn?.turnId && !messages.some(item => item.messageId === message.messageId || (item.turnId === message.turnId && item.role === message.role))) messages.push(message);
        }
        dispatch({ type: "PATCH", patch: { sessionDetail: { ...detail, messages }, sessionError: "" } });
        const result = await readCards(selected.activeSessionId!);
        if (version !== readVersions.current.detail || !result) return;
        dispatch({ type: "PATCH", patch: { researchCards: result.cards.filter(card => card.sessionId === selected.activeSessionId), researchCardsError: "" } });
        for (const snapshot of failures) {
          const failure = current.current.pendingFailures[snapshot.key];
          if (!failure || failure.sessionId !== detail.sessionId || (failure.category !== "status_unknown" && failure.operationKind !== "research_supersede")) continue;
          if (failure.operationKind === "turn") {
            const operation = pendingTurnOpRef.current.get(detail.sessionId);
            if (!operation) continue;
            const candidates = [...new Set(detail.messages.map(message => message.turnId)
              .filter(id => id && !operation.baselineTurnIds.has(id) && !operation.checkedTerminalTurnIds.has(id)))].reverse();
            // Bound recovery reads; observed turns cannot identify the uncertain request.
            for (const id of candidates.slice(0, 5)) {
              try {
                const turn = await request(signal => agentApi.getTurn(id, signal));
                if (turn.sessionId !== detail.sessionId || turn.turnId !== id) continue;
                if (["prepared", "reserved", "running"].includes(turn.state)) {
                  if (!isTurnStreaming(current.current.activeTurn)) {
                    activeHandle.current?.abort();
                    dispatch({ type: "TURN_START", turn }); connectTurn(turn);
                  }
                } else if (["completed", "cancelled", "failed"].includes(turn.state)) operation.checkedTerminalTurnIds.add(id);
              } catch (error) { if (cleared.current || context !== contextEpoch.current) throw error; }
            }
            // Even identical content cannot release the original idempotency key.
            dispatch({ type: "SET_FAILURE", failure: { ...failure, inspected: false,
              message: (operation.failure.message || failure.message) + (candidates.length > 5 ? " 本次仅核对最近 5 个执行，请继续刷新状态核对其余执行。" : "") } });
          } else if (failure.callId) {
            try {
              const card = result.cards.find(item => item.callId === failure.callId)
                ?? await request(signal => agentApi.getToolCall(failure.callId!, signal));
              if (card.callId !== failure.callId || card.sessionId !== detail.sessionId) continue;
              dispatch({ type: "UPSERT_RESEARCH_CARD", card });
              if (failure.operationKind === "research_supersede") {
                reconcileSupersededDraft(card);
              } else if (card.jobId || ["confirmed", "rejected", "expired", "deleted"].includes(card.status)
                || (card.status === "pending_confirmation" && (!card.confirmStartedAt || Boolean(card.lastErrorCode)))) resolveFailure(failure);
            } catch (error) {
              if (cleared.current || context !== contextEpoch.current) throw error;
              const unavailable = error instanceof AgentApiError && [404, 410].includes(error.status);
              dispatch({ type: "SET_FAILURE", failure: { ...failure, inspected: unavailable, authoritativeUnavailable: unavailable,
                ...(unavailable ? { message: "服务端返回该研究草案已不存在或已失效（404/410）。这不代表未扣费，系统不会自动重试；请在核对研究记录后手动关闭此提示。" } : {}) } });
            }
          }
        }
      }
    } catch (error) { showReadError(error, message => ({ type: "PATCH", patch: { sessionError: message } })); }
    finally {
      if (epoch === generation.current && context === contextEpoch.current) {
        writeLock.current = false; if (alive.current) setReconciling(false);
      }
    }
  }
  function connectTurn(turn: AgentTurn) {
    const epoch = generation.current, context = contextEpoch.current;
    const valid = () => !cleared.current && alive.current && generation.current === epoch && contextEpoch.current === context && current.current.activeTurn?.turnId === turn.turnId;
    const onError = (error: AgentApiError) => {
      if (epoch === generation.current && alive.current && !cleared.current && authLoss(error)) { authLostRef.current(error); return; }
      if (!valid()) return;
      streamClient.clear();
      dispatch({ type: "TURN_FAILURE", turnId: turn.turnId, failure: agentFailure(error, { write: false }) });
    };
    try {
      const handle = streamClient.streamTurn(turn.turnId, {
        eventsUrl: turn.eventsUrl,
        onEvent: event => {
          // Injected streams are subject to the same authentication policy as the SDK.
          if (epoch === generation.current && alive.current && !cleared.current && event.event === "error" && ["unauthenticated", "forbidden", "authz_stale"].includes(event.payload.code)) {
            authLostRef.current(new AgentApiError(event.payload.message, event.payload.code, event.payload.code === "forbidden" ? 403 : 401)); return;
          }
          if (!valid()) return;
          const before = current.current.activeTurn;
          if (before?.resumeUnavailable) return;
          if (before && !before.terminalStatus && event.seq > before.lastSeq && event.event === "memory.updated" && event.payload.operation === "retracted") {
            deadMemoryIdsRef.current.add(event.payload.memoryId);
            memoryHydrationEpochRef.current.set(event.payload.memoryId, (memoryHydrationEpochRef.current.get(event.payload.memoryId) || 0) + 1);
          }
          dispatch({ type: "SSE_EVENT", event });
          if (!before || before.terminalStatus || event.seq <= before.lastSeq) return;
          if (event.event === "memory.proposed" || event.event === "memory.updated") {
            const memoryId = event.event === "memory.proposed" ? event.payload.proposalId : event.payload.memoryId;
            if (deadMemoryIdsRef.current.has(memoryId)) {
              dispatch({ type: "SCRUB_MEMORY", memoryId, permanent: true }); return;
            }
          }
          if (event.event === "tool.called" && event.payload.tool === "research_query" && event.payload.status === "pending_confirmation") void refreshResearch(event.payload.callId);
          if (event.event === "memory.updated" && current.current.memoryDrawerOpen) setMemoryRefresh(value => value + 1);
          if (event.event === "turn.completed") { void loadUsage(); void loadIndex(); }
        },
        onStateChange: streamState => { if (valid()) dispatch({ type: "STREAM_STATE", turnId: turn.turnId, streamState }); }, onError,
      });
      activeHandle.current = handle;
      void handle.done.catch(error => onError(error instanceof AgentApiError ? error : new AgentApiError("连接状态未知，请刷新查看当前执行。", "stream_disconnected", 0, { failureCategory: "status_unknown" })))
        .finally(() => { if (activeHandle.current === handle) activeHandle.current = null; });
    } catch (error) { onError(error instanceof AgentApiError ? error : new AgentApiError("执行流连接未能确认。", "stream_failed", 0, { failureCategory: "status_unknown" })); }
  }
  async function sendTurn() {
    const selected = current.current;
    if (!canWrite() || isTurnStreaming(selected.activeTurn) || turnUncertain() || selected.activeTurn?.failure?.category === "status_unknown" || !selected.composer.text.trim()) return;
    if (selected.composer.selectedSkill === "research_query") {
      dispatch({ type: "PATCH", patch: { localDraftResearchCard: { projectId: selected.activeProjectId || "", query: selected.composer.text, days: 30 } } }); return;
    }
    const input = { message: selected.composer.text.trim(), tool: selected.composer.selectedSkill ?? undefined, references: selected.composer.references.map(item => ({ ...item })) };
    await perform(async signal => {
      readVersions.current.detail++;
      const sessionId = await ensureSession(signal);
      const operation = { idempotencyKey: crypto.randomUUID(), sessionId, input, baselineTurnIds: new Set(current.current.sessionDetail?.messages.map(message => message.turnId) || []), checkedTerminalTurnIds: new Set<string>(),
        requestFingerprint: JSON.stringify(input) };
      const failure: AgentFailureRecord = { ...agentFailure(new AgentApiError("发送结果尚未确认，请刷新会话状态。", "network_error", 0, { write: true })),
        key: `turn:${sessionId}`, operationKind: "turn", ...operation };
      pendingTurnOpRef.current.set(sessionId, { ...operation, failure });
      const turn = await request(next => agentApi.createTurn(sessionId, input, { idempotencyKey: operation.idempotencyKey, signal: next }), signal);
      pendingTurnOpRef.current.delete(sessionId);
      dispatch({ type: "CLEAR_FAILURE", key: `turn:${sessionId}` });
      dispatch({ type: "TURN_START", turn, userMessage: { messageId: `${turn.turnId}:user`, turnId: turn.turnId, sessionId,
        role: "user", body: input.message, references: input.references, sourceRefs: [], createdAt: new Date().toISOString() } });
      dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [] } });
      connectTurn(turn);
    }, error => {
      const sessionId = current.current.activeSessionId, operation = sessionId ? pendingTurnOpRef.current.get(sessionId) : undefined;
      const failure: AgentFailureRecord = { ...agentFailure(error), key: `turn:${sessionId || "new"}`, operationKind: "turn", sessionId: sessionId || undefined, ...(operation ? {
        sessionId: operation.sessionId, idempotencyKey: operation.idempotencyKey,
      } : {}) };
      if (operation) {
        if (failure.category === "status_unknown") operation.failure = failure;
        else pendingTurnOpRef.current.delete(operation.sessionId);
      }
      dispatch({ type: "TURN_FAILURE", failure });
    });
  }
  async function retryUncertainTurn(sessionId: string) {
    const operation = pendingTurnOpRef.current.get(sessionId), selected = current.current;
    if (!operation || selected.activeSessionId !== sessionId || selected.sessionDetail?.sessionId !== sessionId
      || selected.sessionDetail.studyId !== selected.activeProjectId || isTurnStreaming(selected.activeTurn)) return;
    await perform(async signal => {
      readVersions.current.detail++;
      const turn = await request(next => agentApi.createTurn(operation.sessionId, operation.input, { idempotencyKey: operation.idempotencyKey, signal: next }), signal);
      pendingTurnOpRef.current.delete(sessionId);
      dispatch({ type: "CLEAR_FAILURE", key: `turn:${sessionId}` });
      const composer = current.current.composer;
      if (JSON.stringify({ message: composer.text.trim(), tool: composer.selectedSkill ?? undefined, references: composer.references }) === operation.requestFingerprint)
        dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [] } });
      dispatch({ type: "TURN_START", turn, userMessage: current.current.sessionDetail?.messages.some(message => message.turnId === turn.turnId && message.role === "user")
        ? undefined : { messageId: `${turn.turnId}:user`, turnId: turn.turnId, sessionId,
          role: "user", body: operation.input.message, references: operation.input.references, sourceRefs: [], createdAt: new Date().toISOString() } });
      activeHandle.current?.abort(); connectTurn(turn);
    }, error => {
      const failure: AgentFailureRecord = { ...agentFailure(error), key: `turn:${sessionId}`, operationKind: "turn", sessionId, idempotencyKey: operation.idempotencyKey };
      if (error instanceof AgentApiError && [400, 403, 404, 410, 422, 429].includes(error.status)
        && error.code !== "idempotency_conflict" && error.code !== "stream_conflict" && failure.category !== "status_unknown")
        pendingTurnOpRef.current.delete(operation.sessionId);
      else {
        failure.category = "status_unknown"; failure.canResendDraft = false; failure.inspected = false; failure.retryable = false;
        if (error instanceof AgentApiError && (error.status === 409 || ["idempotency_conflict", "stream_conflict"].includes(error.code)))
          failure.message = `服务端原请求仍在对账或执行中（${error.status}），已保留原幂等键与锁定状态；请刷新状态或继续用原幂等键重试，切勿重复提交。`;
        operation.failure = failure;
      }
      dispatch({ type: "SET_FAILURE", failure });
    });
  }
  function turnUncertain() {
    const selected = current.current;
    return Object.values(selected.pendingFailures).some(failure => failure.sessionId === selected.activeSessionId && failure.category === "status_unknown" && failure.operationKind === "turn")
      || (!!selected.activeSessionId && pendingTurnOpRef.current.has(selected.activeSessionId));
  }
  function researchLocked(callId?: string) {
    return turnUncertain() || Object.values(current.current.pendingFailures).some(failure => !!callId && failure.callId === callId
      && (failure.category === "status_unknown" || failure.operationKind === "research_supersede"));
  }
  function researchFailure(error: unknown, operationKind: AgentFailureRecord["operationKind"], callId?: string) {
    dispatch({ type: "SET_FAILURE", failure: { ...agentFailure(error), key: `${operationKind}:${callId}`, canResendDraft: false,
      operationKind, callId, sessionId: current.current.activeSessionId || undefined } });
  }
  async function cancelTurn() {
    const turn = current.current.activeTurn;
    if (!turn || turn.terminalStatus) return;
    await perform(async signal => {
      const receipt = await request(next => activeHandle.current ? activeHandle.current.cancelTurn() : agentApi.cancelTurn(turn.turnId, next), signal);
      activeHandle.current?.abort();
      if (receipt && current.current.activeTurn?.turnId === receipt.turnId && ["completed", "cancelled", "failed"].includes(receipt.state)) {
        const status = receipt.state as "completed" | "cancelled" | "failed";
        dispatch({ type: "PATCH", patch: { activeTurn: { ...current.current.activeTurn, terminalStatus: status, streamState: status, settlementState: receipt.settlementState } } });
      }
      void refreshStatus();
    }, error => dispatch({ type: "TURN_FAILURE", turnId: turn.turnId, failure: agentFailure(error) }));
  }
  async function prepareResearch(draft: LocalResearchDraft, previous?: ResearchCard) {
    if (researchLocked(previous?.callId) || !validResearchQuery(draft.query) || !current.current.projects.some(project => project.id === draft.projectId)) return;
    const callId = crypto.randomUUID();
    let created: ResearchCard | undefined;
    await perform(async signal => {
      readVersions.current.cards++;
      const sessionId = await ensureSession(signal);
      const card = await request(next => agentApi.createResearchDraft(sessionId, { ...draft, query: normalizeResearchQuery(draft.query), callId }, next), signal);
      readVersions.current.cards++;
      dispatch({ type: "PATCH", patch: { localDraftResearchCard: null, researchCardsLoading: false } });
      dispatch({ type: "UPSERT_RESEARCH_CARD", card });
      if (previous?.status === "pending_confirmation") await supersedeResearch(previous.callId, signal);
      const previousStarted = previous && current.current.researchCards.some(item => item.callId === previous.callId && (item.jobId || ["confirmed", "confirming"].includes(item.status)));
      if (!previousStarted && !Object.values(current.current.pendingFailures).some(failure => failure.operationKind === "research_supersede")) created = card;
    }, error => researchFailure(error, "research_draft", callId));
    return created;
  }
  async function startResearch(draft: LocalResearchDraft, previous?: ResearchCard) {
    if (writeLock.current || !canWrite() || researchLocked(previous?.callId) || Object.values(current.current.pendingFailures).some(failure => failure.operationKind === "research_supersede")) return;
    const context = contextEpoch.current;
    const reusable = previous && previous.projectId === draft.projectId && previous.query === normalizeResearchQuery(draft.query) && previous.days === draft.days
      && previous.confirmationExpiresAt * (previous.confirmationExpiresAt < 1e12 ? 1000 : 1) > Date.now();
    const card = reusable ? previous : await prepareResearch(draft, previous);
    if (card && context === contextEpoch.current && !cleared.current) await confirmResearch(card, draft);
  }
  function finishSupersede(callId: string) {
    supersededCards.current.add(callId); readVersions.current.cards++;
    dispatch({ type: "PATCH", patch: { researchCards: current.current.researchCards.filter(card => card.callId !== callId) } });
    dispatch({ type: "CLEAR_FAILURE", key: `research_supersede:${callId}` });
  }
  function reconcileSupersededDraft(card: ResearchCard) {
    if (card.jobId || ["confirming", "confirmed"].includes(card.status)) {
      readVersions.current.cards++;
      dispatch({ type: "UPSERT_RESEARCH_CARD", card });
      dispatch({ type: "CLEAR_FAILURE", key: `research_supersede:${card.callId}` });
      setConfirmedSupersedes(previous => ({ ...previous, [card.callId]: card.sessionId }));
    } else if (["rejected", "expired", "deleted"].includes(card.status)) finishSupersede(card.callId);
  }
  async function supersedeResearch(callId: string, signal: AbortSignal) {
    const failure: AgentFailureRecord = { ...agentFailure(new AgentApiError("新草案已生成，但旧草案作废尚未被服务端确认；为避免重复扣费，请重试作废旧草案或刷新状态。", "supersede_unconfirmed", 0, { write: true })),
      key: `research_supersede:${callId}`, operationKind: "research_supersede", callId, sessionId: current.current.activeSessionId || undefined, canResendDraft: false };
    dispatch({ type: "SET_FAILURE", failure });
    try { await request(next => agentApi.rejectResearchToolCall(callId, "superseded", next), signal); finishSupersede(callId); }
    catch (error) {
      if (signal.aborted || cleared.current) throw error;
      if (error instanceof AgentApiError && error.status === 404) finishSupersede(callId);
      if (error instanceof AgentApiError && error.status === 409) {
        try {
          const authoritative = await request(next => agentApi.getToolCall(callId, next), signal);
          if (authoritative.callId === callId && authoritative.sessionId === failure.sessionId) reconcileSupersededDraft(authoritative);
        } catch (readError) { if (signal.aborted || cleared.current) throw readError; }
      }
      // Keep the cleanup warning and the old card locked until authoritative reconciliation.
    }
  }
  async function retrySupersede(failure: AgentFailureRecord) {
    if (current.current.pendingFailures[failure.key] !== failure || !failure.callId) return;
    await perform(signal => supersedeResearch(failure.callId!, signal));
  }
  async function confirmResearch(card: ResearchCard, draft: LocalResearchDraft) {
    const selected = current.current, live = selected.researchCards.find(item => item.callId === card.callId);
    if (!selected.activeSessionId || selected.sessionDetail?.sessionId !== selected.activeSessionId || selected.sessionDetail.studyId !== selected.activeProjectId) return;
    if (researchLocked(card.callId) || !live || live.status !== "pending_confirmation" || !live.confirmationHash || live.confirmationHash !== card.confirmationHash
      || live.draftVersion !== card.draftVersion || draft.projectId !== card.projectId || normalizeResearchQuery(draft.query) !== card.query || draft.days !== card.days
      || card.confirmationExpiresAt * (card.confirmationExpiresAt < 1e12 ? 1000 : 1) <= Date.now()
      || card.quota.remainingDaily <= 0 || card.quota.remainingActive <= 0) return;
    await perform(async signal => {
      readVersions.current.cards++;
      const receipt = await request(next => agentApi.confirmResearchToolCall(card.callId, { ...draft, confirmationHash: card.confirmationHash, argumentsDigest: card.argumentsDigest }, next), signal);
      readVersions.current.cards++;
      dispatch({ type: "UPSERT_RESEARCH_CARD", card: receipt }); dispatch({ type: "PATCH", patch: { researchCardsLoading: false } }); void loadUsage();
    }, error => researchFailure(error, "research_confirm", card.callId));
  }
  async function rejectResearch(card?: ResearchCard) {
    if (!card) { dispatch({ type: "PATCH", patch: { localDraftResearchCard: null } }); return; }
    if (researchLocked(card.callId)) return;
    await perform(async signal => { readVersions.current.cards++; const receipt = await request(next => agentApi.rejectResearchToolCall(card.callId, "用户取消", next), signal); readVersions.current.cards++; dispatch({ type: "UPSERT_RESEARCH_CARD", card: receipt }); dispatch({ type: "PATCH", patch: { researchCardsLoading: false } }); }, error => researchFailure(error, "research_reject", card.callId));
  }
  useEffect(() => {
    if (!state.activeSessionId || !props.available || cleared.current || !state.researchCards.some(card => card.status === "confirming" || (card.status === "confirmed" && !["ready", "archived", "failed", "deleted"].includes(card.progressPhase || "")))) return;
    const id = state.activeSessionId, controller = new AbortController();
    const timer = setInterval(() => {
      if (document.hidden || cleared.current || writeLock.current) return;
      void readCards(id, controller.signal).then(result => { if (result) dispatch({ type: "PATCH", patch: { researchCards: result.cards.filter(card => card.sessionId === id), researchCardsError: "" } }); })
        .catch(error => showReadError(error, message => ({ type: "PATCH", patch: { researchCardsError: message } })));
    }, 8000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [state.activeSessionId, state.researchCards, props.available, readCards, dispatch, showReadError]);

  function memoryChanged(memory: AgentMemoryItem) {
    if (!contextCurrent()) return;
    if (memory.state === "retracted" || memory.status === "retracted" || memory.deletedAt != null) {
      deadMemoryIdsRef.current.add(memory.memoryId);
      memoryHydrationEpochRef.current.set(memory.memoryId, (memoryHydrationEpochRef.current.get(memory.memoryId) || 0) + 1);
    }
    dispatch({ type: "MEMORY_CHANGED", memory });
  }
  function proposalProps(proposal: AgentTurnMemoryProposal): WorkbenchMemoryProposalProps {
    const turnId = state.activeTurn?.turnId;
    const accessible = (id: string) => {
      const live = current.current.activeTurn?.memoryProposals.find(item => item.memoryId === id);
      return contextCurrent() && propsRef.current.available && current.current.activeTurn?.turnId === turnId && proposal.memoryId === id
        && !deadMemoryIdsRef.current.has(id) && !!live && !live.conflict && !live.unavailable && live.state !== "retracted";
    };
    const writable = (id: string) => accessible(id) && canWrite();
    const mutate = async (id: string, work: () => Promise<AgentMemoryItem>, allowed: (id: string) => boolean, attemptedVersion = proposal.version) => {
      if (!allowed(id)) return;
      const authGen = generation.current, context = contextEpoch.current;
      try { const memory = await work(); if (!allowed(id)) throw abortError(); memoryChanged(memory); return memory; }
      catch (error) {
        const liveVersion = current.current.activeTurn?.memoryProposals.find(item => item.memoryId === id)?.version;
        if (!cleared.current && authGen === generation.current && contextCurrent() && error instanceof AgentApiError
          && contextEpoch.current === context && current.current.activeTurn?.turnId === turnId
          && error.status === 409 && error.code === "state_conflict"
          && (attemptedVersion === undefined || liveVersion === undefined || liveVersion <= attemptedVersion)) {
          memoryHydrationEpochRef.current.set(id, (memoryHydrationEpochRef.current.get(id) || 0) + 1);
          dispatch({ type: "SCRUB_MEMORY", memoryId: id, permanent: false });
        }
        throw error;
      }
    };
    const scrubbed = proposal.state === "retracted" || proposal.unavailable || proposal.conflict;
    return {
      memoryId: proposal.memoryId, body: scrubbed ? "" : proposal.body, version: proposal.version, memoryType: proposal.memoryType,
      sourceRefs: scrubbed ? [] : proposal.sourceRefs, state: proposal.state === "proposed" ? "proposed" : proposal.state === "retracted" ? "retracted" : "committed",
      autoCommitted: proposal.autoCommitted, memberRole: session.member.role, disabled: !props.available || Boolean(scrubbed),
      onConfirm: scrubbed ? undefined : id => mutate(id, () => memoryApi.confirmMemory(id), writable),
      onEditAndConfirm: scrubbed ? undefined : (id, body, version) => mutate(id, () => memoryApi.editMemory(id, { body, version, confirm: true }), writable, version),
      onReject: scrubbed ? undefined : id => mutate(id, () => memoryApi.rejectMemory(id), accessible),
      onUndo: scrubbed ? undefined : id => mutate(id, () => memoryApi.undoMemory(id), accessible),
      onOpenMemoryPanel: openMemoryDrawer,
    };
  }
  function openMemoryDrawer() {
    if (!contextCurrent()) return;
    // Native inert blurs the opener during React's commit, before drawer effects run.
    memoryReturnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dispatch({ type: "PATCH", patch: { memoryDrawerOpen: true, drawerOpen: false } });
  }
  const [memoryRefresh, setMemoryRefresh] = useState(0);
  const memoryPanelProps: WorkbenchMemoryPanelProps = {
    refreshKey: memoryRefresh,
    hideWriteMode: true, backdropRef: memoryBackdropRef,
    projects: state.projects, sourceTitles: Object.fromEntries(state.sessions.map(item => [item.sessionId, item.title])),
    open: state.memoryDrawerOpen, disabled: !props.available, onClose: () => { if (contextCurrent()) dispatch({ type: "PATCH", patch: { memoryDrawerOpen: false } }); },
    memoryApi, sessionId: state.activeSessionId, studyId: state.activeProjectId, memoryMode: state.sessionDetail?.memoryMode ?? "confirm_first",
    consentVersion: state.sessionDetail?.consentVersion, memberRole: session.member.role,
    onMemoryModeChanged: result => {
      if (!contextCurrent()) return;
      const detail = current.current.sessionDetail;
      if (detail?.sessionId === result.sessionId) dispatch({ type: "PATCH", patch: { sessionDetail: { ...detail, ...result },
        sessions: current.current.sessions.map(item => item.sessionId === result.sessionId ? { ...item, ...result } : item) } });
    },
    onMemoryChanged: memoryChanged, onAuthLost: error => { if (renderedGeneration === generation.current && alive.current) authLostRef.current(error); },
    onOpenEvidence: source => {
      if (!contextCurrent() || !validId(source.studyId) || !validId(source.reportId) || !validSectionParam(source.nodeId)) return;
      contextChange();
      dispatch({ type: "SELECT_PROJECT", projectId: source.studyId });
      dispatch({ type: "PATCH", patch: { memoryDrawerOpen: false } });
      propsRef.current.onNavigate(researchPath(new URLSearchParams({ project: source.studyId, job: source.reportId, tab: "outline", section: source.nodeId }).toString()));
    },
  };
  const reportJobId = state.reader.jobId;
  const reportContextCurrent = () => contextCurrent() && reportJobId === current.current.reader.jobId;
  function prefillFromReport(referenceProject: string | undefined, projectId: string | undefined, apply: (target: string | null) => void) {
    if (!parseAgentResearchParams(propsRef.current.researchSearch).overview) { apply(current.current.activeProjectId); focusComposer(); return; }
    if (writeLock.current) return;
    const selected = current.current, reader = selected.reader;
    const target = [referenceProject, projectId, reader.job?.studyId].find(id => id && selected.projects.some(project => project.id === id)) || null;
    if (target !== selected.activeProjectId) {
      contextChange(); dispatch({ type: "SELECT_PROJECT", projectId: target });
      dispatch({ type: "READER", patch: { ...reader, projectJobs: [] } });
    }
    routeConversation.current = undefined;
    if (target) {
      const query = new URLSearchParams({ project: target });
      if (reader.jobId) { query.set("job", reader.jobId); query.set("tab", reader.tab); if (reader.sectionId) query.set("section", reader.sectionId); }
      setOverviewDismissed(false);
      propsRef.current.onNavigate(researchPath(query.toString()));
    } else setOverviewDismissed(true);
    apply(target); focusComposer();
  }

  const reportAgent: WorkbenchReportPanelAgentProps = {
    defaultStructured: true,
    enabled: true, projectId: state.activeProjectId ?? undefined, memberRole: session.member.role, notesApi,
    activeTab: state.reader.tab, activeSectionId: state.reader.sectionId,
    onTabChange: tab => { if (!reportContextCurrent()) return; dispatch({ type: "READER", patch: { tab } }); propsRef.current.onNavigate(pathForReader({ tab })); },
    onSelectSection: reference => {
      if (!reportContextCurrent() || (!params.overview && reference.studyId && reference.studyId !== current.current.activeProjectId)
        || !reference.sectionId || !validSectionParam(reference.sectionId)) return;
      dispatch({ type: "READER", patch: { sectionId: reference.sectionId, knownSections: upsertReference(current.current.reader.knownSections, reference) } });
      propsRef.current.onNavigate(pathForReader({ sectionId: reference.sectionId }));
    },
    onAskAgentAboutSection: payload => {
      if (!reportContextCurrent() || !canWrite() || (!params.overview && payload.reference.studyId && payload.reference.studyId !== current.current.activeProjectId)) return;
      prefillFromReport(payload.reference.studyId, undefined, projectId => {
        dispatch({ type: "ADD_REFERENCE", reference: { ...payload.reference, studyId: projectId || undefined } });
        const text = current.current.composer.text;
        dispatch({ type: "COMPOSER", patch: { text: text.trim() ? `${text.trimEnd()}\n${payload.promptDraft}` : payload.promptDraft } });
        setComposerNotice("已加入输入框");
      });
    },
    onDeriveSubResearch: payload => {
      if (!reportContextCurrent() || !canWrite() || (!params.overview && ((payload.projectId && payload.projectId !== current.current.activeProjectId)
        || (payload.sourceReference?.studyId && payload.sourceReference.studyId !== current.current.activeProjectId)))) return;
      prefillFromReport(payload.sourceReference?.studyId, payload.projectId, projectId => {
        dispatch({ type: "PATCH", patch: { localDraftResearchCard: { projectId: projectId || "", query: payload.queryDraft, days: payload.days ?? 30 } } });
        dispatch({ type: "COMPOSER", patch: { selectedSkill: "research_query" } });
        if (payload.sourceReference) dispatch({ type: "ADD_REFERENCE", reference: { ...payload.sourceReference, studyId: projectId || undefined } });
        setComposerNotice("已加入输入框");
      });
    },
    onNotesChanged: () => { /* The Notes client is authoritative; the next turn retrieves fresh notes. */ },
    onAuthLost: error => { if (renderedGeneration === generation.current && alive.current) authLostRef.current(error); },
  };
  const slotProps: WorkbenchAgentReportSlotProps = {
    onFullscreen: () => dispatch({ type: "READER", patch: { fullscreen: !state.reader.fullscreen, open: true } }), readerFullscreen: state.reader.fullscreen,
    api: readerApi, available: props.available, job: state.reader.job, jobId: state.reader.jobId,
    jobs: state.reader.projectJobs.filter(job => !props.deletedReports.has(job.reportId || job.id)), error: state.reader.error,
    context: [state.projects.find(project => project.id === state.activeProjectId)?.name || "未归入项目的对话", legacyContext || state.sessionDetail?.title].filter(Boolean).join(" · "),
    deleted: !!state.reader.jobId && props.deletedReports.has(state.reader.job?.reportId || state.reader.jobId), onClose: () => { if (reportContextCurrent()) closeReader(); },
    onSelect: id => { if (reportContextCurrent()) openReport(id); }, onRetry: () => { if (reportContextCurrent()) setRevision(value => value + 1); },
    onCopy: () => { if (reportContextCurrent()) void navigator.clipboard?.writeText(`${window.location.origin}${window.location.pathname}#${pathForReader({})}`).catch(() => undefined); }, agent: reportAgent,
  };
  const reports: StructuredReferenceChip[] = state.reader.projectJobs.filter(job => job.status === "complete" && !props.deletedReports.has(job.reportId || job.id)).map(job => {
    const reportId = job.reportId || job.id;
    const suppliedVersion = (job as Job & { reportVersion?: string }).reportVersion;
    // Report versions are opaque backend revisions, independent of job numbers.
    const reportVersion = typeof suppliedVersion === "string" && suppliedVersion.trim() ? suppliedVersion
      : state.reader.knownSections.find(reference => reference.reportId === reportId && reference.reportVersion?.trim())?.reportVersion;
    return { id: `report:${reportId}${reportVersion ? `:${reportVersion}` : ""}`, kind: "report", label: job.query || `报告 #${job.number}`, reportId, reportVersion, studyId: state.activeProjectId || undefined };
  });
  const readerOpen = state.reader.open || defaultReaderOpen;
  const readerDrawer = readerOpen && viewportWidth < 1280;
  useEffect(() => {
    if (!state.memoryDrawerOpen && !state.drawerOpen && !readerDrawer) return;
    const element = state.memoryDrawerOpen ? memoryDrawerRef.current : state.drawerOpen ? sidebarRef.current : readerRef.current;
    if (!element) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const targets = () => [...element.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex="0"]')]
      .filter(item => !item.closest("[hidden], [inert]") && getComputedStyle(item).display !== "none"
        && (item.checkVisibility?.({ visibilityProperty: true }) ?? true));
    (targets()[0] || element).focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault();
        if (state.memoryDrawerOpen || state.drawerOpen) dispatch({ type: "PATCH", patch: { memoryDrawerOpen: false, drawerOpen: false } });
        else closeReader();
      }
      if (event.key !== "Tab") return;
      const items = targets(), first = items[0], last = items[items.length - 1];
      if (!first) { event.preventDefault(); element.focus(); }
      else if (event.shiftKey && (document.activeElement === first || !element.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !element.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    };
    element.addEventListener("keydown", keydown);
    return () => {
      element.removeEventListener("keydown", keydown);
      const returnTarget = state.memoryDrawerOpen
        ? [memoryReturnFocusRef.current, readerDrawer ? readerRef.current : textareaRef.current]
          .find(item => item?.isConnected && !item.closest("[inert], [hidden]"))
        : previous;
      if (returnTarget?.isConnected && !cleared.current) returnTarget.focus();
    };
  }, [state.memoryDrawerOpen, state.drawerOpen, readerDrawer, dispatch]);
  if (state.authClearedNotice) return <section className="wb-agent-workspace"><p role="status">{state.authClearedNotice}</p></section>;
  const mobileTabs = <div className="wb-agent-mobile-tabs" aria-label="工作区面板">
    <button aria-pressed={!readerOpen} onClick={closeReader}>对话</button>
    <button aria-pressed={readerOpen} onClick={() => dispatch({ type: "READER", patch: { mobilePane: "reader", open: true } })}>阅读</button>
    <button className="wb-agent-drawer-toggle" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: true } })}>项目</button>
  </div>;
  const uncertain = turnUncertain() || state.activeTurn?.failure?.category === "status_unknown" || reconciling;
  const projectSettings = state.activeProjectId ? state.projectSettingsById[state.activeProjectId] ?? DEFAULT_PROJECT_SETTINGS : DEFAULT_PROJECT_SETTINGS;
  const renameSession = (id: string, title: string) => perform(async signal => { const item = await request(next => agentApi.renameSession(id, title, next), signal); const detail = current.current.sessionDetail;
    dispatch({ type: "PATCH", patch: { sessions: current.current.sessions.map(old => old.sessionId === id ? item : old), ...(detail?.sessionId === id ? { sessionDetail: { ...detail, ...item } } : {}) } }); void loadIndex(); });
  const returnToReportList = () => { setDefaultReaderOpen(true); dispatch({ type: "READER", patch: { jobId: undefined, job: undefined, error: undefined, open: true, fullscreen: false } }); props.onNavigate(pathForReader({}, true)); };
  const sessionReady = !state.activeSessionId || (state.sessionDetail?.sessionId === state.activeSessionId && state.sessionDetail.studyId === state.activeProjectId);
  return <section className={`wb-agent-workspace${state.drawerOpen ? " wb-agent-drawer-open" : ""}`} aria-label="个人 Agent 研究工作区"
    style={{ ...sidebarWidth.style, ...readerWidth.style }} data-reader-open={readerOpen} data-reader-fullscreen={state.reader.fullscreen} data-sidebar-collapsed={sidebarCollapsed && !state.drawerOpen}
    data-mobile-pane={state.reader.mobilePane} data-memory-open={state.memoryDrawerOpen}>
    <button className="wb-agent-drawer-backdrop" hidden={!state.drawerOpen} tabIndex={-1} aria-label="关闭项目抽屉" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: false } })} />
    <aside id="wb-agent-sidebar" ref={sidebarRef} className="wb-agent-sidebar" aria-label="项目与对话" role={state.drawerOpen ? "dialog" : undefined} aria-modal={state.drawerOpen || undefined} tabIndex={-1} inert={state.memoryDrawerOpen || (readerDrawer && !state.drawerOpen) || (viewportWidth < 1024 && !state.drawerOpen)}>
      <WorkbenchAgentSessionList state={state} memberRole={session.member.role} disabled={!props.available} busy={busy} collapsed={sidebarCollapsed && !state.drawerOpen} onToggleSidebar={() => setSidebarCollapsed(value => !value)}
        onSearch={searchQuery => dispatch({ type: "PATCH", patch: { searchQuery } })} onToggleProject={projectId => dispatch({ type: "TOGGLE_PROJECT", projectId })}
        onSelectProject={selectProject} onSelectSession={selectSession} onNewSession={id => void startNewSession(id)}
        onCreateProject={name => perform(async signal => {
          const project = await request(() => api.createStudy(name, "", crypto.randomUUID()), signal);
          dispatch({ type: "PATCH", patch: { projects: [...current.current.projects, project] } }); void loadIndex(); selectProject(project.id);
        }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onRenameProject={(id, name) => perform(async signal => { const project = await request(() => api.renameStudy(id, name), signal); dispatch({ type: "PATCH", patch: { projects: current.current.projects.map(item => item.id === id ? project : item) } }); void loadIndex(); }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onDeleteProject={id => perform(async signal => { await request(() => api.deleteStudy(id), signal); if (current.current.activeProjectId === id) selectProject(null); dispatch({ type: "PATCH", patch: { projects: current.current.projects.filter(item => item.id !== id), sessions: current.current.sessions.filter(item => item.studyId !== id) } }); void loadIndex(); }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onRenameSession={renameSession}
        onDeleteSession={id => perform(async signal => { await request(next => agentApi.deleteSession(id, next), signal); if (current.current.activeSessionId === id) selectProject(current.current.activeProjectId); dispatch({ type: "PATCH", patch: { sessions: current.current.sessions.filter(item => item.sessionId !== id) } }); void loadIndex(); })}
        onProjectSettings={id => { if (id !== state.activeProjectId) selectProject(id); setSourcesOpen(true); }}
        onMemory={openMemoryDrawer} onCloseDrawer={() => dispatch({ type: "PATCH", patch: { drawerOpen: false } })} />
    </aside>
    <WorkbenchWorkspaceResize width={sidebarWidth.width} onChange={sidebarWidth.change} label="调整左侧栏宽度" min={184} max={360} edge="left" unit="px" ariaControls="wb-agent-sidebar" />
    <div className="wb-agent-split" ref={splitRef} inert={state.drawerOpen || state.memoryDrawerOpen}>
      <main className="wb-agent-main" inert={readerDrawer}>{mobileTabs}
        {Object.entries(confirmedSupersedes).filter(([, sessionId]) => sessionId === state.activeSessionId).map(([callId]) =>
          <p role="alert" key={callId}>原研究草案已确认执行，已保留原任务进度卡；请勿重复确认新草案以免二次扣费。草案：{callId}</p>)}
        {params.invalid && <p role="alert">链接包含无效参数，已忽略不安全的坐标。</p>}
        {params.overview && !overviewDismissed && <><button className="wb-agent-drawer-toggle" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: true } })}>项目与对话</button>
          <WorkbenchReportOverview api={readerApi} available={props.available} revision={revision} deletedReports={props.deletedReports}
            onOpen={(_conversation, jobId) => openReport(jobId)} onClose={closeReader} onSource={(conversation, job) => props.onNavigate(researchPath(new URLSearchParams({ conversation, ...(job ? { job } : {}) }).toString()))} onArchives={props.onArchives} /></>}
        <WorkbenchAgentConversation state={state} hidden={params.overview && !overviewDismissed} memberRole={session.member.role} disabled={!props.available || uncertain || !sessionReady} busy={busy} legacyContext={legacyContext}
          knowledgeCount={[projectSettings.use_reports, projectSettings.use_notes, projectSettings.use_public_daily, projectSettings.use_global_memory].filter(Boolean).length} onAvailableSources={() => setSourcesOpen(true)} onRenameTitle={title => state.activeSessionId ? renameSession(state.activeSessionId, title) : Promise.resolve()}
          onOpenReport={openReport} readerOpen={readerOpen} onExample={text => { const deep = text.startsWith("@深度研究 "); dispatch({ type: "COMPOSER", patch: { text: deep ? text.replace(/^@深度研究\s+/, "") : text, selectedSkill: deep ? "research_query" : null } }); focusComposer(); }} onToggleReader={() => {
            if (readerOpen) closeReader();
            else if (state.reader.jobId) openReport(state.reader.jobId, state.reader.sectionId);
            else dispatch({ type: "READER", patch: { open: true, mobilePane: "reader" } });
          }}
          onToggleDrawer={() => dispatch({ type: "PATCH", patch: { drawerOpen: !state.drawerOpen } })}
          onRefresh={() => void refreshStatus()} onResend={() => void sendTurn()}
          onRefreshFailure={failure => void refreshStatus(failure.key)}
          onRetryUncertainTurn={sessionId => void retryUncertainTurn(sessionId)}
          onDismissFailure={failure => { if (failure.inspected && !reconciling && !writeLock.current && (failure.operationKind !== "turn" || !isTurnStreaming(current.current.activeTurn))) resolveFailure(failure); }}
          onRetrySupersede={failure => void retrySupersede(failure)} recoveryBusy={busy || reconciling}
          onPrepareResearch={(draft, card) => void prepareResearch(draft, card)} onConfirmResearch={(card, draft) => void confirmResearch(card, draft)} onRejectResearch={card => void rejectResearch(card)} onRefreshResearch={id => void refreshResearch(id)}
          onStartResearch={(draft, card) => void startResearch(draft, card)}
          memoryProposalProps={proposalProps} renderMemoryProposal={props.renderMemoryProposal} />
        <div hidden={params.overview && !overviewDismissed} className="wb-agent-composer-slot">{composerNotice && <p role="status" className="wb-agent-composer-notice">{composerNotice}</p>}<WorkbenchAgentComposer composer={state.composer} memberRole={session.member.role} disabled={!props.available || busy || state.sessionLoading || uncertain || !sessionReady}
          settings={projectSettings}
          streaming={isTurnStreaming(state.activeTurn)} textareaRef={textareaRef} reports={reports} sections={state.reader.knownSections}
          onChange={patch => { setComposerNotice(""); dispatch({ type: "COMPOSER", patch }); }} onSelectSkill={skill => {
            dispatch({ type: "COMPOSER", patch: { selectedSkill: skill } });
          }} onAddReference={reference => dispatch({ type: "ADD_REFERENCE", reference })} onSend={() => void sendTurn()} onCancelTurn={() => void cancelTurn()} /></div>
      </main>
      <WorkbenchWorkspaceResize width={readerWidth.width} onChange={readerWidth.change} label="调整右侧报告栏宽度" min={30} max={62} step={2} shiftStep={5} edge="right" unit="%" containerWidth={() => splitRef.current?.getBoundingClientRect().width || window.innerWidth || 1280} className="wb-agent-reader-resizer" ariaControls="wb-agent-reader" />
      <section ref={readerRef} className="wb-agent-reader" id="wb-agent-reader" role={readerDrawer ? "dialog" : undefined} aria-modal={readerDrawer || undefined} aria-label="报告阅读面板" tabIndex={-1}>{mobileTabs}<header className="wb-agent-reader-heading" hidden={!!state.reader.jobId}><h2><FileText size={17} aria-hidden="true" />项目报告</h2><div className="wb-agent-actions">
        <button className="wb-agent-icon-button" aria-label={state.reader.fullscreen ? "退出全屏" : "全屏阅读"} title={state.reader.fullscreen ? "退出全屏" : "全屏阅读"} onClick={() => dispatch({ type: "READER", patch: { fullscreen: !state.reader.fullscreen, open: true } })}>{state.reader.fullscreen ? <Minimize2 size={17} aria-hidden="true" /> : <Maximize2 size={17} aria-hidden="true" />}</button>
        <button className="wb-agent-icon-button" aria-label="关闭报告栏" title="关闭报告栏" onClick={closeReader}><X size={18} aria-hidden="true" /></button></div></header>
        {props.renderReportPanel ? props.renderReportPanel(slotProps) : state.reader.jobId ? <WorkbenchReportPanel {...slotProps} onBack={returnToReportList} /> : <WorkbenchProjectReports key={state.activeProjectId || "all"} api={readerApi} projectId={state.activeProjectId} jobs={slotProps.jobs} available={props.available} onOpen={openReport} onDeleted={props.onReportDeleted} />}
      </section>
    </div>
    <button className="wb-agent-reader-backdrop" hidden={!readerDrawer} tabIndex={-1} aria-label="关闭报告抽屉" onClick={closeReader} />
    <button ref={memoryBackdropRef} className="wb-agent-memory-backdrop" hidden={!state.memoryDrawerOpen} tabIndex={-1} aria-label="关闭记忆抽屉" onClick={memoryPanelProps.onClose} />
    <div className="wb-agent-memory-drawer" ref={memoryDrawerRef} hidden={!state.memoryDrawerOpen} tabIndex={-1}>
      {state.memoryDrawerOpen && (props.renderMemoryPanel ? props.renderMemoryPanel(memoryPanelProps) : <WorkbenchMemoryPanel {...memoryPanelProps} />)}
    </div>
    {sourcesOpen && <WorkbenchAgentDialog title="可用资料" onClose={() => setSourcesOpen(false)}><p className="wb-agent-meta">{state.activeProjectId ? `对 ${state.projects.find(project => project.id === state.activeProjectId)?.name || "当前"} 项目中的所有对话生效` : "未归入项目的对话使用默认资料范围；想调整请把对话移入项目。"}</p><WorkbenchAgentProjectSettings settings={projectSettings} memberRole={session.member.role} loading={state.settingsLoading} saving={state.settingsSaving} error={state.settingsError} disabled={!state.activeProjectId || !props.available} onChange={patch => void updateSettings(patch)} /></WorkbenchAgentDialog>}
  </section>;
}
