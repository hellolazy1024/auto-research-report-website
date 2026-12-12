// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkbenchFalsifiableCard } from "./WorkbenchFalsifiableCard";
import { AgentApiError } from "./workbench-agent-contracts";
import { judgmentFixture as fixture, judgmentEvidenceFixture as evidence } from "./workbench-project-judgments-fixtures";
import type { FalsifiableJudgmentCard } from "./workbench-research-contracts";

afterEach(cleanup);
const card = { ...fixture, readiness: "ready" as const, supportingEvidenceIds: [evidence.id] };
function setup(patch: Partial<FalsifiableJudgmentCard> = {}, save = vi.fn().mockResolvedValue(undefined)) {
  const remove = vi.fn().mockResolvedValue(undefined);
  const props = { card: { ...card, ...patch }, evidence: [evidence], onSave: save, onDelete: remove };
  return { ...render(<WorkbenchFalsifiableCard {...props} />), save, remove, props };
}
describe("falsifiable judgment card", () => {
  it("blocks all missing route fields and experiment requirements with field errors", async () => {
    const { save } = setup({ route: {}, experiment: null, supportingEvidenceIds: [] });
    fireEvent.click(screen.getByRole("button", { name: "提交判断" }));
    expect(save).not.toHaveBeenCalled();
    for (const label of ["近邻后续工作缝隙", "原文页码证据", "打破的隐含前提", "核心壁垒", "仍待验证临界条件", "撤回假设条件", "基线", "干预", "指标", "判定规则"]) {
      expect(screen.getByLabelText(label).getAttribute("aria-invalid")).toBe("true");
      expect(screen.getByText(`请填写${label}`)).toBeTruthy();
    }
    expect(screen.getByText("请选择至少一条含原文定位的可访问支持证据")).toBeTruthy();
  });
  it("saves an incomplete draft without filling in missing text", async () => {
    const { save } = setup({ route: {}, experiment: null, readiness: "draft" });
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0]).toMatchObject({ route: {}, readiness: "draft", experiment: { baseline: "", intervention: "" } });
  });
  it("submits all six fields and explicit experiment with the original revision", async () => {
    const { save } = setup();
    fireEvent.click(screen.getByRole("button", { name: "提交判断" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0]).toMatchObject([{ route: card.route, experiment: card.experiment, readiness: "ready" }, card.revision]);
  });
  it("shows 409 conflict and preserves the author's edited text", async () => {
    const { save } = setup({}, vi.fn().mockRejectedValue(new AgentApiError("Conflict", "version_conflict", 409)));
    fireEvent.change(screen.getByLabelText("核心壁垒"), { target: { value: "my unsaved reasoning" } });
    fireEvent.click(screen.getByRole("button", { name: "提交判断" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("版本冲突"));
    expect((screen.getByLabelText("核心壁垒") as HTMLTextAreaElement).value).toBe("my unsaved reasoning");
    expect(save).toHaveBeenCalledOnce();
  });
  it("shows structured backend field errors", async () => {
    setup({}, vi.fn().mockRejectedValue(new AgentApiError("Invalid", "judgment_validation", 422, { details: { errors: [{ field: "route.coreBarrier", code: "required", message: "Evidence does not establish this barrier" }] } })));
    fireEvent.click(screen.getByRole("button", { name: "提交判断" }));
    await waitFor(() => expect(screen.getByText("Evidence does not establish this barrier")).toBeTruthy());
  });
  it("keeps scientific withdrawal separate from irreversible privacy erasure", async () => {
    const { save, remove } = setup();
    fireEvent.click(screen.getByRole("button", { name: "科学撤回（保留历史）" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0].lifecycle).toBe("retracted");
    expect(remove).not.toHaveBeenCalled();
    await waitFor(() => expect((screen.getByRole("button", { name: "隐私彻底删除" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "隐私彻底删除" }));
    expect(remove).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "确认隐私删除" });
    expect(within(dialog).getByText(/无法恢复/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "隐私彻底删除" }));
    fireEvent.click(screen.getByRole("button", { name: "永久删除" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(card.revision));
    await screen.findByText("此判断卡及其修订记录已永久删除。");
    expect(screen.queryByLabelText("核心壁垒")).toBeNull();
    expect(screen.queryByText("科学修订历史")).toBeNull();
  });
  it("presents scientific history, review state and read-only restrictions", () => {
    render(<WorkbenchFalsifiableCard card={{ ...card, needsReview: true, dependencyIssues: ["evidence_unlinked"] }} evidence={[evidence]} history={[{ ...card, lifecycle: "superseded" }]} readOnly onSave={vi.fn()} onDelete={vi.fn()} />);
    expect(screen.getByText(/来源关联已变化/)).toBeTruthy();
    expect(screen.getByText(/superseded/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "提交判断" }) as HTMLButtonElement).disabled).toBe(true);
  });
  it("resets unsaved fields on project/revision changes", () => {
    const { rerender, props } = setup();
    fireEvent.change(screen.getByLabelText("核心壁垒"), { target: { value: "old private draft" } });
    rerender(<WorkbenchFalsifiableCard {...props} card={{ ...card, id: "other", projectId: "another", revision: 2, route: { coreBarrier: "new project" } }} />);
    expect((screen.getByLabelText("核心壁垒") as HTMLTextAreaElement).value).toBe("new project");
    expect(screen.queryByText("old private draft")).toBeNull();
  });
});
