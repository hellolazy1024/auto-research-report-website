import LocalFileContentSelection, { type LocalContentSelectionProps } from "./LocalFileContentSelection";
import { ChevronUp } from "lucide-react";
import PublicNotesMarks from "./PublicNotesMarks";
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { usesReportSelection } from "./public-page-dom";
import { revealPublicSelection } from "./public-selection-range";
export { revealPublicSelection } from "./public-selection-range";
import { useWorkbenchSession } from "./WorkbenchSession";
import { SelectionFeedback } from "./SelectionFeedback";
import { workbenchLoginEntry } from "./workbench-api";
import { capturePublicSelection, publicSelectionPath, resolvePublicSelection, sourceIdentity,
  type PublicProjection, type PublicSelection, type PublicSource, type PublicTarget } from "./public-content-source";
import "./public-content-selection.css";
import PublicSelectionAIAction from "./PublicSelectionAIAction";

/** A source adapter may supply verified coordinates; presentation stays in this component. */
export interface ExternalPublicSelection {
  container: HTMLElement;
  selection: PublicSelection | null;
  message: string;
  context?: string;
  media?: string;
  imageUrl?: string;
  allowAI?: boolean;
  onDismiss: () => void;
  onMessage: (message: string) => void;
  additionalActions?: ReactNode;
}

export interface PublicContentSelectionProps {
  external?: ExternalPublicSelection;
  source: PublicSource; blocks: PublicProjection; children: ReactNode;
  /** Internal extension points for the three feature groups; never persisted here. */
  onSelectionChange?: (selection: PublicSelection | null) => void;
  onAddNote?: (selection: PublicSelection) => void;
  onOpenNotes?: (ids: string[]) => void;
}

function PublicSourceSelection({ source, blocks, children, onSelectionChange, external, onAddNote, onOpenNotes }: PublicContentSelectionProps) {
  const identity = sourceIdentity(source);
  const [query] = useSearchParams();
  const anchor = query.get("selection");
  const root = useRef<HTMLDivElement>(null);
  const state = useWorkbenchSession();
  const [selected, setSelected] = useState<PublicSelection | null>(null);
  const [localMessage, setLocalMessage] = useState("");
  const message = external?.message ?? localMessage;
  const setMessage = external?.onMessage ?? setLocalMessage;
  const [railLeft, setRailLeft] = useState(0);
  const [railWidth, setRailWidth] = useState<number | null>(null);
  const [compactExpanded, setCompactExpanded] = useState(false);
  const panelId = useId();
  const compactTrigger = useRef<HTMLButtonElement>(null);
  const quote = useRef<HTMLQuoteElement>(null);
  const [fadingContent, setFadingContent] = useState<{
    selection: PublicSelection | null; message: string;
  } | null>(null);
  const generation = useRef(0);
  const copyAttempt = useRef(0);
  const callbacks = useRef({ onSelectionChange });
  callbacks.current = { onSelectionChange };
  const workbenchEnabled = import.meta.env.VITE_WORKBENCH_MODE === "enabled";
  const previewOnly = !workbenchEnabled && import.meta.env.VITE_PUBLIC_SELECTION_PREVIEW === "true";
  const enabled = workbenchEnabled || previewOnly || Boolean(external && workbenchLoginEntry(import.meta.env.VITE_WORKBENCH_ORIGIN));
  const currentSelection = external ? external.selection : selected;
  const active = currentSelection?.target.dailyReportId === identity ? currentSelection : null;
  const toolsOpen = enabled && Boolean(active || message);
  const panelOpen = toolsOpen && (railWidth !== null || compactExpanded);
  const toolsContent = toolsOpen ? { selection: active, message } : fadingContent;
  useEffect(() => {
    if (compactExpanded && railWidth === null && toolsOpen) quote.current?.focus({ preventScroll: true });
  }, [compactExpanded, railWidth, toolsOpen]);
  // Measure existing whitespace; the toolbar must never take width from the report.
  useEffect(() => {
    if (!enabled || !root.current) return;
    const container = external?.container ?? root.current;
    const measure = () => {
      const rect = container.getBoundingClientRect();
      const viewport = document.documentElement.clientWidth || window.innerWidth;
      const available = Math.floor(viewport - rect.right - 60);
      setRailLeft(rect.right + 12);
      setRailWidth(!container.closest("dialog,[role=dialog]") && rect.width > 0 && available >= 144 ? Math.min(224, available) : null);
    };
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(container);
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => { observer?.disconnect(); window.removeEventListener("resize", measure); window.removeEventListener("scroll", measure, true); };
  }, [enabled, identity, external?.container]);
  // Retain the last frame while fading out; version/session resets clear it immediately.
  useEffect(() => {
    if (toolsOpen) { setFadingContent({ selection: active, message }); return; }
    const timer = window.setTimeout(() => setFadingContent(null), 180);
    return () => window.clearTimeout(timer);
  }, [toolsOpen, active, message]);
  // Reset the previous authority before the new selection can be interacted with.
  // A passive reset can otherwise undo the first click after snapshot verification.
  useLayoutEffect(() => {
    const clear = () => {
      generation.current++; setSelected(null); setLocalMessage("");
      setFadingContent(null);
      setCompactExpanded(false);
      callbacks.current.onSelectionChange?.(null);
    };
    clear();
    const unsubscribe = state?.onClearMemory?.(clear);
    return () => { unsubscribe?.(); generation.current++; };
  }, [identity, blocks, state?.api, state?.onClearMemory]);
  useEffect(() => {
    if (external || !enabled || !anchor || !root.current) return;
    const frame = requestAnimationFrame(() => {
      try {
        const restored = resolvePublicSelection(source, blocks, { dailyReportId: identity, anchor });
        if (!root.current || !revealPublicSelection(root.current, restored, blocks)) throw new Error("原文暂不可见，请清除筛选或展开正文后重试");
        setSelected(restored); setMessage("已定位到该版本的原文");
        callbacks.current.onSelectionChange?.(restored);
      } catch (error) { setMessage(error instanceof Error ? error.message : "无法定位原文"); }
    });
    return () => cancelAnimationFrame(frame);
  }, [identity, anchor, blocks, enabled]); // source identity includes its immutable version.

  function dismiss() {
    external?.onDismiss();
    generation.current++; setSelected(null); setMessage("");
    setCompactExpanded(false);
    callbacks.current.onSelectionChange?.(null);
  }

  function collapse() {
    setCompactExpanded(false);
    compactTrigger.current?.focus({ preventScroll: true });
  }

  function capture() {
    if (external || !enabled || !root.current) return;
    generation.current++;
    setCompactExpanded(false);
    const native=window.getSelection();
    if(document.documentElement.hasAttribute("data-page-feedback-enabled") && native?.rangeCount && !native.isCollapsed && !usesReportSelection(native.getRangeAt(0),root.current)) {
      setSelected(null); setMessage(""); callbacks.current.onSelectionChange?.(null); return;
    }
    try {
      const next = capturePublicSelection(root.current, source, blocks);
      setSelected(next); callbacks.current.onSelectionChange?.(next);
      const selection = window.getSelection();
      const hint = source.surface === "analysis"
        ? "请在问题标题、背景、局限或研究机会的正文内选取；材料卡片暂未接入。"
        : "请从可选正文开始和结束，可连续跨段选择";
      setMessage(!next && selection && !selection.isCollapsed && root.current.contains(selection.anchorNode)
        ? hint : "");
    } catch (error) { setSelected(null); callbacks.current.onSelectionChange?.(null); setMessage((error as Error).message); }
  }
  // Touch selection handles may settle after pointerup, particularly when extending a quote.
  useEffect(() => {
    if (external || !enabled || !window.matchMedia?.("(pointer: coarse)").matches) return;
    let timer=0;
    function changed() {
      window.clearTimeout(timer);
      timer=window.setTimeout(()=>{
        const container=root.current, native=window.getSelection();
        if(!container || !native?.rangeCount || native.isCollapsed || document.activeElement?.closest("textarea,input,[data-selection-ignore=true]")) return;
        const range=native.getRangeAt(0);
        if(!container.contains(range.commonAncestorContainer) || !usesReportSelection(range,container))return;
        try {
          const next=capturePublicSelection(container,source,blocks,native);
          if(next && next.target.anchor!==selected?.target.anchor)capture();
        } catch { capture(); }
      },150);
    }
    document.addEventListener("selectionchange",changed);
    return ()=>{window.clearTimeout(timer);document.removeEventListener("selectionchange",changed);};
  },[enabled,identity,blocks,selected]);

  const dismissLatest = useRef(dismiss); dismissLatest.current = dismiss;
  useEffect(() => {
    const claim = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== panelId) dismissLatest.current();
    };
    document.addEventListener("public-selection-claim", claim);
    return () => document.removeEventListener("public-selection-claim", claim);
  }, [panelId]);
  useEffect(() => {
    if (active) document.dispatchEvent(new CustomEvent("public-selection-claim", {detail: panelId}));
  }, [panelId, active?.target.dailyReportId, active?.target.anchor]);

  async function copy(target: PublicTarget) {
    const token = generation.current, attempt = ++copyAttempt.current;
    try {
      const url = new URL(window.location.href);
      url.hash = publicSelectionPath(target); url.search = "";
      await navigator.clipboard.writeText(url.href);
      if (token === generation.current && attempt === copyAttempt.current) setMessage("选文链接已复制");
    } catch {
      if (token === generation.current && attempt === copyAttempt.current) setMessage("复制失败，请允许剪贴板访问后重试");
    }
  }
  const login = workbenchLoginEntry(import.meta.env.VITE_WORKBENCH_ORIGIN);
  const mirrorHref = login ? `${new URL(login).origin}/#/${source.kind === "page" ? "feedback-source" : source.kind === "daily" ? "reports" : "topics"}/${source.id}?version=${source.version}${source.surface === "analysis" ? "&view=analysis-source" : source.kind === "topic" ? "&view=report" : ""}` : undefined;
  return <div className={`public-content-selection${external ? " public-content-selection--external" : ""}${enabled ? " public-content-selection--enabled" : ""}`} ref={root} data-feedback-day={source.kind === "daily" ? source.id : undefined} data-feedback-version={source.kind === "daily" ? source.version : undefined}
    data-public-reader-kind={!external ? source.kind : undefined} data-public-reader-id={!external ? source.id : undefined} data-public-reader-version={!external ? source.version : undefined} onPointerUp={event => {
    if (!(event.target as Element).closest('[data-selection-ignore="true"]')) capture();
  }} onKeyUp={event => {
    if (event.key === "Escape") {
      if (railWidth === null && compactExpanded) collapse();
      else dismiss();
    }
    else if (event.shiftKey && event.key.startsWith("Arrow") && !(event.target as Element).closest('[data-selection-ignore="true"]')) capture();
  }}>
    {!enabled && mirrorHref && <p data-selection-ignore="true"><a href={mirrorHref}>去工作台选取原文</a></p>}
    <div className="public-selection-body">{children}{workbenchEnabled && onOpenNotes && <PublicNotesMarks source={source} blocks={blocks} onOpenNotes={onOpenNotes} />}</div>
    {enabled && <div className="public-selection-rail" data-present={Boolean(toolsContent)}
      data-selection-ignore="true" data-placement={railWidth === null ? "compact" : "right"}
      style={railWidth === null ? undefined : { width: railWidth, ...(external ? {left: railLeft} : {}) }}>
      {railWidth === null && toolsOpen && <button className="public-selection-trigger" ref={compactTrigger}
        type="button" aria-label="展开选文面板" aria-expanded={compactExpanded} aria-controls={panelId}
        onClick={() => compactExpanded ? collapse() : setCompactExpanded(true)}>选文</button>}
      <aside id={panelId} className="public-selection-tools" aria-label="原文选取" data-selection-ignore="true"
        data-open={panelOpen} aria-hidden={!panelOpen} inert={!panelOpen}>
        {toolsContent?.selection && <blockquote ref={quote} tabIndex={0} aria-label="选取的原文">
          {external?.media && /^[a-f0-9]{64}$/.test(external.media) && <img className="public-selection-image" alt="选取的图片" src={import.meta.env.BASE_URL + "feedback-pages/media/" + external.media + ".png"} />}
          <span className="public-selection-excerpt">{toolsContent.selection.highlightText.split(/(\r\n|\n|\r)/).map((part, index) =>
            index % 2 ? part : <span key={index} className="public-selection-paragraph" data-empty={!part.trim()}>{part}</span>)}
          </span>
        </blockquote>}
        <div className="public-selection-footer">
          {external?.context && <small className="public-selection-context">{external.context}</small>}
          <div className="public-selection-actions" role="group" aria-label="选文操作">
            {toolsContent?.selection && <>
              <button type="button" aria-label="复制选文链接" disabled={!panelOpen} onClick={() => active && void copy(active.target)}>复制选文链接</button>
                {active && onAddNote && <button type="button" disabled={!panelOpen || !workbenchEnabled} onClick={() => { onAddNote(active); setCompactExpanded(false); }}>添加笔记</button>}
                {active && (!external || external.allowAI) && <PublicSelectionAIAction selection={active} disabled={!panelOpen}
                  onPrepared={() => { if (railWidth === null) setCompactExpanded(false); }} />}
            </>}
            <SelectionFeedback key={identity} sourceId={identity} persistent={!external || !external.container.querySelector("[data-report-pointer]")} selection={active} preview={!workbenchEnabled} disabled={!panelOpen}
              onOpened={() => setCompactExpanded(false)} />
          </div>
          {external?.imageUrl && /^https?:\/\//.test(external.imageUrl) && <a href={external.imageUrl} target="_blank" rel="noreferrer">查看原图</a>}
          {external?.additionalActions}
          {external && active && !workbenchEnabled && login && <a href={new URL(login).origin + "/#" + publicSelectionPath(active.target)}>去工作台反馈</a>}
          {previewOnly && <p>选文预览：可复制选文链接；保存笔记和提交反馈需进入工作台。</p>}
          <p role="status">{toolsContent?.message}</p>
        </div>
        <button type="button" className="public-selection-dismiss" disabled={!panelOpen}
          aria-label="收起并清除选文" title="收起并清除选文" onClick={dismiss}>
          <ChevronUp size={20} aria-hidden="true" />
        </button>
      </aside>
    </div>}
  </div>;
}

export default function PublicContentSelection(props: PublicContentSelectionProps | LocalContentSelectionProps) {
  return "local" in props ? <LocalFileContentSelection {...props} /> : <PublicSourceSelection {...props} />;
}
