// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useRef, useState } from "react";
import WorkbenchAgentComposer from "./WorkbenchAgentComposer";
import { createInitialAgentWorkspaceState, DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";
import type { ProjectKnowledgeSettings, StructuredReferenceChip } from "./workbench-agent-contracts";

afterEach(cleanup);

it("combines compact report references with independent public and project source permissions", () => {
  const reference: StructuredReferenceChip = { id: "report:r1:catalog-v3", kind: "report", studyId: "p1",
    reportId: "r1", reportVersion: "catalog-v3", label: "保留在请求中的完整原始提问及尾部关键词" };
  const onAddReference = vi.fn(), onSelectSkill = vi.fn();
  function Composer({ settings }: { settings: ProjectKnowledgeSettings }) {
    const [composer, setComposer] = useState(createInitialAgentWorkspaceState().composer);
    return <WorkbenchAgentComposer composer={composer} streaming={false} textareaRef={useRef<HTMLTextAreaElement>(null)}
      reports={[{ reference, number: 17, title: "精简报告标题" }]} sections={[]} settings={settings}
      onChange={change => setComposer(current => ({ ...current, ...change }))} onSelectSkill={onSelectSkill}
      onAddReference={onAddReference} onSend={vi.fn()} onCancelTurn={vi.fn()} />;
  }
  const view = render(<Composer settings={{ ...DEFAULT_PROJECT_SETTINGS, use_reports: true, use_public_daily: false }} />);
  const input = screen.getByRole("textbox", { name: "消息" });
  fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" }));
  const publicOption = screen.getByRole("option", { name: "@检索公开资料" });
  expect(publicOption.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(publicOption);
  expect(onSelectSkill).not.toHaveBeenCalled();
  expect(screen.getByRole("option", { name: "@报告：精简报告标题" }).getAttribute("aria-disabled")).toBe("false");

  fireEvent.change(input, { target: { value: "@尾部关键词" } });
  const reportOption = screen.getByRole("option", { name: "@报告：精简报告标题" });
  expect(reportOption.getAttribute("aria-description")).toBe("报告 #17");
  expect(reportOption.getAttribute("title")).toBe(reference.label);
  fireEvent.click(reportOption);
  expect(onAddReference).toHaveBeenCalledExactlyOnceWith(reference);

  view.rerender(<Composer settings={{ ...DEFAULT_PROJECT_SETTINGS, use_reports: false, use_public_daily: true }} />);
  fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" }));
  const blockedReport = screen.getByRole("option", { name: "@报告：精简报告标题" });
  expect(blockedReport.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(blockedReport);
  expect(onAddReference).toHaveBeenCalledTimes(1);
  const enabledPublic = screen.getByRole("option", { name: "@检索公开资料" });
  expect(enabledPublic.getAttribute("aria-disabled")).toBe("false");
  fireEvent.click(enabledPublic);
  expect(onSelectSkill).toHaveBeenCalledExactlyOnceWith("public_daily_search");
});
