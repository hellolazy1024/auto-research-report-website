import { useState } from "react";
import type { Conditions, ProjectEvidenceItem } from "./workbench-research-contracts";
import "./workbench-project-evidence.css";

type Kind = ProjectEvidenceItem["kind"];
export type ProjectEvidencePanelProps = {
  projectId: string;
  items: readonly ProjectEvidenceItem[];
  loading?: boolean;
  error?: string | null;
  canWrite?: boolean;
  kind?: Kind | "all";
  hasMore?: boolean;
  removingIds?: readonly string[];
  onKindChange: (kind: Kind | "all") => void;
  onRemove: (item: ProjectEvidenceItem) => Promise<void>;
  onRetry?: () => void;
  onLoadMore?: () => void;
};
const kinds: Record<Kind, string> = { local_file: "本地文件", daily: "公开日报", topic: "专题条目", arxiv: "arXiv 论文", report_excerpt: "深研摘录" };
const depths: Record<ProjectEvidenceItem["readDepth"], string> = { metadata: "仅元数据", abstract: "已读摘要", sections: "已读部分章节", full_text: "已读全文", visual_checked: "图表已核查" };
const conditionLabels: Record<Exclude<keyof Conditions, "unknownFields">, string> = {
  hardware: "硬件", model: "模型", precision: "精度", parallelism: "并行方式", workload: "负载", memoryBudget: "内存预算", baselineTuning: "基线调优", metric: "指标",
};

export default function WorkbenchProjectEvidencePanel(props: ProjectEvidencePanelProps) {
  // Key by project: an old async operation cannot alter another project's state.
  return <EvidencePanel key={props.projectId} {...props} />;
}
function EvidencePanel({ projectId, items, loading, error, canWrite = false, kind = "all", hasMore,
  removingIds = [], onKindChange, onRemove, onRetry, onLoadMore }: ProjectEvidencePanelProps) {
  const [pending, setPending] = useState<string[]>([]);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const visible = items.filter(item => item.projectId === projectId && (kind === "all" || item.kind === kind));
  async function remove(item: ProjectEvidenceItem) {
    setPending(value => [...value, item.id]); setRemoveError(null);
    try { await onRemove(item); }
    catch { setRemoveError("移除未完成，请刷新列表后重试。"); }
    finally { setPending(value => value.filter(id => id !== item.id)); }
  }
  return <section className="project-evidence" aria-label="项目证据篮子" aria-busy={loading || undefined}>
    <header><h2>项目证据篮子</h2><label>来源类型 <select value={kind} onChange={event => onKindChange(event.target.value as Kind | "all")}>
      <option value="all">全部类型</option>{Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label></header>
    {loading && <p role="status">正在读取证据…</p>}
    {(error || removeError) && <div role="alert"><p>{error || removeError}</p>{onRetry && <button type="button" onClick={onRetry}>重新读取</button>}</div>}
    {!loading && !error && visible.length === 0 && <p>还没有收藏证据。可从论文、日报、专题或本地文件加入。</p>}
    <ul>{visible.map(item => <li key={item.id}>
      <div className="project-evidence-badges"><span>{kinds[item.kind]}</span><span>{depths[item.readDepth]}</span><span>固定版本 {item.pinnedRevision}</span>{item.evidenceLevel && <span>证据级别 {item.evidenceLevel}</span>}</div>
      <p className="project-evidence-source">{item.paperIdentity.arxivId && <strong>arXiv:{item.paperIdentity.arxivId}{item.paperIdentity.version !== null ? `v${item.paperIdentity.version}` : "（论文版本未知）"}</strong>}
        {item.paperIdentity.prKey && <strong>{item.paperIdentity.prKey}</strong>}<small>{item.sourceKey}</small></p>
      {(item.paperIdentity.baseSha || item.paperIdentity.headSha || item.paperIdentity.checkedAt) && <p>PR 基线 {item.paperIdentity.baseSha ?? "未知"} · 提交 {item.paperIdentity.headSha ?? "未知"} · 核查 {item.paperIdentity.checkedAt ?? "未知"}</p>}
      <p>定位：{item.locator.page ? `第 ${item.locator.page} 页 ` : ""}{item.locator.section || item.locator.locationId || "未指定"}{item.locator.parseVersion && ` · 解析版本 ${item.locator.parseVersion}`}</p>
      <details><summary>实验条件与局限</summary><dl>{Object.entries(conditionLabels).map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{item.conditions[field as keyof typeof conditionLabels] ?? "未知"}</dd></div>)}</dl>
        {!!item.conditions.unknownFields?.length && <p>待核查：{item.conditions.unknownFields.join("、")}</p>}
        {item.limitations.length > 0 ? <ul>{item.limitations.map((text, i) => <li key={i}>{text}</li>)}</ul> : <p>局限尚未记录</p>}
      </details>
      {canWrite && <button type="button" disabled={pending.includes(item.id) || removingIds.includes(item.id)} onClick={() => void remove(item)} aria-label={`移除 ${item.paperIdentity.prKey || item.paperIdentity.arxivId || item.sourceKey}`}>
        {pending.includes(item.id) || removingIds.includes(item.id) ? "正在移除…" : "移除"}</button>}
    </li>)}</ul>
    {hasMore && onLoadMore && <button type="button" disabled={loading} onClick={onLoadMore}>加载更多</button>}
  </section>;
}
