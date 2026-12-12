import { useEffect, useState } from "react";
import type { NotesClientLike, PrivateNoteItem, StructuredReferenceChip } from "./workbench-agent-contracts";
import { localFileError } from "./workbench-local-files-api";
export default function WorkbenchNoteReferencePicker({ notesApi, sessionId, projectId, onSelect }: { notesApi: NotesClientLike; sessionId: string; projectId?: string; onSelect: (reference: StructuredReferenceChip) => void }) {
  const [open, setOpen] = useState(false), [items, setItems] = useState<PrivateNoteItem[]>([]), [cursor, setCursor] = useState<string>(), [next, setNext] = useState<string | null>(null), [error, setError] = useState(""), [loading, setLoading] = useState(false), [revision, setRevision] = useState(0);
  useEffect(() => { if (!open) return; const refresh = () => { setItems([]); setRevision(value => value + 1); }; window.addEventListener("focus", refresh); return () => window.removeEventListener("focus", refresh); }, [open]);
  useEffect(() => {
    if (!open) return; const controller = new AbortController(); setLoading(true); setItems([]); setError("");
    void notesApi.listItems({ sessionId, projectId, limit: 20, cursor }, controller.signal).then(page => { if (!controller.signal.aborted) { setItems(page.items); setNext(page.hasMore ? page.nextCursor : null); } }).catch(cause => { if (!controller.signal.aborted) setError(localFileError(cause)); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [notesApi, sessionId, projectId, cursor, open, revision]);
  return <details className="wb-file-note-picker" onToggle={event => setOpen(event.currentTarget.open)}><summary>引用已有笔记（可与文件、报告混合选择）</summary>
    {open && <>{loading && <p role="status">正在读取本页笔记…</p>}{error && <p role="alert">{error}</p>}
      {items.filter(note => note.operation === "upsert" && !note.sourceDeleted && !note.sourceUnavailable && (!note.sourceState || note.sourceState === "available")).map(note => note.operation === "upsert" && <article className="wb-note-card" key={note.noteId}><p>{note.noteMarkdown || note.highlightText}</p><button type="button" onClick={() => onSelect({ id: `note:${note.noteId}`, kind: "note", noteId: note.noteId, label: (note.noteMarkdown || note.highlightText || "笔记").slice(0, 80) })}>引用这条笔记</button></article>)}
      {!loading && !error && !items.length && <p>本页暂无可用笔记。</p>}
      {cursor && <button type="button" disabled={loading} onClick={() => setCursor(undefined)}>返回第一页</button>}{next && <button type="button" disabled={loading} onClick={() => setCursor(next)}>下一页可引用笔记</button>}
    </>}
  </details>;
}
