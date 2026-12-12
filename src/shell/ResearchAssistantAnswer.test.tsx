// @vitest-environment jsdom

import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import ResearchAssistantAnswer from "./ResearchAssistantAnswer";

beforeAll(async () => { await import("./ResearchAssistantMarkdown"); });
afterEach(cleanup);

it("renders headings, emphasis, lists, code and GitHub-flavored tables", async () => {
  const source = [
    "## 缓存",
    "",
    "使用 **分块**，例如 `cache_size`。",
    "",
    "- 分配",
    "- 释放",
    "",
    "```python",
    "if left < right:",
    "    return left",
    "```",
    "",
    "| 项目 | 说明 |",
    "| --- | --- |",
    "| KV | 缓存 |",
  ].join("\n");
  const onReady = vi.fn();
  const { container } = render(<ResearchAssistantAnswer text={source} onReady={onReady} />);
  await screen.findByRole("heading", { name: "缓存", level: 2 });
  expect(container.querySelector("strong")?.textContent).toBe("分块");
  expect(container.querySelector("p code")?.textContent).toBe("cache_size");
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual(["分配", "释放"]);
  expect(container.querySelector("pre code")?.textContent).toBe("if left < right:\n    return left\n");
  expect(within(screen.getByRole("table")).getByRole("columnheader", { name: "说明" })).toBeTruthy();
  expect(onReady).toHaveBeenCalled();
});

it("reformats an answer as streamed Markdown arrives, including an open code fence", async () => {
  const onReady = vi.fn();
  const partial = "1. 第一步\n\n```js\nconst answer = 4";
  const { container, rerender } = render(<ResearchAssistantAnswer text={partial} onReady={onReady} />);
  await screen.findByRole("listitem");
  expect(container.querySelector("pre code")?.textContent).toBe("const answer = 4\n");
  const completed = partial + "2;\n```\n\n> 完成";
  rerender(<ResearchAssistantAnswer text={completed} onReady={onReady} />);
  expect(container.querySelector("pre code")?.textContent).toBe("const answer = 42;\n");
  expect(container.querySelector("blockquote")?.textContent).toContain("完成");
});

it("renders safe links without activating model-generated markup or images", async () => {
  const source = [
    "[文档](https://example.org/doc) [危险链接](javascript:alert%281%29)",
    "",
    "![缓存示意图](https://example.org/track.png)",
    "",
    '<iframe src="https://example.org/track"></iframe>',
  ].join("\n");
  const { container } = render(<ResearchAssistantAnswer text={source} onReady={vi.fn()} />);
  const link = await screen.findByRole("link", { name: "文档" });
  expect(link.getAttribute("href")).toBe("https://example.org/doc");
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  expect(screen.getByText("危险链接").closest("a")).toBeNull();
  expect(screen.getByText("缓存示意图")).toBeTruthy();
  expect(container.querySelector("img, iframe")).toBeNull();
});
