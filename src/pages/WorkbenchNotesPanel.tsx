import { useLayoutEffect, useRef, useState } from "react";
import {
  AgentApiError, isAgentAbortError, isAgentAuthLoss, type AgentRole, type NoteColor, type NotesChangedEvent,
  type NotesClientLike, type PrivateNoteItem, type PrivateNoteUpsertEvent, type PrivateNoteWriteReceipt,
  type ReportNoteTarget,
} from "./workbench-agent-contracts";
import type { StructuredReportDocument } from "./workbench-report-model";
import { decodeReportSelectionAnchor, normalizeReportTargetForWrite, noteMatchesSectionScope, resolveHighlightInBlock, type CapturedReportSelection } from "./WorkbenchReportSelection";
import WorkbenchNoteEditor, { type NoteEditorDraft } from "./WorkbenchNoteEditor";
import { Notice, dateText } from "./workbench-ui";
import "./workbench-reader.css";

export const WORKBENCH_NOTES_SOURCE_APP = "workbench-web";
type UpsertNote = Extract<PrivateNoteItem, { operation: "upsert" }>;

function hasReportTarget(note: PrivateNoteItem): note is UpsertNote & { target: ReportNoteTarget } {
  return note.operation === "upsert" && typeof note.target.reportId === "string"
    && typeof note.target.sectionId === "string" && typeof note.target.anchor === "string";
}

export function evaluateNoteStatus(note: PrivateNoteItem, report: StructuredReportDocument | null | undefined,
  reportArchived: boolean): { status: "matched" | "note_only" | "archived_redacted" | "orphaned"; reason?: string; blockPointer?: string } {
  if (reportArchived) return { status: "archived_redacted" };
  if (note.operation !== "upsert" || !note.highlightText.trim()) return { status: "note_only" };
  if (!report) return { status: "matched", reason: "pending_structural_check" };
  if (!hasReportTarget(note)) return { status: "orphaned", reason: "unsupported_target" };
  if (note.target.reportId !== report.reportId) return { status: "orphaned", reason: "report_mismatch" };
  const decoded = decodeReportSelectionAnchor(note.target.anchor);
  const blockPointer = decoded?.blockPointer ?? note.target.sectionId;
  const resolution = resolveHighlightInBlock({
    blockPointer, blockText: report.blocksByPointer[blockPointer]?.canonicalText, highlightText: note.highlightText,
    anchor: note.target.anchor, noteReportVersion: note.target.reportVersion, currentReportVersion: report.version,
  });
  if (resolution.status === "orphaned") return { status: "orphaned", reason: resolution.reason };
  return { status: "matched", blockPointer };
}

export interface WorkbenchNotesPanelProps {
  notesApi?: NotesClientLike;
  reportId: string;
  reportVersion?: string;
  reportTitle?: string;
  projectId?: string;
  memberRole?: AgentRole;
  reportArchived: boolean;
  reportDeleted: boolean;
  structuredReport?: StructuredReportDocument | null;
  notes?: readonly PrivateNoteItem[];
  onNotesSync?: (notes: PrivateNoteItem[]) => void;
  pendingDraft?: { selection: CapturedReportSelection; color: NoteColor; seq: number } | null;
  onClearPendingDraft?: () => void;
  filterSectionId?: string | null;
  onClearSectionFilter?: () => void;
  activeNoteId?: string | null;
  onJumpToNote?: (note: PrivateNoteItem) => void;
  onNotesChanged?: (event: NotesChangedEvent) => void;
  onAuthLost?: (error: AgentApiError) => void;
}

type EditorSession = {
  key: string; externalNoteId: string; original: UpsertNote | null; target: ReportNoteTarget;
  highlightText: string; noteMarkdown: string; color: NoteColor; tags: string[]; targetLabel: string;
};
type UpsertRetry = { fingerprint: string; event: PrivateNoteUpsertEvent; idempotencyKey: string };

function identity(prefix: string): string {
  return `${prefix}-${globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`}`;
}
function maxIso(now: string, previous?: string): string {
  return previous && Date.parse(previous) > Date.parse(now) ? previous : now;
}
function redactNote(note: UpsertNote): UpsertNote {
  return hasReportTarget(note) ? { ...note, highlightText: "", target: { ...note.target, anchor: note.target.sectionId } }
    : { ...note, highlightText: "" };
}
function reportNotes(items: readonly PrivateNoteItem[], reportId: string, archived: boolean): UpsertNote[] {
  return items.filter((item): item is UpsertNote => hasReportTarget(item)
    && item.target.reportId === reportId && item.sourceApp === WORKBENCH_NOTES_SOURCE_APP)
    .map(item => archived ? redactNote(item) : item);
}
function checkReceipt(receipt: PrivateNoteWriteReceipt): void {
  if (receipt.status === "version_conflict" || receipt.status === "ignored_stale") {
    throw new AgentApiError("笔记版本已变化，请刷新最新笔记后重试。", "version_conflict", 409);
  }
  if (receipt.status === "source_deleted") throw new AgentApiError("报告已永久删除。", "source_deleted", 410);
  if (receipt.status === "report_archived") throw new AgentApiError("报告原文已归档。", "report_archived", 410);
}

// A report change unmounts the old request scope before the new report can render notes.
export default function WorkbenchNotesPanel(props: WorkbenchNotesPanelProps) {
  return <ReportNotesPanel key={JSON.stringify([props.reportId, props.projectId])} {...props} />;
}

function ReportNotesPanel(props: WorkbenchNotesPanelProps) {
  const { notesApi, reportId, reportVersion, reportTitle, projectId, memberRole, reportArchived, reportDeleted,
    structuredReport, notes, pendingDraft, filterSectionId, activeNoteId, onJumpToNote } = props;
  const [items, setItems] = useState<UpsertNote[]>(() => reportNotes(notes ?? [], reportId, reportArchived));
  const itemsRef = useRef(items);
  const [editor, setEditor] = useState<EditorSession | null>(null);
  const [sourceDeleted, setSourceDeleted] = useState(reportDeleted);
  const [archivedByApi, setArchivedByApi] = useState(false);
  const [authStopped, setAuthStopped] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [deleteConfirm, setDeleteConfirm] = useState<string | null>(null);
  const scope = useRef<AbortController | null>(null);
  const listRequest = useRef<AbortController | null>(null);
  const authBlocked = useRef(false);
  const deleted = useRef(reportDeleted || sourceDeleted);
  const archived = useRef(reportArchived || archivedByApi);
  const busyRef = useRef(false);
  const upsertRetry = useRef<UpsertRetry | null>(null);
  const deleteRetries = useRef(new Map<string, string>());
  const consumedDraft = useRef<number | null>(null);
  const latest = useRef(props);
  latest.current = props;
  deleted.current = reportDeleted || sourceDeleted;
  archived.current = reportArchived || archivedByApi;
  const effectiveArchived = reportArchived || archivedByApi;
  const canWrite = memberRole !== "viewer" && !reportDeleted && !sourceDeleted && !authStopped;

  function current(controller: AbortController): boolean {
    return scope.current === controller && !controller.signal.aborted && !authBlocked.current && !deleted.current;
  }
  function publish(next: readonly PrivateNoteItem[], notify = true) {
    const safe = reportNotes(next, reportId, archived.current);
    itemsRef.current = safe;
    setItems(safe);
    if (notify) latest.current.onNotesSync?.(safe);
    return safe;
  }
  function clearPrivateState() {
    itemsRef.current = [];
    setItems([]);
    setEditor(null);
    setDeleteConfirm(null);
    consumedDraft.current = null;
    upsertRetry.current = null;
    deleteRetries.current.clear();
    busyRef.current = false;
    setBusy(false);
    setLoading(false);
    setConflict(null);
    latest.current.onNotesSync?.([]);
    latest.current.onClearPendingDraft?.();
  }
  function handleError(cause: unknown, controller: AbortController) {
    if (isAgentAbortError(cause) || !current(controller)) return;
    if (cause instanceof AgentApiError) {
      if (cause.authLost || isAgentAuthLoss(cause.status, cause.code)) {
        authBlocked.current = true;
        controller.abort();
        listRequest.current?.abort();
        setAuthStopped(true);
        clearPrivateState();
        setError("登录状态已失效，请重新登录后读取笔记。");
        latest.current.onAuthLost?.(cause);
        return;
      }
      if (cause.status === 410 && cause.code === "source_deleted") {
        deleted.current = true;
        setSourceDeleted(true);
        controller.abort();
        listRequest.current?.abort();
        clearPrivateState();
        setError(null);
        return;
      }
      if (cause.status === 410 && cause.code === "report_archived") {
        archived.current = true;
        setArchivedByApi(true);
        listRequest.current?.abort();
        setLoading(false);
        publish(itemsRef.current);
        upsertRetry.current = null;
        setEditor(previous => previous ? { ...previous, highlightText: "",
          target: { ...previous.target, anchor: previous.target.sectionId },
          original: previous.original ? redactNote(previous.original) : null } : null);
        setError(null);
        return;
      }
      if (cause.status === 409 && cause.code === "version_conflict") {
        setConflict("笔记版本冲突：服务器已有更新，请刷新最新笔记后再保存或删除。");
      }
      setError(/[\u3400-\u9fff]/.test(cause.message) ? cause.message : "笔记请求失败，请重试。");
    } else setError("笔记请求失败，请重试。");
  }

  async function loadNotes(controller = scope.current): Promise<UpsertNote[] | null> {
    if (!notesApi || !controller || !current(controller)) return null;
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    setLoading(true);
    setError(null);
    try {
      const collected: PrivateNoteItem[] = [];
      const seen = new Set<string>();
      let cursor: string | undefined;
      do {
        const page = await notesApi.listItems({ reportId, projectId, sourceApp: WORKBENCH_NOTES_SOURCE_APP,
          ...(cursor ? { cursor } : {}) }, request.signal);
        if (!current(controller) || request.signal.aborted || listRequest.current !== request) return null;
        collected.push(...page.items);
        cursor = page.hasMore && page.nextCursor ? page.nextCursor : undefined;
        if (cursor && seen.has(cursor)) throw new Error("Repeated notes cursor");
        if (cursor) seen.add(cursor);
      } while (cursor);
      return publish(collected);
    } catch (cause) {
      if (!request.signal.aborted && listRequest.current === request) handleError(cause, controller);
      return null;
    } finally {
      if (scope.current === controller && listRequest.current === request) {
        listRequest.current = null;
        setLoading(false);
      }
    }
  }

  useLayoutEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    consumedDraft.current = null;
    authBlocked.current = false;
    setAuthStopped(false);
    setError(null);
    setConflict(null);
    setEditor(null);
    setDeleteConfirm(null);
    busyRef.current = false;
    setBusy(false);
    if (reportDeleted || deleted.current) {
      deleted.current = true;
      setSourceDeleted(true);
      clearPrivateState();
    } else {
      publish(latest.current.notes ?? [], false);
      if (latest.current.notes === undefined) void loadNotes(controller);
    }
    return () => {
      controller.abort();
      listRequest.current?.abort();
      listRequest.current = null;
      if (scope.current === controller) scope.current = null;
      itemsRef.current = [];
      upsertRetry.current = null;
      deleteRetries.current.clear();
      if (latest.current.notes === undefined) {
        latest.current.onNotesSync?.([]);
        latest.current.onClearPendingDraft?.();
      }
    };
  }, [notesApi, reportDeleted]);

  useLayoutEffect(() => {
    if (authBlocked.current || deleted.current) return;
    if (notes) publish(notes, archived.current && notes.some(note => note.operation === "upsert" && !!note.highlightText));
  }, [notes]);

  useLayoutEffect(() => {
    if (!effectiveArchived || authBlocked.current || deleted.current) return;
    publish(itemsRef.current);
    upsertRetry.current = null;
    setEditor(previous => previous ? { ...previous, highlightText: "",
      target: { ...previous.target, anchor: previous.target.sectionId },
      original: previous.original ? redactNote(previous.original) : null } : null);
  }, [effectiveArchived]);

  useLayoutEffect(() => {
    if (!pendingDraft || consumedDraft.current === pendingDraft.seq) return;
    if (busyRef.current) return;
    consumedDraft.current = pendingDraft.seq;
    if (canWrite && notesApi && !authBlocked.current && !deleted.current) {
      const selection = pendingDraft.selection;
      const target: ReportNoteTarget = { reportId, sectionId: selection.sectionPointer,
        anchor: effectiveArchived ? selection.sectionPointer : selection.anchor, reportVersion, title: reportTitle };
      setEditor({ key: identity("editor"), externalNoteId: identity("note"), original: null, target,
        highlightText: effectiveArchived ? "" : selection.exact, noteMarkdown: "", color: pendingDraft.color, tags: [],
        targetLabel: selection.sectionTitle || selection.sectionPointer });
      upsertRetry.current = null;
      setError(null);
      setConflict(null);
    }
    latest.current.onClearPendingDraft?.();
  }, [pendingDraft, canWrite, notesApi, effectiveArchived, busy]);

  function beginCreate() {
    if (!canWrite || !notesApi || busyRef.current || authBlocked.current) return;
    const sectionId = filterSectionId ?? "/abstract";
    setEditor({ key: identity("editor"), externalNoteId: identity("note"), original: null,
      target: { reportId, sectionId, anchor: sectionId || reportId, reportVersion, title: reportTitle },
      highlightText: "", noteMarkdown: "", color: "none", tags: [], targetLabel: sectionId || reportTitle || reportId });
    upsertRetry.current = null;
    setError(null);
    setConflict(null);
    setDeleteConfirm(null);
  }
  function beginEdit(note: UpsertNote) {
    if (!canWrite || !notesApi || busyRef.current || !hasReportTarget(note)) return;
    setEditor({ key: identity("editor"), externalNoteId: note.externalNoteId, original: note,
      target: effectiveArchived ? { ...note.target, anchor: note.target.sectionId } : note.target,
      highlightText: effectiveArchived ? "" : note.highlightText, noteMarkdown: note.noteMarkdown,
      color: note.color, tags: [...note.tags], targetLabel: note.target.sectionId });
    upsertRetry.current = null;
    setError(null);
    setConflict(null);
    setDeleteConfirm(null);
  }

  async function saveNote(draft: NoteEditorDraft) {
    const controller = scope.current;
    if (!editor || !canWrite || !notesApi || !controller || !current(controller) || busyRef.current) return;
    const highlightText = archived.current ? "" : draft.highlightText;
    if ((!highlightText.trim() && !draft.noteMarkdown.trim()) || (archived.current && !draft.noteMarkdown.trim())) {
      setError("请填写非空的自写笔记正文。"); return;
    }
    const target = normalizeReportTargetForWrite(editor.target, structuredReport, archived.current);
    const fingerprint = JSON.stringify({ externalNoteId: editor.externalNoteId, version: editor.original?.version ?? 0,
      target, highlightText, noteMarkdown: draft.noteMarkdown, color: draft.color, tags: draft.tags, projectId });
    if (upsertRetry.current?.fingerprint !== fingerprint) {
      const now = new Date().toISOString();
      upsertRetry.current = { fingerprint, idempotencyKey: identity("note-upsert"), event: {
        externalNoteId: editor.externalNoteId, sourceApp: WORKBENCH_NOTES_SOURCE_APP,
        version: (editor.original?.version ?? 0) + 1, visibility: "private", operation: "upsert", projectId, target,
        highlightText, noteMarkdown: draft.noteMarkdown, tags: [...draft.tags], color: draft.color,
        createdAt: editor.original?.createdAt ?? now, updatedAt: maxIso(now, editor.original?.updatedAt),
      } };
    }
    const retry = upsertRetry.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    listRequest.current?.abort();
    try {
      const receipt = await notesApi.upsertItem(retry.event, { idempotencyKey: retry.idempotencyKey, signal: controller.signal });
      if (!current(controller)) return;
      checkReceipt(receipt);
      const updated: UpsertNote = { ...retry.event, version: receipt.version,
        noteId: receipt.noteId ?? editor.original?.noteId ?? editor.externalNoteId, indexState: receipt.indexState };
      publish([...itemsRef.current.filter(item => item.externalNoteId !== updated.externalNoteId), updated]);
      setEditor(null);
      setConflict(null);
      upsertRetry.current = null;
      latest.current.onNotesChanged?.({ action: "upsert", reportId, projectId, noteId: updated.noteId, externalNoteId: updated.externalNoteId });
    } catch (cause) { handleError(cause, controller); }
    finally { if (current(controller)) { busyRef.current = false; setBusy(false); } }
  }

  async function deleteNote(note: UpsertNote) {
    const controller = scope.current;
    if (!notesApi || !controller || !current(controller) || busyRef.current) return;
    const retryId = JSON.stringify([note.sourceApp, note.externalNoteId, note.version + 1]);
    const idempotencyKey = deleteRetries.current.get(retryId) ?? identity("note-delete");
    deleteRetries.current.set(retryId, idempotencyKey);
    busyRef.current = true;
    setBusy(true);
    setError(null);
    listRequest.current?.abort();
    try {
      const receipt = await notesApi.deleteItem({ externalNoteId: note.externalNoteId, sourceApp: note.sourceApp,
        version: note.version + 1 }, { idempotencyKey, signal: controller.signal });
      if (!current(controller)) return;
      checkReceipt(receipt);
      publish(itemsRef.current.filter(item => item.externalNoteId !== note.externalNoteId));
      if (editor?.externalNoteId === note.externalNoteId) { setEditor(null); upsertRetry.current = null; }
      setDeleteConfirm(null);
      setConflict(null);
      deleteRetries.current.delete(retryId);
      latest.current.onNotesChanged?.({ action: "delete", reportId, projectId, noteId: note.noteId, externalNoteId: note.externalNoteId });
    } catch (cause) { handleError(cause, controller); }
    finally { if (current(controller)) { busyRef.current = false; setBusy(false); } }
  }

  async function refreshLatest() {
    if (busyRef.current) return;
    const refreshed = await loadNotes();
    if (!refreshed) return;
    setConflict(null);
    setDeleteConfirm(null);
    deleteRetries.current.clear();
    upsertRetry.current = null;
    if (editor?.original) {
      const updated = refreshed.find(item => item.externalNoteId === editor.externalNoteId);
      if (updated) beginEdit(updated);
      else setEditor(null);
    }
  }

  if (reportDeleted || sourceDeleted) return <section className="wb-notes-panel" aria-label="笔记">
    <Notice error>报告已永久删除，无法继续读取或写入笔记。</Notice>
  </section>;
  if (authStopped) return <section className="wb-notes-panel" aria-label="笔记"><Notice error>{error}</Notice></section>;

  const visible = items.filter(note => !filterSectionId || noteMatchesSectionScope(note, filterSectionId));
  return <section className="wb-notes-panel" aria-label="笔记" aria-busy={busy || loading}>
    <h3>笔记</h3>
    {memberRole === "viewer" && <Notice>只读角色 (Viewer)：可查看或删除本人已有笔记，不可新建或编辑</Notice>}
    {effectiveArchived && <div className="wb-reader-archived" role="status"><strong>原文已归档</strong>
      <p>原文已满 30 天归档，已隐藏原文摘录，保留你的自写笔记。</p></div>}
    {!notesApi && <Notice>笔记服务尚未连接，当前仅可查看已有笔记。</Notice>}
    {filterSectionId && <p>当前章节：<code>{filterSectionId}</code> {props.onClearSectionFilter && <button type="button" onClick={props.onClearSectionFilter}>清除章节筛选</button>}</p>}
    <div className="wb-note-actions">
      {canWrite && <button type="button" disabled={!notesApi || busy || loading} onClick={beginCreate}>新建笔记</button>}
      {notesApi && !conflict && <button type="button" disabled={busy || loading} onClick={() => { void refreshLatest(); }}>刷新最新笔记</button>}
    </div>
    {loading && <Notice>正在加载笔记…</Notice>}
    {error && <Notice error>{error}</Notice>}
    {conflict && <Notice error><p>{conflict}</p><button type="button" disabled={busy || loading}
      onClick={() => { void refreshLatest(); }}>刷新最新笔记</button></Notice>}
    {editor && canWrite && <WorkbenchNoteEditor key={editor.key} mode={editor.original ? "edit" : "create"}
      initialHighlightText={effectiveArchived ? "" : editor.highlightText} initialNoteMarkdown={editor.noteMarkdown}
      initialColor={editor.color} initialTags={editor.tags} targetLabel={editor.targetLabel} archived={effectiveArchived}
      canWrite={canWrite} busy={busy || loading} error={error} conflictMessage={conflict}
      onReloadLatest={() => { void refreshLatest(); }} onSubmit={saveNote}
      onCancel={() => { setEditor(null); upsertRetry.current = null; setError(null); setConflict(null); }} />}
    {visible.map(note => {
      const status = evaluateNoteStatus(note, structuredReport, effectiveArchived);
      const orphaned = status.status === "orphaned";
      return <article key={note.externalNoteId} className={`wb-note-card${orphaned ? " wb-note-orphaned" : ""}${activeNoteId === note.noteId || activeNoteId === note.externalNoteId ? " wb-hl-active" : ""}`}
        aria-label="私有笔记" data-note-id={note.noteId}>
        {!effectiveArchived && <>
          {orphaned && <p className="wb-note-status" title={status.reason}>定位失效 (orphaned)</p>}
          {orphaned && <p>原文位置已变化或版本不匹配，保留笔记内容但不猜测高亮位置。</p>}
          {note.highlightText && <blockquote>{note.highlightText}</blockquote>}
        </>}
        {note.noteMarkdown && <p>{note.noteMarkdown}</p>}
        {note.tags.length > 0 && <ul className="wb-note-tags" aria-label="标签">{note.tags.map((tag, index) => <li key={`${index}:${tag}`}>{tag}</li>)}</ul>}
        <small>创建：{dateText(note.createdAt)} · 更新：{dateText(note.updatedAt)}</small>
        <div className="wb-note-actions">
          {!effectiveArchived && !orphaned && onJumpToNote && <button type="button" onClick={() => onJumpToNote(note)}>跳转原文</button>}
          {canWrite && <button type="button" disabled={!notesApi || busy || loading} onClick={() => beginEdit(note)}>编辑</button>}
          <button type="button" disabled={!notesApi || busy || loading} onClick={() => setDeleteConfirm(note.externalNoteId)}>删除</button>
        </div>
        {deleteConfirm === note.externalNoteId && <div role="group" aria-label="确认删除笔记">
          <p>确认删除这条本人私有笔记？</p>
          <button type="button" disabled={busy || loading} onClick={() => { void deleteNote(note); }}>确认删除</button>
          <button type="button" disabled={busy} onClick={() => setDeleteConfirm(null)}>取消删除</button>
        </div>}
      </article>;
    })}
    {!loading && visible.length === 0 && <p>{filterSectionId ? "当前章节暂无笔记。" : "暂无私有笔记。"}</p>}
  </section>;
}
