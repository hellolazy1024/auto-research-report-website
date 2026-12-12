import type { LocalFileAnchor } from "./workbench-local-files-types";
// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import WorkbenchAgentConversation, { type WorkbenchAgentConversationProps } from "./WorkbenchAgentConversation";
import WorkbenchAgentMessage, { AgentCitations } from "./WorkbenchAgentMessage";
import { RetrievalTraceCard } from "./WorkbenchAgentToolCard";
import WorkbenchTurnEvidence from "./WorkbenchTurnEvidence";
import { normalizeAgentSessionDetail, WorkbenchAgentApi } from "./workbench-agent-api";
import type { AgentCitation, AgentMessage, AgentSSEEvent, RetrievalTraceHit, TurnEvidence } from "./workbench-agent-contracts";
import { agentWorkspaceReducer, createInitialAgentWorkspaceState, type AgentWorkspaceState } from "./workbench-agent-state";
import { parseAgentSSEFrame } from "./workbench-agent-stream";

// Protocol fixtures only: these assertions exercise entry callbacks, not document rendering.
const at = "2026-12-09T04:00:00Z", sessionId = "entry-session", turnId = "entry-turn";
const source = { fileId: "same-document", parseVersion: "v1", title: "实验记录.txt", representation: "native" as const };
const textCitations: AgentCitation[] = [
  { ...source, citationId: "methods-citation", resourceId: "local:methods", locationId: "methods",
    location: { kind: "text", lineStart: 3, lineEnd: 3, paragraph: 2, charStart: 17, charEnd: 38 }, selection: { start: 2, end: 8 } },
  { ...source, citationId: "results-citation", resourceId: "local:results", locationId: "results",
    location: { kind: "text", lineStart: 7, lineEnd: 8, paragraph: 4, charStart: 90, charEnd: 123 }, textSelection: { start: 7, end: 12 } },
];
const pdfCitations: AgentCitation[] = [
  { ...source, title: "实验记录.pdf", citationId: "table-citation", resourceId: "local:table", locationId: "table",
    location: { kind: "pdf", page: 8, bbox: [40, 322, 555, 542], pageWidth: 595, pageHeight: 842, rotation: 0 }, representation: "ocr", aiReviewed: false },
  { ...source, title: "实验记录.pdf", citationId: "figure-citation", resourceId: "local:figure", locationId: "figure",
    location: { kind: "pdf", page: 9, bbox: [28, 75, 340, 310], pageWidth: 595, pageHeight: 842, rotation: 90 }, representation: "visual_description" },
];
const message = (citations: AgentCitation[]): AgentMessage => ({
  messageId: "answer", turnId, sessionId, role: "assistant", body: "两种配置在同一台机器测量。结果见引用。",
  sourceRefs: ["local_file:same-document"], createdAt: at, citations,
});
const session = { sessionId, title: "文献问答", studyId: null, memoryMode: "confirm_first" as const, messages: [] as AgentMessage[] };
const initialState = (): AgentWorkspaceState => ({ ...createInitialAgentWorkspaceState(), activeSessionId: sessionId, sessionDetail: session });
function emit(state: AgentWorkspaceState, event: AgentSSEEvent["event"], payload: unknown) {
  const seq = state.activeTurn!.lastSeq + 1;
  const parsed = parseAgentSSEFrame(`id: ${turnId}:${seq}\nevent: ${event}\ndata: ${JSON.stringify({ v: 1, turnId, seq, at, payload })}\n\n`, turnId)!;
  return agentWorkspaceReducer(state, { type: "SSE_EVENT", event: parsed });
}
function conversationProps(state: AgentWorkspaceState, open: ReturnType<typeof vi.fn<(anchor: LocalFileAnchor) => void>>): WorkbenchAgentConversationProps {
  return {
    state, onOpenLocalFile: open, onOpenReport: vi.fn(), onToggleReader: vi.fn(), examples: null,
    knowledgeCount: 1, onAvailableSources: vi.fn(), onRenameTitle: vi.fn().mockResolvedValue(undefined),
    onToggleDrawer: vi.fn(), onRefresh: vi.fn(), onRefreshFailure: vi.fn(), onRetrySupersede: vi.fn(),
    onRetryUncertainTurn: vi.fn(), onPrepareResearch: vi.fn(), onConfirmResearch: vi.fn(), onRejectResearch: vi.fn(),
    onRefreshResearch: vi.fn(), onStartResearch: vi.fn(),
    memoryProposalProps: () => { throw new Error("No memory proposal belongs to these fixtures"); },
  };
}
function assertAnswerClicks(open: ReturnType<typeof vi.fn<(anchor: LocalFileAnchor) => void>>, citations: AgentCitation[]) {
  open.mockClear();
  const entries = within(screen.getByRole("list", { name: "回答引用" })).getAllByRole("button");
  expect(entries).toHaveLength(2);
  entries.forEach((entry, index) => {
    fireEvent.click(entry);
    expect(open).toHaveBeenCalledTimes(index + 1);
    expect(open.mock.calls[index][0]).toStrictEqual(citations[index]);
  });
}
function hitsFor(citations: AgentCitation[]): RetrievalTraceHit[] {
  return citations.map((citation, index) => ({
    ...citation, resourceId: citation.resourceId!, sourceId: "local_file:same-document", sourceType: "local_file",
    sourceArchived: false, score: 0.8 - index / 10, modelId: null, sourcePath: "实验记录", title: citation.title!,
    level: 3, text: `当时保存的片段 ${index + 1}`,
  }));
}
function toggleEvidence(open: boolean) {
  const element = screen.getByText("查看本次依据").closest("details")!;
  act(() => { element.open = open; fireEvent(element, new Event("toggle")); });
}
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
afterEach(cleanup);

describe.each([{ name: "text selections", citations: textCitations }, { name: "PDF areas", citations: pdfCitations }])("local evidence entry: $name", ({ citations }) => {
  it("keeps two positions independently clickable during streaming, after completion, and after history normalization", () => {
    const open = vi.fn();
    let state = agentWorkspaceReducer(initialState(), { type: "TURN_START", turn: { turnId, sessionId, state: "running" } });
    state = emit(state, "message.delta", { messageId: "answer", text: message(citations).body });
    citations.forEach(citation => { state = emit(state, "citation.attached", { ...citation, messageId: "answer" }); });
    const attached = citations.map(citation => ({ ...citation, messageId: "answer" }));
    const props = conversationProps(state, open);
    const view = render(<MemoryRouter><WorkbenchAgentConversation {...props} /></MemoryRouter>);
    expect(screen.getByText("助手 · 正在回答")).toBeTruthy();
    assertAnswerClicks(open, attached);

    state = emit(state, "turn.completed", { status: "completed", settlementState: "settled" });
    view.rerender(<MemoryRouter><WorkbenchAgentConversation {...props} state={state} /></MemoryRouter>);
    expect(screen.getAllByRole("article", { name: "助手消息" })).toHaveLength(1);
    assertAnswerClicks(open, attached);

    // Model a refreshed response with no live turn; use the real SDK normalizer.
    state = { ...initialState(), sessionDetail: normalizeAgentSessionDetail(JSON.parse(JSON.stringify({ ...session, messages: [message(attached)] })), sessionId) };
    view.rerender(<MemoryRouter><WorkbenchAgentConversation {...props} state={state} /></MemoryRouter>);
    expect(screen.queryByLabelText("当前执行")).toBeNull();
    assertAnswerClicks(open, attached);
  });

  it("opens each live retrieval item directly with one click", () => {
    const hits = hitsFor(citations), open = vi.fn();
    render(<RetrievalTraceCard hits={hits} onOpenLocalFile={open} />);
    fireEvent.click(screen.getByText("已检索 2 条资料"));
    const entries = screen.getAllByRole("button", { name: "查看文件原文" });
    expect(entries).toHaveLength(2);
    entries.forEach((entry, index) => {
      fireEvent.click(entry);
      expect(open).toHaveBeenCalledTimes(index + 1);
      expect(open.mock.calls[index][0]).toStrictEqual(hits[index]);
    });
  });

  it("preserves both positions through the historical sources SDK and opens either item without another chooser", async () => {
    const hits = hitsFor(citations), open = vi.fn();
    const result: TurnEvidence = { turnId, sessionId, status: "ready", hits };
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(json(result));
    const api = new WorkbenchAgentApi({ getCsrfToken: () => "" }, { fetchImpl: fetcher });
    const load = vi.fn((id: string, signal: AbortSignal) => api.getTurnSources(id, signal));
    render(<WorkbenchTurnEvidence turnId={turnId} load={load} onOpenLocalFile={open} />);
    expect(fetcher).not.toHaveBeenCalled();
    toggleEvidence(true);
    const entries = await screen.findAllByRole("button", { name: "查看文件原文" });
    expect(entries).toHaveLength(2);
    entries.forEach((entry, index) => {
      fireEvent.click(entry);
      expect(open).toHaveBeenCalledTimes(index + 1);
      expect(open.mock.calls[index][0]).toStrictEqual(hits[index]);
    });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][0]).toBe(`/api/agent/turns/${turnId}/sources`);
  });
});

it.each([false, true])("does not open deleted citations, including redacted history (redacted=%s)", sourceRedacted => {
  const open = vi.fn(), saved = { ...message([{ ...textCitations[0], sourceDeleted: true }]), sourceRedacted };
  render(<WorkbenchAgentMessage message={saved} onOpenLocalFile={open} />);
  expect(screen.getByText("来源已删除")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  if (sourceRedacted) expect(screen.queryByText(saved.body)).toBeNull();
  expect(open).not.toHaveBeenCalled();
});

it.each(["fileId", "parseVersion", "locationId"] as const)("does not infer a missing %s from the filename, resource ID, or excerpt", field => {
  const open = vi.fn(), citation = { ...textCitations[0], [field]: undefined, sourcePath: "实验记录.txt:3", title: "实验记录.txt 第 3 行" };
  const saved = { ...message([citation]), citationNotice: "原位置不可用；保留当时回答，无法恢复可靠的引用位置。" };
  const history = normalizeAgentSessionDetail(JSON.parse(JSON.stringify({ ...session, messages: [saved] })), sessionId);
  render(<WorkbenchAgentMessage message={history.messages[0]} onOpenLocalFile={open} />);
  expect(screen.getByText(saved.body)).toBeTruthy();
  expect(screen.getByText(saved.citationNotice)).toBeTruthy();
  expect(screen.getByText(citation.title)).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  expect(open).not.toHaveBeenCalled();
});

it.each([403, 404, 410])("removes formerly readable historical entries when revalidation returns %s", async status => {
  const open = vi.fn(), hits = hitsFor(textCitations);
  const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ turnId, sessionId, status: "ready", hits }))
    .mockResolvedValueOnce(json({ detail: { code: "file_scope_unavailable", message: "Source unavailable" } }, status));
  const api = new WorkbenchAgentApi({ getCsrfToken: () => "" }, { fetchImpl: fetcher });
  const load = (id: string, signal: AbortSignal) => api.getTurnSources(id, signal);
  render(<WorkbenchTurnEvidence turnId={turnId} load={load} onOpenLocalFile={open} />);
  toggleEvidence(true);
  await screen.findAllByRole("button", { name: "查看文件原文" });
  toggleEvidence(false);
  toggleEvidence(true);
  await screen.findByRole("alert");
  expect(screen.getByRole("alert").textContent).toContain("本次依据已不可用，来源可能已删除或访问权限已变化。");
  expect(screen.queryByRole("button", { name: "查看文件原文" })).toBeNull();
  expect(screen.queryByText(hits[0].text)).toBeNull();
  expect(open).not.toHaveBeenCalled();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it("keeps the existing report, public selection, and external citation actions alongside a local file", () => {
  const open = vi.fn(), report = vi.fn();
  const publicTarget = { dailyReportId: `daily:2026-12-01@${"a".repeat(64)}`, anchor: "pub-sel:v1?ptr=%2Fintro%2F0&s=0&e=2" };
  render(<MemoryRouter><AgentCitations citations={[
    textCitations[0], { title: "项目报告", reportId: "report-1", sectionId: "section-2" },
    { title: "公开选文", publicTarget },
    { title: "外部论文", url: "https://example.org/paper" },
  ]} onOpenLocalFile={open} onOpenReport={report} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "实验记录.txt" }));
  expect(open).toHaveBeenCalledExactlyOnceWith(textCitations[0]);
  expect(report).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "项目报告" }));
  expect(report).toHaveBeenCalledExactlyOnceWith("report-1", "section-2");
  const href = screen.getByRole("link", { name: "公开选文 · 定位原文" }).getAttribute("href")!;
  expect(new URL(href, "https://fixture.invalid").searchParams.get("selection")).toBe(publicTarget.anchor);
  expect(screen.getByRole("link", { name: "外部论文" }).getAttribute("href")).toBe("https://example.org/paper");
});
