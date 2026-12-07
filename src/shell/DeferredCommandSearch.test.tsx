// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useEffect, useRef, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import DeferredCommandSearch from "./DeferredCommandSearch";
import { AsyncLoadBoundary } from "./AsyncLoadBoundary";
import type { CommandSearchModalProps } from "./CommandSearchModal";

function deferred<T>() { let resolve!: (value: T) => void, reject!: (error: Error) => void; const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }
function LoadedSearch({ open, onClose, initialQuery = "" }: CommandSearchModalProps) {
  const [query, setQuery] = useState(initialQuery), input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) input.current?.focus(); }, [open]);
  return open ? <div className="cmd-dialog" role="dialog" aria-label="全局快速检索"><input ref={input} type="search" aria-label="全局搜索关键词" value={query} onChange={event => setQuery(event.target.value)} /><p>已加载：{query}</p><button onClick={onClose}>关闭检索</button></div> : null;
}
const moduleValue = { default: LoadedSearch };
function Harness({ loader }: { loader: () => Promise<typeof moduleValue> }) {
  const [open, setOpen] = useState(false);
  return <><textarea aria-label="研究草稿" defaultValue="UNSENT-DRAFT" /><button onClick={() => setOpen(true)}>打开检索</button><DeferredCommandSearch open={open} onClose={() => setOpen(false)} days={[]} loadSearch={loader} /></>;
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
function open() { const draft = screen.getByRole("textbox", { name: "研究草稿" }) as HTMLTextAreaElement; draft.focus(); fireEvent.click(screen.getByRole("button", { name: "打开检索" })); return draft; }

describe("deferred search interaction", () => {
  it("takes focus immediately while loading, keeps typing out of the draft and cancels without a late popup", async () => {
    const gate = deferred<typeof moduleValue>(); render(<Harness loader={() => gate.promise} />); const draft = open();
    const field = screen.getByRole("searchbox", { name: "全局搜索关键词" }); expect(document.activeElement).toBe(field);
    fireEvent.change(field, { target: { value: "SEARCHONLY" } }); fireEvent.keyDown(field, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull(); expect(draft.value).toBe("UNSENT-DRAFT"); expect(document.activeElement).toBe(draft);
    await act(async () => { gate.resolve(moduleValue); }); expect(screen.queryByRole("dialog")).toBeNull(); expect(draft.value).toBe("UNSENT-DRAFT");
  });
  it("hands pending search text to the loaded search and retains it on reopen", async () => {
    const gate = deferred<typeof moduleValue>(), loader = vi.fn(() => gate.promise); render(<Harness loader={loader} />); const draft = open();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "KV cache" } });
    await act(async () => { gate.resolve(moduleValue); }); expect(screen.getByText("已加载：KV cache")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "关闭检索" })); expect(document.activeElement).toBe(draft);
    fireEvent.click(screen.getByRole("button", { name: "打开检索" })); expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("KV cache"); expect(loader).toHaveBeenCalledTimes(1);
  });
  it("keeps the workspace and draft after import failure and offers a deliberate reload", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const gate = deferred<typeof moduleValue>(); render(<Harness loader={() => gate.promise} />); const draft = open();
    await act(async () => { gate.reject(new Error("Failed to fetch dynamically imported module")); });
    expect(screen.getByRole("alert").textContent).toContain("保存未发送内容"); expect(screen.getByRole("button", { name: "重新加载网页" })).toBeTruthy();
    expect(draft.isConnected).toBe(true); expect(draft.value).toBe("UNSENT-DRAFT"); fireEvent.keyDown(screen.getByRole("searchbox"), { key: "Escape" }); expect(screen.queryByRole("dialog")).toBeNull(); expect(document.activeElement).toBe(draft);
  });
  it("cycles Tab inside the loading dialog", () => {
    render(<Harness loader={() => new Promise(() => {})} />); open(); const input = screen.getByRole("searchbox"), close = screen.getByRole("button", { name: "ESC" });
    fireEvent.keyDown(input, { key: "Tab", shiftKey: true }); expect(document.activeElement).toBe(close); fireEvent.keyDown(close, { key: "Tab" }); expect(document.activeElement).toBe(input);
  });
  it("contains an optional section error without unmounting surrounding inputs", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    function Broken(): never { throw Error("missing page chunk"); }
    render(<><textarea aria-label="现有输入" defaultValue="keep" /><AsyncLoadBoundary fallback={<p role="alert">页面暂时无法打开</p>}><Broken /></AsyncLoadBoundary></>);
    expect(screen.getByRole("alert")).toBeTruthy(); expect((screen.getByRole("textbox", { name: "现有输入" }) as HTMLTextAreaElement).value).toBe("keep");
  });
});
