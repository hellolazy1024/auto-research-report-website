import { loadPublicNotes } from "./public-notes-load";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useWorkbenchSession } from "./WorkbenchSession";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { publicNoteView, type PublicNoteView } from "./public-notes-model";
import { blockTextNodes, textNodesRange, type NoteMarkSegment, findPublicSelectionSegments, revealPublicSelection } from "./public-selection-range";
import { resolvePublicSelection, sourceIdentity, type PublicProjection, type PublicSelection, type PublicSource } from "./public-content-source";
import "./public-notes-marks.css";

const MARK_COLORS: Record<string, string> = {
  yellow: "#ffdc00", green: "#2f7d5a", blue: "#3b6fd4", pink: "#c2588b", purple: "#7a5bb5", none: "#64748b",
};

function markColor(color: string | undefined): string {
  if (!color) return MARK_COLORS.yellow;
  if (color.startsWith("#")) return color;
  return MARK_COLORS[color] ?? MARK_COLORS.yellow;
}

function parseHex(hex: string): [number, number, number] {
  const value = hex.replace("#", "");
  if (value.length !== 6) return [100, 116, 139];
  return [Number.parseInt(value.slice(0, 2), 16), Number.parseInt(value.slice(2, 4), 16), Number.parseInt(value.slice(4, 6), 16)];
}

function opaqueWash(hex: string, _surface: [number, number, number], alpha = 0.22): string {
  const [r, g, b] = parseHex(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function surfaceColor(node: Element | null): [number, number, number] {
  let current: Element | null = node;
  while (current) {
    const raw = getComputedStyle(current).backgroundColor;
    const match = raw.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
    if (match && (match[4] === undefined || Number(match[4]) > 0.5)) {
      return [Number(match[1]), Number(match[2]), Number(match[3])];
    }
    current = current.parentElement;
  }
  return [255, 255, 255];
}

interface Rect { top: number; left: number; width: number; height: number }

interface MarkGroup {
  key: string;
  ids: string[];
  count: number;
  color: string;
  badge: { top: number; left: number };
  entries: { color: string; shade: string; range: Range; rects: Rect[] }[];
  label: string;
  reveal: PublicSelection;
}

interface PublicNotesMarksProps {
  source: PublicSource;
  blocks: PublicProjection;
  container?: HTMLElement;
  resolveSegments?: (selected: PublicSelection) => NoteMarkSegment[];
  onOpenNotes?: (externalNoteIds: string[]) => void;
}

/** One wash per note plus a single marker at the end of each annotated paragraph. */
export default function PublicNotesMarks({ source, blocks, onOpenNotes, container: suppliedContainer, resolveSegments }: PublicNotesMarksProps) {
  const identity = sourceIdentity(source);
  const highlightPrefix="public-note-"+useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const nativeHighlights=typeof CSS!=="undefined" && "highlights" in CSS && typeof Highlight!=="undefined";
  const clearHighlights=useCallback(()=>{
    if(nativeHighlights) for(const color of Object.keys(MARK_COLORS)) CSS.highlights.delete(`${highlightPrefix}-${color}`);
  },[highlightPrefix,nativeHighlights]);
  const state = useWorkbenchSession();
  const api = useMemo(() => state ? new WorkbenchNotesApi(state.api) : null, [state?.api]);
  const layer = useRef<HTMLDivElement>(null);
  const [detectedContainer, setContainer] = useState<HTMLElement | null>(null);
  const container=suppliedContainer ?? detectedContainer;
  const [views, setViews] = useState<PublicNoteView[]>([]);
  const [marks, setMarks] = useState<MarkGroup[]>([]);
  const hasSession = Boolean(state?.session);

  useEffect(() => {
    const parent = layer.current?.parentElement;
    if (parent) setContainer(parent);
  }, []);

  const request = useRef<AbortController | null>(null);
  const userId = state?.session?.member.user_id;
  const authz = state?.session?.member.authz_version;
  const load = useCallback(async () => {
    request.current?.abort();
    if (!api || !hasSession) { clearHighlights(); setViews([]); setMarks([]); return; }
    const controller = new AbortController(); request.current=controller;
    try {
      const result=await loadPublicNotes(api,controller.signal);
      if (!controller.signal.aborted) setViews(result.items.map(publicNoteView).filter((view): view is PublicNoteView => view !== null && view.dailyReportId === identity));
    } catch { if (!controller.signal.aborted) setViews([]); }
  }, [api, hasSession, userId, authz, identity, clearHighlights]);
  useEffect(() => {
    setViews([]); setMarks([]); void load();
    const clear=()=>{request.current?.abort();clearHighlights();setViews([]);setMarks([]);};
    const unsubscribe=state?.onClearMemory?.(clear);
    const refresh=()=>{void load();};
    window.addEventListener("public-notes-changed",refresh); window.addEventListener("focus",refresh);
    return ()=>{clear();unsubscribe?.();window.removeEventListener("public-notes-changed",refresh);window.removeEventListener("focus",refresh);};
  },[load,state?.onClearMemory,clearHighlights]);

  const segmentsFor = useCallback((selected: PublicSelection): NoteMarkSegment[] => {
    if (!container) return [];
    return resolveSegments ? resolveSegments(selected) : findPublicSelectionSegments(container,selected,blocks).map(segment=>({...segment,nodes:blockTextNodes(segment.block),key:segment.block.dataset.reportPointer!}));
  },[container,resolveSegments,blocks]);
  const compute = useCallback(() => {
    if (!container || views.length === 0) { setMarks([]); return; }
    const base = container.getBoundingClientRect();
    const surface = surfaceColor(container);
    type BucketEntry = { view: PublicNoteView; resolved: PublicSelection; start: number; end: number; span: number };
    const grouped = new Map<string, { block: HTMLElement; nodes: Text[]; entries: BucketEntry[] }>();
    views.forEach((view) => {
      let resolved: PublicSelection;
      try {
        resolved = resolvePublicSelection(source, blocks, { dailyReportId: view.dailyReportId, anchor: view.anchor }, view.highlightText);
      } catch {
        return;
      }
      for (const {block,nodes,key,start,end} of segmentsFor(resolved)) {
        const entry: BucketEntry={view,resolved,start,end,span:Array.from(resolved.highlightText).length};
        const bucket=grouped.get(key);
        if(bucket) bucket.entries.push(entry); else grouped.set(key,{block,nodes,entries:[entry]});
      }
    });
    const next: MarkGroup[] = [];
    grouped.forEach((bucket, key) => {
      const { block, nodes, entries } = bucket;
      const fallback = block.getBoundingClientRect();
      if (entries.length === 0 || fallback.width === 0 || fallback.height === 0) return;
      const ordered = [...entries].sort((a, b) => b.span - a.span);
      const text = nodes.map((node) => node.data).join("");
      const length = Array.from(text).length;
      const owner = new Int32Array(length).fill(-1);
      ordered.forEach((entry, index) => {
        if (entry.view.color === "none") return;
        for (let i = Math.max(0, entry.start); i < Math.min(entry.end, length); i += 1) owner[i] = index;
      });
      const paints: MarkGroup["entries"] = [];
      let badge: { top: number; left: number } | null = null;
      ordered.forEach((entry, index) => {
        if ((entry.view.color ?? "yellow") === "none") return;
        let runStart = -1;
        const flush = (runEnd: number) => {
          if (runStart < 0) return;
          const range = textNodesRange(nodes, runStart, runEnd);
          runStart = -1;
          if (!range) return;
          const rects = Array.from(range.getClientRects())
            .filter((rect) => rect.width > 0 && rect.height > 0)
            .map((rect) => ({ top: rect.top - base.top, left: rect.left - base.left, width: rect.width, height: rect.height }));
          if (rects.length === 0) return;
          paints.push({ shade: entry.view.color ?? "yellow", range, color: opaqueWash(markColor(entry.view.color), surface, entry.view.color === "yellow" ? 0.48 : 0.34), rects });
          const last = rects[rects.length - 1];
          if (!badge || last.top > badge.top) {
            badge = { top: last.top + Math.max(0, last.height - 20), left: Math.min(fallback.right - base.left + 4, base.width - 24) };
          }
        };
        for (let i = entry.start; i <= entry.end; i += 1) {
          const inside = i < entry.end && i < length && owner[i] === index;
          if (inside && runStart < 0) runStart = i;
          if (!inside) flush(i);
        }
      });
      next.push({
        key,
        ids: entries.map((entry) => entry.view.externalNoteId),
        count: entries.length,
        color: markColor(ordered[0].view.color),
        badge: badge ?? { top: fallback.bottom - base.top - 16, left: Math.min(fallback.right - base.left + 4, base.width - 24) },
        entries: paints,
        label: entries[0].view.highlightText.replace(/\s+/g, " ").slice(0, 40),
        reveal: entries[0].resolved,
      });
    });
    setMarks(next);
  }, [container, views, source, blocks, segmentsFor]);

  useEffect(() => {
    compute();
    const onResize = () => compute();
    window.addEventListener("resize", onResize);
    document.addEventListener("toggle", onResize, true);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(onResize);
    if (container) observer?.observe(container);
    const mutations=new MutationObserver(records=>{
      if(records.some(record=>!(record.target instanceof Element ? record.target : record.target.parentElement)?.closest('[data-selection-ignore="true"]'))) compute();
    });
    if(container) mutations.observe(container,{childList:true,subtree:true,characterData:true});
    return () => {
      window.removeEventListener("resize", onResize);
      document.removeEventListener("toggle", onResize, true);
      observer?.disconnect(); mutations.disconnect();
    };
  }, [compute, container]);

  // Browser highlights paint behind glyphs: never tint or lighten the foreground text.
  useEffect(()=>{
    if(!nativeHighlights)return;
    clearHighlights();
    for(const shade of Object.keys(MARK_COLORS)){
      const ranges=marks.flatMap(mark=>mark.entries.filter(entry=>entry.shade===shade).map(entry=>entry.range));
      if(ranges.length) CSS.highlights.set(`${highlightPrefix}-${shade}`,new Highlight(...ranges));
    }
    return clearHighlights;
  },[marks,nativeHighlights,highlightPrefix,clearHighlights]);

  function open(mark: MarkGroup) {
    if (container) {
      try {
        if(resolveSegments){
          const parts=segmentsFor(mark.reveal),first=parts[0],last=parts.at(-1);
          if(first && last){
            const a=textNodesRange(first.nodes,first.start,first.end),b=textNodesRange(last.nodes,last.start,last.end);
            if(a && b){a.setEnd(b.endContainer,b.endOffset);first.block.scrollIntoView?.({block:"center"});const selection=window.getSelection();selection?.removeAllRanges();selection?.addRange(a);}
          }
        } else revealPublicSelection(container, mark.reveal, blocks);
      } catch { /* the marker stays useful even if the DOM changed */ }
    }
    onOpenNotes?.(mark.ids);
  }

  return <>
    <div className="public-notes-marks" ref={layer} data-selection-ignore="true" aria-hidden="true">
      {nativeHighlights && <style>{Object.entries(MARK_COLORS).map(([shade,hex])=>
        `::highlight(${highlightPrefix}-${shade}) { background-color: ${opaqueWash(hex,[255,255,255],shade === "yellow" ? 0.48 : 0.34)}; }`).join("\n")}</style>}
      {!nativeHighlights && marks.map(mark => mark.entries.map((entry, entryIndex) => entry.rects.map((rect, index) => <span
        key={`${mark.key}-${entryIndex}-${index}`}
        className="public-notes-highlight"
        style={{ top: rect.top, left: rect.left, width: rect.width, height: rect.height, borderBottomColor: entry.color }} />)))}
    </div>
    <div className="public-notes-badges" data-selection-ignore="true">
      {marks.map(mark => <button key={mark.key} type="button"
        className={`public-notes-mark${mark.count > 1 ? " public-notes-mark--stacked" : ""}`}
        title={`打开该段落的 ${mark.count} 条笔记`}
        aria-label={`打开该段落的 ${mark.count} 条笔记`}
        style={{ top: mark.badge.top, left: mark.badge.left, backgroundColor: mark.color, color: mark.color === "#ffdc00" ? "#493d00" : undefined }}
        onClick={() => open(mark)}>{mark.count > 1 ? mark.count : "✎"}</button>)}
    </div>
  </>;
}
