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
    expect(screen.queryByText(/MiB|耗时降低|0.4095/)).toBeNull();
    fireEvent.click(select("128"));
    expect(screen.getByText("18.5 MiB")).toBeDefined();
    expect(screen.getByText(/16.79%/)).toBeDefined();
    fireEvent.click(select("1"));
    expect(screen.getByText("0.145 MiB")).toBeDefined();
    expect(screen.getByText(/15.93%/)).toBeDefined();
    expect(select("256").getAttribute("aria-pressed")).toBe("false");
  });
});
