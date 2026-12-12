// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AclGraphTopic from "./AclGraphTopic";
import { ACLGRAPH_PROBLEMS } from "./aclgraph-analysis";
import { graphSections, projectAnalysis } from "./analysis-text";
import { capturePublicSelection, publicSelectionPath } from "./public-content-source";
import { findPublicSelectionRange } from "./public-selection-range";
import versions from "./analysis-text-versions";
import { readingModels } from "./aclgraph-readings";

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return <><output aria-label="query">{location.search}</output><button onClick={() => navigate(-1)}>Back</button><button onClick={() => navigate(1)}>Forward</button></>;
}
function show(search: string, previous?: string) {
  const entries = [...(previous ? ["/topics/aclgraph" + previous] : []), "/topics/aclgraph" + search];
  return render(<MemoryRouter initialEntries={entries}><AclGraphTopic /><LocationProbe /></MemoryRouter>);
}
beforeEach(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("single problem reading and public notes", () => {
  it.each(ACLGRAPH_PROBLEMS)("opens every current material and its schematic in $id with local evidence boundaries", problem => {
    const { container } = show("?view=analysis&problem=" + problem.id);
    const model = readingModels[problem.id];
    const cards = [...problem.papers, ...problem.prs];
    const shelf = screen.getByRole("region", { name: "本题证据" });
    expect(within(shelf).getAllByRole("button")).toHaveLength(cards.length);
    const picker = screen.getByRole("combobox", { name: "按材料定位" });
    fireEvent.click(screen.getByRole("button", { name: "单项工作对照" }));
    for (const card of cards) {
      const tile = container.querySelector<HTMLButtonElement>(`[data-card-id="${card.id}"]`)!;
      fireEvent.click(tile);
      expect(screen.getByRole("dialog").textContent).toContain(card.title);
      fireEvent.keyDown(document, { key: "Escape" });
      expect(document.activeElement).toBe(tile);
      fireEvent.change(picker, { target: { value: card.id } });
      const map = model.works.find(work => work.cardId === card.id)!;
      expect(container.querySelectorAll(".acl-object-board [data-object-id]")).toHaveLength(map.objects.length);
      fireEvent.click(screen.getByRole("button", { name: "材料中的机制" }));
      expect(container.querySelector(".acl-object-effect")?.textContent).toContain(map.effect[1]);
      expect(container.querySelector(".acl-figure-boundary")?.textContent).toContain(card.effectsAndLimits.limitations);
    }
  });

  it("opens a directory and preserves history, canonical body pointers and variable card totals", () => {
    const { container } = show("?view=analysis&utm_source=test");
    const nav = within(screen.getByRole("navigation", { name: "核心问题导航" }));
    expect(nav.getAllByRole("link")).toHaveLength(ACLGRAPH_PROBLEMS.length);
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(0);
    fireEvent.click(nav.getByRole("link", { name: new RegExp(ACLGRAPH_PROBLEMS[0].shortTitle) }));
    const p1 = ACLGRAPH_PROBLEMS[0];
    expect(container.querySelectorAll(".acl-problem-section")).toHaveLength(1);
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(p1.papers.length + p1.prs.length);
    expect(screen.getByText(p1.gap.background).getAttribute("data-report-pointer")).toBe("/analysis/0/0/0");
    expect(container.querySelector(".public-content-selection")).toBeTruthy();
    expect(screen.getByText("机制示意（非同条件实验快照）")).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: /下一题/ }));
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(container.querySelector(".acl-problem-section")?.id).toBe("problem-p1");
    expect(screen.getByLabelText("query").textContent).toContain("utm_source=test");
  });

  it("closes a direct card deep link into the correct problem and returns focus", () => {
    const p = ACLGRAPH_PROBLEMS[0], card = p.prs.at(-1)!;
    const { container } = show(`?view=evidence&problem=p6&card=${card.id}&utm_campaign=deep`);
    expect(screen.getByRole("dialog").textContent).toContain(card.title);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement?.id).toBe("acl-problem-heading-p1");
    const tile = container.querySelector<HTMLButtonElement>(`[data-card-id="${card.id}"]`)!;
    fireEvent.click(tile);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(document.activeElement).toBe(tile);
  });

  it("shows zero research opportunities for P6 alongside the canonical reason", () => {
    const { container } = show("?view=analysis&problem=p6");
    expect(container.querySelectorAll(".acl-discussion-grid article")).toHaveLength(0);
    expect(screen.getAllByText(ACLGRAPH_PROBLEMS.find(p => p.id === "p6")!.assessment!.reason).length).toBeGreaterThan(0);
  });

  it("returns from a cross-problem material detail to its search context", () => {
    show("?view=analysis&panel=materials&q=%2323481&kind=pr&utm_source=search", "?view=analysis");
    const input = screen.getByRole("searchbox") as HTMLInputElement;
    expect(input.value).toBe("#23481");
    fireEvent.click(screen.getByRole("button", { name: /#23481/ }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("#23481");
    expect(screen.getByLabelText("query").textContent).toContain("kind=pr");
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.getByRole("navigation", { name: "核心问题导航" })).toBeTruthy();
  });

  it("captures and relocates a pinned note in the new reading beside the interactive diagram", () => {
    const { container } = show("?view=analysis&problem=p5");
    const paragraph = container.querySelector<HTMLElement>('[data-report-pointer="/analysis/4/0/0"]')!;
    const range = document.createRange();
    range.setStart(paragraph.firstChild!, 0);
    range.setEnd(paragraph.firstChild!, 8);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
    const source = { kind: "topic" as const, id: "aclgraph", version: versions.aclgraph, surface: "analysis" as const };
    const blocks = projectAnalysis(graphSections(ACLGRAPH_PROBLEMS));
    const note = capturePublicSelection(container, source, blocks)!;
    expect(note.highlightText).toBe(paragraph.textContent!.slice(0, 8));
    expect(publicSelectionPath(note.target)).toContain("view=analysis-source");
    expect(findPublicSelectionRange(container, note, blocks)?.range.toString()).toBe(note.highlightText);
    expect(container.querySelector(".acl-lifecycle-object-figure")).toBeTruthy();
    paragraph.textContent = "Changed source text";
    expect(findPublicSelectionRange(container, note, blocks)).toBeNull();
  });
});
