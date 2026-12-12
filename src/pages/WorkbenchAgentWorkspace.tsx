import WorkbenchLocalNotesLibrary from "./WorkbenchLocalNotesLibrary";
import { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import { useWorkbenchLocalFiles } from "./useWorkbenchLocalFiles";
import WorkbenchLocalFilesPanel, { fileReference } from "./WorkbenchLocalFilesPanel";
import WorkbenchLocalFileUploadPanel from "./WorkbenchLocalFileUploadPanel";
import WorkbenchLocalFileStatus from "./WorkbenchLocalFileStatus";
import { FileTransfers } from "./WorkbenchLocalFileUpload";
import WorkbenchLocalFileReader from "./WorkbenchLocalFileReader";
import WorkbenchNoteReferencePicker from "./WorkbenchNoteReferencePicker";
import { fileHasPublishedContent } from "./workbench-local-files-types";
import type { LocalFileAnchor, LocalFileContext, LocalFileRecord, LocalFileUploadTarget } from "./workbench-local-files-types";
import "./workbench-local-files.css";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { FileText, Maximize2, Minimize2, X } from "lucide-react";
import { WorkbenchError, errorMessage, validId, type Job, type Session, type Study, type WorkbenchApi } from "./workbench-api";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import WorkbenchSessionProjectDialog from "./WorkbenchSessionProjectDialog";
import { WorkbenchAgentStreamClient, type AgentTurnStreamHandle } from "./workbench-agent-stream";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { WorkbenchMemoryApi } from "./workbench-memory-api";
import {
  AgentApiError, createAgentAuthProvider, isAgentAbortError,
  type AgentMemoryItem, type AgentSession, type AgentSessionDetail, type AgentTurn, type CreateAgentTurnInput, type MemoryClientLike, type NotesClientLike,
  type ProjectKnowledgeSettings, type ResearchCard, type StructuredReferenceChip,
  type WorkbenchMemoryPanelProps, type WorkbenchMemoryProposalProps, type WorkbenchReportPanelAgentProps,
} from "./workbench-agent-contracts";
import {
  agentFailure, agentWorkspaceReducer, createInitialAgentWorkspaceState, DEFAULT_PROJECT_SETTINGS, hasComposerDraft, isTurnStreaming, normalizeResearchQuery,
  researchReportAvailability, upsertReference, validResearchQuery, type AgentWorkspaceAction, type LocalResearchDraft, type AgentTurnMemoryProposal, type AgentFailureRecord,
} from "./workbench-agent-state";
import { parseAgentResearchParams, researchPath, validSectionParam } from "./workbench-navigation";
import WorkbenchWorkspaceResize, { useAgentReaderWidth, useAgentSidebarWidth } from "./WorkbenchWorkspaceResize";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import WorkbenchReportOverview from "./WorkbenchReportOverview";
import WorkbenchAgentSessionList from "./WorkbenchAgentSessionList";
import WorkbenchAgentConversation from "./WorkbenchAgentConversation";
import WorkbenchAgentComposer, { type ReportReferenceOption } from "./WorkbenchAgentComposer";
import { reportJobTitle } from "./workbench-report-presentation";
import WorkbenchAgentExamples, { type ExampleReport } from "./WorkbenchAgentExamples";
import { useReportDeadline } from "./workbench-retention";
import WorkbenchMemoryPanel from "./WorkbenchMemoryPanel";
import { contentFailure, localizedRequestMessage, type ContentFailure } from "./WorkbenchContentState";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";
import WorkbenchAgentProjectSettings from "./WorkbenchAgentProjectSettings";
import WorkbenchProjectReports from "./WorkbenchProjectReports";
import type { AgentSelectionDraft } from "./AgentSelectionContext";
import { WorkbenchResearchArtifactsPanel } from "./WorkbenchResearchArtifactsPanel";
import { renderSafeSkillMarkdown } from "./WorkbenchSkillRunPanel";
import { useWorkbenchNatureSkills } from "./workbench-nature-skills";
import { isNatureSkill, natureSkillRequest } from "./workbench-agent-skills";

export interface WorkbenchAgentReportSlotProps {
  api: WorkbenchApi; available: boolean; job?: Job; jobId?: string; jobs: Job[]; error?: string | ContentFailure; context: string;
  deleted?: boolean; onClose: () => void; onSelect?: (jobId: string) => void; onRetry?: () => void; onCopy?: () => void;
  onSource?: () => void; sourcePending?: boolean; sourceNotice?: string; onNewQuestion?: () => void; returnLabel?: string;
  agent: WorkbenchReportPanelAgentProps;
  onFullscreen?: () => void; readerFullscreen?: boolean;
}
export interface WorkbenchAgentWorkspaceProps {
  floating?: boolean; initialSelection?: AgentSelectionDraft;
  selectionPreviewContainer?: HTMLElement | null;
  api: WorkbenchApi; session: Session; available: boolean; researchSearch: string; onNavigate: (path: string) => void;
  onArchives: () => void; deletedReports: ReadonlySet<string>; onReportDeleted: (id: string) => void;
  onClearMemory?: (listener: () => void) => () => void; notifyAuthRejected?: (error: WorkbenchError) => void;
  localFilesApi?: WorkbenchLocalFilesApi; agentApi?: WorkbenchAgentApi; streamClient?: WorkbenchAgentStreamClient; notesApi?: NotesClientLike; memoryApi?: MemoryClientLike;
  renderReportPanel?: (props: WorkbenchAgentReportSlotProps) => ReactNode;
  renderResearchMarkdown?: (markdown: string) => ReactNode;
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
  const sidebarId = props.floating ? "wb-floating-agent-sidebar" : "wb-agent-sidebar";
  const readerId = props.floating ? "wb-floating-agent-reader" : "wb-agent-reader";
  const [state, reactDispatch] = useReducer(agentWorkspaceReducer, undefined, createInitialAgentWorkspaceState);
  const current = useRef(state), propsRef = useRef(props); current.current = state; propsRef.current = props;
  const alive = useRef(true), cleared = useRef(false), generation = useRef(0), contextEpoch = useRef(0);
  const readerEpoch = useRef(0), originEpoch = useRef(0);
  const originFlight = useRef<number | null>(null);
  const appliedSelection = useRef<string | null>(null);
  const controllers = useRef(new Map<AbortController, boolean>()), activeHandle = useRef<AgentTurnStreamHandle | null>(null);
  const streamGeneration = useRef(0);
  const authLostRef = useRef<(error: AgentApiError | WorkbenchError) => void>(() => undefined);
  const authNotified = useRef(false), routeConversation = useRef<string | undefined>(undefined);
  const writeLock = useRef(false), [busy, setBusy] = useState(false), [revision, setRevision] = useState(0);
  const readVersions = useRef({ usage: 0, index: 0, detail: 0, cards: 0, cardList: 0 });
  const detailRefreshing = useRef(false);
  const projectJobsRequest = useRef<AbortController | null>(null);
  const returnedDuringRead = useRef<string | undefined>(undefined);
  const observedReportIds = useRef(new Set<string>());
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
  const [filesMode, setFilesMode] = useState<"session" | "study" | "manage" | null>(null);
  const [fileListOpened, setFileListOpened] = useState(false);
  const [fileUpload, setFileUpload] = useState<{ target: LocalFileUploadTarget; returnMode: "session" | "study" | "manage" | null; batchId: string }>();
  const [fileReader, setFileReader] = useState<{ fileId: string; context: LocalFileContext; anchor?: LocalFileAnchor; visible?: boolean; fromAnswer?: boolean }>();
  const [filesRevision, setFilesRevision] = useState(0);
  const [movingSession, setMovingSession] = useState<AgentSession | null>(null);
  const [moveNotice, setMoveNotice] = useState("");
  const [sessionScopeRevision, setSessionScopeRevision] = useState(0);
  const newMoveProject = useRef<{ sessionId: string; name: string; key: string; project?: Study } | null>(null);
  const [composerNotice, setComposerNotice] = useState("");
  const [originStatus, setOriginStatus] = useState<{ key: number; state: "loading" | "missing" | "error" } | null>(null);
  const [originTarget, setOriginTarget] = useState<{ sessionId: string; callId: string } | null>(null);
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth);
  const [defaultReaderOpen, setDefaultReaderOpen] = useState(() => !props.floating && window.innerWidth >= 1280);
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
    if (["SELECT_SESSION", "SELECT_PROJECT"].includes(action.type) && next.activeSessionId) {
      const pending = pendingTurnOpRef.current.get(next.activeSessionId);
      next = { ...next, pendingFailures: { ...(pending ? { [pending.failure.key]: pending.failure } : {}),
        ...unresolvedBySessionRef.current.get(next.activeSessionId) } };
    }
    if (next.activeSessionId) unresolvedBySessionRef.current.set(next.activeSessionId, Object.fromEntries(Object.entries(next.pendingFailures)
      .filter(([, failure]) => failure.category === "status_unknown" || failure.operationKind === "research_supersede")));
    if (next.activeTurn) next = { ...next, activeTurn: { ...next.activeTurn, memoryProposals: next.activeTurn.memoryProposals.map(item =>
      deadMemoryIdsRef.current.has(item.memoryId) ? { ...item, body: "", sourceRefs: [], state: "retracted", unavailable: true } : item) } };
    if (next.activeProjectId !== current.current.activeProjectId || next.activeSessionId !== current.current.activeSessionId
      || next.reader.jobId !== current.current.reader.jobId) { readerEpoch.current++; originEpoch.current++; }
    else if (next.reader.open !== current.current.reader.open) originEpoch.current++;
    current.current = next;
    if (alive.current) reactDispatch({ type: "PATCH", patch: next });
  }, []);
  const auth = useMemo(() => createAgentAuthProvider(api, error => authLostRef.current(error)), [api]);
  const agentApi = useMemo(() => props.agentApi ?? new WorkbenchAgentApi(auth), [props.agentApi, auth]);
  const localFilesApi = useMemo(() => props.localFilesApi ?? new WorkbenchLocalFilesApi(auth), [props.localFilesApi, auth]);
  const localFiles = useWorkbenchLocalFiles(localFilesApi, state.activeSessionId, props.available && !cleared.current);
  useEffect(() => { if (!fileUpload) localFiles.clearCompletedTransfers(); }, [fileUpload, localFiles.transfers, localFiles.clearCompletedTransfers]);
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
  const natureComposer = useRef<typeof state.composer | null>(null);
  const nature = useWorkbenchNatureSkills({ auth, projectId: state.activeProjectId, sessionId: state.activeSessionId,
    authzEpoch: `${session.member.authz_version ?? 0}:${renderedGeneration}:${renderedContext}`,
    available: props.available && !cleared.current && !props.floating,
    canWrite: session.member.role !== "viewer" && !cleared.current,
    ensureSession, request,
    onStarted: () => {
      dispatch({ type: "READER", patch: { open: true, mobilePane: "reader" } });
      if (current.current.composer === natureComposer.current) dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [], excludedFileIds: [] } });
      natureComposer.current = null;
    },
    onInvalidated: notice => {
      if (notice.reason === "authorization_expired") { authLostRef.current(new AgentApiError("登录授权已过期。", "unauthenticated", 401)); return; }
      const id = current.current.activeProjectId;
      contextChange(); natureComposer.current = null;
      pendingTurnOpRef.current.clear(); unresolvedBySessionRef.current.clear();
      clearClient(rawNotesApi); clearClient(rawMemoryApi); localFilesApi.clear();
      // Clear before selecting: selectContext would otherwise park the revoked draft again.
      dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [], excludedFileIds: [] } });
      if (id) dispatch({ type: "FORGET_DRAFTS", projectId: id });
      dispatch({ type: "SELECT_PROJECT", projectId: id });
      dispatch({ type: "READER", patch: createInitialAgentWorkspaceState().reader });
      navigateContext(id); setComposerNotice("来源或访问已撤销，已清除项目正文、运行态和草稿。");
    },
  });
  const resetNature = nature.reset;
  const showNatureReport = nature.showReport;
  const loadTurnSources = useCallback((turnId: string, signal: AbortSignal) =>
    contextRequest(next => agentApi.getTurnSources(turnId, next), signal), [contextRequest, agentApi]);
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
    resetNature(true); natureComposer.current = null;
    for (const controller of controllers.current.keys()) controller.abort(); controllers.current.clear();
    // Every cleanup runs even if an injected client's clear method throws.
    for (const clear of [() => activeHandle.current?.abort(), () => streamClient.clear(), () => agentApi.clear(),
      () => localFilesApi.clear(), () => clearClient(rawNotesApi), () => clearClient(rawMemoryApi), () => api.cancelPending()]) {
      try { clear(); } catch { /* Continue wiping the remaining private consumers. */ }
    }
    activeHandle.current = null; streamGeneration.current++; writeLock.current = false; detailRefreshing.current = false;
    pendingTurnOpRef.current.clear(); supersededCards.current.clear();
    if (alive.current) setConfirmedSupersedes({});
    unresolvedBySessionRef.current.clear(); deadMemoryIdsRef.current.clear(); memoryHydrationEpochRef.current.clear();
    routeConversation.current = undefined;
    readVersions.current = { usage: 0, index: 0, detail: 0, cards: 0, cardList: 0 }; cardReads.current.clear();
    dispatch({ type: "RESET_ALL" });
    if (alive.current) { setFilesMode(null); setFileListOpened(false); setFileUpload(undefined); setFileReader(undefined); setMovingSession(null); setMoveNotice(""); newMoveProject.current = null; setBusy(false); setReconciling(false); setOverviewDismissed(false); setFocusRequest(0); setLegacyContext(""); setOriginStatus(null); setOriginTarget(null); dispatch({ type: "PATCH", patch: { authClearedNotice: "私人工作区已清空，请重新确认登录状态。" } }); }
  }, [api, agentApi, localFilesApi, streamClient, rawNotesApi, rawMemoryApi, dispatch, resetNature]);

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
    // RESET_ALL also discards the composer reference. Replay its incoming draft
    // when React reinitializes this lifetime (including StrictMode effect replay).
    // Ordinary removal, sending and context changes must not reapply the draft.
    appliedSelection.current = null;
    dispatch({ type: "RESET_ALL" });
    const unsubscribe = props.onClearMemory?.(wipeAllMemory);
    return () => { unsubscribe?.(); alive.current = false; wipeAllMemory(); };
  }, [props.onClearMemory, wipeAllMemory, dispatch]);

  const contextChange = useCallback(() => {
    contextEpoch.current++;
    resetNature(); natureComposer.current = null; setComposerNotice("");
    setFilesMode(null); setFileListOpened(false); setFileUpload(undefined); setFileReader(undefined); setMovingSession(null); setMoveNotice(""); newMoveProject.current = null;
    dispatch({ type: "PATCH", patch: { localDraftComposer: undefined, researchComposerSources: {} } });
    detailRefreshing.current = false;
    cardReads.current.clear();
    streamGeneration.current++; activeHandle.current?.abort(); activeHandle.current = null; streamClient.clear();
    for (const [controller, contextual] of controllers.current) if (contextual) { controller.abort(); controllers.current.delete(controller); }
    writeLock.current = false; setBusy(false); setReconciling(false); setFocusRequest(0); setOriginStatus(null); setOriginTarget(null); originEpoch.current++;
  }, [streamClient, dispatch, resetNature]);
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
          if (signal.aborted) throw abortError();
        if (rows.size >= page.total) return [...rows.values()];
        if (offset >= page.total || before === rows.size) throw new WorkbenchError("项目报告列表不完整，请重新加载。", "invalid_response");
      }
      }, undefined, false).then(projects => publish({ type: "PATCH", patch: { projects, projectsLoading: false } }))
        .catch(error => { if (version === readVersions.current.index) showReadError(error, message => ({ type: "PATCH", patch: { projectsError: message, projectsLoading: false } })); }),
      request(async signal => {
        const rows = new Map<string, AgentSession>(); let offset = 0;
        for (;;) { const page = await agentApi.listSessions({ limit: 100, offset }, signal); const before = rows.size;
          page.sessions.forEach(item => rows.set(item.sessionId, item)); offset += page.sessions.length;
          if (signal.aborted) throw abortError();
          if (!page.sessions.length || rows.size === before || page.hasMore === false || (page.total !== undefined ? offset >= page.total : !page.hasMore)) return [...rows.values()]; }
      }, undefined, false).then(sessions => {
        const detail = current.current.sessionDetail, summary = sessions.find(item => item.sessionId === detail?.sessionId);
        publish({ type: "PATCH", patch: { sessions, sessionsLoading: false,
          ...(detail && summary ? { sessionDetail: { ...detail, title: summary.title } } : {}) } });
      })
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
        : { type: "SELECT_PROJECT", projectId, legacyConversationId: params.legacyConversationId });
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
    if (!state.activeSessionId || state.activeSessionId !== current.current.activeSessionId || !props.available || cleared.current) return;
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
        dispatch({ type: "READER", patch: { ...reader, projectJobs: [], projectJobsStatus: undefined } });
      }
      applySessionDetail(detail);
      dispatch({ type: "PATCH", patch: { sessionLoading: false } });
      try {
        const result = await readCards(id, controller.signal);
        if (result && current.current.activeSessionId === id) dispatch({ type: "PATCH", patch: { researchCards: result.cards.filter(card => card.sessionId === id), researchCardsLoading: false } });
      } catch (error) { showReadError(error, message => ({ type: "PATCH", patch: { researchCardsLoading: false, researchCardsError: message } })); }
    }).catch(error => showReadError(error, message => ({ type: "PATCH", patch: { sessionLoading: false, researchCardsLoading: false, sessionError: message, sessionFailure: contentFailure(error) } })));
    return () => controller.abort();
  }, [state.activeSessionId, props.available, params.projectId, sessionScopeRevision, agentApi, request, readCards, dispatch, showReadError]);
  useEffect(() => {
    if (!params.legacyConversationId || !props.available || cleared.current) return;
    const controller = new AbortController();
    void request(signal => api.conversation(params.legacyConversationId!, signal), controller.signal).then(conversation => {
      if (conversation.projectId !== current.current.activeProjectId) {
        const reader = current.current.reader;
        dispatch({ type: "SELECT_PROJECT", projectId: conversation.projectId, legacyConversationId: params.legacyConversationId });
        dispatch({ type: "READER", patch: { ...reader, projectJobs: [], projectJobsStatus: undefined } });
      }
      setLegacyContext(`历史对话：${conversation.name} · ${conversation.projectId ? "项目研究" : "独立研究"}`);
      dispatch({ type: "PATCH", patch: { sessionLoading: false } });
    }).catch(error => showReadError(error, message => ({ type: "PATCH", patch: { sessionLoading: false, sessionError: message } })));
    return () => controller.abort();
  }, [params.legacyConversationId, props.available, api, request, dispatch, showReadError]);
  useEffect(() => {
    const id = state.activeProjectId;
    // A route effect earlier in this commit may already have changed the context.
    if (!id || !props.available || cleared.current || renderedContext !== contextEpoch.current || current.current.activeProjectId !== id) return;
    const controller = new AbortController();
    const scopeCurrent = () => !controller.signal.aborted && !cleared.current
      && renderedContext === contextEpoch.current && current.current.activeProjectId === id;
    dispatch({ type: "PATCH", patch: { settingsLoading: true, settingsError: "" } });
    void request(signal => agentApi.getProjectSettings(id, signal), controller.signal).then(settings => {
      if (scopeCurrent()) dispatch({ type: "PATCH", patch: {
        projectSettingsById: { ...current.current.projectSettingsById, [id]: settings }, settingsLoading: false,
      } });
    }).catch(error => {
      if (scopeCurrent()) dispatch({ type: "PATCH", patch: { settingsLoading: false,
        settingsError: localizedRequestMessage(error, "知识配置读取中断，请刷新后重试。") } });
    });
    return () => controller.abort();
  }, [state.activeProjectId, renderedContext, props.available, agentApi, request, dispatch, revision, sessionScopeRevision]);

  const refreshProjectJobs = useCallback(() => {
    const id = state.activeProjectId;
    if (!id || !props.available || !contextCurrent() || current.current.activeProjectId !== id || projectJobsRequest.current) return;
    const controller = new AbortController();
    projectJobsRequest.current = controller;
    const scopeCurrent = () => !controller.signal.aborted && contextCurrent() && current.current.activeProjectId === id;
    dispatch({ type: "READER", patch: { projectJobsStatus: "loading" } });
    void request(async signal => {
      const rows = new Map<string, Job>(); let offset = 0;
      for (;;) { const page = await api.jobs(id, offset, signal), before = rows.size;
        page.items.forEach(job => rows.set(job.id, job)); offset += page.items.length;
        if (signal.aborted) throw abortError();
        if (rows.size >= page.total) return [...rows.values()];
        if (offset >= page.total || before === rows.size) throw new WorkbenchError("项目报告列表不完整，请重新加载。", "invalid_response");
      }
    }, controller.signal).finally(() => {
      if (projectJobsRequest.current === controller) projectJobsRequest.current = null;
    }).then(projectJobs => {
      if (scopeCurrent()) dispatch({ type: "READER", patch: { projectJobs, projectJobsStatus: "ready" } });
    }).catch(error => {
      if (scopeCurrent()) showReadError(error, () => ({ type: "READER", patch: { projectJobsStatus: "error" } }));
    });
  }, [state.activeProjectId, props.available, contextCurrent, api, request, dispatch, showReadError]);

  useEffect(() => {
    returnedDuringRead.current = undefined;
    observedReportIds.current.clear();
    refreshProjectJobs();
    return () => {
      projectJobsRequest.current?.abort();
      projectJobsRequest.current = null;
    };
  }, [refreshProjectJobs, revision, sessionScopeRevision]);

  useEffect(() => {
    // A list read started before a card completed can still return its old snapshot.
    // Compare after the read settles so the completion triggers one catch-up read.
    if (!state.reader.projectJobsStatus || state.reader.projectJobsStatus === "loading") return;
    const includesReport = (id: string) => state.reader.projectJobs.some(job =>
      job.status === "complete" && (job.id === id || job.reportId === id));
    const returnedId = returnedDuringRead.current;
    returnedDuringRead.current = undefined;
    let needsRefresh = !!returnedId && state.reader.projectJobsStatus === "ready" && !includesReport(returnedId);
    for (const card of state.researchCards) {
      if (card.projectId !== state.activeProjectId) continue;
      const id = researchReportAvailability(card).readableId;
      if (!id || observedReportIds.current.has(id)) continue;
      observedReportIds.current.add(id);
      if (!includesReport(id)) needsRefresh = true;
    }
    if (needsRefresh) refreshProjectJobs();
  }, [state.researchCards, state.activeProjectId, state.reader.projectJobsStatus, state.reader.projectJobs, refreshProjectJobs]);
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
    showNatureReport();
    const selected = current.current;
    const jobId = selected.reader.projectJobs.find(job => job.id === id || job.reportId === id)?.id || id;
    const changed = selected.reader.jobId !== jobId, tab = changed ? "original" : selected.reader.tab;
    dispatch({ type: "READER", patch: { jobId, open: true, mobilePane: "reader", tab, sectionId: sectionId || undefined,
      ...(changed ? { job: undefined, error: undefined, loading: true, knownSections: [] } : {}) } });
    propsRef.current.onNavigate(pathForReader({ jobId, tab, sectionId: sectionId ?? "" }));
  }, [dispatch, pathForReader, showNatureReport]);
  function hideReader() {
    setDefaultReaderOpen(false);
    dispatch({ type: "READER", patch: { open: false, fullscreen: false, mobilePane: "chat" } });
  }
  function closeReader() {
    hideReader();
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
  async function ensureSession(signal: AbortSignal) {
    const selected = current.current;
    if (selected.activeSessionId) {
      if (selected.sessionDetail?.sessionId !== selected.activeSessionId || selected.sessionDetail.studyId !== selected.activeProjectId)
        throw new AgentApiError("请先重新读取并确认当前项目的对话。", "context_mismatch", 400, { dispatched: false });
      return selected.activeSessionId;
    }
    const projectId = selected.activeProjectId;
    const reuseEmpty = !selected.parkedDrafts.some(draft => draft.projectId === projectId && draft.page.startsWith("session:"));
    const item = await request(next => agentApi.createSession({ studyId: projectId, title: "新对话", memoryMode: "confirm_first", reuseEmpty }, next), signal);
    dispatch({ type: "PATCH", patch: { activeSessionId: item.sessionId, sessionLoading: false, sessionError: "", sessionFailure: undefined, researchCardsLoading: false, sessions: [...current.current.sessions.filter(old => old.sessionId !== item.sessionId), item], sessionDetail: { ...item, messages: [], turns: [], turnsNextCursor: null } } });
    void loadIndex();
    const query = new URLSearchParams(); if (item.studyId) query.set("project", item.studyId); query.set("session", item.sessionId);
    const reader = current.current.reader;
    if (reader.open && reader.jobId) { query.set("job", reader.jobId); query.set("tab", reader.tab); if (reader.sectionId) query.set("section", reader.sectionId); }
    propsRef.current.onNavigate(researchPath(query.toString()));
    return item.sessionId;
  }
  async function startNewSession(projectId: string | null) {
    if (!canWrite() || writeLock.current) return;
    const selected = current.current;
    if (selected.activeProjectId === projectId && ((!selected.activeSessionId && selected.composerPage === "new") ||
      (selected.sessionDetail?.sessionId === selected.activeSessionId && !selected.sessionDetail.messages.length && !selected.activeTurn && !hasComposerDraft(selected.composer)))) {
      dispatch({ type: "PATCH", patch: { drawerOpen: false } }); focusComposer(); return;
    }
    contextChange(); dispatch({ type: "START_NEW_SESSION", projectId }); navigateContext(projectId);
    focusComposer();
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
  function applySessionDetail(detail: AgentSessionDetail, resume = true) {
    const selected = current.current;
    if (cleared.current || !propsRef.current.available || !propsRef.current.session.authenticated
      || detail.sessionId !== selected.activeSessionId || detail.studyId !== selected.activeProjectId) return;
    dispatch({ type: "SESSION_DETAIL", detail });
    const active = (detail.turns || []).find(turn => ["prepared", "running"].includes(turn.state));
    if (!active) {
      if (current.current.activeTurn?.terminalStatus) { streamGeneration.current++; activeHandle.current?.abort(); activeHandle.current = null; }
      return;
    }
    if (!resume || !canWrite() || detail.archivedAt) return;
    if (current.current.activeTurn?.turnId === active.turnId && activeHandle.current) return;
    const samePage = current.current.activeTurn?.turnId === active.turnId && !current.current.activeTurn.resumeUnavailable;
    if (!samePage) dispatch({ type: "TURN_START", turn: active });
    // Server lastEventId is a high-water mark, never a browser acknowledgement.
    connectTurn(active, samePage ? current.current.activeTurn?.lastEventId : null);
  }
  async function loadEarlierTurns() {
    const selected = current.current, detail = selected.sessionDetail, cursor = detail?.turnsNextCursor;
    if (!propsRef.current.available || cleared.current || selected.sessionLoading || selected.turnsPageLoading
      || detailRefreshing.current || writeLock.current || !detail || !cursor) return;
    const version = readVersions.current.detail, context = contextEpoch.current;
    dispatch({ type: "PATCH", patch: { turnsPageLoading: true, turnsPageError: "" } });
    try {
      const page = await request(signal => agentApi.getSession(detail.sessionId, signal, { turnsLimit: 50, turnsCursor: cursor }));
      if (version !== readVersions.current.detail || context !== contextEpoch.current) return;
      if (page.turnsNextCursor === cursor) throw new AgentApiError("无法继续加载请求状态，请刷新后重试。", "invalid_response", 200);
      dispatch({ type: "SESSION_TURNS_PAGE", detail: page, cursor });
    } catch (error) {
      if (version === readVersions.current.detail && context === contextEpoch.current) showReadError(error, message => ({ type: "PATCH", patch: { turnsPageError: message } }));
    } finally {
      if (version === readVersions.current.detail && context === contextEpoch.current) dispatch({ type: "PATCH", patch: { turnsPageLoading: false } });
    }
  }
  async function readExpandedSession(sessionId: string) {
    const previousTurns = current.current.sessionDetail?.turns || [];
    const remainingTurnIds = new Set(previousTurns.map(turn => turn.turnId));
    const maxPages = Math.min(Math.max(Math.ceil(previousTurns.length / 50) + 2, 4), 20);
    const active = (turn: AgentTurn) => ["prepared", "running"].includes(turn.state);
    // Date.parse truncates sub-millisecond precision retained in the server's ISO timestamps.
    const subMillisecond = (turn: AgentTurn) => (turn.createdAt.match(/\.(\d+)/)?.[1].slice(3) || "").replace(/0+$/, "");
    const compareTurns = (left: AgentTurn, right: AgentTurn) => {
      const time = Date.parse(left.createdAt) - Date.parse(right.createdAt);
      if (time) return time;
      const leftFraction = subMillisecond(left), rightFraction = subMillisecond(right);
      return leftFraction < rightFraction ? -1 : leftFraction > rightFraction ? 1
        : left.turnId < right.turnId ? -1 : left.turnId > right.turnId ? 1 : 0;
    };
    return request(async signal => {
      const detail = await agentApi.getSession(sessionId, signal);
      const turns = new Map((detail.turns || []).map(turn => [turn.turnId, turn]));
      for (const turnId of turns.keys()) remainingTurnIds.delete(turnId);
      // Ignore a covered active turn's pinned position; an unseen former active turn may now be terminal.
      const boundaryTurns = previousTurns.filter(turn => !active(turn) || remainingTurnIds.has(turn.turnId));
      const oldest = boundaryTurns.length && boundaryTurns.every(turn => Number.isFinite(Date.parse(turn.createdAt)))
        ? boundaryTurns.reduce((left, right) => compareTurns(left, right) < 0 ? left : right) : null;
      const passedBoundary = (page: AgentSessionDetail) => oldest && (page.turns || []).some(turn => !active(turn)
        && Number.isFinite(Date.parse(turn.createdAt)) && compareTurns(turn, oldest) < 0);
      const cursors = new Set<string>();
      let cursor = detail.turnsNextCursor, pages = 1, pastBoundary = passedBoundary(detail);
      // Cover previously visible turns using only authoritative pages, even when new turns arrive.
      while (cursor && remainingTurnIds.size && !pastBoundary && pages < maxPages) {
        if (signal.aborted) throw abortError();
        if (cursors.has(cursor)) throw new AgentApiError("无法刷新请求状态，请稍后重试。", "invalid_response", 200);
        cursors.add(cursor);
        const page = await agentApi.getSession(sessionId, signal, { turnsLimit: 50, turnsCursor: cursor });
        if (page.sessionId !== detail.sessionId || page.studyId !== detail.studyId) throw new AgentApiError("会话与项目不匹配。", "context_mismatch", 400);
        for (const turn of page.turns || []) { turns.set(turn.turnId, turn); remainingTurnIds.delete(turn.turnId); }
        cursor = page.turnsNextCursor;
        pages++; pastBoundary = passedBoundary(page);
      }
      return { ...detail, turns: [...turns.values()], turnsNextCursor: cursor ?? null };
    });
  }
  async function refreshSessionMessages(sessionId: string) {
    if (!propsRef.current.available || cleared.current || current.current.activeSessionId !== sessionId) return;
    const version = ++readVersions.current.detail;
    detailRefreshing.current = true;
    dispatch({ type: "PATCH", patch: { turnsPageLoading: false, turnsPageError: "" } });
    try {
      const detail = await readExpandedSession(sessionId);
      if (version === readVersions.current.detail && current.current.activeSessionId === sessionId) applySessionDetail(detail, false);
    } catch (error) { showReadError(error, message => ({ type: "PATCH", patch: { sessionError: message } })); }
    finally { if (version === readVersions.current.detail) detailRefreshing.current = false; }
  }
  async function refreshStatus(failureKey?: string, turnId?: string, resume = true) {
    if (!propsRef.current.available || cleared.current || writeLock.current) return;
    const selected = current.current, version = ++readVersions.current.detail, epoch = generation.current, context = contextEpoch.current;
    const failures = Object.values(selected.pendingFailures).filter(failure => !failureKey || failure.key === failureKey);
    detailRefreshing.current = true;
    dispatch({ type: "PATCH", patch: { turnsPageLoading: false, turnsPageError: "" } });
    writeLock.current = true; setReconciling(true);
    for (const failure of failures) dispatch({ type: "SET_FAILURE", failure: { ...failure, inspected: false } });
    setRevision(value => value + 1); void loadIndex();
    try {
      const usageVersion = ++readVersions.current.usage;
      const usage = await request(signal => agentApi.getUsage(signal));
      if (usageVersion === readVersions.current.usage) dispatch({ type: "PATCH", patch: { usage, usageError: "" } });
      const inspectTurnId = turnId || selected.activeTurn?.turnId;
      if (inspectTurnId) {
        try {
          const receipt = await request(signal => agentApi.getTurn(inspectTurnId, signal));
          if (receipt.turnId === inspectTurnId && receipt.sessionId === selected.activeSessionId) {
            dispatch({ type: "TURN_STATUS", turn: receipt });
            if (current.current.activeTurn?.turnId === receipt.turnId && current.current.activeTurn.terminalStatus) {
              streamGeneration.current++; activeHandle.current?.abort(); activeHandle.current = null;
            }
          }
        } catch (error) {
          if (cleared.current || context !== contextEpoch.current) throw error;
          showReadError(error, message => ({ type: "PATCH", patch: { sessionError: message } }));
        }
      }
      if (selected.activeSessionId) {
        const detail = await readExpandedSession(selected.activeSessionId);
        if (version !== readVersions.current.detail || current.current.activeTurn?.turnId !== selected.activeTurn?.turnId) return;
        const projectId = parseAgentResearchParams(propsRef.current.researchSearch).projectId;
        if ((projectId && detail.studyId !== projectId) || (selected.sessionDetail && detail.studyId !== selected.activeProjectId))
          throw new AgentApiError("会话与项目不匹配。", "context_mismatch", 400);
        if (current.current.activeProjectId !== detail.studyId) {
          contextChange(); dispatch({ type: "SELECT_SESSION", sessionId: detail.sessionId, projectId: detail.studyId });
          return;
        }
        applySessionDetail(detail, resume);
        dispatch({ type: "PATCH", patch: { sessionError: "" } });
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
                if (resume && ["prepared", "running"].includes(turn.state)) {
                  if (!activeHandle.current) { dispatch({ type: "TURN_START", turn }); connectTurn(turn); }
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
        if (version === readVersions.current.detail) detailRefreshing.current = false;
        writeLock.current = false; if (alive.current) setReconciling(false);
      }
    }
  }
  function connectTurn(turn: AgentTurn, lastEventId: string | null = null) {
    if (!canWrite() || !propsRef.current.session.authenticated || current.current.activeSessionId !== turn.sessionId
      || !["prepared", "running"].includes(turn.state)) return;
    activeHandle.current?.abort(); activeHandle.current = null;
    const epoch = generation.current, context = contextEpoch.current, stream = ++streamGeneration.current;
    dispatch({ type: "STREAM_STATE", turnId: turn.turnId, streamState: "connecting" });
    const valid = () => !cleared.current && alive.current && propsRef.current.available && generation.current === epoch && contextEpoch.current === context
      && streamGeneration.current === stream && current.current.activeSessionId === turn.sessionId && current.current.activeTurn?.turnId === turn.turnId;
    const onError = (error: AgentApiError) => {
      if (epoch === generation.current && alive.current && !cleared.current && authLoss(error)) { authLostRef.current(error); return; }
      if (!valid()) return;
      streamGeneration.current++; streamClient.clear(); activeHandle.current = null;
      dispatch({ type: "TURN_FAILURE", turnId: turn.turnId, failure: { ...agentFailure(error, { write: false }),
        category: "status_unknown", retryable: false, canResendDraft: false } });
      if (error.code === "stream_resume_unavailable") void refreshStatus(undefined, turn.turnId, false);
    };
    try {
      const handle = streamClient.streamTurn(turn.turnId, {
        eventsUrl: turn.eventsUrl, lastEventId,
        ...((turn.references?.length ? turn.references : current.current.sessionDetail?.messages.find(message => message.turnId === turn.turnId && message.role === "user")?.references ?? []).some(reference => reference.kind === "local_file") ? { initialConnectTimeoutMs: 60_000 } : {}),
        onEvent: event => {
          // Injected streams are subject to the same authentication policy as the SDK.
          if (epoch === generation.current && alive.current && !cleared.current && event.event === "error" && ["unauthenticated", "forbidden", "authz_stale"].includes(event.payload.code)) {
            authLostRef.current(new AgentApiError(event.payload.message, event.payload.code, event.payload.code === "forbidden" ? 403 : 401)); return;
          }
          if (!valid()) return;
          const before = current.current.activeTurn;
          if (before?.resumeUnavailable) return;
          dispatch({ type: "SSE_EVENT", event });
          if (!before || before.terminalStatus || event.turnId !== turn.turnId || event.seq <= before.lastSeq
            || current.current.activeTurn?.lastSeq !== event.seq) return;
          if (event.event === "memory.updated" && event.payload.operation === "retracted") {
            deadMemoryIdsRef.current.add(event.payload.memoryId);
            memoryHydrationEpochRef.current.set(event.payload.memoryId, (memoryHydrationEpochRef.current.get(event.payload.memoryId) || 0) + 1);
          }
          if (event.event === "memory.proposed" || event.event === "memory.updated") {
            const memoryId = event.event === "memory.proposed" ? event.payload.proposalId : event.payload.memoryId;
            if (deadMemoryIdsRef.current.has(memoryId)) {
              dispatch({ type: "SCRUB_MEMORY", memoryId, permanent: true }); return;
            }
          }
          if (event.event === "tool.called" && event.payload.tool === "research_query" && event.payload.status === "pending_confirmation") void refreshResearch(event.payload.callId);
          if (event.event === "memory.updated" && current.current.memoryDrawerOpen) setMemoryRefresh(value => value + 1);
          if (event.event === "turn.completed") { void refreshSessionMessages(turn.sessionId); void loadUsage(); void loadIndex(); }
        },
        onStateChange: streamState => { if (valid()) dispatch({ type: "STREAM_STATE", turnId: turn.turnId, streamState }); }, onError,
      });
      activeHandle.current = handle;
      void handle.done.catch(error => onError(error instanceof AgentApiError ? error : new AgentApiError("连接状态未知，请刷新查看当前执行。", "stream_disconnected", 0, { failureCategory: "status_unknown" })))
        .finally(() => { if (activeHandle.current === handle) activeHandle.current = null; });
    } catch (error) { onError(error instanceof AgentApiError ? error : new AgentApiError("执行流连接未能确认。", "stream_failed", 0, { failureCategory: "status_unknown" })); }
  }
  function composerInput(composer: typeof state.composer, draft = composer.text): CreateAgentTurnInput {
    const message = draft;
    const automatic = !composer.selectedSkill && !message.trimStart().startsWith("@");
    return { ...(composer.excludedFileIds?.length ? { excludedFileIds: [...composer.excludedFileIds] } : {}), message, tool: automatic ? "auto_retrieval" : isNatureSkill(composer.selectedSkill) ? undefined : composer.selectedSkill ?? undefined,
      ...(automatic ? { arguments: { query: message, automatic: true } } : {}),
      ...(composer.selectedSkill === "note_lookup" && composer.noteLookup ? { arguments: { ...composer.noteLookup } } : {}),
      ...(composer.selectedSkill === "feedback_lookup" ? { arguments: composer.feedbackLookup ? { ...composer.feedbackLookup } : { query: "", offset: 0, limit: 10 } } : {}),
      references: composer.references.map(item => ({ ...item })) };
  }
  function prepareFeedback(callId: string) {
    const selected = current.current, page = selected.activeTurn?.toolCalls.find(call => call.callId === callId)?.feedbackPage;
    if (!page?.hasMore || page.nextOffset === null || !canWrite() || isTurnStreaming(selected.activeTurn) || selected.activeTurn?.failure || selected.activeTurn?.resumeUnavailable || turnUncertain() || writeLock.current || selected.composer.text.trim() || selected.composer.references.length) return;
    dispatch({ type: "COMPOSER", patch: { text: "继续查询我的反馈", selectedSkill: "feedback_lookup", feedbackLookup: { ...page.lookup, offset: page.nextOffset } } });
    setComposerNotice("已准备下一页反馈；发送后查询，修改问题会从第一页重新查询。");
    focusComposer();
  }
  function prepareNotes(callId: string, noteId?: string) {
    const selected = current.current, page = selected.activeTurn?.toolCalls.find(call => call.callId === callId)?.notePage;
    if (!page || !canWrite() || isTurnStreaming(selected.activeTurn) || selected.activeTurn?.failure || selected.activeTurn?.resumeUnavailable || turnUncertain() || writeLock.current || selected.composer.text.trim() || selected.composer.references.length) return;
    if (noteId) {
      if (!page.notes.some(note => note.noteId === noteId)) return;
      dispatch({ type: "ADD_REFERENCE", reference: { id: `note:${noteId}`, kind: "note", label: "我的笔记", noteId } });
      setComposerNotice("已引用笔记，请输入问题后发送。");
    } else {
      if (!page.hasMore || page.nextOffset === null) return;
      dispatch({ type: "COMPOSER", patch: { text: page.lookup.query ? `继续检索我的笔记：${page.lookup.query}` : "继续检索我的笔记", selectedSkill: "note_lookup",
        noteLookup: { ...page.lookup, offset: page.nextOffset } } });
      setComposerNotice("已准备下一页；发送后沿用原关键词，编辑问题或引用会重新开始检索。");
    }
    focusComposer();
  }

  async function sendTurn(retryInput?: CreateAgentTurnInput, text?: string) {
    const selected = current.current, draft = text ?? selected.composer.text;
    if (!canWrite() || isTurnStreaming(selected.activeTurn) || hasActiveServerTurn() || turnUncertain() || selected.activeTurn?.failure?.category === "status_unknown" || (!retryInput && !draft.trim())) return;
    const natureRequest = !retryInput && !props.floating ? natureSkillRequest(draft, selected.composer.selectedSkill) : null;
    if (natureRequest) {
      natureComposer.current = selected.composer;
      await nature.prepare(natureRequest.skill, natureRequest.query, selected.composer.references, selected.composer.excludedFileIds);
      return;
    }
    if (!retryInput && selected.composer.selectedSkill === "research_query") {
      dispatch({ type: "PATCH", patch: { localDraftResearchCard: { projectId: selected.activeProjectId || "", query: draft, days: 30 }, localDraftComposer: selected.composer } }); return;
    }
    if (!retryInput && localFiles.uploading) { setComposerNotice("文件仍在传输中，请等待上传完成。"); return; }
    if (!retryInput && localFiles.files.some(file => file.state === "processing" && !file.parseVersion && !selected.composer.excludedFileIds?.includes(file.fileId))) {
      setComposerNotice("有文件正在处理，请选择“本轮略过”后发送，或等待入库。"); return;
    }
    const input: CreateAgentTurnInput = retryInput ? structuredClone(retryInput) : composerInput(selected.composer, draft);
    await perform(async signal => {
      readVersions.current.detail++;
      const sessionId = await ensureSession(signal);
      const operation = { idempotencyKey: crypto.randomUUID(), sessionId, input, baselineTurnIds: new Set(current.current.sessionDetail?.messages.map(message => message.turnId) || []), checkedTerminalTurnIds: new Set<string>(),
        requestFingerprint: JSON.stringify(input) };
      const failure: AgentFailureRecord = { ...agentFailure(new AgentApiError("发送结果尚未确认，请刷新会话状态。", "network_error", 0, { write: true })),
        key: `turn:${sessionId}`, operationKind: "turn", requestedSkill: input.tool ?? null, ...operation };
      pendingTurnOpRef.current.set(sessionId, { ...operation, failure });
      const turn = await request(next => agentApi.createTurn(sessionId, input, { idempotencyKey: operation.idempotencyKey, signal: next }), signal);
      pendingTurnOpRef.current.delete(sessionId);
      dispatch({ type: "CLEAR_FAILURE", key: `turn:${sessionId}` });
      dispatch({ type: "TURN_START", turn: { ...turn, requestedSkill: turn.requestedSkill }, userMessage: { messageId: turn.userMessageId || `${turn.turnId}:user`, turnId: turn.turnId, sessionId,
        role: "user", body: input.message, references: input.references, sourceRefs: [], createdAt: new Date().toISOString() } });
      if (!retryInput && current.current.composer === selected.composer)
        dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [], excludedFileIds: [] } });
      connectTurn(turn);
      if (["completed", "failed", "cancelled"].includes(turn.state)) await refreshSessionMessages(sessionId);
      void loadIndex();
    }, error => {
      const sessionId = current.current.activeSessionId, operation = sessionId ? pendingTurnOpRef.current.get(sessionId) : undefined;
      const failure: AgentFailureRecord = { ...agentFailure(error), key: `turn:${sessionId || "new"}`, operationKind: "turn", requestedSkill: input.tool ?? null, sessionId: sessionId || undefined, ...(operation ? {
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
      if (JSON.stringify(composerInput(composer)) === operation.requestFingerprint)
        dispatch({ type: "COMPOSER", patch: { text: "", selectedSkill: null, references: [], excludedFileIds: [] } });
      dispatch({ type: "TURN_START", turn: { ...turn, requestedSkill: turn.requestedSkill }, userMessage: current.current.sessionDetail?.messages.some(message => message.turnId === turn.turnId && message.role === "user")
        ? undefined : { messageId: turn.userMessageId || `${turn.turnId}:user`, turnId: turn.turnId, sessionId,
          role: "user", body: operation.input.message, references: operation.input.references, sourceRefs: [], createdAt: new Date().toISOString() } });
      activeHandle.current?.abort(); connectTurn(turn);
      if (["completed", "failed", "cancelled"].includes(turn.state)) await refreshSessionMessages(sessionId);
    }, error => {
      const failure: AgentFailureRecord = { ...agentFailure(error), key: `turn:${sessionId}`, operationKind: "turn", requestedSkill: operation.input.tool ?? null, sessionId, idempotencyKey: operation.idempotencyKey };
      if (error instanceof AgentApiError && [400, 403, 404, 410, 413, 422, 429].includes(error.status)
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
  function hasActiveServerTurn() { return current.current.sessionDetail?.turns?.some(turn => ["prepared", "running"].includes(turn.state)) === true; }
  async function retryTerminalTurn(turnId: string) {
    const selected = current.current, turn = selected.sessionDetail?.turns?.find(item => item.turnId === turnId);
    if (!turn || turn.sessionId !== selected.activeSessionId || !["failed", "cancelled"].includes(turn.state)
      || !turn.retryable || turn.settlementState !== "settled" || turn.referencesUnavailable || !turn.retryInput || selected.sessionDetail?.archivedAt) return;
    await sendTurn(turn.retryInput);
  }
  function editTerminalTurn(turnId: string) {
    const selected = current.current, turn = selected.sessionDetail?.turns?.find(item => item.turnId === turnId);
    if (!canWrite() || writeLock.current || turnUncertain() || isTurnStreaming(selected.activeTurn) || !turn
      || !["failed", "cancelled"].includes(turn.state) || turn.settlementState !== "settled") return;
    const message = selected.sessionDetail?.messages.find(item => item.messageId === turn.userMessageId && item.role === "user" && !item.sourceRedacted);
    const restored = { text: turn.retryInput?.message || message?.body || "", selectedSkill: turn.requestedSkill ?? turn.retryInput?.tool ?? null,
      references: turn.referencesUnavailable ? [] : turn.references.map(item => ({ ...item })), excludedFileIds: [...(turn.retryInput?.excludedFileIds || turn.excludedFileIds || [])] };
    const draft = selected.composer;
    const replacesDraft = (draft.text !== "" && draft.text !== restored.text)
      || (draft.selectedSkill !== null && draft.selectedSkill !== restored.selectedSkill)
      || draft.references.some(ref => !restored.references.some(item => item.id === ref.id && item.reportVersion === ref.reportVersion));
    if (replacesDraft && !window.confirm("用原请求替换当前草稿？取消可保留已写的文字、技能和引用。")) return;
    dispatch({ type: "COMPOSER", patch: restored });
    setComposerNotice(turn.referencesUnavailable ? "部分引用已不可用，请重新选择资料后发送。" : "已填入原问题，请核对后发送。");
    focusComposer();
  }
  function researchLocked(callId?: string) {
    return turnUncertain() || Object.values(current.current.pendingFailures).some(failure => !!callId && failure.callId === callId
      && (failure.category === "status_unknown" || failure.operationKind === "research_supersede"));
  }
  function researchFailure(error: unknown, operationKind: AgentFailureRecord["operationKind"], callId?: string) {
    dispatch({ type: "SET_FAILURE", failure: { ...agentFailure(error), key: `${operationKind}:${callId}`, canResendDraft: false,
      operationKind, requestedSkill: "research_query", callId, sessionId: current.current.activeSessionId || undefined } });
  }
  async function cancelTurn(turnId?: string) {
    const turn = turnId ? current.current.sessionDetail?.turns?.find(item => item.turnId === turnId) : current.current.activeTurn;
    if (!turn || ("state" in turn ? !["prepared", "running"].includes(turn.state) : turn.terminalStatus)) return;
    await perform(async signal => {
      const receipt = await request(next => activeHandle.current && current.current.activeTurn?.turnId === turn.turnId ? activeHandle.current.cancelTurn() : agentApi.cancelTurn(turn.turnId, next), signal);
      if (current.current.activeTurn?.turnId === turn.turnId) { streamGeneration.current++; activeHandle.current?.abort(); activeHandle.current = null; }
      if (receipt && receipt.turnId === turn.turnId && receipt.sessionId === current.current.activeSessionId) dispatch({ type: "TURN_STATUS", turn: receipt });
      await refreshSessionMessages(turn.sessionId);
    }, error => dispatch({ type: "TURN_FAILURE", turnId: turn.turnId, failure: agentFailure(error) }));
  }
  async function prepareResearch(draft: LocalResearchDraft, previous?: ResearchCard) {
    if (researchLocked(previous?.callId) || !validResearchQuery(draft.query) || !current.current.projects.some(project => project.id === draft.projectId)) return;
    const callId = crypto.randomUUID();
    const source = previous ? current.current.researchComposerSources[previous.callId]?.snapshot : current.current.localDraftComposer;
    let created: ResearchCard | undefined;
    await perform(async signal => {
      readVersions.current.cards++;
      const sessionId = await ensureSession(signal);
      const card = await request(next => agentApi.createResearchDraft(sessionId, { ...draft, query: normalizeResearchQuery(draft.query), callId }, next), signal);
      readVersions.current.cards++;
      if (source && card.callId === callId && card.sessionId === sessionId) dispatch({ type: "BIND_RESEARCH_COMPOSER", callId: card.callId, sessionId, snapshot: source });
      dispatch({ type: "PATCH", patch: { localDraftResearchCard: null, localDraftComposer: undefined, researchCardsLoading: false } });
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
    dispatch({ type: "RELEASE_RESEARCH_COMPOSER_SOURCE", callId });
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
    if (!selected.activeSessionId || card.sessionId !== selected.activeSessionId || selected.sessionDetail?.sessionId !== selected.activeSessionId || selected.sessionDetail.studyId !== selected.activeProjectId) return;
    if (researchLocked(card.callId) || !live || live.status !== "pending_confirmation" || !live.confirmationHash || live.confirmationHash !== card.confirmationHash
      || live.draftVersion !== card.draftVersion || draft.projectId !== card.projectId || normalizeResearchQuery(draft.query) !== card.query || draft.days !== card.days
      || card.confirmationExpiresAt * (card.confirmationExpiresAt < 1e12 ? 1000 : 1) <= Date.now()
      || card.quota.remainingDaily <= 0 || card.quota.remainingActive <= 0) return;
    await perform(async signal => {
      readVersions.current.cards++;
      const receipt = await request(next => agentApi.confirmResearchToolCall(card.callId, { ...draft, confirmationHash: card.confirmationHash, argumentsDigest: card.argumentsDigest }, next), signal);
      readVersions.current.cards++;
      if (receipt.callId === card.callId && receipt.sessionId === card.sessionId && receipt.status === "confirmed") {
        dispatch({ type: "CLEAR_SUBMITTED_COMPOSER", callId: receipt.callId, sessionId: receipt.sessionId });
      }
      dispatch({ type: "UPSERT_RESEARCH_CARD", card: receipt }); dispatch({ type: "PATCH", patch: { researchCardsLoading: false } }); void loadUsage();
    }, error => researchFailure(error, "research_confirm", card.callId));
  }
  async function rejectResearch(card?: ResearchCard) {
    if (!card) { dispatch({ type: "PATCH", patch: { localDraftResearchCard: null, localDraftComposer: undefined } }); return; }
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
  const originKey = originEpoch.current;
  const originState = originStatus?.key === originKey ? originStatus.state : undefined;
  const originJob = state.reader.job;
  const canOpenOrigin = !!originJob && originJob.status === "complete" && (!originJob.deleteState || originJob.deleteState === "none")
    && !originJob.reportArchived && !originJob.reportExpired
    && !props.deletedReports.has(originJob.reportId || originJob.id) && !state.reader.error;
  async function openReportOrigin() {
    if (!canOpenOrigin || !originJob || !propsRef.current.available || writeLock.current || turnUncertain() || !reportContextCurrent() || originState === "loading") return;
    const key = originEpoch.current;
    if (originFlight.current === key) return;
    originFlight.current = key;
    const stillReading = () => reportContextCurrent() && key === originEpoch.current && current.current.reader.open && propsRef.current.available
      && !writeLock.current && !turnUncertain() && !propsRef.current.deletedReports.has(originJob.reportId || originJob.id);
    setOriginStatus({ key, state: "loading" });
    try {
      const source = await request(signal => agentApi.getReportOrigin(originJob.studyId, originJob.id, signal));
      if (!stillReading()) return;
      if (!source) { setOriginStatus({ key, state: "missing" }); return; }
      // Verify the session through the existing owner-authorized session endpoint.
      const target = await request(signal => agentApi.getSession(source.sessionId, signal));
      if (!stillReading()) return;
      if (target.studyId !== source.projectId || target.sessionId !== source.sessionId) {
        setOriginStatus({ key, state: "missing" }); return;
      }
      setOriginStatus(null);
      setDefaultReaderOpen(false);
      routeConversation.current = undefined;
      const selected = current.current;
      if (selected.activeSessionId !== source.sessionId || selected.activeProjectId !== source.projectId) {
        selectSession(target);
        dispatch({ type: "READER", patch: { open: false, fullscreen: false, mobilePane: "chat" } });
      }
      else {
        dispatch({ type: "READER", patch: { open: false, fullscreen: false, mobilePane: "chat" } });
        navigateContext(source.projectId, source.sessionId);
      }
      setOriginTarget({ sessionId: source.sessionId, callId: source.callId });
    } catch (error) {
      if (stillReading() && !isAgentAbortError(error)) setOriginStatus({ key, state: error instanceof AgentApiError && error.status === 404 ? "missing" : "error" });
    } finally {
      if (originFlight.current === key) originFlight.current = null;
      setOriginStatus(old => old?.key === key && old.state === "loading" ? null : old);
    }
  }
  function newQuestionFromReport() {
    if (!canOpenOrigin || !originJob || !canWrite() || writeLock.current || turnUncertain() || !reportContextCurrent()) return;
    setDefaultReaderOpen(false);
    const selected = current.current;
    if (selected.activeProjectId !== originJob.studyId || selected.activeSessionId || routeConversation.current) {
      routeConversation.current = undefined;
      selectProject(originJob.studyId);
    } else if (params.overview) navigateContext(originJob.studyId);
    else closeReader();
    hideReader();
    focusComposer();
  }
  useEffect(() => {
    if (!originTarget || originTarget.sessionId !== state.activeSessionId || state.researchCardsLoading) return;
    if (!state.researchCards.some(card => card.callId === originTarget.callId)) return;
    const history = splitRef.current?.querySelector<HTMLElement>(".wb-message-history");
    const target = Array.from(history?.querySelectorAll<HTMLElement>("[data-call-id]") ?? [])
      .find(element => element.dataset.callId === originTarget.callId);
    if (target && history && !history.hidden) {
      const viewport = history.getBoundingClientRect(), item = target.getBoundingClientRect();
      if (item.bottom > viewport.bottom || item.height > viewport.height) history.scrollTop += item.bottom - viewport.bottom;
      else if (item.top < viewport.top) history.scrollTop += item.top - viewport.top;
      target.focus({ preventScroll: true }); setOriginTarget(null);
    }
  }, [originTarget, state.activeSessionId, state.researchCards, state.researchCardsLoading, params.overview, overviewDismissed]);
  function prefillFromReport(referenceProject: string | undefined, projectId: string | undefined, apply: (target: string | null) => void) {
    if (!parseAgentResearchParams(propsRef.current.researchSearch).overview) { apply(current.current.activeProjectId); focusComposer(); return; }
    if (writeLock.current) return;
    const selected = current.current, reader = selected.reader;
    const target = [referenceProject, projectId, reader.job?.studyId].find(id => id && selected.projects.some(project => project.id === id)) || null;
    if (target !== selected.activeProjectId) {
      contextChange(); dispatch({ type: "SELECT_PROJECT", projectId: target });
      dispatch({ type: "READER", patch: { ...reader, projectJobs: [], projectJobsStatus: undefined } });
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
        dispatch({ type: "PATCH", patch: { localDraftResearchCard: { projectId: projectId || "", query: payload.queryDraft, days: payload.days ?? 30 }, localDraftComposer: undefined } });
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
    returnLabel: "收起报告", onSource: canOpenOrigin ? () => void openReportOrigin() : undefined,
    sourcePending: originState === "loading" || busy || turnUncertain(),
    sourceNotice: originState === "missing" ? "未找到可打开的生成对话。" : originState === "error" ? "来源对话查询失败，请重试。" : undefined,
    onNewQuestion: originState === "missing" && canWrite() ? newQuestionFromReport : undefined,
    onSelect: id => { if (reportContextCurrent()) openReport(id); }, onRetry: () => { if (reportContextCurrent()) setRevision(value => value + 1); },
    onCopy: () => { if (reportContextCurrent()) void navigator.clipboard?.writeText(`${window.location.origin}${window.location.pathname}#${pathForReader({})}`).catch(() => undefined); }, agent: reportAgent,
  };
  const now = Date.now();
  const onlineJobs = slotProps.jobs.filter(job => job.studyId === state.activeProjectId && job.status === "complete"
    && !job.reportArchived && !job.reportExpired && job.deleteState !== "complete" && job.deleteState !== "pending" && job.report?.json
    && (!job.userReadableUntil || Date.parse(job.userReadableUntil) > now));
  const nextDeadline = onlineJobs.map(job => job.userReadableUntil).filter((date): date is string => !!date)
    .sort((a, b) => Date.parse(a) - Date.parse(b))[0];
  useReportDeadline(nextDeadline, !!nextDeadline);
  const exampleReports: (ExampleReport & ReportReferenceOption)[] = onlineJobs.map(job => {
    const reportId = job.reportId || job.id;
    // Report versions are opaque backend revisions, independent of job numbers.
    const reportVersion = job.reportVersion || state.reader.knownSections.find(ref => ref.reportId === reportId && ref.reportVersion?.trim())?.reportVersion;
    return { number: job.number, title: reportJobTitle(job), finished: job.completedAt || job.createdAt,
      reference: { id: `report:${reportId}${reportVersion ? `:${reportVersion}` : ""}`, kind: "report", label: job.query || `报告 #${job.number}`, reportId, reportVersion, studyId: job.studyId } };
  });
  const reports: ReportReferenceOption[] = exampleReports.slice();
  exampleReports.sort((a, b) => Date.parse(b.finished) - Date.parse(a.finished) || b.number - a.number);
  useEffect(() => {
    const draft = props.initialSelection;
    if (!draft || appliedSelection.current === draft.id || !props.available || cleared.current || session.member.role === "viewer") return;
    if (draft.reference.studyId && draft.reference.studyId !== state.activeProjectId) return;
    appliedSelection.current = draft.id;
    dispatch({ type: "ADD_REFERENCE", reference: { ...draft.reference } });
    setComposerNotice("已放入选文，请输入问题后发送。");
    focusComposer();
  }, [props.initialSelection, props.available, session.member.role, state.activeProjectId, dispatch]);
  const readerOpen = !props.floating && (state.reader.open || defaultReaderOpen);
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
  async function openFiles(mode: "session" | "study" | "manage") {
    if (!propsRef.current.available || cleared.current) return;
    setFileListOpened(true);
    if (mode === "session" && !current.current.activeSessionId) {
      if (!canWrite()) return;
      await perform(async signal => { await ensureSession(signal); setFilesMode(mode); setFileReader(undefined); });
    } else { setFilesMode(mode); setFileReader(undefined); }
  }
  function uploadScope(returnMode: "session" | "study" | "manage" | null): "session" | "study" {
    const active = current.current;
    return returnMode === "study" || returnMode === "manage" && active.activeProjectId && !active.activeSessionId ? "study" : "session";
  }
  function uploadTargetReady(scope: "session" | "study") {
    if (!canWrite() || writeLock.current) return false;
    const active = current.current;
    const projectReady = !active.activeProjectId || !active.projectsLoading && !active.projectsError && active.projects.some(project => project.id === active.activeProjectId);
    if (scope === "study") return !!active.activeProjectId && projectReady;
    if (!active.activeSessionId) return !active.sessionLoading && projectReady;
    return !active.sessionLoading && active.sessionDetail?.sessionId === active.activeSessionId && active.sessionDetail.studyId === active.activeProjectId;
  }
  async function openFileUpload(returnMode: "session" | "study" | "manage" | null, scope?: "session" | "study") {
    const targetScope = scope ?? uploadScope(returnMode);
    if (!uploadTargetReady(targetScope)) return;
    const active = current.current;
    const show = (target: LocalFileUploadTarget) => {
      localFiles.clearCompletedTransfers();
      setFilesMode(returnMode); setFileReader(undefined);
      setFileUpload({ target, returnMode, batchId: crypto.randomUUID() });
    };
    if (targetScope === "study") { if (active.activeProjectId) show({ studyId: active.activeProjectId }); }
    else await perform(async signal => { const id = await ensureSession(signal); show({ sessionId: id }); });
  }
  function returnFromUpload() {
    setFilesMode(fileUpload?.returnMode ?? null); setFileUpload(undefined); localFiles.clearCompletedTransfers();
  }
  function selectLocalFileReference(reference: StructuredReferenceChip) {
    dispatch({ type: "COMPOSER", patch: { excludedFileIds: current.current.composer.excludedFileIds?.filter(id => id !== reference.fileId) } });
    dispatch({ type: "ADD_REFERENCE", reference });
    setFilesMode(null); focusComposer();
  }
  async function referenceUploadedFile(file: LocalFileRecord, signal: AbortSignal) {
    const active = current.current, sessionId = active.activeSessionId;
    if (!sessionId || !uploadTargetReady("session") || !contextCurrent() || signal.aborted) return;
    // Recheck the actual conversation scope; upload ownership alone does not grant use here.
    const latest = await localFilesApi.detail(file.fileId, { sessionId }, signal);
    if (!contextCurrent() || signal.aborted || !uploadTargetReady("session") || current.current.activeSessionId !== sessionId) return;
    if (latest.fileId !== file.fileId || latest.state !== "ready" || !latest.parseVersion)
      throw new AgentApiError("文件尚未入库或已不可用，请核对当前状态。", "file_not_ready", 409);
    setFileUpload(undefined); localFiles.clearCompletedTransfers();
    selectLocalFileReference(fileReference(latest));
  }
  const openLocalFile = useCallback((anchor: LocalFileAnchor) => {
    const id = current.current.activeSessionId;
    if (!id || cleared.current) return;
    setFileUpload(undefined); setFilesMode("session"); setFileReader({ fileId: anchor.fileId, anchor, context: { sessionId: id }, fromAnswer: true });
  }, []);
  function uploadsChanged() { localFiles.refresh(); setFilesRevision(value => value + 1); }
  function filesChanged() {
    uploadsChanged();
    if (current.current.activeSessionId) void refreshSessionMessages(current.current.activeSessionId);
  }
  async function uploadFiles(files: File[]) {
    if (!canWrite() || !fileUpload) return;
    await localFiles.upload(files, fileUpload.target, fileUpload.batchId);
    uploadsChanged();
  }
  function openManagedFile(file: LocalFileRecord, context: LocalFileContext) {
    if (context.manage) {
      const active = current.current, id = active.activeSessionId;
      const currentAllowed = id && file.bindings.some(binding => binding.scope === "global" || binding.sessionId === id || binding.studyId && binding.studyId === active.activeProjectId);
      const other = file.bindings.find(binding => binding.sessionId && active.sessions.some(item => item.sessionId === binding.sessionId));
      const sessionId = currentAllowed ? id : other?.sessionId;
      if (sessionId) { setFileReader({ fileId: file.fileId, context: { sessionId } }); return; }
    }
    if (context.studyId) {
      const active = current.current;
      if (active.sessionDetail?.sessionId === active.activeSessionId && active.sessionDetail?.studyId === context.studyId && active.activeSessionId) setFileReader({ fileId: file.fileId, context: { sessionId: active.activeSessionId } });
      else void perform(async signal => { const id = await ensureSession(signal); setFileReader({ fileId: file.fileId, context: { sessionId: id } }); });
    } else setFileReader({ fileId: file.fileId, context });
  }
  const readingFile = !!fileReader && fileReader.visible !== false;
  if (state.authClearedNotice) return <section className="wb-agent-workspace"><p role="status">{state.authClearedNotice}</p></section>;
  const mobileTabs = <div className="wb-agent-mobile-tabs" aria-label="工作区面板">
    <button aria-pressed={!readerOpen} onClick={closeReader}>对话</button>
    <button aria-pressed={readerOpen} onClick={() => dispatch({ type: "READER", patch: { mobilePane: "reader", open: true } })}>阅读</button>
    <button className="wb-agent-drawer-toggle" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: true } })}>项目</button>
  </div>;
  const uncertain = turnUncertain() || state.activeTurn?.failure?.category === "status_unknown" || reconciling;
  const projectSettings = state.activeProjectId ? state.projectSettingsById[state.activeProjectId] ?? DEFAULT_PROJECT_SETTINGS : DEFAULT_PROJECT_SETTINGS;
  const exampleProject = state.projects.find(project => project.id === state.activeProjectId);
  const renameSession = (id: string, title: string) => perform(async signal => { const item = await request(next => agentApi.renameSession(id, title, next), signal); const detail = current.current.sessionDetail;
    dispatch({ type: "PATCH", patch: { sessions: current.current.sessions.map(old => old.sessionId === id ? item : old), ...(detail?.sessionId === id ? { sessionDetail: { ...detail, ...item } } : {}) } }); void loadIndex(); });
  async function moveSession(target: AgentSession, projectId: string | null, newProjectName?: string) {
    if (!canWrite() || writeLock.current || turnUncertain()) throw new Error("请等待当前操作完成后再移动对话。");
    const epoch = generation.current, context = contextEpoch.current;
    writeLock.current = true; setBusy(true);
    try {
      let project = current.current.projects.find(item => item.id === projectId);
      if (projectId !== null && !project && !newProjectName) throw new Error("请选择一个可用项目。");
      if (newProjectName) {
        if (newMoveProject.current?.sessionId !== target.sessionId || newMoveProject.current.name !== newProjectName)
          newMoveProject.current = { sessionId: target.sessionId, name: newProjectName, key: crypto.randomUUID() };
        const attempt = newMoveProject.current;
        project = attempt.project ?? await request(() => api.createStudy(newProjectName, "", attempt.key));
        if (cleared.current || epoch !== generation.current || context !== contextEpoch.current) return;
        attempt.project = project;
        dispatch({ type: "PATCH", patch: { projects: [...current.current.projects.filter(item => item.id !== project!.id), project] } });
      }
      const destination = project?.id ?? null;
      if (destination === target.studyId) return;
      const item = await request(signal => agentApi.moveSession(target.sessionId, destination, signal, target.studyId));
      if (cleared.current || epoch !== generation.current || context !== contextEpoch.current) return;
      readVersions.current.index++;
      dispatch({ type: "PATCH", patch: { sessions: current.current.sessions.map(old => old.sessionId === item.sessionId ? item : old),
        collapsedProjectIds: new Set([...current.current.collapsedProjectIds].filter(id => id !== destination)) } });
      const active = current.current.activeSessionId === item.sessionId;
      if (active) contextChange();
      dispatch({ type: "MOVE_SESSION_DRAFT", sessionId: item.sessionId, projectId: destination });
      if (active) {
        navigateContext(destination, item.sessionId);
        // Normally the new URL reloads the session. If it already names the
        // destination, trigger the same read without waiting for navigation.
        if (destination === (params.projectId ?? null)) setSessionScopeRevision(value => value + 1);
      }
      setMoveNotice(project ? `已移入项目「${project.name}」` : "对话已移出项目。"); setSourcesOpen(false);
      void loadIndex();
    } catch (error) {
      if (error instanceof AgentApiError && error.status === 409) {
        void loadIndex();
        throw new Error("对话正在处理回答或已归档，或项目归属已变更。请核对当前状态后重试。");
      }
      throw new Error(localizedRequestMessage(error, "移动失败，请重试；也可刷新侧栏确认当前归属。"));
    } finally {
      if (!cleared.current && epoch === generation.current && context === contextEpoch.current) { writeLock.current = false; if (alive.current) setBusy(false); }
    }
  }
  const returnToReportList = () => {
    setDefaultReaderOpen(true);
    const { job } = current.current.reader;
    if (projectJobsRequest.current && job?.status === "complete" && job.studyId === current.current.activeProjectId) {
      returnedDuringRead.current = job.id;
    }
    refreshProjectJobs();
    dispatch({ type: "READER", patch: { jobId: undefined, job: undefined, error: undefined, open: true, fullscreen: false } });
    props.onNavigate(pathForReader({}, true));
  };
  const selectionPreview = props.initialSelection && state.composer.references.some(item => item.id === props.initialSelection?.reference.id)
    ? <details key={props.initialSelection.id} className="wb-agent-selection-preview" open><summary>待提问的选文</summary><blockquote>{props.initialSelection.quote}</blockquote><p className="wb-agent-meta">发送时由服务端核验固定版本。</p></details> : null;
  const selectionPreviewSlot = props.selectionPreviewContainer === undefined ? selectionPreview
    : props.selectionPreviewContainer && createPortal(selectionPreview, props.selectionPreviewContainer);
  const sessionReady = !state.activeSessionId || (state.sessionDetail?.sessionId === state.activeSessionId && state.sessionDetail.studyId === state.activeProjectId);
  return <section className={`wb-agent-workspace${state.drawerOpen ? " wb-agent-drawer-open" : ""}`} aria-label="个人 Agent 研究工作区"
    style={{ ...sidebarWidth.style, ...readerWidth.style }} data-reader-open={readerOpen} data-reader-fullscreen={state.reader.fullscreen} data-sidebar-collapsed={sidebarCollapsed && !state.drawerOpen}
    data-mobile-pane={state.reader.mobilePane} data-memory-open={state.memoryDrawerOpen}>
    <button className="wb-agent-drawer-backdrop" hidden={!state.drawerOpen} tabIndex={-1} aria-label="关闭项目抽屉" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: false } })} />
    <aside id={sidebarId} ref={sidebarRef} className="wb-agent-sidebar" aria-label="项目与对话" role={state.drawerOpen ? "dialog" : undefined} aria-modal={state.drawerOpen || undefined} tabIndex={-1} inert={state.memoryDrawerOpen || (readerDrawer && !state.drawerOpen) || (viewportWidth < 1024 && !state.drawerOpen)}>
      <WorkbenchAgentSessionList state={state} evidenceCounts={nature.evidenceCounts} memberRole={session.member.role} disabled={!props.available} busy={busy} collapsed={sidebarCollapsed && !state.drawerOpen} onToggleSidebar={() => setSidebarCollapsed(value => !value)}
        onSearch={searchQuery => dispatch({ type: "PATCH", patch: { searchQuery } })} onToggleProject={projectId => dispatch({ type: "TOGGLE_PROJECT", projectId })}
        onSelectProject={selectProject} onSelectSession={selectSession} onNewSession={id => void startNewSession(id)}
        onCreateProject={name => perform(async signal => {
          const project = await request(() => api.createStudy(name, "", crypto.randomUUID()), signal);
          dispatch({ type: "PATCH", patch: { projects: [...current.current.projects, project] } }); void loadIndex(); selectProject(project.id);
        }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onRenameProject={(id, name) => perform(async signal => { const project = await request(() => api.renameStudy(id, name), signal); dispatch({ type: "PATCH", patch: { projects: current.current.projects.map(item => item.id === id ? project : item) } }); void loadIndex(); }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onDeleteProject={id => perform(async signal => {
          await request(() => api.deleteStudy(id), signal);
          nature.forgetProject(id);
          if (current.current.activeProjectId === id) selectProject(null);
          dispatch({ type: "FORGET_DRAFTS", projectId: id });
          dispatch({ type: "PATCH", patch: { projects: current.current.projects.filter(item => item.id !== id), sessions: current.current.sessions.filter(item => item.studyId !== id) } });
          void loadIndex();
        }, error => dispatch({ type: "PATCH", patch: { projectsError: errorMessage(error) } }))}
        onRenameSession={renameSession}
        onMoveSession={item => { setSourcesOpen(false); setMovingSession(item); }}
        onDropSession={(item, projectId) => {
          const context = contextEpoch.current;
          void moveSession(item, projectId).catch(error => {
            if (!cleared.current && context === contextEpoch.current) setMoveNotice(errorMessage(error));
          });
        }}
        onDeleteSession={id => perform(async signal => {
          await request(next => agentApi.deleteSession(id, next), signal);
          if (current.current.activeSessionId === id) selectProject(current.current.activeProjectId);
          dispatch({ type: "FORGET_DRAFTS", sessionId: id });
          dispatch({ type: "PATCH", patch: { sessions: current.current.sessions.filter(item => item.sessionId !== id) } });
          void loadIndex();
        })}
        onProjectSettings={id => { if (id !== state.activeProjectId) selectProject(id); setSourcesOpen(true); }}
        onMemory={openMemoryDrawer} onCloseDrawer={() => dispatch({ type: "PATCH", patch: { drawerOpen: false } })} />
    </aside>
    <WorkbenchWorkspaceResize width={sidebarWidth.width} onChange={sidebarWidth.change} label="调整左侧栏宽度" min={184} max={360} edge="left" unit="px" ariaControls={sidebarId} />
    <div className="wb-agent-split" ref={splitRef} inert={state.drawerOpen || state.memoryDrawerOpen}>
      <main className="wb-agent-main" inert={readerDrawer}>{mobileTabs}
        {moveNotice && <p className="wb-agent-meta" role="status">{moveNotice}</p>}
        {Object.entries(confirmedSupersedes).filter(([, sessionId]) => sessionId === state.activeSessionId).map(([callId]) =>
          <p role="alert" key={callId}>原研究草案已确认执行，已保留原任务进度卡；请勿重复确认新草案以免二次扣费。草案：{callId}</p>)}
        {params.invalid && <p role="alert">链接包含无效参数，已忽略不安全的坐标。</p>}
        {params.overview && !overviewDismissed && <><button className="wb-agent-drawer-toggle" onClick={() => dispatch({ type: "PATCH", patch: { drawerOpen: true } })}>项目与对话</button>
          <WorkbenchReportOverview api={readerApi} available={props.available} revision={revision} deletedReports={props.deletedReports}
            onOpen={(_conversation, jobId) => openReport(jobId)} onClose={closeReader} onSource={(conversation, job) => props.onNavigate(researchPath(new URLSearchParams({ conversation, ...(job ? { job } : {}) }).toString()))} onArchives={props.onArchives} /></>}
        <WorkbenchAgentConversation state={state} hidden={params.overview && !overviewDismissed} memberRole={session.member.role} disabled={!props.available || uncertain || !sessionReady} busy={busy} legacyContext={legacyContext}
          hideReaderToggle={props.floating} sidebarId={sidebarId} readerId={readerId}
          onOpenLocalFile={openLocalFile} onLocalFiles={() => void openFiles("session")} onProjectFiles={() => void openFiles("study")} onManageFiles={() => void openFiles("manage")}
          knowledgeCount={[projectSettings.use_reports, projectSettings.use_notes, projectSettings.use_public_daily, projectSettings.use_global_memory].filter(Boolean).length} onAvailableSources={() => setSourcesOpen(true)} onRenameTitle={title => state.activeSessionId ? renameSession(state.activeSessionId, title) : Promise.resolve()}
          examples={props.floating ? null : <WorkbenchAgentExamples key={`${state.activeProjectId}/${state.activeSessionId}`}
            projectName={state.activeProjectId ? state.projects.find(project => project.id === state.activeProjectId)?.name || state.activeProjectId : undefined}
            reports={exampleReports} draft={state.composer} disabled={!props.available || uncertain || !sessionReady || busy || session.member.role === "viewer"}
            status={state.projectsError || state.settingsError || state.reader.projectJobsStatus === "error" ? "error"
              : !exampleProject || state.settingsLoading || state.settingsSaving || !state.projectSettingsById[state.activeProjectId || ""] || state.reader.projectJobsStatus !== "ready" ? "loading"
              : projectSettings.use_reports ? "ready" : "excluded"}
            onProjects={() => {
              setSidebarCollapsed(false);
              dispatch({ type: "PATCH", patch: { drawerOpen: viewportWidth < 1024, searchQuery: "" } });
              requestAnimationFrame(() => {
                const sidebar = sidebarRef.current;
                (sidebar?.querySelector<HTMLElement>(".wb-agent-project-link") || sidebar?.querySelector<HTMLElement>('[aria-label="新建项目"]'))?.focus();
              });
            }}
            onSources={() => setSourcesOpen(true)} onRetry={() => setRevision(value => value + 1)}
            onDraft={draft => { if (contextCurrent()) { dispatch({ type: "COMPOSER", patch: draft }); focusComposer(); } }} />}
          onOpenReport={openReport} readerOpen={readerOpen} onToggleReader={() => {
            if (readerOpen) closeReader();
            else if (state.reader.jobId) openReport(state.reader.jobId, state.reader.sectionId);
            else dispatch({ type: "READER", patch: { open: true, mobilePane: "reader" } });
          }}
          onToggleDrawer={() => dispatch({ type: "PATCH", patch: { drawerOpen: !state.drawerOpen } })}
          onNextFeedback={callId => prepareFeedback(callId)} onNextNotes={callId => prepareNotes(callId)} onReferenceNote={(callId, noteId) => prepareNotes(callId, noteId)}
          onRefresh={() => void refreshStatus()} onResend={() => void sendTurn()}
          onLoadEarlierTurns={() => void loadEarlierTurns()} onRefreshTurn={turnId => void refreshStatus(undefined, turnId)}
          onLoadTurnSources={loadTurnSources}
          onRefreshFailure={failure => void refreshStatus(failure.key)}
          onRetryUncertainTurn={sessionId => void retryUncertainTurn(sessionId)}
          onRetryTurn={turnId => void retryTerminalTurn(turnId)} onEditTurn={editTerminalTurn} onStopTurn={turnId => void cancelTurn(turnId)}
          onDismissFailure={failure => { if (failure.inspected && !reconciling && !writeLock.current && (failure.operationKind !== "turn" || !isTurnStreaming(current.current.activeTurn))) resolveFailure(failure); }}
          onRetrySupersede={failure => void retrySupersede(failure)} recoveryBusy={busy || reconciling}
          onPrepareResearch={(draft, card) => void prepareResearch(draft, card)} onConfirmResearch={(card, draft) => void confirmResearch(card, draft)} onRejectResearch={card => void rejectResearch(card)} onRefreshResearch={id => void refreshResearch(id)}
          onStartResearch={(draft, card) => void startResearch(draft, card)}
          memoryProposalProps={proposalProps} renderMemoryProposal={props.renderMemoryProposal} />
        <div hidden={params.overview && !overviewDismissed} className="wb-agent-composer-slot">{selectionPreviewSlot}
          <div className="wb-nature-composer-status">{nature.manifestCard}{nature.preparing && <p role="status">正在准备科研材料确认清单…</p>}
            {nature.notice && <p role="alert">{nature.notice}</p>}</div>
          {!fileUpload && <FileTransfers transfers={localFiles.transfers} onRetry={item => void localFiles.retryTransfer(item)} onDismiss={localFiles.dismissTransfer} />}
          {localFiles.error && <p role="alert" className="wb-agent-composer-notice">{localFiles.error}<button type="button" onClick={localFiles.refresh}>重试读取文件</button></p>}
          <div className="wb-composer-files">{localFiles.files.filter(file => file.state === "processing" || file.state === "failed" || state.composer.excludedFileIds?.includes(file.fileId)).map(file => <article key={file.fileId}>
            <strong>{file.filename}</strong><WorkbenchLocalFileStatus file={file} />
            {file.state !== "failed" && <label><input type="checkbox" checked={state.composer.excludedFileIds?.includes(file.fileId) || false} onChange={event => {
              const ids = new Set(current.current.composer.excludedFileIds); if (event.target.checked) ids.add(file.fileId); else ids.delete(file.fileId);
              dispatch({ type: "COMPOSER", patch: { excludedFileIds: [...ids], references: current.current.composer.references.filter(ref => !ids.has(ref.fileId || "")) } });
            }} />本轮略过</label>}
            {file.state === "failed" && file.error?.retryable !== false && <button type="button" onClick={() => void localFilesApi.retry(file.fileId).then(filesChanged).catch(() => setComposerNotice("重试处理失败，请从文件管理查看详情。"))}>重试处理</button>}
          </article>)}</div>{composerNotice && <p role="status" className="wb-agent-composer-notice">{composerNotice}</p>}<div className="wb-agent-composer-scroll"><WorkbenchAgentComposer composer={state.composer} memberRole={session.member.role} disabled={!props.available || busy || nature.preparing || state.sessionLoading || uncertain || !sessionReady}
          settings={projectSettings} autoRetrieval={props.floating} natureSkills={!props.floating} onUpload={() => void openFileUpload(null)} localReferences={localFiles.files.filter(fileHasPublishedContent).map(file => ({ id: `local:${file.fileId}`, kind: "local_file", fileId: file.fileId, parseVersion: file.parseVersion || undefined, label: file.filename }))}
          streaming={isTurnStreaming(state.activeTurn) || hasActiveServerTurn()} textareaRef={textareaRef} reports={reports} sections={state.reader.knownSections}
          onChange={patch => { setComposerNotice(""); dispatch({ type: "COMPOSER", patch }); }} onSelectSkill={skill => {
            dispatch({ type: "COMPOSER", patch: { selectedSkill: skill } });
          }} onAddReference={reference => { if (reference.fileId && state.composer.excludedFileIds?.includes(reference.fileId)) { setComposerNotice("该文件已选择本轮略过，请先取消略过。"); return; } dispatch({ type: "ADD_REFERENCE", reference }); }} onSend={text => void sendTurn(undefined, text)} onCancelTurn={() => void cancelTurn()} /></div></div>
      </main>
      <WorkbenchWorkspaceResize width={readerWidth.width} onChange={readerWidth.change} label="调整右侧报告栏宽度" min={30} max={62} step={2} shiftStep={5} edge="right" unit="%" containerWidth={() => splitRef.current?.getBoundingClientRect().width || window.innerWidth || 1280} className="wb-agent-reader-resizer" ariaControls={readerId} />
      <section ref={readerRef} className="wb-agent-reader" id={readerId} role={readerDrawer ? "dialog" : undefined} aria-modal={readerDrawer || undefined} aria-label="报告阅读面板" tabIndex={-1}>{mobileTabs}<header className="wb-agent-reader-heading" hidden={!!state.reader.jobId}><h2><FileText size={17} aria-hidden="true" />项目报告</h2><div className="wb-agent-actions">
        <button className="wb-agent-icon-button" aria-label={state.reader.fullscreen ? "退出全屏" : "全屏阅读"} title={state.reader.fullscreen ? "退出全屏" : "全屏阅读"} onClick={() => dispatch({ type: "READER", patch: { fullscreen: !state.reader.fullscreen, open: true } })}>{state.reader.fullscreen ? <Minimize2 size={17} aria-hidden="true" /> : <Maximize2 size={17} aria-hidden="true" />}</button>
        <button className="wb-agent-icon-button" aria-label="关闭报告栏" title="关闭报告栏" onClick={closeReader}><X size={18} aria-hidden="true" /></button></div></header>
        <WorkbenchResearchArtifactsPanel {...nature.panelProps} renderMarkdown={props.renderResearchMarkdown ?? renderSafeSkillMarkdown}
          renderReportPanel={() => props.renderReportPanel ? props.renderReportPanel(slotProps) : state.reader.jobId ? <WorkbenchReportPanel {...slotProps} onBack={returnToReportList} /> : <WorkbenchProjectReports key={state.activeProjectId || "all"} api={readerApi} projectId={state.activeProjectId} jobs={slotProps.jobs} status={state.reader.projectJobsStatus} onRetry={refreshProjectJobs} available={props.available} onOpen={openReport} onDeleted={props.onReportDeleted} />} />
      </section>
    </div>
    <button className="wb-agent-reader-backdrop" hidden={!readerDrawer} tabIndex={-1} aria-label="关闭报告抽屉" onClick={closeReader} />
    <button ref={memoryBackdropRef} className="wb-agent-memory-backdrop" hidden={!state.memoryDrawerOpen} tabIndex={-1} aria-label="关闭记忆抽屉" onClick={memoryPanelProps.onClose} />
    <div className="wb-agent-memory-drawer" ref={memoryDrawerRef} hidden={!state.memoryDrawerOpen} tabIndex={-1}>
      {state.memoryDrawerOpen && (props.renderMemoryPanel ? props.renderMemoryPanel(memoryPanelProps) : <WorkbenchMemoryPanel {...memoryPanelProps} />)}
    </div>
    {movingSession && <WorkbenchSessionProjectDialog title={movingSession.title} projects={state.projects} currentProjectId={movingSession.studyId}
      onMove={(projectId, newProjectName) => moveSession(movingSession, projectId, newProjectName)} onClose={() => setMovingSession(null)} />}
    {sourcesOpen && <WorkbenchAgentDialog title="可用资料" onClose={() => setSourcesOpen(false)}><p className="wb-agent-meta">{state.activeProjectId ? `对 ${state.projects.find(project => project.id === state.activeProjectId)?.name || "当前"} 项目中的所有对话生效` : "未归入项目的对话使用默认资料范围；移入项目后可调整。"}</p>
      {!state.activeProjectId && (state.sessionDetail ? <button type="button" disabled={busy || uncertain || !props.available || session.member.role === "viewer"}
        onClick={() => { setSourcesOpen(false); setMovingSession(state.sessionDetail); }}>移入项目</button>
        : <p>请先建立对话，或关闭此窗口并在新建对话菜单中选择项目。</p>)}
      <div className="wb-file-actions"><button type="button" onClick={() => { setSourcesOpen(false); void openFiles("session"); }}>本地文献与笔记</button>{state.activeProjectId && <button type="button" onClick={() => { setSourcesOpen(false); void openFiles("study"); }}>项目资料页</button>}<button type="button" onClick={() => { setSourcesOpen(false); void openFiles("manage"); }}>文件管理</button></div>
      <WorkbenchAgentProjectSettings settings={projectSettings} memberRole={session.member.role} loading={state.settingsLoading} saving={state.settingsSaving} error={state.settingsError} disabled={!state.activeProjectId || !props.available} onChange={patch => void updateSettings(patch)} /></WorkbenchAgentDialog>}
    {(filesMode || fileUpload) && <WorkbenchAgentDialog title={fileUpload ? "上传文献" : readingFile ? "本地文献阅读" : filesMode === "manage" ? "文件管理" : filesMode === "study" ? "项目资料" : "本地文献与引用"} compactHeader={readingFile && !fileUpload} onClose={() => { if (fileUpload) returnFromUpload(); else { setFilesMode(null); setFileReader(undefined); } }}>
      {fileUpload ? <WorkbenchLocalFileUploadPanel api={localFilesApi} target={fileUpload.target}
        targetLabel={fileUpload.target.studyId ? `项目 · ${state.projects.find(project => project.id === fileUpload.target.studyId)?.name || "当前项目"}` : `对话 · ${state.sessions.find(item => item.sessionId === fileUpload.target.sessionId)?.title || "当前对话"}`}
        targetOptions={fileUpload.returnMode === "manage" && state.activeProjectId ? [{ scope: "session", label: `对话 · ${state.sessionDetail?.title || "当前新对话"}` }, { scope: "study", label: `项目 · ${state.projects.find(project => project.id === state.activeProjectId)?.name || "当前项目"}` }] : undefined}
        onTargetChange={scope => void openFileUpload(fileUpload.returnMode, scope)} canWrite={canWrite()} transfers={localFiles.transfers.filter(item => item.batchId === fileUpload.batchId)}
        returnLabel={fileUpload.returnMode === "manage" ? "返回文件管理" : fileUpload.returnMode === "study" ? "返回项目资料" : fileUpload.returnMode === "session" ? "返回本地文献" : undefined}
        referenceContext={state.activeSessionId && uploadTargetReady("session") ? { sessionId: state.activeSessionId, studyId: state.activeProjectId } : undefined}
        onReference={referenceUploadedFile}
        onReturn={returnFromUpload} onUpload={uploadFiles} onRetry={item => void localFiles.retryTransfer(item)} onDismiss={localFiles.dismissTransfer} onChanged={uploadsChanged} />
      : <>
        {fileReader && <div hidden={!readingFile} className="wb-file-reader-view"><WorkbenchLocalFileReader key={fileReader.fileId} api={localFilesApi} notesApi={rawNotesApi} fileId={fileReader.fileId} context={fileReader.context} anchor={fileReader.anchor} backLabel={fileReader.fromAnswer ? "返回回答" : "文件管理"} active={readingFile} canWrite={canWrite()}
          onBack={() => { if (fileReader.fromAnswer) { setFilesMode(null); setFileReader(undefined); } else { setFileListOpened(true); setFilesMode("manage"); setFileReader(previous => previous && { ...previous, visible: false }); } }}
          onChanged={() => { if (current.current.activeSessionId) void refreshSessionMessages(current.current.activeSessionId); }} /></div>}
        <div hidden={readingFile}>{fileListOpened && <>
        <WorkbenchLocalFilesPanel key={filesMode} api={localFilesApi} context={filesMode === "manage" ? { manage: true } : filesMode === "study" && state.activeProjectId ? { studyId: state.activeProjectId } : { sessionId: state.activeSessionId! }}
          projects={state.projects} sessions={state.sessions} canWrite={canWrite()} onChanged={filesChanged} onOpen={openManagedFile} onUpload={() => void openFileUpload(filesMode)} uploadDisabled={!uploadTargetReady(uploadScope(filesMode))}
          selectedIds={state.composer.references.flatMap(ref => ref.fileId ? [ref.fileId] : [])} onSelect={filesMode === "session" ? selectLocalFileReference : undefined} />
          {filesMode === "manage" && <WorkbenchLocalNotesLibrary key={filesRevision} api={rawNotesApi} onOpen={(anchor, sessionId) => setFileReader({ fileId: anchor.fileId, anchor, context: { sessionId } })} />}
          {filesMode === "session" && state.activeSessionId && <WorkbenchNoteReferencePicker notesApi={rawNotesApi} sessionId={state.activeSessionId} projectId={state.activeProjectId || undefined} onSelect={reference => { dispatch({ type: "ADD_REFERENCE", reference }); setFilesMode(null); focusComposer(); }} />}
        </>}
        </div>
      </>}
    </WorkbenchAgentDialog>}
  </section>;
}
