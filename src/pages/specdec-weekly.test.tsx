import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import actualIndex from "../../public/word-reports/topics.json";
import TopicPages, { type Topic, type TopicIndex } from "./TopicPages";
import { liveSpecDecEntries } from "./SpecDecCommunity";
import { evidenceTimeline } from "./topic-report";

const index = actualIndex as unknown as TopicIndex;
const spec = index.topics.find(t => t.id === "speculative-decoding")!;
const render = (search: string, topic: Topic = spec) => renderToStaticMarkup(<MemoryRouter initialEntries={["/topics/speculative-decoding?" + search]}><Routes><Route path="/topics/:topicId" element={<TopicPages index={{ ...index, topics: index.topics.map(t => t.id === spec.id ? topic : t) }} />} /></Routes></MemoryRouter>);

describe("SpecDec live PR trends", () => {
  it("uses the daily-report index, ignoring retired weekly snapshot selectors", () => {
    const live = render("view=evidence");
    expect(live).toContain("PR 收录趋势");
    expect(live).toContain('class="specdec-trend-scroll"');
    expect(live).not.toContain("每周研究报告");
    expect(live).not.toContain("周报期次");
    expect(liveSpecDecEntries(spec, new URLSearchParams("week=2026-11-22"))).toEqual(liveSpecDecEntries(spec, new URLSearchParams()));
  });

  it("uses identical filtered and deduplicated entries for the list and trend", () => {
    const sample = spec.entries[0];
    const topic = { ...spec, entries: [...spec.entries, sample] };
    const q = new URLSearchParams({ repo: sample.repository, q: sample.workId, label: sample.label });
    expect(liveSpecDecEntries(topic, q)).toEqual([sample]);
    expect(evidenceTimeline({ ...topic, entries: liveSpecDecEntries(topic, q) })[0].pending).toBe(1);
    expect(render("view=evidence&" + q, topic)).toContain(sample.day);
    expect(render("view=evidence&q=no-such-pr-99999999")).toContain("当前筛选下没有 PR 收录记录");
  });

  it("allocates a fixed minimum spacing for every date, including the latest date", () => {
    const entries = Array.from({ length: 90 }, (_, i) => ({ ...spec.entries[0], workId: "github:vllm-project/vllm#" + (900000 + i), day: new Date(Date.UTC(2026, 10, 1 + i)).toISOString().slice(0, 10) }));
    const html = render("view=evidence", { ...spec, entries });
    const width = 40 + entries.length * 64;
    expect(html).toContain('viewBox="0 0 ' + width + ' 185"');
    expect(html).toContain('min-width:' + width + 'px');
    expect(html).toContain('aria-label="PR 收录趋势，可横向滚动查看全部日期"');
    for (const e of entries) expect(html).toContain(">" + e.day + "</text>");
  });
});
