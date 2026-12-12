// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import DocxPreview from "./DocxPreview";
import TopicPages, { type TopicIndex } from "./TopicPages";
import actualIndex from "../../public/word-reports/topics.json";

const request = vi.hoisted(() => ({ paths: [] as (string | undefined)[] }));
vi.mock("./report-preview-data", async importOriginal => ({
  ...await importOriginal<typeof import("./report-preview-data")>(),
  useJson: (path?: string) => { request.paths.push(path); return undefined; },
}));
vi.mock("../shell/SiteLayout", () => ({ default: ({ children, wide }: { children: React.ReactNode; wide?: boolean }) => <main data-testid="layout" data-wide={String(wide)}>{children}</main> }));
vi.mock("./WorkloadAnalysis", () => ({ default: () => <p>Workload route</p> }));
vi.mock("./ContentFeedback", () => ({ default: () => <p>Feedback route</p> }));
vi.mock("./PageContentFeedback", () => ({ PageContentFeedback: () => null, PinnedPublicPage: () => <p>Pinned page route</p> }));
vi.mock("./DistributedParallelTopic", () => ({ default: () => <p>Parallel topic route</p>, DistributedParallelTopicCard: () => null }));
vi.mock("./PublicTopicVersion", () => ({ default: ({ version }: { version: string }) => <p>Report version {version}</p> }));
vi.mock("./AnalysisSelection", () => ({ PinnedAnalysis: ({ version }: { version: string }) => <p>Analysis version {version}</p>, AnalysisSelection: ({ children }: { children: React.ReactNode }) => children }));

afterEach(() => { cleanup(); request.paths = []; vi.unstubAllEnvs(); });

describe("feedback and upstream route integration", () => {
  it.each([
    ["/workloads", "Workload route", "true"],
    ["/workloads/example", "Workload route", "true"],
    ["/feedback", "Feedback route", "false"],
    ["/feedback-source/example", "Pinned page route", "false"],
  ])("opens %s without waiting for the daily catalog", async (path, label, wide) => {
    vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
    render(<MemoryRouter initialEntries={[path]}><DocxPreview /></MemoryRouter>);
    expect(await screen.findByText(label)).toBeTruthy();
    expect(screen.getByTestId("layout").getAttribute("data-wide")).toBe(wide);
    expect(request.paths).not.toContain("catalog.json");
  });

  it.each([
    ["", "Parallel topic route"],
    ["?view=report&version=old-report", "Report version old-report"],
    ["?view=analysis-source&version=old-analysis", "Analysis version old-analysis"],
  ])("keeps pinned sources ahead of the parallel topic default: %s", (query, label) => {
    render(<MemoryRouter initialEntries={["/topics/distributed-parallel-optimization" + query]}><Routes><Route path="/topics/:topicId" element={<TopicPages index={actualIndex as unknown as TopicIndex} />} /></Routes></MemoryRouter>);
    expect(screen.getByText(label)).toBeTruthy();
  });
});
