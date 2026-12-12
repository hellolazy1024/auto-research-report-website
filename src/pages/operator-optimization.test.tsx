// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import index from "../../public/word-reports/topics.json";
import OperatorOptimizationTopic from "./OperatorOptimizationTopic";
import type { TopicIndex } from "./TopicPages";

const topic = (index as unknown as TopicIndex).topics.find(row => row.id === "operator-optimization")!;

afterEach(cleanup);

describe("OPset fusion comparison", () => {
  it("pairs each archived mean with that shape's estimated intermediate traffic", () => {
    render(<MemoryRouter><OperatorOptimizationTopic topic={topic} /></MemoryRouter>);
    const picker = within(screen.getByRole("group", { name: "选择输入行数 M" }));
    const select = (rows: string) => picker.getByRole("button", { name: rows });
    expect(select("32").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("4.625 MiB")).toBeDefined();
    expect(screen.getByText("0.4095")).toBeDefined();
    fireEvent.click(select("256"));
    expect(screen.getByText(/回退到原生路径/)).toBeDefined();
    const fusion = within(screen.getByRole("region", { name: "融合后，哪次读写消失了？" }));
    expect(fusion.queryByText(/MiB|耗时降低|0.4095/)).toBeNull();
    fireEvent.click(select("128"));
    expect(screen.getByText("18.5 MiB")).toBeDefined();
    expect(screen.getByText(/16.79%/)).toBeDefined();
    fireEvent.click(select("1"));
    expect(screen.getByText("0.145 MiB")).toBeDefined();
    expect(screen.getByText(/15.93%/)).toBeDefined();
    expect(select("256").getAttribute("aria-pressed")).toBe("false");
  });

  it("separates quadratic prefill storage from linear shared KV reads and leaves OPset unchanged", () => {
    render(<MemoryRouter><OperatorOptimizationTopic topic={topic} /></MemoryRouter>);
    const picker = within(screen.getByRole("group", { name: "选择文章长度" }));
    for (const [length, matrices, prefix] of [
      ["2048", "16 MiB", "2 → 1 MiB"],
      ["4096", "64 MiB", "4 → 2 MiB"],
      ["1024", "4 MiB", "1 → 0.5 MiB"],
    ]) {
      const button = picker.getByRole("button", { name: length });
      fireEvent.click(button);
      expect(button.getAttribute("aria-pressed")).toBe("true");
      expect(screen.getByText(matrices)).toBeDefined();
      expect(screen.getByText(prefix)).toBeDefined();
      expect(screen.getByText("4.625 MiB")).toBeDefined();
    }
    expect(screen.getByRole("link", { name: /查看共享前缀/ }).getAttribute("href")).toContain("problem=shared-prefix-hbm-reads");
    expect(screen.getByRole("link", { name: /查看分块融合/ }).getAttribute("href")).toContain("problem=fusion-intermediate-traffic");
  });
});
