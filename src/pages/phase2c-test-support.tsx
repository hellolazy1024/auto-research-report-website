import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { vi } from "vitest";
import ResearchWorkbench from "./ResearchWorkbench";
import WorkbenchSelectionAssistant from "../shell/WorkbenchSelectionAssistant";
import { WorkbenchSessionProvider, useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";

export const NESTED_TEXT = "甲📝乙🚀𠀀中文研究终点";
export const NESTED_SECTION = "/sections/0/subsections/0";
export const NESTED_BLOCK = NESTED_SECTION + "/body";
export const REPORT_FIXTURE = {
  version: "1", title: "Integrated nested report", abstract: "研究摘要",
  sections: [{ title: "父级证据", body: "父级正文", subsections: [{ title: "嵌套证据", body: NESTED_TEXT }] }],
};
export function browserPrimitives() {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  vi.stubEnv("VITE_WORKBENCH_ORIGIN", "");
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:phase2c") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  // Browser-only APIs are shimmed; Blob, Selection, SDKs and Track C stay real.
  vi.stubGlobal("EventSource", vi.fn(() => { throw new Error("SSE must use fetch"); }));
  localStorage.clear(); sessionStorage.clear();
}
export function mountWorkbench(path: string, withFloating = false) {
  let state: WorkbenchSessionState | null = null;
  function Observe() {
    state = useWorkbenchSession();
    const location = useLocation();
    return <output data-testid="phase2c-location">{location.pathname + location.search}</output>;
  }
  const workspace = withFloating ? <WorkbenchSelectionAssistant><ResearchWorkbench /></WorkbenchSelectionAssistant> : <ResearchWorkbench />;
  const view = render(<MemoryRouter initialEntries={[path]}><WorkbenchSessionProvider><Observe />{workspace}</WorkbenchSessionProvider></MemoryRouter>);
  return { ...view, state: () => { if (!state) throw new Error("Session provider not ready"); return state; } };
}
export const composer = () => screen.getByRole("textbox", { name: "消息" }) as HTMLTextAreaElement;
export async function settle() { await act(async () => { for (let n = 0; n < 20; n++) await Promise.resolve(); }); }
export async function readyAgent(timeout?: number) {
  await screen.findByRole("region", { name: "个人 Agent 研究工作区" }, { timeout });
  await waitFor(() => { if (!document.querySelector(".wb-agent-session-link")) throw new Error("Session index not ready"); }, { timeout });
  await settle();
  await waitFor(() => { if (composer().disabled) throw new Error("Composer not ready"); }, { timeout });
}
export async function click(name: string | RegExp, role: "button" | "tab" = "button") {
  for (const element of document.querySelectorAll<HTMLDetailsElement>("details")) {
    if ([...element.querySelectorAll("button")].some(button => typeof name === "string" ? button.textContent === name : name.test(button.textContent || ""))) {
      if (!element.open) fireEvent.click(element.querySelector("summary")!);
    }
  }
  fireEvent.click(screen.getByRole(role, { name })); await settle();
}
export function selectNestedText(start = 1, end = 8) {
  const block = document.querySelector<HTMLElement>(`[data-report-pointer="${NESTED_BLOCK}"]`);
  if (!block) throw new Error("Nested report block missing");
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walker.nextNode()) if (!walker.currentNode.parentElement?.closest('[data-selection-ignore="true"]')) nodes.push(walker.currentNode as Text);
  function boundary(offset: number): [Text, number] {
    for (const node of nodes) { if (offset <= node.length) return [node, offset]; offset -= node.length; }
    throw new Error("Selection offset outside canonical report text");
  }
  const range = document.createRange(); range.setStart(...boundary(start)); range.setEnd(...boundary(end));
  const selection = window.getSelection()!; selection.removeAllRanges(); selection.addRange(range);
  fireEvent.mouseUp(block);
  return selection.toString();
}
