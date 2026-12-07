import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, type ComponentType, type KeyboardEvent } from "react";
import type { CommandSearchModalProps } from "./CommandSearchModal";
import { AsyncLoadBoundary } from "./AsyncLoadBoundary";

type SearchLoader = () => Promise<{ default: ComponentType<CommandSearchModalProps> }>;
const loadSearch: SearchLoader = () => import("./CommandSearchModal");

function SearchShell({ query, onChange, onClose, onMount, failed = false }: {
  query: string; onChange: (value: string) => void; onClose: () => void; onMount: () => void; failed?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => { onMount(); input.current?.focus(); }, [onMount]);
  function keydown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); onClose(); }
    if (event.key !== "Tab") return;
    const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('input, button:not(:disabled)'));
    const first = controls[0], last = controls.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  }
  return <div className="cmd-backdrop" role="presentation" onClick={onClose}>
    <div className="cmd-dialog" role="dialog" aria-modal="true" aria-label="全局快速检索" onClick={event => event.stopPropagation()} onKeyDown={keydown}>
      <div className="cmd-input-row">
        <input ref={input} type="search" value={query} onChange={event => onChange(event.target.value)} placeholder="搜索 PR、日期、专题、MOD 名称或维护者…" aria-label="全局搜索关键词" autoComplete="off" />
        <button type="button" className="cmd-esc-btn" onClick={onClose}>ESC</button>
      </div>
      <div className="cmd-empty" aria-busy={!failed}>
        {failed ? <><p role="alert">搜索暂时不可用。可关闭后继续操作；重新加载前请先保存未发送内容。</p><button type="button" className="cmd-tab" onClick={() => window.location.reload()}>重新加载网页</button></>
          : <p role="status">正在打开搜索…</p>}
      </div>
    </div>
  </div>;
}

export default function DeferredCommandSearch({ open, onClose, days, catalog, loadSearch: loader = loadSearch }: Omit<CommandSearchModalProps, "initialQuery"> & { loadSearch?: SearchLoader }) {
  const [Search] = useState(() => lazy(loader));
  const [requested, setRequested] = useState(open), [query, setQuery] = useState("");
  const previousFocus = useRef<HTMLElement | null>(null), wasOpen = useRef(false), container = useRef<HTMLDivElement>(null);
  const rememberFocus = useCallback(() => {
    if (!wasOpen.current && !previousFocus.current && document.activeElement instanceof HTMLElement) previousFocus.current = document.activeElement;
  }, []);
  useEffect(() => { if (open) setRequested(true); }, [open]);
  useLayoutEffect(() => {
    if (open && !wasOpen.current) {
      rememberFocus();
      container.current?.querySelector<HTMLInputElement>('input[aria-label="全局搜索关键词"]')?.focus();
    } else if (!open && wasOpen.current) {
      const target = previousFocus.current;
      if (target?.isConnected && !target.closest("[inert], [hidden]")) target.focus();
      previousFocus.current = null;
    }
    wasOpen.current = open;
  }, [open, rememberFocus]);
  if (!open && !requested) return null;
  const shell = (failed: boolean) => open ? <SearchShell query={query} onChange={setQuery} onClose={onClose} onMount={rememberFocus} failed={failed} /> : null;
  return <div ref={container} style={{ display: "contents" }}>
    <AsyncLoadBoundary fallback={shell(true)}>
      <Suspense fallback={shell(false)}>
        <Search open={open} onClose={onClose} days={days} catalog={catalog} initialQuery={query} />
      </Suspense>
    </AsyncLoadBoundary>
  </div>;
}
