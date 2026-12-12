import { lazy, Suspense, useCallback, useId, useLayoutEffect, useRef, useState } from "react";
import { AsyncLoadBoundary } from "./AsyncLoadBoundary";
import assistantMascot from "./assistant-mascot.webp";
import { chooseDock, constrainAssistant, viewportSize, type Dock, type Point } from "./assistant-position";
import { useFloatingDrag } from "./useFloatingDrag";
import "./research-assistant.css";

const ResearchAssistantPanel = lazy(() => import("./ResearchAssistantPanel"));

function Mascot() {
  return <span className="research-assistant-mascot">
    <img src={assistantMascot} alt="" decoding="async" draggable={false} />
  </span>;
}

export default function ResearchAssistant({ hidden = false, raised = false }: { hidden?: boolean; raised?: boolean }) {
  const [open, setOpen] = useState(false);
  const [requested, setRequested] = useState(false);
  const [position, setPosition] = useState<Point | null>(null);
  const [dock, setDock] = useState<Dock>({ above: true, right: true });
  const [dialog, setDialog] = useState<HTMLElement | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const visible = open && !hidden;
  const dragWidget = useFloatingDrag(trigger, (start, delta) => {
    setPosition(constrainAssistant(
      { ...start, x: start.x + delta.x, y: start.y + delta.y },
      dialog?.getBoundingClientRect(), dock, viewportSize(),
    ));
  });

  const alignTrigger = useCallback((panel: HTMLElement | null) => {
    const bounds = trigger.current?.getBoundingClientRect();
    if (!bounds) return;
    const anchor = constrainAssistant(bounds, panel?.getBoundingClientRect(), dock, viewportSize());
    if (anchor.x !== bounds.x || anchor.y !== bounds.y) setPosition(anchor);
  }, [dock]);

  useLayoutEffect(() => {
    const button = trigger.current;
    if (!button || hidden) return;
    const update = () => alignTrigger(dialog);
    update();
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(update);
    observer?.observe(button);
    if (dialog) observer?.observe(dialog);
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("resize", update);
      observer?.disconnect();
    };
  }, [alignTrigger, dialog, hidden]);

  const close = useCallback(() => setOpen(false), []);

  function minimize() {
    close();
    trigger.current?.focus({ preventScroll: true });
  }

  function toggle() {
    if (open) {
      minimize();
      return;
    }
    const bounds = trigger.current?.getBoundingClientRect();
    if (bounds) setDock(chooseDock(bounds, viewportSize()));
    setRequested(true);
    setOpen(true);
  }

  return (
    <aside
      className="research-assistant"
      data-raised={raised || undefined}
      aria-label={hidden ? undefined : "AI 提问"}
      hidden={hidden}
      style={position ? { left: position.x, top: position.y, right: "auto", bottom: "auto" } : undefined}
      data-side={dock.above ? "above" : "below"}
      data-align={dock.right ? "right" : "left"}
    >
      {/* Once requested, the panel owns its conversation across minimization and route changes. */}
      {requested && (
        <AsyncLoadBoundary fallback={visible ? (
          <div className="research-assistant-panel research-assistant-load-status" role="alert">
            研报助手暂时无法打开。
            <button type="button" onClick={() => window.location.reload()}>重新加载网页</button>
          </div>
        ) : null}>
          <Suspense fallback={visible ? (
            <div className="research-assistant-panel research-assistant-load-status" role="status">正在打开研报助手…</div>
          ) : null}>
            <ResearchAssistantPanel open={visible} id={panelId} dock={dock} trigger={trigger} mascot={<Mascot />}
              dragWidget={dragWidget} onMinimize={minimize} onClose={close} onPanelChange={setDialog} alignTrigger={alignTrigger} />
          </Suspense>
        </AsyncLoadBoundary>
      )}
      {!hidden && <button
        type="button"
        className="research-assistant-trigger"
        ref={trigger}
        aria-label={visible ? "收起 AI 提问" : "向 AI 提问"}
        aria-expanded={visible}
        aria-controls={dialog ? panelId : undefined}
        onClick={toggle}
        title={visible ? "点击收起，拖动移动" : "点击提问，拖动移动"}
        {...dragWidget}
      >
        <Mascot />
      </button>}
    </aside>
  );
}
