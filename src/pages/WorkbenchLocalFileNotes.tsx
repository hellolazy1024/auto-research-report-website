import { useEffect, useRef, useState } from "react";
import type { NotesClientLike, PrivateNoteItem, PrivateNoteUpsertEvent, NoteQuota } from "./workbench-agent-contracts";
import { AgentApiError, isAgentAbortError } from "./workbench-agent-contracts";
import type { LocalFileAnchor, LocalFileContext, LocalFileNoteTarget, LocalFileSegment } from "./workbench-local-files-types";
import WorkbenchNoteEditor, { type NoteEditorDraft } from "./WorkbenchNoteEditor";
import OriginalNotesDrawer from "./OriginalNotesDrawer";
import { checkPublicNoteSize, explainNotesError, newPublicNoteId, PUBLIC_NOTES_SOURCE_APP, receiptProblem, sliceCodePoints } from "./public-notes-model";

type FileNote = PrivateNoteItem & PrivateNoteUpsertEvent & { target: LocalFileNoteTarget };
export interface LocalFileNotesProps {
  notesApi: NotesClientLike; fileId: string; context: LocalFileContext; canWrite: boolean; title: string;
  open: boolean; disabled?: boolean; onOpenChange: (open: boolean) => void; toolbar?: HTMLElement | null; onSelectionHandled: () => void;
  selection?: { segment: LocalFileSegment; text: string; start: number; end: number; textSelection?: { start: number; end: number }; nonce: number };
  onUnavailable: (cause: unknown) => void; onJump: (anchor: LocalFileAnchor, sessionId?: string) => void; onSaved: () => void;
}
export default function WorkbenchLocalFileNotes({ notesApi, fileId, context, canWrite, title, open, disabled, onOpenChange, toolbar, onSelectionHandled, selection, onUnavailable, onJump, onSaved }: LocalFileNotesProps) {
  const [items, setItems] = useState<FileNote[]>([]), [cursor, setCursor] = useState<string | null>(null), [pageCursor, setPageCursor] = useState<string>(), [revision, setRevision] = useState(0);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [conflict, setConflict] = useState(""), [quota, setQuota] = useState<NoteQuota>();
  const [editor, setEditor] = useState<{ id: string; target: LocalFileNoteTarget; highlight: string; original?: FileNote }>();
  const retry = useRef<{ fingerprint: string; key: string; event: PrivateNoteUpsertEvent } | undefined>(undefined), writes = useRef(new AbortController()), requestEpoch = useRef(0);
  const callbacks = useRef({ onUnavailable, onSelectionHandled }); callbacks.current = { onUnavailable, onSelectionHandled };
  const contextKey = JSON.stringify(context);
  function failure(cause: unknown) {
    setError(explainNotesError(cause));
    if (cause instanceof AgentApiError && ([401, 403, 404, 410].includes(cause.status) || cause.code === "source_deleted")) {
      setItems([]); setEditor(undefined); retry.current = undefined; callbacks.current.onUnavailable(cause);
    }
  }
  useEffect(() => {
    writes.current = new AbortController(); setEditor(undefined); setItems([]); setPageCursor(undefined); setCursor(null); setError("");
    return () => { writes.current.abort(); retry.current = undefined; requestEpoch.current++; };
  }, [fileId, contextKey]);
  useEffect(() => {
    if (!selection || !canWrite || !context.sessionId) return;
    setEditor({ id: newPublicNoteId(), target: { fileId, parseVersion: selection.segment.parseVersion, locationId: selection.segment.locationId, sessionId: context.sessionId,
      ...(selection.textSelection ? { textSelection: selection.textSelection } : selection.text ? { selection: { start: selection.start, end: selection.end } } : {}), title }, highlight: selection.text });
    retry.current = undefined; setError(""); setConflict(""); onOpenChange(true);
  }, [selection, fileId, contextKey, canWrite, title]);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController(); setLoading(true); setError("");
    void notesApi.listItems({ fileId, sessionId: context.sessionId, limit: 20, cursor: pageCursor }, controller.signal).then(page => {
      if (controller.signal.aborted) return;
      setItems(page.items.filter((note): note is FileNote => note.operation === "upsert" && "fileId" in note.target && note.target.fileId === fileId));
      setCursor(page.hasMore ? page.nextCursor : null); setQuota(page.quota);
    }).catch(cause => { if (!controller.signal.aborted && !isAgentAbortError(cause)) failure(cause); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [notesApi, fileId, contextKey, open, pageCursor, revision]);
  function close() { requestEpoch.current++; writes.current.abort(); writes.current = new AbortController(); setBusy(false); setEditor(undefined); retry.current = undefined; setError(""); setConflict(""); callbacks.current.onSelectionHandled(); onOpenChange(false); }
  async function save(draft: NoteEditorDraft) {
    if (!editor || busy || !canWrite) return;
    const fingerprint = JSON.stringify([editor.id, editor.original?.version, draft, editor.target]);
    if (retry.current?.fingerprint !== fingerprint) {
      const now = new Date().toISOString();
      retry.current = { fingerprint, key: crypto.randomUUID(), event: { externalNoteId: editor.id, sourceApp: editor.original?.sourceApp || PUBLIC_NOTES_SOURCE_APP, operation: "upsert", visibility: "private", version: (editor.original?.version ?? 0) + 1,
        target: editor.target, highlightText: editor.highlight, noteMarkdown: draft.noteMarkdown, color: draft.color, tags: draft.tags, createdAt: editor.original?.createdAt || now, updatedAt: now } };
    }
    const sizeProblem = checkPublicNoteSize(retry.current.event);
    if (sizeProblem) { setError(sizeProblem); return; }
    setBusy(true); setError(""); setConflict(""); const controller = writes.current, epoch = requestEpoch.current;
    try {
      const receipt = await notesApi.upsertItem(retry.current.event, { idempotencyKey: retry.current.key, signal: controller.signal });
      if (controller.signal.aborted || epoch !== requestEpoch.current) return;
      if (receipt.status === "version_conflict") { setConflict("这条笔记已在别处更新，请加载最新服务器版本后重新编辑。"); return; }
      const problem = receiptProblem(receipt); if (problem) { setError(problem); return; }
      setEditor(undefined); retry.current = undefined; callbacks.current.onSelectionHandled(); setRevision(value => value + 1); onSaved();
    } catch (cause) { if (!controller.signal.aborted && epoch === requestEpoch.current) failure(cause); }
    finally { if (!controller.signal.aborted && epoch === requestEpoch.current) setBusy(false); }
  }
  async function remove(note: FileNote) {
    if (busy || !canWrite || !window.confirm("删除这条笔记？")) return;
    setBusy(true); setError(""); const controller = writes.current;
    try {
      const receipt = await notesApi.deleteItem({ externalNoteId: note.externalNoteId, sourceApp: note.sourceApp, version: note.version + 1 }, { idempotencyKey: `file-note-delete:${note.noteId}:${note.version + 1}`, signal: controller.signal });
      if (!controller.signal.aborted) { const problem = receiptProblem(receipt); if (problem) setError(problem); else { setRevision(value => value + 1); onSaved(); } }
    } catch (cause) { if (!controller.signal.aborted) failure(cause); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <OriginalNotesDrawer open={open} onOpen={() => onOpenChange(true)} onClose={close} onCollapse={() => onOpenChange(false)}
    disabled={disabled} onEscape={editor && !busy ? () => { setEditor(undefined); retry.current = undefined; callbacks.current.onSelectionHandled(); setError(""); } : close} subtitle={title} count={items.length} inline triggerContainer={toolbar}>
    {quota && <p className="public-notes-empty" role="status">本人笔记 {quota.used} / {quota.limit} 条</p>}
    {editor ? <WorkbenchNoteEditor key={editor.id} mode={editor.original ? "edit" : "create"} initialHighlightText={editor.highlight}
      initialNoteMarkdown={editor.original?.noteMarkdown || ""} initialTags={editor.original?.tags || []} initialColor={editor.original?.color || "yellow"}
      targetLabel={title} archived={false} canWrite={canWrite} busy={busy} error={error} conflictMessage={conflict}
      onReloadLatest={() => { setEditor(undefined); retry.current = undefined; setConflict(""); callbacks.current.onSelectionHandled(); setRevision(value => value + 1); }}
      onSubmit={save} onCancel={() => { setEditor(undefined); retry.current = undefined; callbacks.current.onSelectionHandled(); setError(""); }} />
      : <div className="public-notes-body">
        {loading && <p className="public-notes-empty" role="status">正在加载笔记…</p>}{error && <p className="public-notes-error" role="alert">{error}</p>}
        {!context.sessionId && <p className="public-notes-empty">请从可使用此文件的对话打开，选中文字添加笔记。</p>}
        {!loading && !error && !items.length && <p className="public-notes-empty">当前没有笔记。选中正文文字后点「添加笔记」。</p>}
        <ul className="public-notes-list">{items.map(note => {
          const available = !note.sourceDeleted && !note.sourceUnavailable && (!note.sourceState || note.sourceState === "available");
          return <li className="public-notes-item" key={note.noteId} data-color={note.color}>
            {available ? note.highlightText && <blockquote>{sliceCodePoints(note.highlightText, 160)}</blockquote> : <p>{note.sourceState === "deleted" || note.sourceDeleted ? "来源已删除" : "当前范围已不可用"}</p>}
            {note.noteMarkdown && <p className="public-notes-note">{note.noteMarkdown}</p>}
            <div className="public-notes-meta">{note.tags?.map(tag => <span className="public-notes-tag" key={tag}>#{tag}</span>)}<time>{note.updatedAt?.slice(0, 10)}</time></div>
            <div className="public-notes-actions">
              {available && <button type="button" onClick={() => onJump(note.target, note.target.sessionId)}>查看原文</button>}
              {canWrite && available && <button type="button" disabled={busy} onClick={() => { setEditor({ id: note.externalNoteId, target: note.target, highlight: note.highlightText, original: note }); retry.current = undefined; setError(""); }}>编辑</button>}
              {canWrite && <button type="button" disabled={busy} onClick={() => void remove(note)}>删除</button>}
            </div>
          </li>;
        })}</ul>
        <div className="public-notes-actions">{pageCursor && <button type="button" disabled={busy || loading} onClick={() => setPageCursor(undefined)}>返回第一页笔记</button>}{cursor && <button type="button" disabled={busy || loading} onClick={() => setPageCursor(cursor)}>下一页笔记</button>}</div>
      </div>}
  </OriginalNotesDrawer>;
}
