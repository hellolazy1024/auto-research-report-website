import { useEffect, useRef, useState } from "react";
import ContentFeedbackImprovement from "./ContentFeedbackImprovement";
import type { WorkbenchApi } from "./workbench-api";

const states = { queued: "待处理", running: "处理中", evaluated: "建议已保存", blocked: "需处理", invalidated: "材料已失效" };
type State = keyof typeof states;
type Job = { id: string; feedbackId: string; revision: number; decisionVersion: number; cutoff: string; state: State; code: string | null };
type Page = { total: number; items: Job[] };
type Advice = { status: "suggested"; requiresHumanApproval: true; model: string; items: {
  feedbackId: string; verdict: "supported" | "unsupported" | "needs_evidence"; rationale: string; evidenceQuote: string;
  impact: "low" | "medium" | "high" | "unknown"; cost: "low" | "medium" | "high" | "unknown";
  component: "none" | "prompt" | "configuration" | "content"; proposedChange: string; validationPlan: string;
}[] };
const levels = { low: "低", medium: "中", high: "高", unknown: "尚不能确定" };
const verdicts = { supported: "有依据", unsupported: "缺乏支持", needs_evidence: "需要补充证据" };
const components = { none: "暂无", prompt: "生成提示词", configuration: "生成配置", content: "内容" };

export default function ContentFeedbackAI({ api, inspect, refreshKey = 0 }: {
  api: WorkbenchApi; inspect: (id: string) => void; refreshKey?: number;
}) {
  const [open, setOpen] = useState(false), [state, setState] = useState("");
  const [offset, setOffset] = useState(0), [selected, setSelected] = useState("");
  const [refresh, setRefresh] = useState(0), [page, setPage] = useState<Page>();
  const [job, setJob] = useState<Job>(), [advice, setAdvice] = useState<Advice>();
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null), saving = useRef(false);
  function clear() {
    request.current?.abort(); request.current = null;
    setAdvice(undefined); setJob(undefined); setPage(undefined); setError("");
    saving.current = false; setBusy(false);
  }
  function reload() { clear(); setRefresh(n => n + 1); }
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController(), signal = controller.signal;
    request.current = controller; saving.current = false; setBusy(false);
    setPage(undefined); setJob(undefined); setAdvice(undefined); setError("");
    async function load() {
      const query = new URLSearchParams({ limit: "10", offset: String(offset) });
      if (state) query.set("state", state);
      const result = await api.feedback<Page>("review/ai-jobs", "GET", undefined, undefined, query, signal);
      if (signal.aborted) return;
      setPage(result);
      if (!selected) return;
      const current = await api.feedback<Job>("review/ai-jobs/" + selected, "GET", undefined, undefined, undefined, signal);
      if (signal.aborted) return;
      setJob(current);
      if (current.state === "queued" || current.state === "invalidated") return;
      const saved = await api.feedback<Advice>("review/ai-jobs/" + selected + "/evaluation", "GET", undefined, undefined, undefined, signal);
      if (signal.aborted) return;
      if (saved.status !== "suggested" || saved.requiresHumanApproval !== true ||
          saved.items.length !== 1 || saved.items[0].feedbackId !== current.feedbackId) throw Error("模型建议与当前任务不匹配，请重新核对。");
      setAdvice(saved);
    }
    load().catch(e => { if (!signal.aborted) { setAdvice(undefined); setError(e instanceof Error ? e.message : "任务读取失败，请重新核对。"); } });
    return () => controller.abort();
  }, [api, open, offset, state, selected, refresh, refreshKey]);
  useEffect(() => {
    if (!open) return;
    const recheck = () => { request.current?.abort(); setAdvice(undefined); setRefresh(n => n + 1); };
    window.addEventListener("focus", recheck);
    return () => window.removeEventListener("focus", recheck);
  }, [open]);
  async function reconcile() {
    const controller = request.current;
    if (!job || !advice || saving.current || !controller || controller.signal.aborted || !["blocked", "running"].includes(job.state)) return;
    saving.current = true; setBusy(true); setError("");
    try {
      await api.feedback("review/ai-jobs/" + job.id + "/reconcile", "POST", { expectedState: job.state }, undefined, undefined, controller.signal);
      if (!controller.signal.aborted) reload();
    } catch (e) {
      if (!controller.signal.aborted) { setAdvice(undefined); setError(e instanceof Error ? e.message : "恢复未确认，请重新核对任务。"); }
    } finally {
      if (request.current === controller) { saving.current = false; setBusy(false); }
    }
  }
  return <details className="feedback-card" onToggle={e => { clear(); setOpen(e.currentTarget.open); }}>
    <summary>周期 AI 预评估</summary>
    {open && <>
      <p>查看分配给你的周期任务。模型建议供人工审核参考，不代表已采纳、独立评测通过或发布。</p>
      <div className="feedback-filters"><label>任务状态<select value={state} onChange={e => { clear(); setSelected(""); setOffset(0); setState(e.target.value); }}>
        <option value="">全部</option>{Object.entries(states).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label><button type="button" disabled={busy} onClick={reload}>重新核对任务</button></div>
      {error && <p role="alert">{error}</p>}
      {!page && !error && <p role="status">正在读取周期任务…</p>}
      {page?.total === 0 && <p>暂无符合条件的周期任务。此处为空不表示周期调度已启用。</p>}
      <ul className="feedback-rows">{page?.items.map(item => <li key={item.id}><button type="button" className="feedback-row"
        aria-pressed={selected === item.id} disabled={busy} onClick={() => { clear(); setSelected(item.id); setRefresh(n => n + 1); }}>
        <span className="feedback-description">反馈 {item.feedbackId.slice(0, 8)}<small>原文修订 {item.revision}</small></span>
        <span className="feedback-status">{states[item.state]}</span><time dateTime={item.cutoff}>{new Date(item.cutoff).toLocaleString()}</time>
      </button></li>)}</ul>
      {offset > 0 && <button type="button" disabled={busy} onClick={() => { clear(); setSelected(""); setOffset(offset - 10); }}>上一页任务</button>}
      {page && offset + 10 < page.total && <button type="button" disabled={busy} onClick={() => { clear(); setSelected(""); setOffset(offset + 10); }}>下一页任务</button>}
      {job && <section className="feedback-detail" aria-label="周期任务详情">
        <h2>{states[job.state]}</h2>
        <p>任务 {job.id} · 原文修订 {job.revision} · 审核版本 {job.decisionVersion}</p>
        {job.code && <p>处理提示：{job.code}</p>}
        <button type="button" onClick={() => { clear(); inspect(job.feedbackId); }}>查看原反馈与固定原文</button>
        {job.state === "queued" && <p>任务等待后台处理，尚无模型建议。</p>}
        {job.state === "invalidated" && <p>原反馈或审核版本已变化，旧建议不可继续使用。</p>}
        {advice && <><p>模型：{advice.model} · 仅建议，需人工审核</p>{advice.items.map(item => <article key={item.feedbackId}>
          <h3>{verdicts[item.verdict]}</h3><p>{item.rationale}</p>
          {item.evidenceQuote && <><h4>原文依据</h4><blockquote>{item.evidenceQuote}</blockquote></>}
          <p>影响范围：{levels[item.impact]} · 估计修改成本：{levels[item.cost]} · 建议涉及：{components[item.component]}</p>
          <p>成本为模型定性判断，不是工时承诺。</p>
          <h4>改进建议</h4><p>{item.proposedChange || "暂无具体修改建议。"}</p>
          <h4>验证计划</h4><p>{item.validationPlan}</p>
        </article>)}
          <ContentFeedbackImprovement key={job.id} api={api} job={job.id} />
          {["blocked", "running"].includes(job.state) && <><p>仅恢复已有有效回执对应的任务状态。仍在运行的任务不能恢复；不会重新请求模型。</p>
            <button type="button" disabled={busy} onClick={() => void reconcile()}>{busy ? "正在核对回执…" : "恢复已保存结果"}</button></>}
        </>}
      </section>}
    </>}
  </details>;
}
