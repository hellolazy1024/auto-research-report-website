import { useEffect, useState } from "react";
import type { NotesClientLike, PrivateNoteItem, PrivateNoteUpsertEvent } from "./workbench-agent-contracts";
import type { LocalFileAnchor, LocalFileNoteTarget } from "./workbench-local-files-types";
import { localFileError } from "./workbench-local-files-api";
type FileNote = PrivateNoteItem & PrivateNoteUpsertEvent & { target: LocalFileNoteTarget };
export default function WorkbenchLocalNotesLibrary({ api, onOpen }: { api: NotesClientLike; onOpen: (anchor: LocalFileAnchor, sessionId: string) => void }) {
  const [open, setOpen] = useState(false), [notes, setNotes] = useState<FileNote[]>([]), [cursor, setCursor] = useState<string>(), [next, setNext] = useState<string | null>(null), [error, setError] = useState(""), [loading, setLoading] = useState(false), [revision, setRevision] = useState(0);
  useEffect(() => { if (!open) return; const refresh = () => { setNotes([]); setRevision(value => value + 1); }; window.addEventListener("focus", refresh); return () => window.removeEventListener("focus", refresh); }, [open]);
  useEffect(() => {
    if (!open) return; const controller = new AbortController(); setLoading(true); setNotes([]); setError("");
    void api.listItems({ sourceApp: "workbench", limit: 20, cursor }, controller.signal).then(page => {
      if (controller.signal.aborted) return;
      setNotes(page.items.filter((note): note is FileNote => note.operation === "upsert" && "fileId" in note.target)); setNext(page.hasMore ? page.nextCursor : null);
    }).catch(cause => { if (!controller.signal.aborted) setError(localFileError(cause)); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, open, cursor, revision]);
  return <details className="wb-file-note-library" onToggle={event => setOpen(event.currentTarget.open)}><summary>文献笔记（含已删除来源）</summary>
    {open && <><p>保留服务端仍允许读取的自写批注。来源不可用时隐藏原文摘录；查看原文时重新核对原会话范围。</p>
      {loading && <p role="status">正在读取本页文献笔记…</p>}{error && <p role="alert">{error}</p>}
      {notes.map(note => <article className="wb-note-card" key={note.noteId}>
        {note.sourceState === "deleted" || note.sourceDeleted ? <p>来源已删除</p> : note.sourceState === "scope_unavailable" || note.sourceUnavailable ? <p>当前范围不可用</p> : <><strong>{note.target.title || "文献笔记"}</strong>{note.highlightText && <blockquote>{note.highlightText}</blockquote>}</>}
        {note.noteMarkdown && <p>{note.noteMarkdown}</p>}
        {(!note.sourceState || note.sourceState === "available") && !note.sourceDeleted && !note.sourceUnavailable && note.target.sessionId && <button type="button" onClick={() => onOpen(note.target, note.target.sessionId!)}>查看笔记原文</button>}
      </article>)}
      {!loading && !error && !notes.length && <p>本页暂无文献笔记。</p>}
      <button type="button" disabled={loading} onClick={() => setRevision(value => value + 1)}>刷新文献笔记</button>
      {cursor && <button type="button" disabled={loading} onClick={() => setCursor(undefined)}>返回第一页文献笔记</button>}{next && <button type="button" disabled={loading} onClick={() => setCursor(next)}>下一页文献笔记</button>}
    </>}
  </details>;
}
