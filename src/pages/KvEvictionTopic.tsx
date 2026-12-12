import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import KvEvictionGuide from "./KvEvictionGuide";
import { KV_EVICTION_DESCRIPTION, KV_EVICTION_PATH, KV_EVICTION_PROBLEMS, KV_EVICTION_SOURCES, KV_EVICTION_TITLE } from "./kv-eviction-data";
import { getAclGraphAnalysisStats, getAclGraphRepositoryCounts } from "./aclgraph-analysis";
import TopicDetailLayout from "./TopicDetailLayout";
import "./kv-eviction.css";

const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

export const kvEvictionStats = getAclGraphAnalysisStats(KV_EVICTION_PROBLEMS);
const repositories = getAclGraphRepositoryCounts(KV_EVICTION_PROBLEMS);

export { KvEvictionTopicCard } from "./TopicDirectoryCards";

export default function KvEvictionTopic() {
  const [query, setQuery] = useSearchParams();
  const { section, problemId, cardId, needsNormalize, normalizedParams } = resolveAclGraphSearch(query, KV_EVICTION_PROBLEMS);
  const normalized = normalizedParams.toString();
  useEffect(() => { if (needsNormalize) setQuery(normalized, { replace: true }); }, [needsNormalize, normalized, setQuery]);
  useEffect(() => { if (!problemId && !cardId) window.scrollTo(0, 0); }, [section, problemId, cardId]);

  return <TopicDetailLayout title={KV_EVICTION_TITLE} subtitle={KV_EVICTION_DESCRIPTION} className="kv-eviction-topic"
    sections={sections.map(item => ({ label: item.label, to: { pathname: KV_EVICTION_PATH, search: item.search }, current: section === item.id ? "page" : undefined }))}>
    {section === "guide" ? <KvEvictionGuide /> : <AclGraphAnalysis problems={KV_EVICTION_PROBLEMS}
      testId="kv-eviction-analysis" copy={{ eyebrow: "", title: "从闲置前缀驱逐到运行请求恢复",
        scope: "源码核对聚焦单实例 GPU 缓存，链接固定到 2026 年 12 月 6 日的主分支提交。论文涵盖驱逐策略、抢占调度与分层恢复。",
        background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会", paperGroup: "学术论文", showStepTags: false }}
      renderProgressLinks={problem => problem.id === "recovery" ? null : <div className="topic-section-links">
        {problem.id === "prefix" ? <><a href={KV_EVICTION_SOURCES.vllmPool}>vLLM 块池 ↗</a><a href={KV_EVICTION_SOURCES.sglangExtend}>SGLang 扩展分配 ↗</a></>
          : <><a href={KV_EVICTION_SOURCES.vllmRunning}>vLLM 运行分支 ↗</a><a href={KV_EVICTION_SOURCES.sglangRetract}>SGLang 回撤逻辑 ↗</a></>}
      </div>} />}
  </TopicDetailLayout>;
}
