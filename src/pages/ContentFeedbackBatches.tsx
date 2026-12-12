import { useEffect, useRef, useState } from "react";
import type { WorkbenchApi } from "./workbench-api";
import type { FeedbackRow, FeedbackCategory } from "./content-feedback-types";
import { reasonLabels } from "./SelectionFeedback";

export const routeLabels: Record<FeedbackCategory, string> = {
  website: "保留在网站审核队列", content_error: "正文内容错误", expression: "正文表达",
  generation_pattern: "生成流程共性问题", quality_example: "正向观察案例",
};
export type Category = keyof typeof routeLabels;
type BatchHeader = { id: string; created: string; originalCount: number };
type Batch = BatchHeader & {validCount: number; groups: {
  target: {dailyReportId: string; anchor: string}; category: Category; rating: string; reason: string | null;
  items: Pick<FeedbackRow, "id" | "revision">[];
}[]};

export default function ContentFeedbackBatches({api, inspect}: {api: WorkbenchApi; inspect: (id: string) => void}) {
  const [open, setOpen] = useState(false), [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0), [selected, setSelected] = useState("");
  const [list, setList] = useState<{total: number; items: BatchHeader[]}>();
  const [batch, setBatch] = useState<Batch>(), [error, setError] = useState("");
  const [busy, setBusy] = useState(false), pending = useRef("");
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController(), signal = controller.signal;
    setError(""); setBatch(undefined); setList(undefined);
    async function load() {
      const page = await api.feedback<{total: number; items: BatchHeader[]}>("review/batches", "GET", undefined, undefined,
        new URLSearchParams({offset: String(offset), limit: "10"}), signal);
      if (signal.aborted) return;
      setList(page);
      if (selected) {
        const result = await api.feedback<Batch>("review/batches/" + selected, "GET", undefined, undefined, undefined, signal);
        if (!signal.aborted) setBatch(result);
      }
    }
    load().catch(e => {if (!signal.aborted) setError(e instanceof Error ? e.message : "批次读取失败");});
    return () => controller.abort();
  }, [api, open, offset, refresh, selected]);
  async function freeze() {
    if (busy) return;
    setBusy(true); setError("");
    try {
      pending.current ||= crypto.randomUUID();
      const result = await api.feedback<{id: string}>("review/batches/" + pending.current, "PUT");
      pending.current = ""; setOffset(0); setSelected(result.id); setRefresh(r => r + 1);
    } catch (e) {setError(e instanceof Error ? e.message : "冻结失败，请重试");}
    finally {setBusy(false);}
  }
  return <details className="feedback-card" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>正文改进批次</summary>
    <p>每批最多冻结 50 条已采纳并明确归入正文改进的反馈。再次查看时会重新核对材料。</p>
    <button type="button" disabled={busy} onClick={freeze}>{busy ? "正在冻结…" : "冻结待处理材料"}</button>{" "}
    <button type="button" onClick={() => setRefresh(r => r + 1)}>重新核对批次</button>
    {error && <p role="alert">{error}</p>}
    {list?.total === 0 && <p>暂无批次。</p>}
    <ul>{list?.items.map(b => <li key={b.id}><button onClick={() => setSelected(b.id)}>
      {new Date(b.created).toLocaleString()} · 冻结 {b.originalCount} 条
    </button></li>)}</ul>
    {offset > 0 && <button onClick={() => {setSelected(""); setOffset(offset - 10);}}>上一页批次</button>}
    {list && offset + 10 < list.total && <button onClick={() => {setSelected(""); setOffset(offset + 10);}}>下一页批次</button>}
    {batch && <section><h2>批次核对结果</h2>
      <p>冻结 {batch.originalCount} 条 · 当前有效 {batch.validCount} 条 · 相同引文及原因 {batch.groups.length} 组</p>
      {batch.groups.map(g => <details key={g.items[0].id}><summary>{routeLabels[g.category]} · {g.reason ? reasonLabels[g.reason] : "无补充原因"} · {g.items.length} 条</summary>
        <p>{g.target.dailyReportId}</p>
        {g.items.map(i => <button key={i.id} onClick={() => inspect(i.id)}>查看反馈 {i.id.slice(0,8)} · 修订 {i.revision}</button>)}
      </details>)}
    </section>}
  </details>;
}
