import type { LocalFileAnchor } from "./workbench-local-files-types";
import { useEffect, useState } from "react";
import { AgentApiError, type TurnEvidence } from "./workbench-agent-contracts";
import { isSafeHttpUrl } from "./WorkbenchAgentMessage";

const SOURCE_TYPES: Record<string, string> = { public_daily: "公开日报", report: "项目报告", session: "历史对话", history: "历史对话", note: "笔记", notes: "笔记", local_file: "本地文献", memory: "记忆" };

export default function WorkbenchTurnEvidence({ turnId, load, onOpenReport, onOpenLocalFile }: {
  turnId: string; load: (turnId: string, signal: AbortSignal) => Promise<TurnEvidence>;
  onOpenReport?: (id: string, sectionId?: string) => void; onOpenLocalFile?: (anchor: LocalFileAnchor) => void;
}) {
  const [open, setOpen] = useState(false), [revision, setRevision] = useState(0);
  const [result, setResult] = useState<TurnEvidence | null>(null), [error, setError] = useState("");
  useEffect(() => {
    if (!open) { setResult(null); return; }
    const controller = new AbortController(); setResult(null); setError("");
    void load(turnId, controller.signal).then(value => {
      if (!controller.signal.aborted) setResult(value);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof AgentApiError && [403, 404, 410].includes(cause.status)
        ? "本次依据已不可用，来源可能已删除或访问权限已变化。" : "依据读取失败，请重试。");
    });
    return () => controller.abort();
  }, [open, turnId, load, revision]);
  return <details className="wb-agent-retrieval-card" data-evidence-turn-id={turnId}
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>查看本次依据</summary>
    {open && <>
      <p className="wb-agent-meta">这是本轮当时的检索记录；相关性分数不代表事实准确性。</p>
      {error ? <p role="alert">{error}<button type="button" onClick={() => setRevision(value => value + 1)}>重试读取依据</button></p>
        : !result ? <p role="status">正在读取本次依据…</p> : <>
          {result.status === "not_recorded" ? <p>这轮回答没有可恢复的检索记录，不会重新检索替代原记录。</p>
            : result.status === "unavailable" ? <p>本次依据已不可用，来源可能已删除、归档或访问权限已变化。</p>
            : result.hits.length === 0 ? <p>本轮检索没有命中资料。</p> : <p>本次依据：{result.hits.length} 条</p>}
          {!!result.unavailableCount && result.hits.length > 0 && <p>部分依据已不可用，已隐藏相应片段。</p>}
          {(result.truncated || result.callsTruncated) && <p>记录较长，当前展示部分依据。</p>}
          <ul>{result.hits.map((hit, index) => <li key={`${hit.resourceId}:${index}`}>
            <span className="wb-agent-relevance-badge">{SOURCE_TYPES[hit.sourceType || ""] || "资料"}</span>{" "}<strong>{hit.title || "未命名来源"}</strong>
            <p>{hit.sourcePath}</p>{hit.day && <p>{hit.day}</p>}
            <p className="wb-agent-meta">检索相关性：{typeof hit.score === "number" && Number.isFinite(hit.score) ? hit.score.toFixed(3) : "未提供"}</p>
            <p>{hit.text}</p>
            <div className="wb-agent-actions">{hit.fileId && hit.parseVersion && hit.locationId && onOpenLocalFile && <button type="button" onClick={() => onOpenLocalFile(hit as LocalFileAnchor)}>查看文件原文</button>}{hit.reportId && onOpenReport && <button type="button" onClick={() => onOpenReport(hit.reportId!, hit.sectionId)}>查看来源章节</button>}
            {hit.url && isSafeHttpUrl(hit.url) && <a href={hit.url} target="_blank" rel="noopener noreferrer">打开原始来源</a>}
            {hit.reportUrl && /^\/#\/reports\/\d{4}-\d{2}-\d{2}\?section=[A-Za-z0-9_-]+$/.test(hit.reportUrl) && <a href={hit.reportUrl} target="_blank" rel="noopener noreferrer">打开公开日报</a>}</div>
          </li>)}</ul>
        </>}
    </>}
  </details>;
}
