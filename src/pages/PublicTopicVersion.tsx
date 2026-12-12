import { useEffect, useState } from "react";
import type { Topic } from "./TopicPages";
import TopicResearchReport from "./TopicResearchReport";
import { loadFrozenVersion, type ResearchReport } from "./topic-report";

/** Selection links must open the pinned report, never silently use today's index. */
export default function PublicTopicVersion({ topic, version }: { topic: Topic; version: string }) {
  const key = `${topic.id}@${version}`;
  const [result, setResult] = useState<{ key: string; report?: ResearchReport; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    void loadFrozenVersion(topic.id, version, controller.signal)
      .then(value => { if (!controller.signal.aborted) setResult({ key, report: value.report }); })
      .catch(() => { if (!controller.signal.aborted) setResult({ key, error: "该固定版本暂不可用，未切换到其他版本。" }); });
    return () => controller.abort();
  }, [key, topic.id, version]);
  if (result?.key !== key) return <p role="status">正在加载原文对应版本…</p>;
  if (!result.report) return <p role="alert">{result.error}</p>;
  const historicalTopic = topic.archivedSurvey?.reportVersion === version
    ? { ...topic, report: result.report, survey: topic.archivedSurvey }
    : topic;
  return <TopicResearchReport key={key} topic={historicalTopic} report={result.report} />;
}
