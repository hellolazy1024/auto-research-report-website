import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { useWorkbenchSession } from "./WorkbenchSession";
import { loginRouteFor } from "./workbench-navigation";
import { publicSelectionPath, type PublicSelection } from "./public-content-source";
import { WorkbenchError, type WorkbenchApi } from "./workbench-api";
import type { CreationReceipt, Evaluation, FeedbackPage } from "./content-feedback-types";
import "./content-feedback.css";
import "./public-notes-drawer.css";
import "./selection-feedback-drawer.css";

export const reasonLabels: Record<string, string> = {
  clear: "讲解清楚", well_supported: "证据充分", factual_error: "事实错误",
  missing_condition: "缺少条件", citation_mismatch: "引用不符", hard_to_follow: "难以理解", other: "其他",
};
export const emptyEvaluation: Evaluation = { rating: "helpful", reason: null, note: "" };
const reasons = { helpful: ["clear", "well_supported"], problem: ["factual_error", "missing_condition", "citation_mismatch", "hard_to_follow", "other"] };

export function EvaluationForm({ initial, save, label }: {
  initial: Evaluation; save: (value: Evaluation) => Promise<void>; label: string;
}) {
  const [value, setValue] = useState(initial), [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError("");
    try { await save(value); }
    catch (e) { setError(e instanceof Error ? e.message : "提交失败，请重试。"); }
    finally { setBusy(false); }
  }
  return <form onSubmit={submit} className="feedback-form"><fieldset disabled={busy}>
    <legend>内容评价</legend>
    <label>评价<select value={value.rating} onChange={e => setValue({ ...value, rating: e.target.value as Evaluation["rating"], reason: null })}>
      <option value="helpful">有帮助</option><option value="problem">存在问题</option></select></label>
    <label>原因<select required={value.rating === "problem"} value={value.reason || ""} onChange={e => setValue({ ...value, reason: e.target.value || null })}>
      <option value="">{value.rating === "problem" ? "请选择原因" : "可选"}</option>
      {reasons[value.rating].map(r => <option key={r} value={r}>{reasonLabels[r]}</option>)}</select></label>
    <label>补充说明<textarea value={value.note} maxLength={4000} required={value.reason === "other"} onChange={e => setValue({ ...value, note: e.target.value })} /></label>
    <button disabled={busy || (value.reason === "other" && !value.note.trim())}>{busy ? "正在保存…" : label}</button>
    </fieldset>{error && <p role="alert">{error}</p>}</form>;
}

type SubmissionState = "checking" | "form" | "retry" | "received" | "deleted" | "unavailable";

function receiptId(receipt: CreationReceipt): string {
  if (!receipt || receipt.revision !== 1 || typeof receipt.id !== "string" ||
      !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(receipt.id)) {
    throw new Error("提交回执不完整，请重新核对。");
  }
  return receipt.id;
}

export function FeedbackSubmission({ api, owner, selection }: {
  api: WorkbenchApi; owner: string; selection: PublicSelection;
}) {
  // Canonical coordinates contain no excerpt, evaluation or private note.
  const slot = "feedback:v1:" + JSON.stringify([owner, selection.target.dailyReportId, selection.target.anchor]);
  const [phase, setPhase] = useState<SubmissionState>("checking");
  const [receipt, setReceipt] = useState(""), [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    async function reconcile() {
      setPhase("checking"); setError("");
      try {
        const key = sessionStorage.getItem(slot);
        if (!key) { setPhase("form"); return; }
        const data = await api.feedback<CreationReceipt>("receipt", "GET", undefined, key, undefined, controller.signal);
        if (!controller.signal.aborted) { setReceipt(receiptId(data)); setPhase("received"); }
      } catch (e) {
        if (controller.signal.aborted) return;
        if (e instanceof WorkbenchError && e.code === "receipt_not_found") setPhase("retry");
        else if (e instanceof WorkbenchError && e.code === "feedback_deleted") setPhase("deleted");
        else { setPhase("unavailable"); setError("无法核对上次提交，请检查网络和浏览器会话存储后重试。"); }
      }
    }
    void reconcile();
    return () => controller.abort();
  }, [api, slot, attempt]);

  function startNew() {
    try { sessionStorage.removeItem(slot); setReceipt(""); setError(""); setPhase("form"); }
    catch { setError("浏览器会话存储不可用，请恢复后重试。"); }
  }
  return <>
    {phase === "checking" && <p role="status">正在核对提交回执…</p>}
    {phase === "received" && <p role="status">已收到反馈。<Link to={"/feedback?id=" + receipt}>查看我的反馈</Link></p>}
    {phase === "deleted" && <p role="status">上次提交的反馈已删除。</p>}
    {(phase === "received" || phase === "deleted") && <button onClick={startNew}>再次评价这段内容</button>}
    {phase === "retry" && <p>尚未查到上次提交的回执。请核对评价和说明后重试。</p>}
    {(phase === "form" || phase === "retry") && <EvaluationForm initial={emptyEvaluation}
      label={phase === "retry" ? "继续上次提交" : "提交反馈"} save={async value => {
      setError("");
      let key: string;
      try {
        key = sessionStorage.getItem(slot) || crypto.randomUUID();
        sessionStorage.setItem(slot, key);
      } catch { throw new Error("无法保存重试标识，请允许浏览器使用会话存储后提交。"); }
      try {
        const result = await api.feedback<CreationReceipt>("items", "POST",
          {target: selection.target, highlightText: selection.highlightText, ...value}, key);
        setReceipt(receiptId(result)); setError(""); setPhase("received");
      } catch (e) {
        setError("可核对上次提交结果。");
        throw e;
      }
    }} />}
    {error && <p role="alert">{error} <button onClick={() => setAttempt(n => n + 1)}>核对回执</button></p>}
  </>;
}

function FeedbackHistory({ api, source }: { api: WorkbenchApi; source: string }) {
  const [page, setPage] = useState<FeedbackPage>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setPage(undefined); setError("");
    const query = new URLSearchParams({ source, limit: "25", offset: "0" });
    void api.feedback<FeedbackPage>("items", "GET", undefined, undefined, query, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        if (!Array.isArray(result.items) || !Number.isInteger(result.total) || result.total < 0) throw Error("反馈列表暂不可用，请重试。");
        setPage(result);
      }).catch(e => { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "反馈加载失败，请重试。"); });
    return () => controller.abort();
  }, [api, source, retry]);
  const labels = { pending: "待评估", needs_evidence: "待补证", accepted: "已采纳", declined: "未采纳" };
  return <>
    <p className="public-notes-muted">当前原文下的个人反馈</p>
    {error ? <p role="alert">{error} <button type="button" onClick={() => setRetry(n => n + 1)}>重新加载反馈</button></p>
      : !page ? <p role="status">正在加载反馈…</p>
      : page.total === 0 ? <p className="public-notes-empty">当前没有反馈。选中正文文字后点「反馈意见」。</p>
      : <><ul className="public-notes-list">{page.items.map(item => <li className="public-notes-item" key={item.id}>
          <Link to={"/feedback?id=" + encodeURIComponent(item.id)}>{item.rating === "helpful" ? "有帮助" : "存在问题"}{item.reason ? " · " + (reasonLabels[item.reason] ?? item.reason) : ""}</Link>
          <p className="public-notes-muted">{item.state === "withdrawn" ? "已撤回" : labels[item.assessment]} · {item.updated.slice(0, 10)}</p>
        </li>)}</ul>{page.total > page.items.length && <p>最近显示 {page.items.length} 条，共 {page.total} 条。</p>}</>}
    <p><Link to="/feedback">查看我的全部反馈</Link></p>
  </>;
}

type SelectionFeedbackProps = {
  selection: PublicSelection | null; preview: boolean; disabled?: boolean; onOpened?: () => void;
  sourceId?: string; persistent?: boolean;
};

export function SelectionFeedback(props: SelectionFeedbackProps) {
  const state = useWorkbenchSession();
  const member = state?.session?.member;
  // A different account or changed permissions must never inherit an editor draft.
  return <SelectionFeedbackDrawer key={JSON.stringify([member?.user_id, member?.authz_version, member?.role, member?.read_only, props.preview])} {...props} />;
}

function SelectionFeedbackDrawer({ selection, preview, disabled = false, onOpened, sourceId, persistent = true }: SelectionFeedbackProps) {
  const state = useWorkbenchSession();
  const id = useId();
  const [draft, setDraft] = useState<PublicSelection | null>(null);
  const [open, setOpen] = useState(false);
  const [tabOwner, setTabOwner] = useState<string | null>(null);
  const [host, setHost] = useState<Element | null>(null);
  useEffect(() => { setHost(root.current?.closest('dialog[open]') ?? document.body); }, []);
  const root = useRef<HTMLDivElement | null>(null);
  const panel = useRef<HTMLElement | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const tab = useRef<HTMLButtonElement | null>(null);
  const closeButton = useRef<HTMLButtonElement | null>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const restoreFocus = useRef(true);
  const [width, setWidth] = useState(380);
  const [viewport, setViewport] = useState(() => typeof window === "undefined" ? 1024 : window.innerWidth);
  const resize = useRef<{ id: number; x: number; width: number } | null>(null);
  const limit = Math.min(960, viewport), minimum = Math.min(320, limit);
  const displayedWidth = Math.max(minimum, Math.min(width, limit));
  const changeWidth = (next: number) => setWidth(Math.max(minimum, Math.min(limit, next)));
  useEffect(() => {
    const measure = () => setViewport(host instanceof HTMLDialogElement ? host.clientWidth : window.innerWidth);
    measure(); window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [host]);
  useEffect(() => {
    setDraft(null); setOpen(false);
    return state?.onClearMemory?.(() => { setOpen(false); setDraft(null); setTabOwner(null); document.dispatchEvent(new CustomEvent("public-feedback-release", { detail: id })); });
  }, [state?.api, state?.onClearMemory]);
  useEffect(() => {
    if (!open) return;
    restoreFocus.current = true;
    closeButton.current?.focus({ preventScroll: true });
    const outside = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node) || panel.current?.contains(target) || trigger.current?.contains(target) || tab.current?.contains(target)) return;
      restoreFocus.current = false; setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault(); event.stopPropagation(); setOpen(false);
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", escape, true);
      if (restoreFocus.current) {
        const target = returnFocus.current;
        if (target?.isConnected && !target.closest('[inert]')) target.focus({ preventScroll: true });
        else tab.current?.focus({ preventScroll: true });
      }
    };
  }, [open]);
  function show(next: PublicSelection | null) {
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setHost(root.current?.closest('dialog[open]') ?? document.body);
    setDraft(next); setOpen(true);
    document.dispatchEvent(new CustomEvent("public-feedback-open", { detail: id }));
    onOpened?.();
  }
  useEffect(() => {
    const other = (event: Event) => {
      const owner = (event as CustomEvent<string>).detail;
      setTabOwner(owner);
      if (owner !== id) { restoreFocus.current = false; setOpen(false); }
    };
    const release = (event: Event) => setTabOwner(owner => owner === (event as CustomEvent<string>).detail ? null : owner);
    document.addEventListener("public-feedback-open", other);
    document.addEventListener("public-feedback-release", release);
    return () => {
      document.removeEventListener("public-feedback-open", other);
      document.removeEventListener("public-feedback-release", release);
      document.dispatchEvent(new CustomEvent("public-feedback-release", { detail: id }));
    };
  }, [id]);
  return <div ref={root} className="selection-feedback">
    {selection && <button ref={trigger} type="button" disabled={disabled} aria-expanded={open} aria-controls={id}
      onClick={() => show(selection)}>反馈意见</button>}
    {host && (persistent || draft) && createPortal(<div data-selection-ignore="true" onKeyUp={event => event.stopPropagation()}>
      {(!tabOwner || tabOwner === id) && <button ref={tab} type="button" className="public-notes-tab selection-feedback-tab"
        aria-label={draft ? "继续编辑反馈" : "打开反馈面板"} aria-controls={id} aria-expanded={open} onClick={() => open ? setOpen(false) : show(draft)}>反馈</button>}
      <aside ref={panel} id={id} className="public-notes-drawer selection-feedback-drawer" data-open={open}
        style={{ width: displayedWidth }} role="dialog" aria-labelledby={id + "-title"} aria-hidden={!open} inert={!open}>
        <div className="public-notes-resizer" role="separator" tabIndex={0} aria-label="调整反馈面板宽度"
          aria-orientation="vertical" aria-valuemin={minimum} aria-valuemax={limit} aria-valuenow={displayedWidth}
          onPointerDown={event => {
            if (event.button !== 0) return;
            event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId);
            resize.current = { id: event.pointerId, x: event.clientX, width: displayedWidth };
          }}
          onPointerMove={event => { const drag = resize.current; if (drag?.id === event.pointerId) changeWidth(drag.width + drag.x - event.clientX); }}
          onPointerUp={event => { if (resize.current?.id === event.pointerId) { resize.current = null; event.currentTarget.releasePointerCapture(event.pointerId); } }}
          onPointerCancel={() => { resize.current = null; }} onLostPointerCapture={() => { resize.current = null; }}
          onKeyDown={event => {
            if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
            event.preventDefault(); changeWidth(event.key === "Home" ? 380 : event.key === "End" ? limit : displayedWidth + (event.key === "ArrowLeft" ? 32 : -32));
          }} />
        <header className="public-notes-head">
          <div><strong id={id + "-title"}>原文反馈</strong><small>{draft ? "评价与原文一同提交" : "当前原文 · 我的反馈"}</small></div>
          <button ref={closeButton} type="button" className="public-notes-close" aria-label="关闭反馈面板" onClick={() => setOpen(false)}>×</button>
        </header>
        <div className="public-notes-body">
          {draft && <><h3>选取的原文</h3><blockquote aria-label="反馈对应的原文">{draft.highlightText}</blockquote></>}
          {preview ? <p>公开预览仅展示选文。真实提交请进入工作台。</p>
            : !state?.session ? <Link to={loginRouteFor(draft ? publicSelectionPath(draft.target) : "/feedback")}>登录后反馈</Link>
            : !draft ? (open && (sourceId || selection?.target.dailyReportId)
              ? <FeedbackHistory api={state.api} source={(sourceId || selection?.target.dailyReportId)!} />
              : open ? <p>请先打开一份原文，查看对应反馈。</p> : null)
            : state.session.member.role === "viewer" || state.session.member.read_only ? <p>当前账号仅可查看。</p>
            : <FeedbackSubmission key={JSON.stringify([draft.target.dailyReportId, draft.target.anchor])}
                api={state.api} owner={state.session.member.user_id} selection={draft} />}
        </div>
      </aside>
    </div>, host)}
  </div>;
}
