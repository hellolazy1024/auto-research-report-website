// @vitest-environment jsdom
import { render, screen, cleanup, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FeedbackLookupCard, feedbackLookupPage } from "./agent-feedback-results";
import { agentWorkspaceReducer, createInitialAgentWorkspaceState } from "./workbench-agent-state";

const target = { dailyReportId: `daily:2026-12-01@${"a".repeat(64)}`, anchor: "pub-sel:v1?ptr=%2Fintro%2F0&s=0&e=1" };
const input = () => ({ countScope: "filters_without_keyword_or_id", filteredTotal: 12, returnedItems: 1, scannedItems: 2, hasMore: true, nextOffset: 2,
  lookup: { query: "关键词", limit: 10, state: null, rating: "problem", status: null, feedbackId: null },
  items: [{ id: "10000000-0000-0000-0000-000000000001", revision: 1, state: "active", rating: "problem", assessment: "pending", note: "<script>alert(1)</script>", result: "", highlightText: "原文😀", target, textTruncated: false }] });
afterEach(cleanup);
describe("owner feedback result rendering", () => {
  it("shows separate count scopes and safe internal links without interpreting note HTML", () => {
    const page = feedbackLookupPage(input())!;
    const next = vi.fn();
    render(<MemoryRouter><FeedbackLookupCard page={page} onNext={next} /></MemoryRouter>);
    expect(screen.getByText(/总数未按关键词/)).toBeTruthy();
    expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy();
    expect(document.querySelector("script")).toBeNull();
    expect(screen.getByRole("link", { name: "查看原文" }).getAttribute("href")).toContain("selection=");
    fireEvent.click(screen.getByRole("button", { name: "准备查询下一页反馈" }));
    expect(next).toHaveBeenCalledTimes(1);
  });
  it("does not enable next-page actions while another draft must be preserved", () => {
    render(<MemoryRouter><FeedbackLookupCard page={feedbackLookupPage(input())!} disabled onNext={vi.fn()} /></MemoryRouter>);
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(true);
  });
  it.each(["foreign-id", "javascript:alert(1)"])("rejects malformed result identity %s", id => {
    const data = input(); data.items[0].id = id;
    expect(feedbackLookupPage(data)).toBeUndefined();
  });
  it("rejects invalid sources and misleading pagination", () => {
    const data = input(); data.items[0].target = { ...target, dailyReportId: "private:someone-else" };
    expect(feedbackLookupPage(data)).toBeUndefined();
    expect(feedbackLookupPage({ ...input(), nextOffset: 0 })).toBeUndefined();
  });
  it("retains explicit filters but restarts pagination when the question changes", () => {
    let state = createInitialAgentWorkspaceState();
    state = agentWorkspaceReducer(state, { type: "COMPOSER", patch: { selectedSkill: "feedback_lookup", feedbackLookup: { query: "关键词", rating: "problem", offset: 20, limit: 10 } } });
    state = agentWorkspaceReducer(state, { type: "COMPOSER", patch: { text: "目前处理到哪了" } });
    expect(state.composer.feedbackLookup).toMatchObject({ query: "关键词", rating: "problem", offset: 0 });
    state = agentWorkspaceReducer(state, { type: "COMPOSER", patch: { selectedSkill: "note_lookup" } });
    expect(state.composer.feedbackLookup).toBeUndefined();
  });
});
