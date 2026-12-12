// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { WorkbenchMechanismMatrix } from "./WorkbenchMechanismMatrix";
import { matrixFixture as entry } from "./workbench-project-judgments-fixtures";

afterEach(cleanup);
describe("mechanism matrix", () => {
  it("keeps support, refutation and unknown in separate condition rows", () => {
    render(<WorkbenchMechanismMatrix entries={[
      { ...entry, evidenceId: "support", relation: "supports", unknownReason: null },
      { ...entry, evidenceId: "refutation", relation: "refutes", unknownReason: null, evidenceConditions: { ...entry.evidenceConditions, hardware: "different GPU" }, conditionMismatch: ["hardware"] },
      { ...entry, evidenceId: "unmeasured", relation: "unknown", unknownReason: "No measurement yet" },
    ]} />);
    expect(screen.getAllByRole("row")).toHaveLength(4);
    expect(screen.getByText("支持").getAttribute("data-relation")).toBe("supports");
    expect(screen.getByText("反证").getAttribute("data-relation")).toBe("refutes");
    expect(screen.getByText("No measurement yet").parentElement?.getAttribute("data-relation")).toBe("unknown");
    expect(screen.getAllByText("不可直接比较")).toHaveLength(3);
    expect(screen.getByText("条件差异或缺失：hardware")).toBeTruthy();
    expect(screen.getByText(/different GPU/)).toBeTruthy();
  });
  it("contains the wide table in a 375px panel with keyboard access", () => {
    const { container } = render(<div style={{ width: 375 }}><WorkbenchMechanismMatrix entries={[entry]} /></div>);
    const region = screen.getByRole("region", { name: "矩阵横向滚动区域" });
    expect(region.tabIndex).toBe(0);
    expect(within(region).getByRole("table")).toBeTruthy();
    // Read the real stylesheet: Vitest intentionally stubs CSS module imports.
    const style = document.createElement("style"); style.textContent = readFileSync(resolve("src/pages/workbench-project-judgments.css"), "utf8"); document.head.append(style);
    try {
      expect(getComputedStyle(region).overflowX).toBe("auto");
      expect(getComputedStyle(region).maxWidth).toBe("100%");
      expect(getComputedStyle(container.querySelector("section")!).minWidth).toBe("0");
      expect(getComputedStyle(within(region).getByRole("table")).minWidth).toBe("900px");
    } finally { style.remove(); }
  });
  it("has an explicit empty state", () => {
    render(<WorkbenchMechanismMatrix entries={[]} />);
    expect(screen.getByText("暂无可访问的矩阵证据。")).toBeTruthy();
  });
  it("labels scientific withdrawal and review independently of evidence relation", () => {
    render(<WorkbenchMechanismMatrix entries={[{ ...entry, judgmentLifecycle: "retracted", epistemicStatus: "refuted", needsReview: true }]} />);
    expect(screen.getByText("科学撤回（记录保留）")).toBeTruthy();
    expect(screen.getByText("判断已被反证")).toBeTruthy();
    expect(screen.getByText("来源关联变化，待复核")).toBeTruthy();
  });
});
