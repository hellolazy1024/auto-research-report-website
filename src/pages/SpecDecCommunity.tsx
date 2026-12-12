import { useSearchParams } from "react-router-dom";
import type { Topic } from "./TopicPages";
import { EvidenceList, EvidenceTimeline } from "./TopicEvidence";
import "./specdec-weekly.css";

export function liveSpecDecEntries(topic: Topic, query: URLSearchParams, includeFacets = true) {
  const term = (query.get("q") ?? "").normalize("NFKC").trim().toLowerCase();
  const repo = query.get("repo"), label = query.get("label");
  return [...new Map(topic.entries.map(entry => [entry.workId, entry])).values()].filter(entry =>
    (!includeFacets || ((!repo || entry.repository === repo) && (!label || entry.label === label))) &&
    (!term || [entry.workId, entry.title, entry.summary, entry.number, topic.labels[entry.label]].join(" ").normalize("NFKC").toLowerCase().includes(term)));
}

export default function SpecDecCommunity({ topic }: { topic: Topic }) {
  const [query, setQuery] = useSearchParams();
  const rows = liveSpecDecEntries(topic, query, false);
  const filtered = liveSpecDecEntries(topic, query);
  function search(value: string) {
    const next = new URLSearchParams({ view: "evidence" });
    for (const key of ["repo", "label"]) {
      const current = query.get(key);
      if (current) next.set(key, current);
    }
    if (value) next.set("q", value);
    setQuery(next, { replace: true });
  }
  return <section className="specdec-community specdec-week-library">
    <h2>PR 与趋势</h2>
    <p>随社区日报更新的推测解码 PR，按日报收录日统计并去重。</p>
    <div className="topic-filters specdec-week-search" role="search" aria-label="检索推测解码 PR">
      <label>关键词<input type="search" value={query.get("q") ?? ""} placeholder="PR 编号、模型或机制" onChange={event => search(event.target.value)} /></label>
      <button type="button" onClick={() => setQuery({ view: "evidence" }, { replace: true })}>清空筛选</button>
    </div>
    <EvidenceTimeline topic={{ ...topic, entries: filtered }} scrollable />
    <EvidenceList entries={rows} labels={topic.labels} />
  </section>;
}
