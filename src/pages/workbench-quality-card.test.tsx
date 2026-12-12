// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ResearchProgressCard } from "./WorkbenchAgentToolCard";
import type { ResearchCard } from "./workbench-agent-contracts";
import { parseResearchQuality, type QualityStatus, type ResearchQuality } from "./workbench-quality";

const query = "请比较专家卸载机制、证据边界与最小验证方案。".repeat(15);
const projection = (qualityStatus: QualityStatus): ResearchQuality => ({ qualityStatus,
  bodyProduced: ["sufficient", "limited"].includes(qualityStatus),
  evidence: qualityStatus === "sufficient" ? { papersRetrieved: 2, papersRead: 1, directSources: 1, relatedSources: 1 }
    : { papersRetrieved: 0, papersRead: 0, directSources: 0, relatedSources: 1 },
  missingRequirements: qualityStatus === "sufficient" ? [] : ["question:q2", "minimal_validation"],
  reasonCodes: qualityStatus === "sufficient" ? [] : ["no_papers", "related_only_pr"], nextActions: [],
});
const card = (extra: Partial<ResearchCard> = {}): ResearchCard => ({
  callId: "call1", sessionId: "session1", turnId: "turn1", toolName: "research_query", createdAt: 1,
  projectId: "study1", query, title: "专家卸载研究", days: 30, draft: { projectId: "study1", query, days: 30 },
  status: "confirmed", draftVersion: 1, authzVersion: 1, argumentsDigest: "digest", confirmationExpiresAt: 1,
  confirmationHash: "hash", researchIdempotencyKey: "old-submission", jobId: "old-job", reportId: "old-job",
  jobStatus: "complete", progressPhase: "ready", reportReady: true,
  quota: { dailyGenerationLimit: 5, charged: 1, active: 0, activeJobLimit: 1, day: "2026-12-07", resetsAt: "2100-01-01T00:00:00Z", remainingDaily: 4, remainingActive: 1, timezone: "Asia/Shanghai" },
  ...extra,
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("honest research completion cards", () => {
  it.each([
    ["sufficient", "研究完成，可打开报告", "打开报告"],
    ["limited", "已生成部分结果", "查看已有结果"],
    ["insufficient", "证据不足", "查看已找到材料"],
    ["unavailable", "研究未完成", "查看已有材料"],
    ["unknown", "旧版报告，尚无问题覆盖评估", "打开报告"],
  ] as const)("renders %s separately from readable file delivery", (status, message, openLabel) => {
    const open = vi.fn();
    render(<ResearchProgressCard card={card(projection(status))} onOpenReport={open} />);
    expect(screen.getByRole("status").textContent).toBe(message);
    expect(screen.getByRole("heading", { level: 3 }).textContent).toBe("专家卸载研究");
    expect(screen.getByText("完整原提问").parentElement?.textContent).toContain(query);
    fireEvent.click(screen.getByRole("button", { name: openLabel }));
    expect(open).toHaveBeenCalledExactlyOnceWith("old-job");
    expect(screen.getByRole("region", { name: "研究进度" }).textContent).not.toContain("报告就绪");
    if (status !== "sufficient" && status !== "unknown") {
      expect(screen.getByRole("note", { name: "未回答项与缺项" }).textContent).toContain("研究问题 q2 尚未回答");
      expect(screen.getByRole("note").textContent).toContain("最小验证方案");
      expect(screen.getByText("未检索到论文材料")).toBeTruthy();
      expect(screen.getByText("仅有间接参考，不能代替直接研究证据")).toBeTruthy();
    }
  });

  it.each([undefined, null, "sufficient", {}, { qualityStatus: "sufficient", bodyProduced: "true" }, { qualityStatus: "constructor" }])("fails closed for absent or malformed quality %j", invalid => {
    const data = card({ ...invalid as Partial<ResearchCard>, job: { reviewStatus: "approved", synthesisStatus: "generated" } });
    render(<ResearchProgressCard card={data} onOpenReport={vi.fn()} />);
    expect(screen.getByRole("status").textContent).toBe("旧版报告，尚无问题覆盖评估");
    expect(screen.queryByText("研究完成，可打开报告")).toBeNull();
  });

  it.each([
    { bodyProduced: false, evidence: { papersRetrieved: 0, papersRead: 0, directSources: 0, relatedSources: 0 }, missingRequirements: ["research_questions"], reasonCodes: ["question_unanswered"], nextActions: [] },
    { bodyProduced: false }, { bodyProduced: null }, { bodyProduced: undefined },
    { missingRequirements: ["research_questions"] },
    { evidence: { papersRetrieved: 2, papersRead: 1, directSources: 0, relatedSources: 1 } },
    { evidence: { papersRetrieved: 0, papersRead: 0, directSources: 0, relatedSources: 0 } },
    ...["no_papers", "no_papers_read", "papers_not_cited_in_body", "paper_reading_unavailable", "empty_synthesis", "invalid_citations", "no_direct_evidence", "related_only_pr", "question_unanswered", "missing_output", "review_not_approved", "source_limited", "budget_exhausted", "source_unavailable", "model_unavailable", "missing_requirements", "insufficient_evidence", "review_rejected", "unavailable", "deadline_exceeded", "unknown_failure"].map(code => ({ reasonCodes: [code] })),
  ])("renders contradictory sufficient metadata conservatively %j", overrides => {
    render(<ResearchProgressCard card={card({ ...projection("sufficient"), ...overrides })} onOpenReport={vi.fn()} />);
    expect(screen.getByRole("status").textContent).toBe("旧版报告，尚无问题覆盖评估");
    expect(screen.getByRole("region", { name: "研究进度" }).getAttribute("data-quality")).toBe("unknown");
    expect(screen.queryByText("研究完成，可打开报告")).toBeNull();
    expect(screen.queryByText("本次未形成有证据支持的实质正文。")).toBeNull();
    expect(screen.getByRole("button", { name: "打开报告" })).toBeTruthy();
  });

  it("renders sufficient for direct PR evidence without papers", () => {
    render(<ResearchProgressCard card={card({ ...projection("sufficient"), evidence: { papersRetrieved: 0, papersRead: 0, directSources: 1, relatedSources: 0 } })} onOpenReport={vi.fn()} />);
    expect(screen.getByRole("status").textContent).toBe("研究完成，可打开报告");
    expect(screen.queryByText("本次未形成有证据支持的实质正文。")).toBeNull();
  });

  it("explains an unavailable stop and absence of substantive body", () => {
    render(<ResearchProgressCard card={card({ ...projection("unavailable"), reasonCodes: ["budget_exhausted", "model_unavailable"] })} onOpenReport={vi.fn()} />);
    expect(screen.getByText("已达到本次研究的预算或时间上限")).toBeTruthy();
    expect(screen.getByText("综合或审阅未完成，研究已停止")).toBeTruthy();
    expect(screen.getByText("本次未形成有证据支持的实质正文。")).toBeTruthy();
  });

  it.each([undefined, "😀".repeat(40), "<unsafe title>"])("bounds title fallback independently of the full question %s", title => {
    render(<ResearchProgressCard card={card({ title })} onOpenReport={vi.fn()} />);
    expect([...(screen.getByRole("heading", { level: 3 }).textContent || "")].length).toBeLessThanOrEqual(32);
    expect(screen.getByText("完整原提问").parentElement?.textContent).toContain(query);
  });

  it.each([
    { reportArchived: true }, { progressPhase: "archived" as const }, { status: "deleted" as const },
    { userReadableUntil: "2000-01-01T00:00:00Z" }, { reportReady: false },
  ])("never offers unreadable or archived products %j", state => {
    render(<ResearchProgressCard card={card({ ...projection("insufficient"), ...state })} onOpenReport={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "查看已找到材料" })).toBeNull();
    if (state.reportReady !== false) expect(screen.queryByLabelText("研究质量")).toBeNull();
  });

  it.each([
    ["adjust_terms", "调整检索词后重新研究", 30],
    ["expand_days", "扩大时间范围", 90],
    ["retry_later", "稍后手动重试", 30],
  ] as const)("%s only opens an editable draft, without submission or charging", (action, label, days) => {
    const fetcher = vi.fn(), open = vi.fn(), refresh = vi.fn(), storage = vi.spyOn(Storage.prototype, "setItem");
    vi.stubGlobal("fetch", fetcher);
    const oldCard = card({ ...projection("insufficient"), nextActions: [{ action, label }] });
    render(<ResearchProgressCard card={oldCard} onOpenReport={open} onRefresh={refresh} />);
    fireEvent.click(screen.getByRole("button", { name: label }));
    const draft = screen.getByRole("region", { name: "新研究草稿" });
    expect((within(draft).getByRole("textbox") as HTMLTextAreaElement).value).toBe(query);
    expect((within(draft).getByRole("combobox") as HTMLSelectElement).value).toBe(String(days));
    fireEvent.change(within(draft).getByRole("textbox"), { target: { value: "手动调整后的新问题" } });
    expect(oldCard.query).toBe(query); expect(oldCard.days).toBe(30);
    expect(draft.textContent).toContain("此处不会提交或消耗次数");
    expect(within(draft).queryByRole("button", { name: "开始研究" })).toBeNull();
    expect(fetcher).not.toHaveBeenCalled(); expect(open).not.toHaveBeenCalled(); expect(refresh).not.toHaveBeenCalled(); expect(storage).not.toHaveBeenCalled();
  });

  it("ignores unsafe next actions and extra source/trace fields", () => {
    const clean = parseResearchQuality({ ...projection("limited"), nextActions: [
      { action: "auto_paid_retry", label: "立即收费重跑" }, { action: "retry_later", label: "https://evil.test" },
      { action: "expand_days", label: "扩大时间范围", trace: "private trace", url: "https://evil.test" },
    ], questionCoverage: "private excerpt" });
    expect(clean.nextActions).toEqual([{ action: "expand_days", label: "扩大时间范围" }]);
    expect(JSON.stringify(clean)).not.toMatch(/private|https/);
  });
});
