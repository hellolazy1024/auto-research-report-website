// @vitest-environment jsdom
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isImmutableReportOrBundlePath, staticJsonFetchCache, useJson } from "./report-preview-data";

const hash = "abcdef0123456789".repeat(4);
const immutablePaths = [
  `word-reports/2026-11-28/${hash}/report.json`,
  `word-reports/2024-02-29/${hash}/assets/Figure_1.svg`,
  `word-reports/2000-02-29/${hash}/report.json`,
  `word-reports/topic-papers/example-topic/${hash}/papers.json`,
  `word-reports/topic-reports/0-topic/${hash}/nested/report.json`,
  `group-research/versions/${hash}/bundle.json`,
  `group-research/versions/${hash}/nested/Bundle_1.json`,
];
const mutablePaths = ["word-reports/catalog.json", "word-reports/topics.json", "word-reports/flow-index.json", "group-research/index.json"];

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

describe.each(["/", "/auto-research-report-website/"])("immutable static JSON under %s", base => {
  it.each(immutablePaths)("accepts relative, rooted, and full URLs for %s", relative => {
    for (const input of [relative, base + relative, "https://workbench.sage.org.ai" + base + relative, "http://localhost" + base + relative]) {
      expect(isImmutableReportOrBundlePath(input, base)).toBe(true);
      expect(staticJsonFetchCache(input, base)).toBe("default");
    }
  });
  it.each(mutablePaths)("revalidates mutable index %s", relative => {
    for (const input of [relative, base + relative, "https://workbench.sage.org.ai" + base + relative]) {
      expect(isImmutableReportOrBundlePath(input, base)).toBe(false);
      expect(staticJsonFetchCache(input, base)).toBe("no-cache");
    }
  });
});

describe("strict immutable path boundaries", () => {
  const report = `word-reports/2026-11-28/${hash}/report.json`;
  const rejected: unknown[] = [
    undefined, null, 42, {}, [], "",
    `word-reports/2026-11-28/${hash.toUpperCase()}/report.json`,
    `word-reports/2026-11-28/${hash.slice(1)}/report.json`,
    `word-reports/2026-11-28/${hash}a/report.json`,
    ...["2026-02-30", "2026-02-29", "1900-02-29", "2026-13-01", "2026-00-01", "2026-11-00", "2026-11-32", "2026-1-28"]
      .map(date => `word-reports/${date}/${hash}/report.json`),
    `word-reports/2026-11-28/${hash}`, `word-reports/2026-11-28/${hash}/`,
    `word-reports/topic-reports/example-topic/${hash}`, `group-research/versions/${hash}`,
    ...[".hidden", "../report.json", "nested/../report.json", "nested/./report.json", "nested//report.json", "report..json", "nested/.secret/report.json", "report.json/", "a b.json", "中文.json"]
      .map(file => `word-reports/2026-11-28/${hash}/${file}`),
    ...["%2e%2e", "%2E", "%2f", "%2F", "%5c", "%5C", "%252e", "%61"]
      .map(segment => `group-research/versions/${hash}/${segment}/bundle.json`),
    ...["Uppercase", "under_score", "-leading", ".hidden"].map(slug => `word-reports/topic-reports/${slug}/${hash}/report.json`),
    `word-reports/other/example-topic/${hash}/report.json`, `group-research/latest/${hash}/bundle.json`,
    report.replaceAll("/", "\\"), report + "?version=1", report + "#chapter", report + "?", report + "#",
    "https://workbench.sage.org.ai/" + report + "?q=1", "https://workbench.sage.org.ai/" + report + "#chapter",
    `https://workbench.sage.org.ai/word-reports/2026-11-28/${hash}/./report.json`,
    " https://workbench.sage.org.ai/" + report, "https://workbench.sage.org.ai/" + report + "\n",
    "https://[invalid/" + report, "//workbench.sage.org.ai/" + report,
    "javascript:" + report, "data:" + report, "ftp://workbench.sage.org.ai/" + report,
    `2026-11-28/${hash}/report.json`, "catalog.json", "topics.json", "flow-index.json",
  ];
  it.each(rejected)("rejects unsafe or mutable input %j", input => {
    expect(isImmutableReportOrBundlePath(input as string, "/")).toBe(false);
    expect(staticJsonFetchCache(input as string, "/")).toBe("no-cache");
  });
  it.each(["auto-research-report-website", "/auto-research-report-website", "auto-research-report-website/"])("normalizes base %s", base => {
    expect(isImmutableReportOrBundlePath("/auto-research-report-website/" + report, base)).toBe(true);
  });
  it("uses the configured default base and falls back to root for an empty base", () => {
    vi.stubEnv("BASE_URL", "/auto-research-report-website/");
    expect(staticJsonFetchCache("/auto-research-report-website/" + report)).toBe("default");
    expect(staticJsonFetchCache("/" + report)).toBe("no-cache");
    expect(staticJsonFetchCache("/" + report, "")).toBe("default");
    vi.stubEnv("BASE_URL", "");
    expect(staticJsonFetchCache("/" + report)).toBe("default");
  });
  it.each(["/word-reports/", "/auto-research-report-website-other/word-reports/", "https://workbench.sage.org.ai/word-reports/"])("rejects mismatched base prefix %s", prefix => {
    expect(staticJsonFetchCache(prefix + `2026-11-28/${hash}/report.json`, "/auto-research-report-website/")).toBe("no-cache");
  });
});

describe.each(["/", "/auto-research-report-website/"])("useJson fetch caching under %s", base => {
  let fetcher: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    vi.stubEnv("BASE_URL", base);
    fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ loaded: true }), { status: 200 }));
    vi.stubGlobal("fetch", fetcher);
  });
  it.each([
    [`2026-11-28/${hash}/report.json`, "default"],
    ["catalog.json", "no-cache"], ["topics.json", "no-cache"], ["flow-index.json", "no-cache"],
  ])("fetches %s with cache %s and an abort signal", async (path, cache) => {
    const view = renderHook(() => useJson<{ loaded: boolean }>(path));
    await waitFor(() => expect(view.result.current?.data).toEqual({ loaded: true }));
    expect(fetcher).toHaveBeenCalledExactlyOnceWith(base + "word-reports/" + path, { signal: expect.any(AbortSignal), cache });
    const signal = fetcher.mock.calls[0][1].signal as AbortSignal;
    expect(signal.aborted).toBe(false);
    view.unmount();
    expect(signal.aborted).toBe(true);
  });
});
