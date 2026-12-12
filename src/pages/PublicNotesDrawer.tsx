import OriginalNotesDrawer from "./OriginalNotesDrawer";
import WorkbenchLocalFileNotes, { type LocalFileNotesProps } from "./WorkbenchLocalFileNotes";
import { loadPublicNotes } from "./public-notes-load";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import WorkbenchNoteEditor, { type NoteEditorDraft } from "./WorkbenchNoteEditor";
import { useWorkbenchSession } from "./WorkbenchSession";
import { workbenchLoginEntry } from "./workbench-api";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import {
  AgentApiError,
  isAgentAbortError,
  type PrivateNoteItem,
} from "./workbench-agent-contracts";
import { publicSelectionPath, sourceIdentity, type PublicSelection, type PublicSource, type PublicTarget } from "./public-content-source";
import {
  PUBLIC_NOTES_SOURCE_APP,
  buildPublicNoteUpsert,
  checkPublicNoteSize,
  explainNotesError,
  groupPublicNotes,
  newPublicNoteId,
  publicNoteView,
  receiptProblem,
  sliceCodePoints,
  type PublicNoteView,
} from "./public-notes-model";
import "./public-notes-drawer.css";

export interface PublicNotesDrawerProps {
  source: PublicSource;
  /** A fresh selection captured by PublicContentSelection; creates a new note. */
  selection: PublicSelection | null;
  /** Called after the drawer consumes or discards the pending selection. */
  onSelectionHandled: () => void;
  /** In-article markers asked for these notes: one opens the editor, several open the paragraph list. */
  requestedNotes?: string[] | null;
  onRequestedNotesHandled?: () => void;
}

interface FocusGroup {
  ids: string[];
  anchor: string;
}

interface EditorState {
  mode: "create" | "edit";
  externalNoteId: string;
  createdAt: string;
  version: number;
  idempotencyKey: string;
  updatedAt: string;
  /** Draft signature the current key/updatedAt were minted for; "" means "mint on save". */
  attemptSig: string;
  target: PublicTarget;
  highlightText: string;
  draft: NoteEditorDraft;
}

function noteHref(view: PublicNoteView): string | undefined {
  try {
    return `#${publicSelectionPath({ dailyReportId: view.dailyReportId, anchor: view.anchor, ...(view.title ? { title: view.title } : {}) })}`;
  } catch {
    return undefined;
  }
}

function freshKey(externalNoteId: string, version: number): string {
  return `pub-note-${externalNoteId}-${version}-${Date.now()}`;
}

function PublicSourceNotesDrawer({ source, selection, onSelectionHandled, requestedNotes, onRequestedNotesHandled }: PublicNotesDrawerProps) {
  const enabled = import.meta.env.VITE_WORKBENCH_MODE === "enabled";
  const identity = useMemo(() => {
    try {
      return sourceIdentity(source);
    } catch {
      return null;
    }
  }, [source.kind, source.id, source.version, source.surface]);
  const state = useWorkbenchSession();
  const session = state?.session ?? null;
  // The session provider may hand back a fresh wrapper object on every render; keep
  // the client in a ref so callbacks stay stable and effects do not re-subscribe.
  const apiRef = useRef<WorkbenchNotesApi | null>(null);
  apiRef.current = state ? new WorkbenchNotesApi(state.api) : null;
  const login = workbenchLoginEntry(import.meta.env.VITE_WORKBENCH_ORIGIN);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<PrivateNoteItem[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [quota, setQuota] = useState<import("./workbench-agent-contracts").NoteQuota>();
  const [loading, setLoading] = useState(false);
  const [loadedOnce, setLoadedOnce] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [focusGroup, setFocusGroup] = useState<FocusGroup | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const listAbort = useRef<AbortController | null>(null);
  const saveAbort = useRef<AbortController | null>(null);
  const saveToken = useRef(0);
  const groups = useMemo(() => groupPublicNotes(items, identity ?? ""), [items, identity]);
  const visibleNotes = useMemo(() => {
    if (!focusGroup) return groups.current;
    const ids = new Set(focusGroup.ids);
    return groups.current.filter((view) => ids.has(view.externalNoteId));
  }, [focusGroup, groups]);
  const canWrite = Boolean(session && session.member.role !== "viewer");

  const fetchAll = useCallback(async (signal?: AbortSignal) => {
    const client = apiRef.current;
    if (!client || !session) return { items: [] as PrivateNoteItem[], quota: undefined, truncated: false };
    return loadPublicNotes(client, signal);
  }, [session?.member.user_id, session?.member.authz_version, Boolean(session)]);

  const load = useCallback(async () => {
    if (!apiRef.current || !session) return;
    listAbort.current?.abort();
    const controller = new AbortController();
    listAbort.current = controller;
    setLoading(true);
    setError(null);
    try {
      const result = await fetchAll(controller.signal);
      if (!controller.signal.aborted) {
        setItems(result.items);
        setTruncated(result.truncated); setQuota(result.quota);
        setLoadedOnce(true);
      }
    } catch (caught) {
      if (!isAgentAbortError(caught) && !controller.signal.aborted) setError(explainNotesError(caught));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [fetchAll]);

  // A document/version switch never carries an editor, request or selection across.
  useEffect(() => {
    saveToken.current += 1;
    saveAbort.current?.abort();
    setEditor(null);
    setFocusGroup(null);
    setError(null);
    setConflict(null);
    setItems([]); setQuota(undefined); setLoadedOnce(false); setTruncated(false); setBusy(false); setDeleting(null);
    listAbort.current?.abort();
  }, [identity, session?.member.user_id, session?.member.authz_version]);

  // A new capture always opens the drawer in create mode, even while a list is already open.
  useEffect(() => {
    if (!selection || selection.target.dailyReportId !== identity) return;
    saveToken.current += 1;
    saveAbort.current?.abort();
    setOpen(true); setBusy(false); setDeleting(null);
    setError(null);
    setConflict(null);
    setEditor({
      mode: "create",
      externalNoteId: newPublicNoteId(),
      createdAt: new Date().toISOString(),
      version: 1,
      idempotencyKey: "",
      updatedAt: "",
      attemptSig: "",
      target: selection.target,
      highlightText: selection.highlightText,
      draft: { highlightText: selection.highlightText, noteMarkdown: "", color: "yellow", tags: [] },
    });
  }, [selection, identity]);

  const clearMemoryRef = useRef(state?.onClearMemory);
  clearMemoryRef.current = state?.onClearMemory;

  useEffect(() => {
    const clear = () => {
      saveToken.current += 1;
      saveAbort.current?.abort();
      listAbort.current?.abort();
      setItems([]);
      setEditor(null);
      setError(null);
      setConflict(null); setFocusGroup(null); setLoadedOnce(false); setTruncated(false); setLoading(false); setBusy(false); setDeleting(null); setOpen(false);
      onSelectionHandled(); onRequestedNotesHandled?.();
    };
    const unsubscribe = clearMemoryRef.current?.(clear);
    return () => { unsubscribe?.(); saveToken.current++; saveAbort.current?.abort(); listAbort.current?.abort(); };
  }, [session?.member.user_id, session?.member.authz_version]);

  useEffect(() => {
    if (!open) return;
    void load();
    return () => listAbort.current?.abort();
  }, [open, load, identity]);

  const close = useCallback(() => {
    saveToken.current += 1;
    saveAbort.current?.abort();
    listAbort.current?.abort();
    setOpen(false); setBusy(false); setLoading(false); setDeleting(null);
    setEditor(null);
    setFocusGroup(null);
    setError(null);
    setConflict(null);
    if (selection) onSelectionHandled();
  }, [selection, onSelectionHandled]);

  const recoverConflict = useCallback(async (externalNoteId: string, token: number) => {
    try {
      const result = await fetchAll();
      if (token !== saveToken.current) return;
      setItems(result.items);
      setTruncated(result.truncated); setQuota(result.quota);
      const latest = result.items
        .map((item) => publicNoteView(item))
        .find((view): view is PublicNoteView => view?.externalNoteId === externalNoteId);
      if (!latest) {
        setConflict("这条笔记已在别处被删除，没有可恢复的版本。");
        return;
      }
      setEditor((previous) => previous && previous.externalNoteId === externalNoteId
        ? {
          ...previous,
          version: latest.version + 1,
          idempotencyKey: "",
          updatedAt: "",
          attemptSig: "",
        }
        : previous);
      setConflict("这条笔记已在别处更新。已读取最新记录，确认内容后可再次保存。");
    } catch (caught) {
      if (token === saveToken.current) setError(explainNotesError(caught));
    }
  }, [fetchAll]);

  const startEdit = useCallback((view: PublicNoteView) => {
    saveToken.current += 1;
    saveAbort.current?.abort(); setBusy(false); setDeleting(null);
    setError(null);
    setConflict(null);
    setOpen(true);
    setEditor({
      mode: "edit",
      externalNoteId: view.externalNoteId,
      createdAt: view.createdAt,
      version: view.version + 1,
      idempotencyKey: "",
      updatedAt: "",
      attemptSig: "",
      target: { dailyReportId: view.dailyReportId, anchor: view.anchor, ...(view.title ? { title: view.title } : {}) },
      highlightText: view.highlightText,
      draft: { highlightText: view.highlightText, noteMarkdown: view.noteMarkdown, color: view.color, tags: [...view.tags] },
    });
  }, []);

  // In-article markers: one note opens the editor, several open that paragraph's list.
  useEffect(() => {
    if (!requestedNotes || requestedNotes.length === 0) return;
    setOpen(true);
    if (!loadedOnce) return;
    const requested = new Set(requestedNotes);
    const matches = items
      .map((item) => publicNoteView(item))
      .filter((view): view is PublicNoteView => view !== null && requested.has(view.externalNoteId));
    if (requestedNotes.length === 1) {
      if (matches[0]) startEdit(matches[0]);
    } else if (matches.length > 0) {
      setEditor(null);
      setFocusGroup({ ids: requestedNotes, anchor: matches[0].anchor });
    }
    onRequestedNotesHandled?.();
  }, [requestedNotes, items, loadedOnce, startEdit, onRequestedNotesHandled]);

  const save = useCallback(async (draft: NoteEditorDraft) => {    const client = apiRef.current;
    if (!client || !editor) return;
    const token = saveToken.current + 1;
    saveToken.current = token;
    saveAbort.current?.abort();
    const controller = new AbortController();
    saveAbort.current = controller;

    const noteMarkdown = draft.noteMarkdown.trim();
    const sig = JSON.stringify([noteMarkdown, draft.color, draft.tags]);
    const reuseAttempt = editor.attemptSig === sig && Boolean(editor.idempotencyKey) && Boolean(editor.updatedAt);
    const idempotencyKey = reuseAttempt ? editor.idempotencyKey : freshKey(editor.externalNoteId, editor.version);
    const updatedAt = reuseAttempt ? editor.updatedAt : new Date().toISOString();
    const event = buildPublicNoteUpsert({
      externalNoteId: editor.externalNoteId,
      version: editor.version,
      createdAt: editor.createdAt,
      updatedAt,
      target: editor.target,
      highlightText: editor.highlightText,
      draft: { noteMarkdown, color: draft.color, tags: draft.tags },
    });
    const sizeProblem = checkPublicNoteSize(event);
    if (sizeProblem) {
      setError(sizeProblem);
      return;
    }
    setEditor((previous) => previous && previous.externalNoteId === editor.externalNoteId
      ? { ...previous, idempotencyKey, updatedAt, attemptSig: sig }
      : previous);
    setBusy(true);
    setError(null);
    setConflict(null);
    try {
      const receipt = await client.upsertItem(event, { idempotencyKey, signal: controller.signal });
      if (token !== saveToken.current) return;
      const problem = receiptProblem(receipt);
      if (problem) {
        setError(problem);
        return;
      }
      setEditor(null);
      onSelectionHandled();
      await load();
      if (token === saveToken.current) window.dispatchEvent(new Event("public-notes-changed"));
    } catch (caught) {
      if (token !== saveToken.current || isAgentAbortError(caught)) return;
      if (caught instanceof AgentApiError && caught.status === 409) {
        await recoverConflict(editor.externalNoteId, token);
        return;
      }
      setError(explainNotesError(caught));
    } finally {
      if (token === saveToken.current) setBusy(false);
    }
  }, [editor, load, onSelectionHandled, recoverConflict]);

  const reloadLatest = useCallback(() => {
    if (!editor) return;
    const token = saveToken.current;
    setBusy(true);
    void recoverConflict(editor.externalNoteId, token).finally(() => {
      if (token === saveToken.current) setBusy(false);
    });
  }, [editor, recoverConflict]);

  const remove = useCallback(async (view: PublicNoteView) => {
    const client = apiRef.current;
    if (!client || !window.confirm("删除这条笔记？")) return;
    const token = ++saveToken.current;
    saveAbort.current?.abort(); const controller=new AbortController(); saveAbort.current=controller;
    setDeleting(view.externalNoteId);
    setError(null);
    setConflict(null);
    try {
      const receipt = await client.deleteItem(
        { externalNoteId: view.externalNoteId, sourceApp: PUBLIC_NOTES_SOURCE_APP, version: view.version + 1 },
        { idempotencyKey: `pub-note-delete-${view.externalNoteId}-${view.version + 1}`, signal: controller.signal },
      );
      if (token !== saveToken.current) return;
      const problem = receiptProblem(receipt);
      if (problem) setError(problem);
      else {
        await load();
        if (token === saveToken.current) window.dispatchEvent(new Event("public-notes-changed"));
      }
    } catch (caught) {
      if (token !== saveToken.current || isAgentAbortError(caught)) return;
      if (caught instanceof AgentApiError && caught.status === 409) {
        await recoverConflict(view.externalNoteId, token);
        return;
      }
      setError(explainNotesError(caught));
    } finally {
      if (token === saveToken.current) setDeleting(null);
    }
  }, [load, recoverConflict]);

  if (!enabled || !identity) return null;

  const renderNote = (view: PublicNoteView) => {
    const href = noteHref(view);
    return (
      <li key={view.externalNoteId} className="public-notes-item" data-color={view.color}>
        <blockquote>{sliceCodePoints(view.highlightText, 160)}</blockquote>
        {view.noteMarkdown ? <p className="public-notes-note">{view.noteMarkdown}</p> : null}
        <div className="public-notes-meta">
          {view.tags.map((tag) => <span key={tag} className="public-notes-tag">#{tag}</span>)}
          <time dateTime={view.updatedAt}>{view.updatedAt.slice(0, 10)}</time>
        </div>
        <div className="public-notes-actions">
          {href ? <a href={href}>查看原文</a> : <span className="public-notes-muted">原文定位不可用</span>}
          {canWrite ? <button type="button" onClick={() => startEdit(view)}>编辑</button> : null}
          {canWrite ? <button type="button" disabled={deleting === view.externalNoteId} onClick={() => void remove(view)}>删除</button> : null}
        </div>
      </li>
    );
  };

  return <OriginalNotesDrawer open={open} onOpen={() => setOpen(true)} onClose={close} onCollapse={() => setOpen(false)}
    count={groups.current.length} subtitle={`${source.kind === "daily" ? "日报" : "专题"} · ${source.id}`} id="public-notes-drawer">
        {session && quota && <p className="public-notes-empty" role="status">本人笔记 {quota.used} / {quota.limit} 条{quota.remaining === 0 ? " · 已达上限，可编辑或删除已有笔记，删除后可新增。" : ""}</p>}
        {!session ? (
          <div className="public-notes-empty">
            <p>请先{login ? <a href={login}>登录工作台</a> : "在工作台登录"}后使用笔记。</p>
            <button type="button" className="public-notes-back" onClick={close}>返回阅读</button>
          </div>
        ) : editor ? (
          <WorkbenchNoteEditor key={editor.externalNoteId}
            mode={editor.mode}
            initialHighlightText={editor.highlightText}
            initialNoteMarkdown={editor.draft.noteMarkdown}
            initialColor={editor.draft.color}
            initialTags={editor.draft.tags}
            targetLabel={`${source.kind === "daily" ? "日报" : "专题"} ${source.id} · 固定版本`}
            archived={false}
            canWrite={canWrite}
            busy={busy}
            error={error}
            conflictMessage={conflict}
            onReloadLatest={reloadLatest}
            onSubmit={save}
            onCancel={() => { saveToken.current++; saveAbort.current?.abort(); setBusy(false); if (selection) onSelectionHandled(); setEditor(null); setError(null); setConflict(null); }}
          />
        ) : (
          <div className="public-notes-body">
            {loading ? <p className="public-notes-empty">正在加载笔记…</p> : null}
            {error ? <p className="public-notes-error" role="alert">{error}</p> : null}
            {focusGroup ? (
              <div className="public-notes-group">
                <span>本段落共 {visibleNotes.length} 条笔记</span>
                <button type="button" className="public-notes-back" onClick={() => setFocusGroup(null)}>返回全部笔记</button>
              </div>
            ) : null}
            {!loading && !error && loadedOnce && visibleNotes.length === 0 ? (
              <p className="public-notes-empty">
                {focusGroup ? "这段内容的笔记已全部删除。" : "当前没有笔记。选中正文文字后点「添加笔记」。"}
              </p>
            ) : null}
            {truncated && !focusGroup ? <p className="public-notes-empty">部分笔记尚未加载完成，请刷新后重试。</p> : null}
            <ul className="public-notes-list">{visibleNotes.map(renderNote)}</ul>
            {!focusGroup && groups.otherVersions.length > 0 ? (
              <details className="public-notes-versions">
                <summary>其他版本的笔记（{groups.otherVersions.length}）</summary>
                <ul className="public-notes-list">{groups.otherVersions.map(renderNote)}</ul>
              </details>
            ) : null}
          </div>
        )}
  </OriginalNotesDrawer>;
}

export default function PublicNotesDrawer(props: PublicNotesDrawerProps | { local: LocalFileNotesProps }) {
  return "local" in props ? <WorkbenchLocalFileNotes {...props.local} /> : <PublicSourceNotesDrawer {...props} />;
}
