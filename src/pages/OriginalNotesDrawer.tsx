import { createPortal } from "react-dom";
import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";
import "./public-notes-drawer.css";

/** Shared #232 drawer presentation and reading interactions for public and private sources. */
export default function OriginalNotesDrawer({ open, onOpen, onClose, onCollapse, onEscape, count = 0, subtitle, children, inline = false, triggerRef, triggerContainer, disabled = false, id: suppliedId }: {
  open: boolean; onOpen: () => void; onClose: () => void; onCollapse: () => void; onEscape?: () => void; count?: number;
  subtitle?: ReactNode; children: ReactNode; inline?: boolean; triggerRef?: RefObject<HTMLButtonElement | null>; id?: string; disabled?: boolean; triggerContainer?: HTMLElement | null;
}) {
  const generatedId = useId(), id = suppliedId || generatedId;
  const panel = useRef<HTMLElement>(null), ownTab = useRef<HTMLButtonElement>(null), closeButton = useRef<HTMLButtonElement>(null);
  const tab = triggerRef || ownTab;
  const [width, setWidth] = useState(380), [viewport, setViewport] = useState(() => typeof window === "undefined" ? 1024 : window.innerWidth);
  const resize = useRef<{ id: number; x: number; width: number } | null>(null), restore = useRef(true);
  const callbacks = useRef({ onClose, onCollapse, onEscape }); callbacks.current = { onClose, onCollapse, onEscape };
  const limit = Math.min(960, viewport), minimum = Math.min(320, limit), displayed = Math.max(minimum, Math.min(width, limit));
  const changeWidth = (next: number) => setWidth(Math.max(minimum, Math.min(limit, next)));
  useEffect(() => {
    const measure = () => setViewport(panel.current?.parentElement?.closest("dialog[open],[role=dialog]")?.clientWidth || window.innerWidth);
    measure(); window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);
  useEffect(() => {
    if (!open) return;
    restore.current = true;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : tab.current;
    closeButton.current?.focus({ preventScroll: true });
    const outside = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Element) || panel.current?.contains(target) || tab.current?.contains(target) || target.closest(".public-notes-mark,.public-selection-rail,[data-note-selection-action]")) return;
      restore.current = false; callbacks.current.onCollapse();
    };
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); event.stopImmediatePropagation(); (callbacks.current.onEscape || callbacks.current.onClose)(); }
    };
    const feedback = () => { restore.current = false; callbacks.current.onCollapse(); };
    document.addEventListener("pointerdown", outside, true); window.addEventListener("keydown", key, inline);
    document.addEventListener("public-feedback-open", feedback);
    return () => {
      document.removeEventListener("pointerdown", outside, true); window.removeEventListener("keydown", key, inline);
      document.removeEventListener("public-feedback-open", feedback);
      if (restore.current) (previous?.isConnected ? previous : tab.current)?.focus({ preventScroll: true });
    };
  }, [open, tab]);
  const trigger = <button ref={ownTab} type="button" disabled={disabled} className={`public-notes-tab${inline ? " public-notes-tab--inline" : ""}`} data-selection-ignore="true" aria-expanded={open} aria-controls={id}
      onClick={() => open ? onClose() : onOpen()}>笔记{count > 0 && <span className="public-notes-count">{count}</span>}</button>;
  return <>
    {inline ? triggerContainer && createPortal(trigger, triggerContainer) : trigger}
    <aside ref={panel} id={id} className={`public-notes-drawer${inline ? " public-notes-drawer--inline" : ""}`} data-open={open} style={inline ? undefined : { width: displayed }}
      role="dialog" aria-labelledby={`${id}-title`} aria-hidden={!open} inert={!open} data-selection-ignore="true">
      {!inline && <div className="public-notes-resizer" role="separator" tabIndex={0} aria-label="调整笔记面板宽度" aria-orientation="vertical"
        aria-valuemin={minimum} aria-valuemax={limit} aria-valuenow={displayed}
        onPointerDown={event => { if (event.button !== 0) return; event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); resize.current = { id: event.pointerId, x: event.clientX, width: displayed }; }}
        onPointerMove={event => { const drag = resize.current; if (drag?.id === event.pointerId) changeWidth(drag.width + drag.x - event.clientX); }}
        onPointerUp={event => { if (resize.current?.id === event.pointerId) { resize.current = null; event.currentTarget.releasePointerCapture(event.pointerId); } }}
        onPointerCancel={() => { resize.current = null; }} onLostPointerCapture={() => { resize.current = null; }}
        onKeyDown={event => { if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return; event.preventDefault(); changeWidth(event.key === "Home" ? 380 : event.key === "End" ? limit : displayed + (event.key === "ArrowLeft" ? 32 : -32)); }} />}
      <header className="public-notes-head"><div><strong id={`${id}-title`}>原文笔记</strong>{subtitle && <small>{subtitle}</small>}</div>
        <button ref={closeButton} type="button" className="public-notes-close" onClick={onClose} aria-label="关闭笔记面板">×</button>
      </header>
      {children}
    </aside>
  </>;
}
