import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, Maximize2, Minimize2, PanelRightClose } from "lucide-react";
import { WorkbenchError, isAbort, type Job, type WorkbenchApi } from "./workbench-api";
import { Notice } from "./workbench-ui";
import WorkbenchReport from "./WorkbenchReport";
import { AgentApiError, isAgentAbortError, isAgentAuthLoss, type NotesClientLike, type PrivateNoteItem,
  type PrivateNoteUpsertEvent, type ReportPanelTab, type ReportNoteTarget, type ResearchDays, type StructuredReferenceChip,
  type WorkbenchReportPanelAgentProps } from "./workbench-agent-contracts";
import { parseStructuredReportJsonText, type StructuredReportDocument } from "./workbench-report-model";
import { ancestorJsonPointers, buildReportTargetPayload, decodeReportSelectionAnchor, encodeReportSelectionAnchor, type CapturedReportSelection, type HighlightColor } from "./WorkbenchReportSelection";
import { useAgentSelection } from "./AgentSelectionContext";
import { type ReportSectionActionTarget } from "./WorkbenchStructuredReport";
import WorkbenchReportOutline, { type ReportOutlineFilters } from "./WorkbenchReportOutline";
import WorkbenchNotesPanel, { WORKBENCH_NOTES_SOURCE_APP, type WorkbenchNotesPanelProps } from "./WorkbenchNotesPanel";
import { archivedReportNotice, deadlineReached, useReportDeadline } from "./workbench-retention";
import "./workbench-reader.css";
import { reportJobTitle } from "./workbench-report-presentation";
import WorkbenchContentState, { contentFailure, type ContentFailure } from "./WorkbenchContentState";

const objectIds = new WeakMap<object, number>();
let nextObjectId = 0;
function objectId(value?: object): number {
  if (!value) return 0;
  let id = objectIds.get(value);
  if (id === undefined) { id = ++nextObjectId; objectIds.set(value, id); }
  return id;
}
function readerAuthKey(api: WorkbenchApi, notesApi?: NotesClientLike): string {
  return JSON.stringify([objectId(api), objectId(notesApi),
    typeof api.currentAuthEpoch === "function" ? api.currentAuthEpoch() : 0,
    typeof api.getSessionOwner === "function" ? api.getSessionOwner() : "",
    typeof api.getCsrfToken === "function" ? api.getCsrfToken() : ""]);
}
/** Release the continuation immediately even when a Blob/client ignores abort. */
export async function raceAbort<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  let abort!: () => void;
  try {
    return await new Promise<T>((resolve, reject) => {
      abort = () => reject(new DOMException("Aborted", "AbortError"));
      signal.addEventListener("abort", abort, { once: true });
      if (signal.aborted) abort();
      promise.then(resolve, reject);
    });
  } finally { signal.removeEventListener("abort", abort); }
}
export default function WorkbenchReportPanel({ api, available, job, jobId, jobs = [], error, context, onClose, onSelect, onSource, onRetry, onCopy, onBack, onFullscreen, readerFullscreen, deleted, returnLabel = "返回对话", agent, sourcePending, sourceNotice, onNewQuestion }: {
  api: WorkbenchApi; available: boolean; job?: Job; jobId?: string; jobs?: Job[]; error?: string | ContentFailure; context: string; onClose: () => void;
  onSelect?: (id: string) => void; onSource?: () => void; onRetry?: () => void; onCopy?: () => void; deleted?: boolean; returnLabel?: string; agent?: WorkbenchReportPanelAgentProps;
  sourcePending?: boolean; sourceNotice?: string; onNewQuestion?: () => void;
  onBack?: () => void;
  onFullscreen?: () => void; readerFullscreen?: boolean;
}) {
  const displayTitle = job ? reportJobTitle(job) : "报告";
  const options = [...jobs.filter(item => item.status === "complete"), ...(job && job.status === "complete" && !jobs.some(item => item.id === job.id) ? [job] : [])].sort((a,b) => b.number - a.number);
  return <aside className="wb-report-panel" aria-label="报告阅读">
    <header className="wb-report-panel-heading">{onBack && <button className="wb-icon-button" aria-label="返回项目报告" title="返回项目报告" onClick={onBack}><ArrowLeft size={18} aria-hidden="true" /></button>}<div><h2>{displayTitle}</h2><p className="wb-meta">{context}</p></div>{onFullscreen && <button className="wb-icon-button" aria-label={readerFullscreen ? "退出全屏" : "全屏阅读"} title={readerFullscreen ? "退出全屏" : "全屏阅读"} onClick={onFullscreen}>{readerFullscreen ? <Minimize2 size={17} aria-hidden="true" /> : <Maximize2 size={17} aria-hidden="true" />}</button>}<button className="wb-icon-button" aria-label="收起报告" title="收起报告" onClick={onClose}><PanelRightClose size={19} aria-hidden="true" /></button></header>
    {onSelect && options.length > 0 && <div className="wb-report-selector"><label className="wb-sr-only" htmlFor="wb-report-select">{agent?.enabled ? "项目报告" : "当前对话的报告"}</label><select id="wb-report-select" value={options.some(item => item.id === jobId) ? jobId : ""} onChange={event => onSelect(event.target.value)}>{!options.some(item => item.id === jobId) && <option value="" disabled>选择一份报告</option>}{options.map(item => <option key={item.id} value={item.id}>报告 #{item.number} · {reportJobTitle(item)}</option>)}</select></div>}
    <div className={`wb-report-panel-body${agent?.enabled && job && !error ? " wb-report-panel-body-agent" : ""}`}>
      {onSource && <button className="wb-source-conversation" disabled={!available || sourcePending} onClick={onSource}>{agent?.enabled ? (sourcePending ? "正在查找生成对话…" : "打开生成对话") : "来源对话"}</button>}
      {sourceNotice && <p role="status">{sourceNotice}{onNewQuestion && <button onClick={onNewQuestion}>在项目中新追问</button>}</p>}
      {agent?.enabled && job && !error ? <AgentReportReader key={JSON.stringify([job.id, job.reportId, job.studyId, deleted, agent.projectId, agent.memberRole, readerAuthKey(api, agent.notesApi)])}
        api={api} available={available} job={job} deleted={deleted} agent={agent}
        actions={<><button onClick={onClose}>{returnLabel}</button>{onCopy && <button onClick={onCopy}>复制报告链接</button>}</>} /> : deleted ? <Notice>报告删除已确认，内容不可再读。</Notice> : error ? <WorkbenchContentState failure={typeof error === "string" ? contentFailure(undefined) : error} onRetry={onRetry} /> : job ? <WorkbenchReport key={job.id} api={api} job={job} available={available} actions={<><button onClick={onClose}>{returnLabel}</button>{onCopy && <button onClick={onCopy}>复制报告链接</button>}</>} />
        : jobId ? <Notice>正在读取这份生成记录…</Notice> : <div className="wb-conversation-empty"><h3>尚未生成报告</h3><p>当前对话生成的报告会保留在这里。</p></div>}
    </div>
  </aside>;
}

type UpsertNote = Extract<PrivateNoteItem, { operation: "upsert" }> & { target: ReportNoteTarget };
const TABS: readonly { id: ReportPanelTab; label: string }[] = [
  { id: "original", label: "正文" }, { id: "outline", label: "要点" }, { id: "notes", label: "笔记" },
];
function identity(prefix: string) {
  return `${prefix}-${globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`}`;
}
function toAgentApiError(error: unknown): AgentApiError {
  return error instanceof AgentApiError ? error : error instanceof WorkbenchError
    ? new AgentApiError(error.message, error.code, error.status)
    : new AgentApiError("请求失败，请重试。", "request_failed", 0);
}
function safeNotes(items: readonly PrivateNoteItem[], reportId: string, archived: boolean): UpsertNote[] {
  return items.filter((item): item is UpsertNote => item.operation === "upsert"
    && item.target.reportId === reportId && typeof item.target.sectionId === "string" && typeof item.target.anchor === "string" && item.sourceApp === WORKBENCH_NOTES_SOURCE_APP)
    .map(item => archived ? { ...item, highlightText: "", target: { ...item.target, anchor: item.target.sectionId } } : item);
}

// A keyed reader owns all private data and request scopes for exactly one report.
function AgentReportReader({ api, available, job, deleted, agent, actions }: {
  api: WorkbenchApi; available: boolean; job: Job; deleted?: boolean;
  agent: WorkbenchReportPanelAgentProps; actions: ReactNode;
}) {
  const selectionAssistant = useAgentSelection();
  const id = useId(), reportId = job.reportId ?? job.id;
  const readableUntil = job.userReadableUntil ?? job.reportExpiresAt;
  const timedOut = useReportDeadline(readableUntil, true);
  const [initialAuthKey] = useState(() => readerAuthKey(api, agent.notesApi));
  const authChanged = () => readerAuthKey(api, agent.notesApi) !== initialAuthKey;
  const [tab, setTab] = useState<ReportPanelTab>("original");
  const [jsonAuthorized, setJsonAuthorized] = useState(!!agent.defaultStructured);
  const [initialTabOverride, setInitialTabOverride] = useState<"original" | null>(() => agent.activeTab === "outline" ? "original" : null);
  const currentTab = initialTabOverride ?? agent.activeTab ?? tab;
  const [notesVisited, setNotesVisited] = useState(currentTab === "notes");
  useEffect(() => { if (currentTab === "notes") setNotesVisited(true); }, [currentTab]);
  const previousControlledTab = useRef(agent.activeTab);
  const initialTabNotified = useRef(false);
  const [viewMode, setViewMode] = useState<"sandbox" | "structured">(agent.defaultStructured && job.report?.json ? "structured" : "sandbox");
  const [fallbackNotice, setFallbackNotice] = useState(!!agent.defaultStructured && !job.report?.json);
  const [structuredReport, setStructuredReport] = useState<StructuredReportDocument | null>(null);
  const panelRefs = useRef<Partial<Record<ReportPanelTab, HTMLDivElement>>>({});
  const scrollPositions = useRef<Partial<Record<ReportPanelTab, number>>>({});
  const outlineFilters = useRef<ReportOutlineFilters | undefined>(undefined);
  const pendingJump = useRef<string | null>(agent.activeSectionId ?? null);
  const actionSection = useRef<string | null>(null);
  const [jumpVersion, setJumpVersion] = useState(0);
  useLayoutEffect(() => {
    const panel = panelRefs.current[currentTab];
    if (panel) panel.scrollTop = scrollPositions.current[currentTab] ?? 0;
    if (currentTab !== "original" || !pendingJump.current || !panel) return;
    const pointer = pendingJump.current;
    const target = [...panel.querySelectorAll<HTMLElement>("[data-report-section-anchor], [data-report-pointer]")]
      .find(element => element.getAttribute("data-report-section-anchor") === pointer || element.getAttribute("data-report-pointer") === pointer);
    if (target) { target.scrollIntoView?.({ block: "start" }); pendingJump.current = null; }
  }, [currentTab, structuredReport, jumpVersion]);
  const [structuredLoading, setStructuredLoading] = useState(false), [structuredError, setStructuredError] = useState("");
  const [serverArchived, setServerArchived] = useState(false), [serverDeleted, setServerDeleted] = useState(false);
  const [authStopped, setAuthStopped] = useState(false);
  const [notes, setNotes] = useState<PrivateNoteItem[]>([]);
  const [notesLoadedForReportId, setNotesLoadedForReportId] = useState<string | null>(null);
  const [notesLoading, setNotesLoading] = useState(false), [notesError, setNotesError] = useState("");
  const [pendingNoteDraft, setPendingNoteDraft] = useState<WorkbenchNotesPanelProps["pendingDraft"]>(null);
  const [editingNote, setEditingNote] = useState(false);
  const [filterSectionId, setFilterSectionId] = useState<string | null>(null), [activeNoteId, setActiveNoteId] = useState<string | null>(null);
  const [focusedSectionId, setFocusedSectionId] = useState<string | null>(agent.activeSectionId ?? null);
  const [quickNoteBusy, setQuickNoteBusy] = useState(false), [quickNoteError, setQuickNoteError] = useState("");
  const effectiveDeleted = !!deleted || job.deleteState === "pending" || job.deleteState === "complete" || serverDeleted;
  const effectiveArchived = timedOut || !!job.reportExpired || serverArchived;
  const latest = useRef({ agent, effectiveDeleted, effectiveArchived, readableUntil });
  latest.current = { agent, effectiveDeleted, effectiveArchived, readableUntil };
  const stopped = useRef(false), alive = useRef(false), quickBusy = useRef(false), draftSeq = useRef(0);
  const quickHighlightRetryRef = useRef<{ fingerprint: string; event: PrivateNoteUpsertEvent; idempotencyKey: string } | null>(null);
  const reportRequests = useRef(new Set<AbortController>()), noteRequests = useRef(new Set<AbortController>());
  const jsonRequest = useRef<AbortController | null>(null), notesRequest = useRef<AbortController | null>(null);
  const abortReports = useCallback(() => { jsonRequest.current?.abort(); reportRequests.current.forEach(request => request.abort()); reportRequests.current.clear(); }, []);
  const abortNotes = useCallback(() => { notesRequest.current?.abort(); noteRequests.current.forEach(request => request.abort()); noteRequests.current.clear(); }, []);
  const archivedNow = () => latest.current.effectiveArchived || deadlineReached(latest.current.readableUntil);
  function evictForAuthRotation(error = new AgentApiError("登录状态已变更，请重新登录后继续。", "authz_stale", 401)) {
    if (stopped.current) return;
    stopped.current = true;
    abortReports(); abortNotes();
    quickHighlightRetryRef.current = null;
    outlineFilters.current = undefined;
    setStructuredReport(null); setStructuredError(""); setStructuredLoading(false);
    setNotes([]); setNotesLoadedForReportId(null); setNotesError(""); setNotesLoading(false);
    setPendingNoteDraft(null); setActiveNoteId(null); setFilterSectionId(null); setFocusedSectionId(null);
    quickBusy.current = false; setQuickNoteBusy(false); setQuickNoteError(""); setAuthStopped(true);
    latest.current.agent.onAuthLost?.(error);
  }
  // Every live-state check evicts immediately, including in-place SDK rotation
  // without a parent render. Call this before checking a request's abort flag.
  const blocked = () => {
    if (!alive.current) return true;
    if (authChanged()) { evictForAuthRotation(); return true; }
    return stopped.current || latest.current.effectiveDeleted;
  };

  const fail = useCallback((cause: unknown): boolean => {
    if (!alive.current) return true;
    if (authChanged()) { evictForAuthRotation(); return true; }
    if (isAbort(cause) || isAgentAbortError(cause)) return true;
    if (stopped.current) return true;
    const error = toAgentApiError(cause);
    if (error.authLost || error.status === 401 || error.status === 403 || isAgentAuthLoss(error.status, error.code)) {
      evictForAuthRotation(error);
      return true;
    }
    if (error.code === "source_deleted" || error.code === "report_deleted") {
      latest.current.effectiveDeleted = true;
      quickHighlightRetryRef.current = null;
      abortReports(); abortNotes(); setServerDeleted(true); setStructuredReport(null); setNotes([]); setPendingNoteDraft(null);
      return true;
    }
    if (error.code === "report_archived") {
      latest.current.effectiveArchived = true;
      quickHighlightRetryRef.current = null;
      abortReports(); abortNotes(); setServerArchived(true); setStructuredReport(null); setPendingNoteDraft(null);
      setNotes(items => safeNotes(items, reportId, true));
      return true;
    }
    return false;
  }, [abortReports, abortNotes, reportId]);

  useLayoutEffect(() => {
    alive.current = true;
    return () => { alive.current = false; quickHighlightRetryRef.current = null; abortReports(); abortNotes(); };
  }, [abortReports, abortNotes]);
  useEffect(() => {
    if (!initialTabNotified.current) {
      initialTabNotified.current = true;
      if (initialTabOverride === "original") agent.onTabChange?.("original");
    }
  }, [agent.activeTab, agent.onTabChange, initialTabOverride]);
  useLayoutEffect(() => {
    if (agent.activeTab !== previousControlledTab.current) {
      setInitialTabOverride(null);
      if (previousControlledTab.current !== "outline" && agent.activeTab === "outline") setJsonAuthorized(true);
      previousControlledTab.current = agent.activeTab;
    }
    if (agent.activeTab !== "outline" && initialTabOverride !== null) setInitialTabOverride(null);
  }, [agent.activeTab, initialTabOverride]);
  useLayoutEffect(() => {
    if (agent.activeSectionId !== undefined) {
      // A controlled parent echoes the section after a local leaf jump. The
      // explicit leaf takes priority over that coarser section coordinate.
      if (agent.activeSectionId === actionSection.current) { actionSection.current = null; return; }
      setFocusedSectionId(agent.activeSectionId);
      pendingJump.current = agent.activeSectionId;
      setJumpVersion(value => value + 1);
    }
  }, [agent.activeSectionId]);
  useLayoutEffect(() => {
    if (!effectiveArchived && !effectiveDeleted) return;
    quickHighlightRetryRef.current = null;
    outlineFilters.current = undefined;
    abortReports(); abortNotes();
    setStructuredReport(null); setStructuredError(""); setStructuredLoading(false); setNotesLoading(false);
    setPendingNoteDraft(null); setActiveNoteId(null); setFilterSectionId(null); setFocusedSectionId(null);
    quickBusy.current = false; setQuickNoteBusy(false); setQuickNoteError("");
    setNotes(items => effectiveDeleted ? [] : safeNotes(items, reportId, true));
  }, [effectiveArchived, effectiveDeleted, abortReports, abortNotes, reportId]);

  // Wrap all formats so authoritative expiry/deletion/auth responses also reach
  // the notes state. WorkbenchReportFiles retains its original sandbox behavior.
  const readReport = useCallback(async (format: "html" | "pdf" | "json", signal?: AbortSignal) => {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (blocked() || signal?.aborted || archivedNow()) controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    reportRequests.current.add(controller);
    try {
      if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      const result = await raceAbort(api.report(job.studyId, job.id, format, controller.signal), controller.signal);
      if (blocked() || controller.signal.aborted || archivedNow()) throw new DOMException("Aborted", "AbortError");
      if (format === "html" || format === "json") {
        const text = await raceAbort(result.text(), controller.signal);
        if (authChanged()) { evictForAuthRotation(); throw new DOMException("Aborted", "AbortError"); }
        if (blocked() || controller.signal.aborted || archivedNow()) throw new DOMException("Aborted", "AbortError");
        const materialized = new Blob([text], { type: result.type || (format === "html" ? "text/html;charset=utf-8" : "application/json") });
        if (typeof materialized.text !== "function") Object.defineProperty(materialized, "text", { value: async () => text });
        return materialized;
      }
      return result;
    } catch (cause) {
      if (!blocked() && !controller.signal.aborted) fail(cause);
      throw cause;
    } finally {
      signal?.removeEventListener("abort", abort);
      reportRequests.current.delete(controller);
    }
  }, [api, job.studyId, job.id, fail]);

  // NotesPanel uses this same request scope for manual refresh, edits and deletes.
  const notesApi = useMemo<NotesClientLike | undefined>(() => {
    if (!agent.notesApi) return undefined;
    const client = agent.notesApi;
    async function request<T>(run: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> {
      const controller = new AbortController(), abort = () => controller.abort();
      if (blocked() || signal?.aborted) controller.abort();
      signal?.addEventListener("abort", abort, { once: true });
      noteRequests.current.add(controller);
      try {
        if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
        const result = await raceAbort(run(controller.signal), controller.signal);
        if (blocked() || controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
        return result;
      } catch (cause) {
        if (!blocked() && !controller.signal.aborted) fail(cause);
        throw cause;
      } finally { signal?.removeEventListener("abort", abort); noteRequests.current.delete(controller); }
    }
    return {
      listItems: (params, signal) => request(s => client.listItems(params, s), signal),
      getItem: (externalId, sourceApp, signal) => request(s => client.getItem(externalId, sourceApp, s), signal),
      upsertItem: (event, options) => request(async signal => {
        if (archivedNow() && event.highlightText) throw new AgentApiError("原文已归档，不能写入摘录。", "report_archived", 410);
        const receipt = await client.upsertItem(event, { ...options, signal });
        if (blocked() || signal.aborted || (archivedNow() && event.highlightText)) throw new DOMException("Aborted", "AbortError");
        checkReceipt(receipt.status);
        return receipt;
      }, options.signal),
      deleteItem: (params, options) => request(async signal => {
        const receipt = await client.deleteItem(params, { ...options, signal });
        if (blocked() || signal.aborted) throw new DOMException("Aborted", "AbortError");
        checkReceipt(receipt.status);
        return receipt;
      }, options.signal),
    };
    function checkReceipt(status: string) {
      if (status === "version_conflict" || status === "ignored_stale") throw new AgentApiError("笔记版本冲突，请刷新最新笔记后重试。", "version_conflict", 409);
      if (status === "report_archived" || status === "source_deleted") throw new AgentApiError("报告内容已不可读。", status, 410);
    }
    // Rotate the child write scope at expiry/deletion, aborting pending editors.
  }, [agent.notesApi, fail, effectiveArchived, effectiveDeleted]);

  const needsJson = currentTab === "notes" || (jsonAuthorized && (currentTab === "outline" || (currentTab === "original" && viewMode === "structured")));
  useEffect(() => {
    if (!needsJson || !available || !job.report?.json || effectiveArchived || effectiveDeleted || authStopped || structuredReport || structuredError) return;
    const controller = new AbortController(); jsonRequest.current = controller;
    setStructuredLoading(true);
    void (async () => {
      try {
        if (blocked() || controller.signal.aborted || archivedNow()) return;
        const blob = await readReport("json", controller.signal);
        if (blocked() || controller.signal.aborted || archivedNow()) return;
        const text = await raceAbort(blob.text(), controller.signal);
        if (blocked() || controller.signal.aborted || archivedNow()) return;
        const parsed = parseStructuredReportJsonText(text, { reportId, fallbackTitle: job.query, fallbackQuery: job.query });
        if (!parsed.ok) throw new Error(parsed.error);
        setStructuredReport(parsed.report);
      } catch (cause) {
        if (!blocked() && !controller.signal.aborted && !fail(cause)) {
          setStructuredError("报告阅读内容暂时无法加载，请重试。");
          if (agent.defaultStructured && currentTab === "original") { setFallbackNotice(true); setViewMode("sandbox"); }
        }
      } finally { if (jsonRequest.current === controller) { jsonRequest.current = null; setStructuredLoading(false); } }
    })();
    return () => { controller.abort(); if (jsonRequest.current === controller) jsonRequest.current = null; };
  }, [needsJson, available, job.report?.json, effectiveArchived, effectiveDeleted, authStopped, structuredReport, structuredError, readReport, reportId, job.query, fail]);

  const needsNotes = (needsJson && !fallbackNotice) || currentTab === "notes";
  useEffect(() => {
    if (!needsNotes || !notesApi || effectiveDeleted || authStopped || notesLoadedForReportId === reportId || notesError) return;
    const controller = new AbortController(); notesRequest.current = controller;
    setNotesLoading(true);
    void (async () => {
      try {
        const items: PrivateNoteItem[] = [], seen = new Set<string>();
        let cursor: string | undefined;
        do {
          if (blocked() || controller.signal.aborted) return;
          const page = await notesApi.listItems({ reportId, projectId: agent.projectId, sourceApp: WORKBENCH_NOTES_SOURCE_APP, ...(cursor ? { cursor } : {}) }, controller.signal);
          if (blocked() || controller.signal.aborted) return;
          items.push(...page.items);
          cursor = page.hasMore && page.nextCursor ? page.nextCursor : undefined;
          if (cursor && seen.has(cursor)) throw new Error("Repeated notes cursor");
          if (cursor) seen.add(cursor);
        } while (cursor);
        setNotes(safeNotes(items, reportId, archivedNow())); setNotesLoadedForReportId(reportId);
      } catch (cause) {
        if (!blocked() && !controller.signal.aborted && !fail(cause)) setNotesError("笔记加载失败，请重试。");
      } finally { if (notesRequest.current === controller) { notesRequest.current = null; setNotesLoading(false); } }
    })();
    return () => { controller.abort(); if (notesRequest.current === controller) notesRequest.current = null; };
  }, [needsNotes, notesApi, effectiveDeleted, authStopped, notesLoadedForReportId, notesError, reportId, agent.projectId, fail]);

  function selectTab(next: ReportPanelTab) {
    if (authChanged()) { evictForAuthRotation(); return; }
    if (!alive.current || stopped.current) return;
    const panel = panelRefs.current[currentTab];
    if (panel) scrollPositions.current[currentTab] = panel.scrollTop;
    setTab(next); agent.onTabChange?.(next);
  }
  function explicitTab(next: ReportPanelTab) {
    setInitialTabOverride(null);
    if (next === "outline") setJsonAuthorized(true);
    selectTab(next);
  }
  function selectStructured() {
    setInitialTabOverride(null); setJsonAuthorized(true); setViewMode("structured"); selectTab("original");
  }
  function reference(sectionPointer: string, title?: string): StructuredReferenceChip {
    const sectionTitle = title ?? structuredReport?.toc.find(item => item.sectionId === sectionPointer)?.title ?? sectionPointer;
    return { id: `section:${reportId}:${sectionPointer}`, kind: "section", label: sectionTitle, reportId,
      reportVersion: job.reportVersion ?? structuredReport?.version, jsonPointer: sectionPointer, sectionId: sectionPointer, sectionTitle, studyId: job.studyId };
  }
  function jump(sectionPointer: string, blockPointer?: string) {
    if (blocked() || archivedNow()) return;
    actionSection.current = sectionPointer;
    agent.onSelectSection?.(reference(sectionPointer));
    pendingJump.current = blockPointer ?? sectionPointer;
    setJumpVersion(value => value + 1);
    setFocusedSectionId(blockPointer ?? sectionPointer); selectStructured();
  }
  const onAskSection = agent.onAskAgentAboutSection ? (target: ReportSectionActionTarget) => {
    if (blocked() || archivedNow()) return;
    agent.onAskAgentAboutSection?.({
      reference: reference(target.sectionId, target.title), promptDraft: `请解释「${target.title}」并核对其证据。`, quote: target.excerpt,
    });
  } : undefined;
  const onDeriveResearch = agent.onDeriveSubResearch ? (target: ReportSectionActionTarget) => {
    if (blocked() || archivedNow()) return;
    const clean = target.title.replace(/[\u0000-\u001f\u007f-\u009f]/g, " ").replace(/\s+/g, " ").trim();
    const queryDraft = Array.from(Array.from(clean).length >= 2 ? clean : `深入研究 ${clean}`).slice(0, 120).join("");
    agent.onDeriveSubResearch?.({ projectId: agent.projectId ?? job.studyId, queryDraft,
      days: ([7, 30, 90, 180, 365].includes(job.days ?? 30) ? job.days ?? 30 : 30) as ResearchDays, sourceReference: reference(target.sectionId, target.title) });
  } : undefined;
  function onOpenSectionNotes(sectionPointer: string) { if (blocked()) return; setFilterSectionId(sectionPointer); selectTab("notes"); }
  function syncNotes(items: PrivateNoteItem[]) {
    if (blocked()) return;
    setNotes(safeNotes(items, reportId, archivedNow())); setNotesLoadedForReportId(reportId);
  }
  async function createHighlight(selection: CapturedReportSelection, color: HighlightColor, openEditor: boolean) {
    if (blocked() || !notesApi || archivedNow() || agent.memberRole === "viewer" || quickBusy.current || notesLoading) return;
    if (openEditor) {
      if (editingNote) { selectTab("notes"); return; }
      quickHighlightRetryRef.current = null;
      setPendingNoteDraft({ selection, color, seq: ++draftSeq.current }); setFilterSectionId(null); selectTab("notes"); return;
    }
    quickBusy.current = true; setQuickNoteBusy(true); setQuickNoteError("");
    const controller = new AbortController();
    noteRequests.current.add(controller);
    const fingerprint = JSON.stringify([reportId, agent.projectId, selection.sectionPointer, selection.blockPointer, selection.anchor, selection.exact, color]);
    if (quickHighlightRetryRef.current?.fingerprint !== fingerprint) {
      const now = new Date().toISOString();
      quickHighlightRetryRef.current = { fingerprint, idempotencyKey: identity("note-upsert"), event: { operation: "upsert", visibility: "private", sourceApp: WORKBENCH_NOTES_SOURCE_APP,
      externalNoteId: identity("note"), version: 1, projectId: agent.projectId, createdAt: now, updatedAt: now,
      target: buildReportTargetPayload({ reportId, reportVersion: structuredReport?.version, sectionId: selection.sectionPointer,
        blockPointer: selection.blockPointer, selectors: selection.selectors, title: job.query }),
      highlightText: selection.exact, noteMarkdown: "", color, tags: [] } };
    }
    const { event, idempotencyKey } = quickHighlightRetryRef.current;
    try {
      if (blocked() || archivedNow()) return;
      const receipt = await notesApi.upsertItem(event, { idempotencyKey, signal: controller.signal });
      if (blocked() || archivedNow()) return;
      quickHighlightRetryRef.current = null;
      const updated: PrivateNoteItem = { ...event, version: receipt.version, noteId: receipt.noteId ?? event.externalNoteId, indexState: receipt.indexState };
      setNotes(items => [...items.filter(item => item.externalNoteId !== updated.externalNoteId), updated]);
      agent.onNotesChanged?.({ action: "upsert", reportId, projectId: agent.projectId, noteId: updated.noteId, externalNoteId: updated.externalNoteId });
    } catch (cause) {
      if (!blocked() && !fail(cause)) {
        setQuickNoteError(cause instanceof AgentApiError && cause.status === 409 ? "笔记版本冲突，请打开笔记并刷新最新笔记。" : "高亮保存失败，请重试。");
      }
    } finally {
      noteRequests.current.delete(controller);
      if (alive.current) { quickBusy.current = false; setQuickNoteBusy(false); }
    }
  }
  const visibleNotes = effectiveDeleted || authStopped ? [] : safeNotes(notes, reportId, effectiveArchived);
  const noteCountBySection: Record<string, number> = Object.create(null) as Record<string, number>;
  for (const note of visibleNotes) {
    const scopes = new Set<string>([note.target.sectionId]);
    const blockPointer = decodeReportSelectionAnchor(note.target.anchor)?.blockPointer;
    if (blockPointer) for (const scope of ancestorJsonPointers(blockPointer)) scopes.add(scope);
    for (const scope of scopes) noteCountBySection[scope] = (noteCountBySection[scope] ?? 0) + 1;
  }
  const retryStructured = () => setStructuredError("");
  const unavailable = effectiveDeleted ? <Notice>报告已删除，内容不可再读。</Notice>
    : effectiveArchived ? <Notice>{archivedReportNotice}</Notice>
    : structuredLoading ? <Notice>正在按需加载结构化报告正文…</Notice>
    : structuredError ? <Notice error>{structuredError}<button type="button" onClick={retryStructured}>重试加载结构化报告</button></Notice>
    : <Notice>尚无可用的结构化报告内容。</Notice>;
  if (authStopped) return <WorkbenchContentState failure={contentFailure({ status: 401 })} />;
  return <>
    <div className="wb-reader-tabs" role="tablist" aria-label="报告面板标签页">{TABS.map((item, index) => <button type="button" className="wb-reader-tab"
      key={item.id} id={`${id}-tab-${item.id}`} role="tab" aria-selected={currentTab === item.id} aria-controls={`${id}-panel-${item.id}`}
      tabIndex={currentTab === item.id ? 0 : -1} onClick={() => explicitTab(item.id)} onKeyDown={event => {
        const next = event.key === "Home" ? 0 : event.key === "End" ? TABS.length - 1 : event.key === "ArrowRight" ? (index + 1) % TABS.length : event.key === "ArrowLeft" ? (index + TABS.length - 1) % TABS.length : null;
        if (next === null) return;
        event.preventDefault(); explicitTab(TABS[next].id); document.getElementById(`${id}-tab-${TABS[next].id}`)?.focus();
      }}>{item.label}{item.id === "notes" && <span className="wb-retention-badge">{visibleNotes.length}</span>}</button>)}</div>
    {quickNoteError && <Notice error>{quickNoteError}</Notice>}
    {fallbackNotice && currentTab === "original" && <p className="wb-agent-meta" role="status">本报告暂不支持划词，已自动显示原版。</p>}
    {notesError && <Notice error>{notesError}<button type="button" onClick={() => setNotesError("")}>重试加载笔记</button></Notice>}
    {TABS.map(item => <div key={item.id} role="tabpanel" ref={element => { if (element) panelRefs.current[item.id] = element; else delete panelRefs.current[item.id]; }}
      onScroll={event => { scrollPositions.current[item.id] = event.currentTarget.scrollTop; }}
      id={`${id}-panel-${item.id}`} aria-labelledby={`${id}-tab-${item.id}`} hidden={currentTab !== item.id} tabIndex={0}>
      {(currentTab === item.id || (item.id === "notes" && notesVisited)) && (item.id === "original" ? <WorkbenchReport api={api} job={job} available={available} readReport={readReport} actions={actions}
        dualView={{ viewMode, onViewModeChange: mode => { if (mode === "structured") selectStructured(); else setViewMode(mode); }, canStructured: !!job.report?.json && available && !effectiveArchived && !effectiveDeleted,
          structuredReport: effectiveArchived || effectiveDeleted ? null : structuredReport, structuredLoading, structuredError, onRetryStructured: retryStructured,
          serverArchived: effectiveArchived, serverDeleted: effectiveDeleted, highlights: visibleNotes.map(note => ({ id: note.noteId, externalNoteId: note.externalNoteId,
            color: note.color, highlightText: note.highlightText, noteMarkdown: note.noteMarkdown, sectionId: note.target.sectionId,
            anchor: note.target.anchor, reportVersion: note.target.reportVersion })),
          activeSectionPointer: focusedSectionId, scrollToActiveSection: false, activeNoteId, canWriteNotes: !!notesApi && agent.memberRole !== "viewer" && !effectiveDeleted && !effectiveArchived,
          noteBusy: quickNoteBusy || notesLoading, noteCountBySection,
          onSelectHighlight: noteId => { setActiveNoteId(noteId); setFilterSectionId(null); selectTab("notes"); }, onCreateHighlight: createHighlight,
          onSelectionDismiss: () => { quickHighlightRetryRef.current = null; },
          onSelectionIntentReset: () => { quickHighlightRetryRef.current = null; },
          onAskSection, onDeriveResearch, onOpenSectionNotes,
          onAskSelection: (selectionAssistant || agent.onAskAgentAboutSection) && structuredReport?.version ? selection => {
            if (blocked() || archivedNow() || agent.memberRole === "viewer") return;
            const selected: StructuredReferenceChip = { ...reference(selection.blockPointer, selection.sectionTitle),
              id: identity("selected"), anchor: encodeReportSelectionAnchor(selection.blockPointer, selection.selectors) };
            if (selectionAssistant) selectionAssistant.openSelection(selected, selection.exact);
            else agent.onAskAgentAboutSection?.({ reference: selected,
              promptDraft: "请解释所选内容并核对证据。", quote: selection.exact });
          } : undefined }} />
        : item.id === "outline" ? structuredReport && !effectiveArchived && !effectiveDeleted ? <WorkbenchReportOutline report={structuredReport}
          initialFilters={outlineFilters.current} onFiltersChange={filters => { outlineFilters.current = filters; }}
          activeSectionPointer={focusedSectionId} noteCountBySection={noteCountBySection} onJumpToSection={jump}
          onAskSection={onAskSection} onDeriveResearch={onDeriveResearch} onOpenSectionNotes={onOpenSectionNotes} /> : unavailable
        : !effectiveDeleted && !editingNote && (notesLoading || (!!notesApi && notesLoadedForReportId !== reportId && !notesError)) ? <Notice>正在加载笔记…</Notice> : <WorkbenchNotesPanel notesApi={notesApi} reportId={reportId}
          reportVersion={structuredReport?.version} reportTitle={job.query} projectId={agent.projectId} memberRole={agent.memberRole}
          reportArchived={effectiveArchived} reportDeleted={effectiveDeleted} structuredReport={structuredReport} notes={visibleNotes} onNotesSync={syncNotes}
          structureState={effectiveArchived || effectiveDeleted || structuredReport ? undefined
            : !job.report?.json ? "missing" : structuredError ? "failed" : available ? "loading" : undefined}
          onRetryStructure={retryStructured}
          pendingDraft={pendingNoteDraft} onClearPendingDraft={() => setPendingNoteDraft(null)} filterSectionId={filterSectionId}
          onClearSectionFilter={() => setFilterSectionId(null)} activeNoteId={activeNoteId} onNotesChanged={agent.onNotesChanged} onAuthLost={fail}
          onEditorOpenChange={setEditingNote}
          onJumpToNote={(note, noteOnlySection) => { if (note.operation !== "upsert" || !note.target.sectionId) return;
            setActiveNoteId(note.noteId); jump(noteOnlySection ?? note.target.sectionId,
              noteOnlySection ? undefined : decodeReportSelectionAnchor(note.target.anchor)?.blockPointer); }} />)}
    </div>)}
  </>;
}
