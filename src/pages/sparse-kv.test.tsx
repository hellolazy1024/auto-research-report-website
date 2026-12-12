// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actualIndex from "../../public/word-reports/topics.json";
import TopicPages, { type TopicIndex } from "./TopicPages";
import { validateAclGraphProblems } from "./aclgraph-analysis";
import { sparseKvProblems } from "./sparse-kv-data";

function CurrentLocation() {
  return <output aria-label="当前链接">{useLocation().search}</output>;
}

function renderTopic(search = "") {
  return render(<MemoryRouter initialEntries={[`/topics/sparse-kv${search}`]}>
    <Routes><Route path="/topics/:topicId" element={<TopicPages index={actualIndex as unknown as TopicIndex} />} /></Routes>
    <CurrentLocation />
  </MemoryRouter>);
}

beforeEach(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  HTMLElement.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
});

describe("稀疏 KV 专题", () => {
  it("uses valid, public source cards with stable IDs", () => {
    expect(validateAclGraphProblems(sparseKvProblems)).toEqual([]);
    for (const problem of sparseKvProblems) {
      for (const card of [...problem.papers, ...problem.prs]) {
        expect(card.url).toMatch(/^https:\/\//);
        expect(card.evidenceRefs.every(ref => ref.sourceUrl?.startsWith("https://") && ref.quoteExcerpt.startsWith("摘要："))).toBe(true);
      }
    }
  });

  it("keeps the attention selection fixed when a prefetch succeeds or fails", () => {
    renderTopic();
    const selected = () => screen.getByText("原生选集 · 注意力实际读取").nextElementSibling?.textContent;
    expect(selected()).toBe("BFH");
    fireEvent.click(screen.getByRole("button", { name: "提前搬 F" }));
    expect(screen.getByText(/同步回载 0 个/)).toBeTruthy();
    expect(selected()).toBe("BFH");
    fireEvent.click(screen.getByRole("button", { name: "提前搬 C" }));
    expect(screen.getByText(/同步回载 1 个（F）.*C 未被本步使用/)).toBeTruthy();
    expect(selected()).toBe("BFH");
  });

  it("opens from a paper URL and filters or jumps within the published analysis", () => {
    renderTopic("?view=analysis&problem=native-selection&card=paper-deepseek-v4");
    const paper = within(screen.getByRole("dialog"));
    expect(paper.getByRole("heading", { name: /DeepSeek-V4: Towards/ })).toBeTruthy();
    expect(paper.getByRole("link", { name: /查看 arXiv/ }).getAttribute("href")).toBe("https://arxiv.org/html/2606.19348v1");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /仅看 PR/ }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "#47455" } });
    expect(screen.queryByRole("button", { name: /翻译 C4 逻辑地址/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /共享索引层冗余/ }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByLabelText("当前链接").textContent).toContain("problem=agent-window&card=pr-sglang-47455");
    fireEvent.click(screen.getByRole("button", { name: "关闭卡片详情" }));
    fireEvent.click(screen.getByRole("button", { name: /原生选集与地址映射/ }));
    expect(screen.getByLabelText("当前链接").textContent).toBe("?view=analysis&problem=native-selection");
    expect(screen.getByRole("button", { name: /翻译 C4 逻辑地址/ })).toBeTruthy();
  });

  it("shows the Ascend fusion PR as a draft in its detail", () => {
    renderTopic("?view=analysis&problem=lossless-prefetch&card=pr-ascend-23795");
    const detail = within(screen.getByRole("dialog"));
    expect(detail.getByText("RFC / 草案")).toBeTruthy();
    expect(detail.getByRole("link", { name: /查看 GitHub PR/ }).getAttribute("href")).toBe("https://github.com/vllm-project/vllm-ascend/pull/23795");
  });
});
