import { useEffect, useRef, useState, type ReactNode } from "react";
import { paragraphOffset, paragraphText } from "./public-selection-dom";

export interface OriginalTextSelection { start: number; end: number; text: string; }
export interface LocalContentSelectionProps {
  local: { enabled: boolean; identity: string; onAddNote: (selection: OriginalTextSelection) => Promise<void> | void };
  children: ReactNode;
}
export default function LocalFileContentSelection({ local, children }: LocalContentSelectionProps) {
  const root = useRef<HTMLDivElement>(null), [selection, setSelection] = useState<OriginalTextSelection>(), [position, setPosition] = useState({ left: 0, top: 0 });
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), epoch = useRef(0);
  const capture = () => {
    const element = root.current, native = window.getSelection();
    if (!local.enabled || !element || !native?.rangeCount || native.isCollapsed) { setSelection(undefined); return; }
    const range = native.getRangeAt(0);
    if (!element.contains(range.startContainer) || !element.contains(range.endContainer)) return;
    if ((range.startContainer.parentElement?.closest("[data-selection-ignore=true]")) || range.endContainer.parentElement?.closest("[data-selection-ignore=true]")) return;
    const text = paragraphText(element), start = paragraphOffset(element, range.startContainer, range.startOffset, text), end = paragraphOffset(element, range.endContainer, range.endOffset, text);
    const quote = [...text].slice(start, end).join("");
    if (!quote.trim() || end <= start) { setSelection(undefined); return; }
    setSelection({ start, end, text: quote }); setError("");
    const box = element.getBoundingClientRect(), rect = range.getBoundingClientRect?.() || box;
    setPosition({ left: Math.max(0, Math.min(rect.right - box.left - 85, box.width - 95)), top: Math.max(0, rect.top - box.top - 38) });
  };
  useEffect(() => { epoch.current++; setSelection(undefined); setError(""); return () => { epoch.current++; }; }, [local.identity]);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const changed = () => { clearTimeout(timer); timer = setTimeout(capture, 120); };
    if (window.matchMedia?.("(pointer: coarse)").matches) document.addEventListener("selectionchange", changed);
    return () => { document.removeEventListener("selectionchange", changed); clearTimeout(timer); };
  }, [local.identity, local.enabled]);
  return <div className="wb-original-selection" ref={root} onPointerUp={capture} onMouseUp={capture} onKeyUp={event => { if (event.shiftKey && event.key.startsWith("Arrow")) capture(); if (event.key === "Escape") setSelection(undefined); }}>
    {children}
    {selection && <div className="wb-original-selection-action" data-selection-ignore="true" data-note-selection-action style={position}>
      <button type="button" disabled={busy} onPointerDown={event => event.preventDefault()} onMouseDown={event => event.preventDefault()} onClick={() => {
        const generation = epoch.current; setBusy(true);
        void Promise.resolve(local.onAddNote(selection)).then(() => { if (generation === epoch.current) { setSelection(undefined); window.getSelection()?.removeAllRanges(); } })
          .catch(cause => { if (generation === epoch.current) setError(cause instanceof Error ? cause.message : "无法定位所选原文。"); })
          .finally(() => { if (generation === epoch.current) setBusy(false); });
      }}>{busy ? "正在定位…" : "添加笔记"}</button>{error && <p role="alert">{error}</p>}
    </div>}
  </div>;
}
