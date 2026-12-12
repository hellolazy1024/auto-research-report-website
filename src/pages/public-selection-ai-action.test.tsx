// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AgentSelectionProvider } from "./AgentSelectionContext";
import PublicSelectionAIAction from "./PublicSelectionAIAction";
import type { PublicSelection } from "./public-content-source";

afterEach(cleanup);
const selection: PublicSelection = {
  source: { kind: "page", id: "topics-sample", version: "a".repeat(64) },
  target: { dailyReportId: "page:topics-sample@" + "a".repeat(64), anchor: "pub-sel:v1?ptr=%2Fblocks%2F1&s=0&e=2" },
  highlightText: "甲😀", blockPointer: "/blocks/1", start: 0, end: 2,
};
it("prepares a fixed page reference only after a click, keeping quote separate", () => {
  const openSelection = vi.fn(), onPrepared = vi.fn();
  render(<AgentSelectionProvider value={{openSelection}}><PublicSelectionAIAction selection={selection} onPrepared={onPrepared}/></AgentSelectionProvider>);
  expect(openSelection).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "放入AI助手"}));
  const [reference, quote] = openSelection.mock.calls[0];
  expect(reference).toEqual({id: expect.any(String), kind: "public_selection", label: "专题选文", ...selection.target});
  expect(quote).toBe("甲😀");
  expect(onPrepared).toHaveBeenCalledTimes(1);
});
it("does not expose a backend action without the assistant provider", () => {
  render(<PublicSelectionAIAction selection={selection}/>);
  expect(screen.queryByRole("button")).toBeNull();
});
it("does not prepare a disabled selection", () => {
  const openSelection = vi.fn();
  render(<AgentSelectionProvider value={{openSelection}}><PublicSelectionAIAction selection={selection} disabled/></AgentSelectionProvider>);
  fireEvent.click(screen.getByRole("button"));
  expect(openSelection).not.toHaveBeenCalled();
});
