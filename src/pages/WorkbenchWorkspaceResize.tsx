import { useCallback, useRef, useState, type CSSProperties } from "react";

export type PaneWidthOptions = {
  storageKey: string;
  defaultWidth: number;
  min: number;
  max: number;
  cssVar: string;
  unit?: "px" | "%";
};

/** Persist only a numeric layout preference, and only after an explicit change. */
export function usePaneWidth({ storageKey, defaultWidth, min, max, cssVar, unit = "px" }: PaneWidthOptions) {
  const [width, setWidth] = useState(() => {
    try {
      const stored = localStorage.getItem(storageKey);
      const value = stored === null || stored.trim() === "" ? NaN : Number(stored);
      if (Number.isFinite(value) && value >= min && value <= max) return Math.round(value);
    } catch { /* optional preference */ }
    return Math.round(Math.max(min, Math.min(max, defaultWidth)));
  });
  const change = useCallback((value: number) => {
    if (!Number.isFinite(value)) return;
    const next = Math.round(Math.max(min, Math.min(max, value)));
    setWidth(next);
    try { localStorage.setItem(storageKey, String(next)); } catch { /* optional preference */ }
  }, [storageKey, min, max]);
  const reset = useCallback(() => change(defaultWidth), [change, defaultWidth]);
  return { width, change, reset, style: { [cssVar]: `${width}${unit}` } as CSSProperties };
}

export function useAgentSidebarWidth() {
  return usePaneWidth({ storageKey: "sage-research-workspace-width", defaultWidth: 260, min: 184, max: 360, cssVar: "--wb-sidebar-width", unit: "px" });
}

export function useAgentReaderWidth() {
  return usePaneWidth({ storageKey: "sage-research-agent-reader-width", defaultWidth: 42, min: 30, max: 62, cssVar: "--wb-reader-width", unit: "%" });
}

// PR #111 retains its original default and stored-value behavior.
export function useWorkspaceWidth() {
  const [width, setWidth] = useState(() => { try { const value = Number(localStorage.getItem("sage-research-workspace-width")); return value >= 184 && value <= 360 ? value : 239; } catch { return 239; } });
  function change(value: number) { const next = Math.round(Math.max(184, Math.min(360, value))); setWidth(next); try { localStorage.setItem("sage-research-workspace-width", String(next)); } catch { /* optional preference */ } }
  return { width, change, style: { "--wb-sidebar-width": width + "px" } as CSSProperties };
}
export type WorkbenchWorkspaceResizeProps = {
  width: number;
  onChange: (value: number) => void;
  label?: string;
  min?: number;
  max?: number;
  step?: number;
  shiftStep?: number;
  edge?: "left" | "right";
  unit?: "px" | "%";
  containerWidth?: () => number;
  className?: string;
  ariaControls?: string;
};

export default function WorkbenchWorkspaceResize({
  width, onChange, label = "调整工作区宽度", min = 184, max = 360, step = 8, shiftStep = 24,
  edge = "left", unit = "px", containerWidth, className, ariaControls,
}: WorkbenchWorkspaceResizeProps) {
  const drag = useRef<{ pointer: number; x: number; width: number } | undefined>(undefined);
  const direction = edge === "right" ? -1 : 1;
  return <div className={["wb-workspace-resizer", className].filter(Boolean).join(" ")} role="separator" aria-label={label} aria-controls={ariaControls} aria-orientation="vertical" aria-valuemin={min} aria-valuemax={max} aria-valuenow={width} aria-valuetext={unit === "%" ? `${width}%` : undefined} tabIndex={0}
    onPointerDown={event => { if (event.button !== 0) return; event.preventDefault(); drag.current = { pointer: event.pointerId, x: event.clientX, width }; event.currentTarget.setPointerCapture(event.pointerId); }}
    onPointerMove={event => {
      const current = drag.current;
      if (!current || current.pointer !== event.pointerId) return;
      const dx = (event.clientX - current.x) * direction;
      const delta = unit === "%" ? dx * 100 / (containerWidth?.() || window.innerWidth || 1280) : dx;
      onChange(current.width + delta);
    }}
    onPointerUp={event => { drag.current = undefined; if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId); }} onPointerCancel={() => { drag.current = undefined; }} onLostPointerCapture={() => { drag.current = undefined; }}
    onKeyDown={event => { if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return; event.preventDefault(); onChange(event.key === "Home" ? min : event.key === "End" ? max : width + (event.key === "ArrowLeft" ? -1 : 1) * direction * (event.shiftKey ? shiftStep : step)); }} />;
}
