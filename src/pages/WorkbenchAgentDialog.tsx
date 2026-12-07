import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { createPortal } from "react-dom";

export default function WorkbenchAgentDialog({ title, onClose, children, alert = false }: {
  title: string; onClose: () => void; children: ReactNode; alert?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null), heading = useId(), close = useRef(onClose); close.current = onClose;
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const element = ref.current!;
    const targets = () => [...element.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]')];
    (element.querySelector<HTMLElement>('input') || targets()[0] || element).focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close.current(); }
      if (event.key !== "Tab") return;
      const items = targets(), first = items[0], last = items[items.length - 1];
      if (!first) { event.preventDefault(); element.focus(); }
      else if (event.shiftKey && (document.activeElement === first || !element.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !element.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    };
    element.addEventListener("keydown", keydown);
    return () => { element.removeEventListener("keydown", keydown); if (previous?.isConnected) previous.focus(); };
  }, []);
  return createPortal(<div className="wb-agent-dialog-backdrop" onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div ref={ref} className="wb-agent-dialog" role={alert ? "alertdialog" : "dialog"} aria-modal="true" aria-labelledby={heading} tabIndex={-1}>
      <header><h2 id={heading}>{title}</h2><button type="button" className="wb-agent-icon-button" aria-label={`关闭${title}`} title={`关闭${title}`} onClick={onClose}><X size={17} aria-hidden="true" /></button></header>
      {children}
    </div>
  </div>, document.body);
}
