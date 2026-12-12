import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useWorkbenchSession } from "./WorkbenchSession";
import type { WorkbenchApi } from "./workbench-api";
import { EvaluationForm, reasonLabels } from "./SelectionFeedback";
import { parseSourceIdentity, publicSelectionPath } from "./public-content-source";
import type { FeedbackDetail, FeedbackPage, ReviewDetail, ReviewPage, ReviewGroups } from "./content-feedback-types";
import ContentFeedbackAI from "./ContentFeedbackAI";
import ContentFeedbackBatches, { routeLabels, type Category } from "./ContentFeedbackBatches";
import "./content-feedback.css";

const groupTitles: Record<keyof ReviewGroups, string> = {source: "来源与版本", rating: "评价", reason: "原因", status: "评估状态"};
const labels: Record<string, string> = { helpful: "有帮助", problem: "存在问题", pending: "待评估",
  needs_evidence: "待补证", accepted: "已采纳", declined: "未采纳", ...reasonLabels };
const name = (key: string | null) => key ? labels[key] || key : "未填写";
const failure = (e: unknown) => e instanceof Error ? e.message : "请求失败，请重试。";

function sourceLabel(identity: string) {
  const source = parseSourceIdentity(identity);
  return source ? `${source.kind === "daily" ? "日报" : source.kind === "page" ? "页面" : "专题"} · ${source.id} · ${source.version.slice(0, 8)}` : identity;
}

function ReviewSummary({ page }: { page: ReviewPage }) {
  const count = (rating: string) => page.groups.rating.find(group => group.value === rating)?.count ?? 0;
  return <section className="feedback-card">
    <header><h2>有效反馈统计</h2><span>共 {page.total} 条</span></header>
    <dl className="feedback-counts">{["helpful", "problem"].map(rating =>
      <div key={rating} data-rating={rating}><dt>{name(rating)}</dt><dd>{count(rating)}</dd></div>)}</dl>
    <div className="feedback-groups">{(Object.keys(groupTitles) as (keyof ReviewGroups)[]).map(key =>
      <details key={key}><summary>{groupTitles[key]}</summary><ul>{page.groups[key].map(group =>
        <li key={group.value ?? ""}><span title={group.value ?? undefined}>{key === "source" && group.value ? sourceLabel(group.value) : name(group.value)}</span>
          <strong>{group.count}</strong></li>)}</ul>{page.groups[key].length === 0 && <p>暂无记录</p>}</details>)}</div>
  </section>;
}

function ReviewForm({ apply, detail }: { apply: (status: string, result: string, internal: string, category: Category) => Promise<void>; detail: ReviewDetail }) {
  const [category, setCategory] = useState<Category>(detail.category ?? "website");
  const [status, setStatus] = useState<string>(detail.assessment === "pending" ? "needs_evidence" : detail.assessment);
  const [result, setResult] = useState(detail.result ?? ""), [internal, setInternal] = useState(detail.internalNote ?? "");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault(); if (busy) return;
    setBusy(true); setError("");
    try { await apply(status, result, internal, status === "accepted" ? category : "website"); } catch (e) { setError(failure(e)); } finally { setBusy(false); }
  }
  return <form className="feedback-form" onSubmit={submit}><fieldset disabled={busy}><legend>审核结论</legend>
    <label>评估状态<select value={status} onChange={e => setStatus(e.target.value)}>
      {["needs_evidence", "accepted", "declined"].map(x => <option key={x} value={x}>{name(x)}</option>)}</select></label>
    {status === "accepted" && <label>处理去向<select value={category} onChange={e => setCategory(e.target.value as Category)}>
      {Object.entries(routeLabels).filter(([key]) => key === "website" || (key === "quality_example") === (detail.rating === "helpful"))
        .map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
      <small>仅日报和专题正文的内容意见可归入改进批次。排版和交互问题保留在网站队列。</small></label>}
    <label>用户可见结果<textarea required maxLength={4000} value={result} onChange={e => setResult(e.target.value)} /></label>
    <label>内部备注<textarea maxLength={4000} value={internal} onChange={e => setInternal(e.target.value)} /></label>
    <button disabled={!result.trim()}>保存审核结论</button></fieldset>{error && <p role="alert">{error}</p>}</form>;
}

function FeedbackWorkspace({ api, writable }: { api: WorkbenchApi; writable: boolean }) {
  const [query, setQuery] = useSearchParams(), id = query.get("id"), review = query.get("view") === "review";
  const [allowed, setAllowed] = useState(false), [refresh, setRefresh] = useState(0);
  const [rating, setRating] = useState(""), [offset, setOffset] = useState(0);
  const [ownerState, setOwnerState] = useState("");
  const [criteria, setCriteria] = useState({ source: "", reason: "", status: "", since: "", through: "" });
  const [page, setPage] = useState<FeedbackPage | ReviewPage>(), [detail, setDetail] = useState<FeedbackDetail | ReviewDetail>();
  const [error, setError] = useState(""), [confirm, setConfirm] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api.feedback<{canReview: boolean}>("access", "GET", undefined, undefined, undefined, controller.signal)
      .then(r => setAllowed(r.canReview)).catch(() => setAllowed(false));
    return () => controller.abort();
  }, [api]);
  const route = review ? "review/items" : "items";
  useEffect(() => {
    const controller = new AbortController(), signal = controller.signal;
    setDetail(undefined); setPage(undefined); setError(""); setConfirm("");
    const args = new URLSearchParams({limit: "25", offset: String(offset)});
    if (rating) args.set("rating", rating);
    if (!review && ownerState) args.set("state", ownerState);
    for (const [key, value] of Object.entries(criteria)) if (value) args.set(key, value);
    async function read() {
      if (id) {
        const path = route + "/" + id;
        const data = review
          ? await api.feedback<ReviewDetail>(path, "GET", undefined, undefined, undefined, signal)
          : await api.feedback<FeedbackDetail>(path, "GET", undefined, undefined, undefined, signal);
        if (!signal.aborted) setDetail(data);
      } else {
        const data = review
          ? await api.feedback<ReviewPage>(route, "GET", undefined, undefined, args, signal)
          : await api.feedback<FeedbackPage>(route, "GET", undefined, undefined, args, signal);
        if (!signal.aborted) setPage(data);
      }
    }
    read().catch(e => { if (!signal.aborted) setError(failure(e)); });
    return () => controller.abort();
  }, [api, id, route, offset, rating, ownerState, criteria, review, refresh]);
  function navigate(reviewMode: boolean, nextId?: string) {
    const params = new URLSearchParams();
    if (reviewMode) params.set("view", "review");
    if (nextId) params.set("id", nextId);
    setQuery(params); setOffset(0);
  }
  async function changeState(action: string) {
    if (!detail || busy) return;
    setBusy(true); setError("");
    try {
      if (action === "delete") {
        await api.feedback("items/" + detail.id, "DELETE", undefined, undefined, new URLSearchParams({expectedRevision: String(detail.revision)}));
        navigate(false);
      } else {
        await api.feedback("items/" + detail.id + "/withdraw", "POST", {expectedRevision: detail.revision});
      }
      setRefresh(n => n + 1);
    } catch (e) { setError(failure(e)); } finally { setBusy(false); }
  }
  return <section className="feedback-workspace">
    <h1>{review ? "反馈审核" : "我的反馈"}</h1>
    <nav aria-label="反馈视图"><button aria-current={!review ? "page" : undefined} onClick={() => navigate(false)}>我的反馈</button>{allowed && <button aria-current={review ? "page" : undefined} onClick={() => navigate(true)}>反馈审核</button>}
      <button className="feedback-refresh" onClick={() => setRefresh(v => v + 1)}>刷新</button></nav>
    {error && <p role="alert">{error}</p>}
    {!id && <div className="feedback-filters"><label>评价筛选<select value={rating} onChange={e => {setRating(e.target.value); setOffset(0);}}>
      <option value="">全部</option><option value="helpful">有帮助</option><option value="problem">存在问题</option></select></label>
    {!review && <label>提交状态<select value={ownerState} onChange={e => {setOwnerState(e.target.value); setOffset(0);}}>
      <option value="">全部</option><option value="active">有效</option><option value="withdrawn">已撤回</option>
    </select></label>}
    <details><summary>更多筛选</summary><form className="feedback-form" onSubmit={e => {
      e.preventDefault(); const values = new FormData(e.currentTarget);
      setCriteria({source: String(values.get("source") || "").trim(), reason: String(values.get("reason") || ""),
        status: String(values.get("status") || ""), since: String(values.get("since") || ""), through: String(values.get("through") || "")});
      setOffset(0);
    }}><label>固定版本来源 ID<input name="source" defaultValue={criteria.source} /></label>
      <label>原因<select name="reason" defaultValue={criteria.reason}><option value="">全部</option>
        {Object.entries(reasonLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>评估状态<select name="status" defaultValue={criteria.status}><option value="">全部</option>
        {["pending", "needs_evidence", "accepted", "declined"].map(x => <option key={x} value={x}>{name(x)}</option>)}</select></label>
      <label>提交起日（UTC）<input name="since" type="date" defaultValue={criteria.since} /></label>
      <label>提交止日（UTC）<input name="through" type="date" defaultValue={criteria.through} /></label>
      <button>应用筛选</button></form></details></div>}
    {!id && review && allowed && <ContentFeedbackAI api={api} refreshKey={refresh} inspect={nextId => navigate(true, nextId)} />}
    {!id && review && allowed && <ContentFeedbackBatches api={api} inspect={nextId => navigate(true, nextId)} />}
    {!id && review && page && "groups" in page && <ReviewSummary page={page} />}
    {!id && page && <section className="feedback-card"><header><h2>{review ? "审核队列" : "提交记录"}</h2><span>{page.total} 条记录</span></header>
      {!review && "countsByState" in page && <p>有效 {page.countsByState.active} 条 · 已撤回 {page.countsByState.withdrawn} 条</p>}
      {page.total === 0 && <p>当前条件下暂无反馈。</p>}
      <ul className="feedback-rows">{page.items.map(row => <li key={row.id}>
        <button className="feedback-row" onClick={() => navigate(review, row.id)}>
          <span className="feedback-description"><strong>{row.reason ? name(row.reason) : name(row.rating)}</strong>
            <small title={row.source}>{sourceLabel(row.source)}</small></span>
          <span className="feedback-status">{row.state === "withdrawn" ? "已撤回" : name(row.assessment)}</span>
          <time dateTime={row.updated}>{new Date(row.updated).toLocaleString()}</time>
          <span aria-hidden="true">›</span></button></li>)}</ul>
      {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 25))}>上一页</button>}
      {offset + page.items.length < page.total && <button onClick={() => setOffset(offset + 25)}>下一页</button>}</section>}
    {id && detail && detail.id === id && <article className="feedback-card feedback-detail" key={detail.id + ":" + detail.revision}>
      <p>{detail.state === "withdrawn" ? "已撤回" : "已提交"} · 版本 {detail.revision} · {new Date(detail.created).toLocaleString()}</p>
      {detail.snapshot.pageTitle && <p>{[detail.snapshot.pageTitle,detail.snapshot.context].filter(Boolean).join(" · ")}</p>}
      {detail.snapshot.imageUrl && /^https?:\/\//.test(detail.snapshot.imageUrl) && <a href={detail.snapshot.imageUrl} target="_blank" rel="noreferrer">查看被反馈的外链图片</a>}
      {detail.snapshot.media && /^[a-f0-9]{64}$/.test(detail.snapshot.media) && <img className="feedback-figure" src={import.meta.env.BASE_URL+"feedback-pages/media/"+detail.snapshot.media+".png"} alt={detail.snapshot.highlightText} />}
      <blockquote>{detail.snapshot.highlightText}</blockquote><Link to={publicSelectionPath(detail.snapshot.target)}>定位固定版本原文</Link>
      <details><summary>来源版本 · {sourceLabel(detail.snapshot.target.dailyReportId)}</summary><code>{detail.snapshot.target.dailyReportId}</code></details><p>{name(detail.rating)} · {name(detail.reason)}</p>{detail.note && <p>{detail.note}</p>}
      <dl><dt>意见评估</dt><dd>{name(detail.assessment)} {detail.result}</dd><dt>历史内容修订</dt><dd>{detail.historicalCorrection || "暂无修订记录"}</dd>
      <dt>未来生成改进</dt><dd>{detail.generationChange || "暂无改进记录"}</dd></dl>
      {review && "internalNote" in detail && detail.internalNote && <p>内部备注 · {detail.internalNote}</p>}
      {review && allowed && "decisionVersion" in detail && <><p>当前处理去向 · {routeLabels[detail.category ?? "website"]}</p>
        <ReviewForm key={detail.decisionVersion} detail={detail} apply={async (status, result, internalNote, category) => {
        await api.feedback(route + "/" + id + "/decisions", "POST", {expectedRevision: detail.revision, expectedDecisionVersion: detail.decisionVersion, status, result, internalNote, category});
        setRefresh(v => v + 1);
      }} /></>}
      {!review && writable && <>{detail.state === "active" && <details><summary>修改反馈</summary>
        <EvaluationForm initial={{rating: detail.rating, reason: detail.reason, note: detail.note}} label="保存修改" save={async value => {
          await api.feedback("items/" + id, "PATCH", {expectedRevision: detail.revision, ...value}); setRefresh(v => v + 1);
        }} /></details>}
        {!confirm ? <div>{detail.state === "active" && <button onClick={() => setConfirm("withdraw")}>撤回反馈</button>} <button onClick={() => setConfirm("delete")}>删除反馈</button></div>
          : <div><p>{confirm === "delete" ? "删除将清除这条反馈的原文副本、说明和旧版本。" : "撤回后仅在本人历史中保留，审核和统计将排除本条反馈。"}</p>
          <button disabled={busy} onClick={() => changeState(confirm)}>确认{confirm === "delete" ? "删除" : "撤回"}</button> <button onClick={() => setConfirm("")}>取消</button></div>}</>}
    </article>}
    {!error && ((id && !detail) || (!id && !page)) && <p role="status">正在加载反馈…</p>}
  </section>;
}

export default function ContentFeedback() {
  const state = useWorkbenchSession();
  if (!state) return <p>请在工作台打开反馈。</p>;
  if (!state.session) return <p>请先<Link to="/login?next=%2Ffeedback">登录工作台</Link>查看反馈。</p>;
  return <FeedbackWorkspace key={state.session.member.user_id + ":" + state.session.csrf_token} api={state.api} writable={state.session.member.role !== "viewer"} />;
}
