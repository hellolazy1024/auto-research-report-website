import { useEffect } from "react";
import TopicDetailLayout from "./TopicDetailLayout";
import { useLocation, useSearchParams } from "react-router-dom";
import AclGraphGuide from "./AclGraphGuide";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { renderAclGraphReading } from "./AclGraphReading";
import { ACLGRAPH_PROBLEMS, findAclGraphCardById, getAclGraphAnalysisStats, type AclGraphProblem } from "./aclgraph-analysis";

const title = "ACL Graph";
const subtitle = "昇腾推理图执行：捕获、重放与动态状态";
const path = "/topics/aclgraph";
const description = "从导引理解捕获、重放与动态状态，再按问题查看已有方案、证据边界与待验证判断。";
const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

export function resolveAclGraphSearch(query: URLSearchParams, problems: readonly AclGraphProblem[] = ACLGRAPH_PROBLEMS) {
  const view = query.get("view");
  const part = query.get("part");
  const section = view === "analysis" || view === "report" || view === "evidence"
    || (view === null && (query.has("read") || Boolean(part?.startsWith("survey-"))))
    ? "analysis" : "guide";
  const normalizedParams = new URLSearchParams();
  for (const [key, value] of query) {
    if (/^utm_/i.test(key)) normalizedParams.append(key, value);
  }
  let problemId: string | undefined;
  let cardId: string | undefined;
  if (section === "analysis") {
    normalizedParams.set("view", "analysis");
    const rawCard = query.get("card");
    const entry = rawCard ? findAclGraphCardById(rawCard, problems) : undefined;
    const rawProblem = query.get("problem");
    problemId = entry?.problem.id ?? (problems.some(problem => problem.id === rawProblem) ? rawProblem ?? undefined : undefined);
    cardId = entry?.card.id;
    if (problemId) normalizedParams.set("problem", problemId);
    if (cardId) normalizedParams.set("card", cardId);
    if (query.get("panel") === "materials") {
      normalizedParams.set("panel", "materials");
      if (query.get("q")) normalizedParams.set("q", query.get("q")!);
      if (["paper", "pr"].includes(query.get("kind") ?? "")) normalizedParams.set("kind", query.get("kind")!);
    }
  }
  return { section, problemId, cardId, normalizedParams, needsNormalize: normalizedParams.toString() !== query.toString() };
}

export { AclGraphTopicCard } from "./TopicDirectoryCards";

export default function AclGraphTopic() {
  const [query, setQuery] = useSearchParams();
  const location = useLocation();
  const resolved = resolveAclGraphSearch(query);
  const section = resolved.section;
  const hasAnalysisTarget = Boolean(resolved.problemId || resolved.cardId);
  useEffect(() => {
    if (typeof window !== "undefined" && !hasAnalysisTarget) window.scrollTo(0, 0);
  }, [section, hasAnalysisTarget]);
  useEffect(() => {
    if (resolved.needsNormalize) setQuery(resolved.normalizedParams, { replace: true, state: location.state });
  }, [resolved.needsNormalize, resolved.normalizedParams, setQuery, location.state]);

  return <TopicDetailLayout title={title} subtitle={subtitle} sections={sections.map(({ id, label, search }) => ({
    label,
    to: { pathname: path, search },
    current: section === id ? "page" : undefined,
  }))}>
    {section === "guide" && <AclGraphGuide />}
    {section === "analysis" && <AclGraphAnalysis topic="aclgraph" paginateProblems renderProblemReading={renderAclGraphReading} heading="先看问题与已有方案，再看哪些判断需要验证" />}
  </TopicDetailLayout>;
}
