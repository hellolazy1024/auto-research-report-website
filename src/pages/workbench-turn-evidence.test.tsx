// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import WorkbenchTurnEvidence from "./WorkbenchTurnEvidence";
import type { TurnEvidence } from "./workbench-agent-contracts";

afterEach(cleanup);
const hit = { resourceId: "n1", sourceId: "public-1", sourceType: "public_daily", title: "原始资料标题", text: "本轮原始证据片段", sourcePath: "2026-12-05 > V6", day: "2026-12-05", sourceArchived: false, score: 0.8, modelId: null, level: 3,
  url: "https://github.com/vllm-project/vllm/pull/67510", reportUrl: "/#/reports/2026-12-05?section=V6" };
const result: TurnEvidence = { turnId: "t1", sessionId: "s1", status: "ready", hits: [hit] };
function toggle(open: boolean) {
  const details = screen.getByText("查看本次依据").closest("details")!;
  act(() => { details.open = open; fireEvent(details, new Event("toggle")); });
}
it("lazily reads original evidence, identifies its source, and revalidates on reopen", async () => {
  const load = vi.fn().mockResolvedValue(result);
  render(<WorkbenchTurnEvidence turnId="t1" load={load} />); expect(load).not.toHaveBeenCalled();
  toggle(true); await screen.findByText("本轮原始证据片段");
  expect(screen.getByText("公开日报")).toBeTruthy(); expect(screen.getByText("原始资料标题")).toBeTruthy();
  expect(screen.getByRole("link", { name: "打开原始来源" }).getAttribute("href")).toBe(hit.url);
  const daily = screen.getByRole("link", { name: "打开公开日报" });
  expect(daily.getAttribute("href")).toBe(hit.reportUrl);
  expect(daily.getAttribute("target")).toBe("_blank");
  expect(daily.getAttribute("rel")).toBe("noopener noreferrer");
  toggle(false); toggle(true); await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
  expect(load.mock.calls.every(call => call[0] === "t1")).toBe(true);
});
it.each(["ready", "unavailable", "not_recorded"] as const)("explains the %s empty state", async status => {
  render(<WorkbenchTurnEvidence turnId="t1" load={vi.fn().mockResolvedValue({ ...result, status, hits: [] })} />);
  toggle(true);
  await screen.findByText(status === "ready" ? "本轮检索没有命中资料。" : status === "unavailable" ? /本次依据已不可用/ : /没有可恢复的检索记录/);
});
it("keeps failures retryable without submitting a new conversation turn", async () => {
  const load = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(result);
  render(<WorkbenchTurnEvidence turnId="t1" load={load} />); toggle(true);
  fireEvent.click(await screen.findByRole("button", { name: "重试读取依据" }));
  await screen.findByText("本轮原始证据片段"); expect(load).toHaveBeenCalledTimes(2);
});
it("aborts old-turn requests and never attaches a late result to the next answer", async () => {
  let resolve!: (value: TurnEvidence) => void;
  const load = vi.fn().mockReturnValueOnce(new Promise(yes => { resolve = yes; })).mockResolvedValue({ ...result, turnId: "t2", hits: [] });
  const view = render(<WorkbenchTurnEvidence key="t1" turnId="t1" load={load} />); toggle(true);
  const signal = load.mock.calls[0][1] as AbortSignal;
  view.rerender(<WorkbenchTurnEvidence key="t2" turnId="t2" load={load} />); expect(signal.aborted).toBe(true);
  await act(async () => resolve(result)); toggle(true); await screen.findByText("本轮检索没有命中资料。");
  expect(screen.queryByText("本轮原始证据片段")).toBeNull();
});
it("does not turn unsafe stored URLs into clickable links", async () => {
  render(<WorkbenchTurnEvidence turnId="t1" load={vi.fn().mockResolvedValue({ ...result, hits: [{ ...hit, url: "javascript:alert(1)", reportUrl: "//other.example/" }] })} />);
  toggle(true); await screen.findByText("本轮原始证据片段"); expect(screen.queryByRole("link")).toBeNull();
});
