import { useEffect } from "react";
import TopicDetailLayout from "./TopicDetailLayout";
import { useSearchParams } from "react-router-dom";
import type { Topic } from "./TopicPages";
import SpecDecGuide from "./SpecDecGuide";
import SpecDecCommunity from "./SpecDecCommunity";
import SpecDecAnalysis from "./SpecDecAnalysis";
import { specDecProblems } from "./specdec-analysis";
import { specDecEvidence } from "./specdec-evidence";

const title = "Speculative Decoding";
const path = "/topics/speculative-decoding";
const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
  { id: "evidence", label: "PR 与趋势", search: "view=evidence" },
] as const;

export { SpecDecTopicCard } from "./TopicDirectoryCards";

export default function SpecDecTopic({ topic }: { topic: Topic }) {
  const [query] = useSearchParams();
  const view = query.get("view");
  const part = query.get("part");
  // Retired report/paper URLs resolve to active sections without exposing frozen readers.
  const legacyReport = view === "report" || (!view && (query.has("read") || part?.startsWith("survey-")));
  const section = view === "analysis" ? "analysis" : view === "evidence" || legacyReport ? "evidence" : "guide";
  const hasAnalysisTarget = section === "analysis" && Boolean(query.get("problem") || query.get("card"));
  useEffect(() => { if (!part && !hasAnalysisTarget) window.scrollTo(0, 0); }, [section, part, hasAnalysisTarget]);

  return <TopicDetailLayout
    className="specdec-topic"
    title={title}
    subtitle="大语言模型推测解码：候选生成、验证、状态管理与 Serving"
    navLabel="推测解码专题分区"
    sections={sections.map(({ id, label, search }) => ({
      label,
      to: { pathname: path, search },
      current: section === id ? "page" : undefined,
    }))}
  >
    {section === "guide" && <SpecDecGuide />}
    {section === "analysis" && <SpecDecAnalysis /> }
    {section === "evidence" && <SpecDecCommunity topic={topic}/>}
  </TopicDetailLayout>;
}
