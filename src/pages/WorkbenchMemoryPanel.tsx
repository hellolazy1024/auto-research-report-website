import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import {
  AgentApiError, isAgentAbortError, isAgentAuthLoss, type AgentMemoryItem, type AgentMemoryState,
  type AgentMemoryType, type SessionMemoryModeResult, type WorkbenchMemoryPanelProps,
} from "./workbench-agent-contracts";
import { isMemoryUnavailable, MEMORY_UNAVAILABLE_NOTICE, MemorySourceRefs, MemoryTypeBadge } from "./WorkbenchMemoryProposal";
import { Notice, dateText } from "./workbench-ui";
import "./workbench-reader.css";

export const MEMORY_AUTO_COMMIT_CONSENT_VERSION = "memory-auto-commit-v1";
const RETENTION_POLICY = "个人私有记忆；关联报告满 30 天归档或主动删除时同步失效；撤销后永久擦除检索索引。";
type MemoryAction = "confirm" | "edit" | "reject" | "undo" | "delete";
type MemoryEditor = { item: AgentMemoryItem; body: string; memoryType: AgentMemoryType | ""; confirm: boolean };
const MEMORY_STATE_RANK: Record<AgentMemoryState, number> = {
  proposed: 1,
  committed: 2,
  retracted: 3,
};

function higherState(previous: AgentMemoryState | undefined, next: AgentMemoryState): AgentMemoryState {
  return previous && MEMORY_STATE_RANK[previous] > MEMORY_STATE_RANK[next] ? previous : next;
}

function redactMemory(item: AgentMemoryItem): AgentMemoryItem {
  return item.state === "retracted" || item.deletedAt !== null
    ? { ...item, state: "retracted", status: "retracted", body: "", sourceRefs: [] } : item;
}

const objectIds = new WeakMap<object, number>();
let nextObjectId = 0;
function objectId(value: object): number {
  let id = objectIds.get(value);
  if (id === undefined) { id = ++nextObjectId; objectIds.set(value, id); }
  return id;
}
type AuthSnapshotProvider = { currentAuthEpoch?: () => number; getSessionOwner?: () => string; getCsrfToken?: () => string };
function memoryAuthKey(client: WorkbenchMemoryPanelProps["memoryApi"]): string {
  // AgentHttpClient keeps its provider in a protected runtime property. Read it
  // locally because MemoryClientLike has no public auth accessor; do not mutate
  // the SDK or put the snapshot in DOM attributes or persisted storage.
  const candidate = client as typeof client & AuthSnapshotProvider & { auth?: AuthSnapshotProvider };
  const auth = candidate.auth ?? candidate;
  return JSON.stringify([objectId(client), objectId(auth),
    typeof auth.currentAuthEpoch === "function" ? auth.currentAuthEpoch() : 0,
    typeof auth.getSessionOwner === "function" ? auth.getSessionOwner() : "",
    typeof auth.getCsrfToken === "function" ? auth.getCsrfToken() : ""]);
}

// Removing the open drawer also destroys all transient state and aborts its scope.
export default function WorkbenchMemoryPanel(props: WorkbenchMemoryPanelProps) {
  if (!props.open) return null;
  return <OpenMemoryPanel key={JSON.stringify([memoryAuthKey(props.memoryApi), props.sessionId, props.studyId, props.memberRole])} {...props} />;
}

function OpenMemoryPanel(props: WorkbenchMemoryPanelProps) {
  const { memoryApi, sessionId, studyId, memoryMode, consentVersion, memberRole } = props;
  const [initialAuthKey] = useState(() => memoryAuthKey(memoryApi));
  const generationRef = useRef(0);
  const id = useId();
  const [items, setItems] = useState<AgentMemoryItem[]>([]);
  const itemsRef = useRef<AgentMemoryItem[]>([]);
  const permanentlyUnavailableRef = useRef(new Set<string>());
  const retractedBarrierRef = useRef(new Map<string, AgentMemoryItem>());
  const conflictFenceRef = useRef(new Map<string, { version: number; state: AgentMemoryState }>());
  const highWaterRef = useRef(new Map<string, { version: number; state: AgentMemoryState }>());
  const [scopeFilter, setScopeFilter] = useState<"study" | "all">(studyId ? "study" : "all");
  const [statusFilter, setStatusFilter] = useState<AgentMemoryState | "">("");
  const [typeFilter, setTypeFilter] = useState<AgentMemoryType | "">("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [authStopped, setAuthStopped] = useState(false);
  const [editor, setEditor] = useState<MemoryEditor | null>(null);
  const [consentOpen, setConsentOpen] = useState(false);
  const [consentAccepted, setConsentAccepted] = useState(false);
  const [modeResult, setModeResult] = useState<SessionMemoryModeResult | null>(null);
  const scope = useRef<AbortController | null>(null);
  const listRequest = useRef<AbortController | null>(null);
  const busyRef = useRef(false);
  const authBlocked = useRef(false);
  const latest = useRef(props);
  latest.current = props;
  const dialog = useRef<HTMLDivElement>(null);
  const disabled = busy || props.disabled === true;
  const canWrite = memberRole !== "viewer" && !authStopped;
  const currentMode = modeResult?.memoryMode ?? memoryMode;
  const currentConsent = modeResult ? modeResult.consentVersion : consentVersion;

  function evictForAuthRotation(cause = new AgentApiError("登录状态已变更，请重新登录后管理记忆。", "authz_stale", 401)) {
    if (authBlocked.current) return;
    authBlocked.current = true;
    scope.current?.abort(); listRequest.current?.abort(); listRequest.current = null;
    publish([]); setEditor(null); setConsentOpen(false); setConsentAccepted(false); setModeResult(null);
    busyRef.current = false; setBusy(false); setLoading(false); setAuthStopped(true);
    setError("登录或访问权限已失效，请重新登录后管理记忆。");
    latest.current.onAuthLost?.(cause);
  }
  function authStillValid(): boolean {
    if (memoryAuthKey(memoryApi) !== initialAuthKey) { evictForAuthRotation(); return false; }
    return !authBlocked.current;
  }
  function current(controller: AbortController, generation = generationRef.current): boolean {
    if (!scope.current || !authStillValid()) return false;
    return generation === generationRef.current && scope.current === controller && !controller.signal.aborted
      && !authBlocked.current;
  }
  function observeRetraction(item: AgentMemoryItem) {
    if (item.state !== "retracted" && item.deletedAt === null) return;
    const version = Math.max(item.version, retractedBarrierRef.current.get(item.memoryId)?.version ?? 0,
      highWaterRef.current.get(item.memoryId)?.version ?? 0, conflictFenceRef.current.get(item.memoryId)?.version ?? 0);
    retractedBarrierRef.current.set(item.memoryId, redactMemory({ ...item, version }));
    highWaterRef.current.set(item.memoryId, { version, state: "retracted" });
    conflictFenceRef.current.delete(item.memoryId);
  }
  function publish(next: readonly AgentMemoryItem[]) {
    // Observe every tombstone first, including duplicate IDs in the same response.
    next.forEach(observeRetraction);
    const accepted = new Map<string, AgentMemoryItem>();
    for (const item of next) {
      const memoryId = item.memoryId;
      if (permanentlyUnavailableRef.current.has(memoryId)) continue;
      const tombstone = retractedBarrierRef.current.get(memoryId);
      if (tombstone) { accepted.set(memoryId, tombstone); continue; }
      const fence = conflictFenceRef.current.get(memoryId);
      if (fence && (item.version < fence.version || MEMORY_STATE_RANK[item.state] < MEMORY_STATE_RANK[fence.state]
        || (item.version === fence.version && item.state === fence.state))) continue;
      const seen = highWaterRef.current.get(memoryId);
      if (seen && (item.version < seen.version || MEMORY_STATE_RANK[item.state] < MEMORY_STATE_RANK[seen.state])) continue;
      conflictFenceRef.current.delete(memoryId);
      highWaterRef.current.set(memoryId, { version: item.version, state: item.state });
      accepted.set(memoryId, item);
    }
    const safe = [...accepted.values()];
    itemsRef.current = safe;
    setItems(safe);
  }
  function handleError(cause: unknown, controller: AbortController) {
    if (!current(controller) || isAgentAbortError(cause)) return;
    if (cause instanceof AgentApiError && (cause.authLost || cause.status === 401 || cause.status === 403
      || isAgentAuthLoss(cause.status, cause.code))) {
      evictForAuthRotation(cause);
      return;
    }
    setError(cause instanceof AgentApiError ? cause.message : "记忆请求失败，请重试。");
  }

  async function loadMemories(controller = scope.current, preserveError = false) {
    const generation = generationRef.current;
    if (!controller || !current(controller) || latest.current.disabled) return;
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    setLoading(true);
    if (!preserveError) setError(null);
    try {
      const collected: AgentMemoryItem[] = [];
      let offset = 0;
      let hasMore: boolean;
      do {
        if (!current(controller, generation) || request.signal.aborted) return;
        const page = await memoryApi.listMemories({
          ...(studyId && scopeFilter === "study" ? { studyId } : {}),
          ...(statusFilter ? { status: statusFilter } : {}), limit: 100, offset,
        }, request.signal);
        if (!current(controller, generation) || request.signal.aborted || listRequest.current !== request) return;
        // Retractions take effect even if a later page fails or remains pending.
        page.items.forEach(observeRetraction);
        publish(itemsRef.current);
        collected.push(...page.items);
        hasMore = page.hasMore;
        if (hasMore && page.items.length === 0) throw new Error("Empty memory page with more results");
        offset += page.items.length;
      } while (hasMore);
      publish(collected);
    } catch (cause) {
      if (current(controller, generation) && !request.signal.aborted && listRequest.current === request) {
        if (isMemoryUnavailable(cause) && cause.status !== 409) {
          itemsRef.current.forEach(item => permanentlyUnavailableRef.current.add(item.memoryId));
          publish([]); setEditor(null); setError(MEMORY_UNAVAILABLE_NOTICE);
        } else if (!preserveError) handleError(cause, controller);
        else if (cause instanceof AgentApiError && (cause.authLost || cause.status === 401 || cause.status === 403)) handleError(cause, controller);
      }
    } finally {
      if (current(controller, generation) && listRequest.current === request) {
        listRequest.current = null;
        setLoading(false);
      }
    }
  }

  useLayoutEffect(() => {
    authBlocked.current = false;
    permanentlyUnavailableRef.current.clear(); retractedBarrierRef.current.clear();
    conflictFenceRef.current.clear(); highWaterRef.current.clear();
    setAuthStopped(false);
    setModeResult(null);
    return () => {
      itemsRef.current = [];
      permanentlyUnavailableRef.current.clear(); retractedBarrierRef.current.clear();
      conflictFenceRef.current.clear(); highWaterRef.current.clear();
    };
  }, [memoryApi]);

  useLayoutEffect(() => {
    // Availability changes cancel requests without resetting identity safety barriers.
    generationRef.current++;
    const controller = new AbortController();
    scope.current = controller;
    if (props.disabled) controller.abort();
    busyRef.current = false;
    setBusy(false);
    setLoading(false);
    publish([]);
    setEditor(null);
    setError(null);
    setConsentOpen(false);
    setConsentAccepted(false);
    return () => {
      generationRef.current++;
      controller.abort();
      listRequest.current?.abort();
      listRequest.current = null;
      if (scope.current === controller) scope.current = null;
      busyRef.current = false;
    };
  }, [memoryApi, props.disabled]);

  useEffect(() => {
    generationRef.current++;
    publish([]);
    setEditor(null);
    void loadMemories();
    return () => { generationRef.current++; listRequest.current?.abort(); };
  }, [memoryApi, scopeFilter, statusFilter, props.disabled]);

  useLayoutEffect(() => {
    setModeResult(null);
    setConsentOpen(false);
    setConsentAccepted(false);
  }, [memoryMode, consentVersion]);

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const restore: (() => void)[] = [];
    let branch: HTMLElement | null = dialog.current;
    while (branch && branch !== document.body) {
      const parent: HTMLElement | null = branch.parentElement;
      for (const sibling of Array.from(parent?.children ?? [])) {
        if (!(sibling instanceof HTMLElement) || sibling === branch) continue;
        const inert = sibling.inert, inertAttribute = sibling.getAttribute("inert"), hidden = sibling.getAttribute("aria-hidden");
        sibling.inert = true;
        sibling.setAttribute("inert", "");
        sibling.setAttribute("aria-hidden", "true");
        restore.push(() => {
          sibling.inert = inert;
          if (inertAttribute === null) sibling.removeAttribute("inert"); else sibling.setAttribute("inert", inertAttribute);
          if (hidden === null) sibling.removeAttribute("aria-hidden"); else sibling.setAttribute("aria-hidden", hidden);
        });
      }
      branch = parent;
    }
    const focusable = () => Array.from(dialog.current?.querySelectorAll<HTMLElement>(
      'button, input, select, textarea, [tabindex="0"]',
    ) ?? []).filter(element => !element.matches(":disabled") && !element.closest("[hidden], [inert]"));
    const focusInside = () => (focusable()[0] ?? dialog.current)?.focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (!busyRef.current) latest.current.onClose();
      }
      if (event.key !== "Tab") return;
      const elements = focusable();
      const first = elements[0], last = elements[elements.length - 1];
      if (!first) { event.preventDefault(); dialog.current?.focus(); return; }
      if (!dialog.current?.contains(document.activeElement) || document.activeElement === dialog.current) {
        event.preventDefault(); (event.shiftKey ? last : first).focus();
      } else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    const focusin = (event: FocusEvent) => { if (!dialog.current?.contains(event.target as Node)) focusInside(); };
    document.addEventListener("keydown", keydown, true);
    document.addEventListener("focusin", focusin, true);
    focusInside();
    return () => {
      document.removeEventListener("keydown", keydown, true);
      document.removeEventListener("focusin", focusin, true);
      restore.reverse().forEach(reset => reset());
      if (previousFocus?.isConnected) previousFocus.focus();
    };
  }, []);

  function beginEdit(item: AgentMemoryItem, confirm: boolean) {
    if (!authStillValid() || latest.current.disabled || !canWrite || busyRef.current || item.state === "retracted") return;
    setEditor({ item, body: item.body, memoryType: item.memoryType ?? "", confirm });
    setError(null);
  }

  async function mutate(item: AgentMemoryItem, action: MemoryAction) {
    const generation = generationRef.current;
    const controller = scope.current;
    if (!controller || !current(controller) || latest.current.disabled || busyRef.current || item.state === "retracted") return;
    if ((action === "confirm" || action === "edit") && latest.current.memberRole === "viewer") return;
    if ((action === "confirm" || action === "reject") && item.state !== "proposed") return;
    if ((action === "undo" || action === "delete") && item.state !== "committed") return;
    const draft = editor;
    if (action === "edit" && (!draft || draft.item.memoryId !== item.memoryId || !draft.body.trim())) {
      setError("请输入非空的记忆正文。"); return;
    }
    busyRef.current = true;
    setBusy(true);
    setError(null);
    listRequest.current?.abort();
    setLoading(false);
    try {
      let updated: AgentMemoryItem;
      if (action === "edit" && draft) {
        updated = await memoryApi.editMemory(item.memoryId, { body: draft.body.trim(), version: item.version,
          ...(draft.confirm ? { confirm: true } : {}), ...(draft.memoryType ? { memoryType: draft.memoryType } : {}),
        }, controller.signal);
      } else if (action === "confirm") updated = await memoryApi.confirmMemory(item.memoryId, controller.signal);
      else if (action === "reject") updated = await memoryApi.rejectMemory(item.memoryId, controller.signal);
      else if (action === "undo") updated = await memoryApi.undoMemory(item.memoryId, controller.signal);
      else updated = await memoryApi.deleteMemory(item.memoryId, controller.signal);
      if (!current(controller, generation)) return;
      observeRetraction(updated);
      if (action === "delete") permanentlyUnavailableRef.current.add(item.memoryId);
      const safe = redactMemory(updated);
      publish(action === "delete" ? itemsRef.current.filter(memory => memory.memoryId !== item.memoryId)
        : itemsRef.current.map(memory => memory.memoryId === item.memoryId ? safe : memory));
      setEditor(null);
      latest.current.onMemoryChanged?.(safe, action);
    } catch (cause) {
      if (!current(controller, generation) || isAgentAbortError(cause)) return;
      if (isMemoryUnavailable(cause)) {
        if (cause.status === 409) {
          if (!retractedBarrierRef.current.has(item.memoryId)) {
            const previous = conflictFenceRef.current.get(item.memoryId);
            conflictFenceRef.current.set(item.memoryId, { version: Math.max(previous?.version ?? 0, item.version),
              state: higherState(previous?.state, item.state) });
          }
        } else permanentlyUnavailableRef.current.add(item.memoryId);
        setEditor(null);
        publish(itemsRef.current);
        setError(MEMORY_UNAVAILABLE_NOTICE);
        await loadMemories(controller, true);
        if (!current(controller, generation)) return;
      } else if (cause instanceof AgentApiError && cause.status === 409 && cause.code === "version_conflict") {
        setEditor(null);
        setError("记忆版本冲突 (version_conflict)：已重新加载最新列表，请根据最新版本重试。");
        await loadMemories(controller, true);
        if (!current(controller, generation)) return;
      } else handleError(cause, controller);
    } finally {
      if (current(controller, generation)) { busyRef.current = false; setBusy(false); }
    }
  }

  async function setMode(autoCommit: boolean) {
    const generation = generationRef.current;
    const controller = scope.current;
    if (!authStillValid() || !sessionId || !controller || !current(controller) || latest.current.disabled || busyRef.current || (autoCommit && !canWrite)) return;
    if (autoCommit && (!consentOpen || !consentAccepted)) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await memoryApi.setSessionMemoryMode(sessionId, autoCommit
        ? { memoryMode: "auto_commit_with_undo", consentVersion: MEMORY_AUTO_COMMIT_CONSENT_VERSION }
        : { memoryMode: "confirm_first", consentVersion: null }, controller.signal);
      if (!current(controller, generation)) return;
      setModeResult(result);
      setConsentOpen(false);
      setConsentAccepted(false);
      latest.current.onMemoryModeChanged?.(result);
    } catch (cause) { if (current(controller, generation)) handleError(cause, controller); }
    finally { if (current(controller, generation)) { busyRef.current = false; setBusy(false); } }
  }

  function submitEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (editor) void mutate(editor.item, "edit");
  }
  const visibleItems = items.filter(item => (statusFilter === "retracted" ? item.state === "retracted"
    : item.deletedAt === null && (statusFilter ? item.state === statusFilter : item.state !== "retracted"))
    && (!typeFilter || item.memoryType === typeFilter));

  return <div ref={dialog} className="wb-memory-panel" data-drawer="true" role="dialog" aria-modal="true"
    aria-label="长期记忆管理" aria-busy={busy || loading} tabIndex={-1}>
    <div className="wb-memory-actions"><h2>长期记忆管理</h2>
      <button type="button" disabled={busy} onClick={() => { if (!busyRef.current) latest.current.onClose(); }} aria-label="关闭长期记忆管理">关闭</button>
    </div>
    {error && <Notice error>{error}</Notice>}
    {authStopped ? <Notice>访问已停止，当前记忆列表已清空。</Notice> : <>
      {memberRole === "viewer" && <Notice>只读角色 (Viewer)：不可确认、编辑记忆或启用自动写入；可拒绝、撤销、删除本人记忆并恢复确认后写入。</Notice>}
      <section className="wb-memory-mode-box" aria-label="会话记忆写入模式">
        <strong>当前模式：{currentMode === "confirm_first" ? "确认后写入（默认）" : "自动写入并支持一键撤销"}</strong>
        {currentMode === "auto_commit_with_undo" && <p>当前同意版本 (consent_version)：{currentConsent ?? "尚未提供"}</p>}
        {!sessionId && <p>请先选择或新建一个会话以设置会话记忆写入模式。</p>}
        {sessionId && (canWrite || currentMode === "auto_commit_with_undo") && (currentMode === "confirm_first"
          ? <button type="button" disabled={disabled} aria-expanded={consentOpen}
            onClick={() => { if (!authStillValid()) return; setConsentOpen(true); setConsentAccepted(false); }}>切换为自动写入（可一键撤销）</button>
          : <button type="button" disabled={disabled} onClick={() => { void setMode(false); }}>切回确认后写入（撤回自动写入同意）</button>)}
        {sessionId && canWrite && consentOpen && currentMode === "confirm_first" && <div className="wb-memory-mode-box" aria-label="自动写入明确同意">
          <p>此同意仅适用于当前会话。启用后，Agent 的记忆提议将自动写入你的个人私有记忆并建立检索索引。
            每条记忆都支持一键撤销，撤销会永久擦除该条记忆正文和检索索引。你可随时切回确认后写入，撤回后续自动写入同意。</p>
          <p>consent_version：<code>{MEMORY_AUTO_COMMIT_CONSENT_VERSION}</code></p>
          <label className="wb-memory-consent"><input type="checkbox" checked={consentAccepted} disabled={disabled}
            onChange={event => { if (authStillValid()) setConsentAccepted(event.target.checked); }} />
            我已阅读并明确同意在当前会话启用自动写入（可一键撤销），同意版本：memory-auto-commit-v1</label>
          <button type="button" disabled={disabled || !consentAccepted} onClick={() => { void setMode(true); }}>确认启用自动写入</button>
          <button type="button" disabled={disabled} onClick={() => { if (!authStillValid()) return; setConsentOpen(false); setConsentAccepted(false); }}>取消启用</button>
        </div>}
      </section>
      <div className="wb-memory-mode-box" role="group" aria-label="记忆筛选">
        {studyId && <label htmlFor={`${id}-scope`}>范围 <select id={`${id}-scope`} value={scopeFilter} disabled={disabled}
          onChange={event => { if (!authStillValid()) return; publish([]); setScopeFilter(event.target.value as "study" | "all"); }}>
          <option value="study">当前项目</option><option value="all">全部记忆</option>
        </select></label>}
        <label htmlFor={`${id}-status`}>状态 <select id={`${id}-status`} value={statusFilter} disabled={disabled}
          onChange={event => { if (!authStillValid()) return; publish([]); setStatusFilter(event.target.value as AgentMemoryState | ""); }}>
          <option value="">全部有效</option><option value="proposed">待确认 (proposed)</option>
          <option value="committed">已确认 (committed)</option><option value="retracted">已撤销 (retracted)</option>
        </select></label>
        <label htmlFor={`${id}-type`}>类型 <select id={`${id}-type`} value={typeFilter} disabled={disabled}
          onChange={event => { if (authStillValid()) setTypeFilter(event.target.value as AgentMemoryType | ""); }}>
          <option value="">全部类型</option><option value="conclusion">结论 (conclusion)</option>
          <option value="preference">偏好 (preference)</option><option value="hypothesis">假设 (hypothesis)</option>
        </select></label>
        <button type="button" disabled={disabled || loading} onClick={() => { void loadMemories(); }}>刷新记忆</button>
      </div>
      {loading && <Notice>正在加载长期记忆…</Notice>}
      {visibleItems.map(item => <article key={item.memoryId} className="wb-memory-card" aria-label="个人私有记忆">
        <MemoryTypeBadge memoryType={item.memoryType} />
        <span className="wb-source-chip">{item.state === "proposed" ? "待确认 (proposed)" : item.state === "committed" ? "已确认 (committed)" : "已撤销 (retracted)"}</span>
        {item.state === "retracted" ? <Notice>已撤销并清除索引</Notice> : <p>{item.body}</p>}
        {item.state !== "retracted" && item.deletedAt === null && <MemorySourceRefs sourceRefs={item.sourceRefs} />}
        <p>{item.retentionPolicy ?? RETENTION_POLICY}</p>
        <p>v{item.version}{item.consentVersion ? ` · consent_version：${item.consentVersion}` : ""}</p>
        <small>创建：{dateText(item.createdAt)} · 更新：{dateText(item.updatedAt)}</small>
        {item.deletedAt !== null && <p>撤销：<time dateTime={item.deletedAt}>{item.deletedAt}</time></p>}
        {editor?.item.memoryId === item.memoryId && item.state !== "retracted" && canWrite && <form className="wb-note-editor" onSubmit={submitEdit}>
          <label>记忆正文<textarea value={editor.body} disabled={disabled} required
            onChange={event => { if (authStillValid()) setEditor({ ...editor, body: event.target.value }); }} /></label>
          <label>记忆类型<select value={editor.memoryType} disabled={disabled}
            onChange={event => { if (authStillValid()) setEditor({ ...editor, memoryType: event.target.value as AgentMemoryType | "" }); }}>
            <option value="">未指定</option><option value="conclusion">结论</option>
            <option value="preference">偏好</option><option value="hypothesis">待验证假设</option>
          </select></label>
          {editor.memoryType === "hypothesis" && <p className="wb-badge-hypothesis">此条为待验证假设，尚未证实，请勿直接当作已确认事实。</p>}
          <div className="wb-memory-actions">
            <button type="submit" disabled={disabled || !editor.body.trim()}>{editor.confirm ? "保存修改并确认" : "保存修改"}</button>
            <button type="button" disabled={disabled} onClick={() => { if (authStillValid()) setEditor(null); }}>取消编辑</button>
          </div>
        </form>}
        <div className="wb-memory-actions">
          {item.state === "proposed" && <>
            {canWrite && <>
              <button type="button" disabled={disabled || loading} onClick={() => { void mutate(item, "confirm"); }}>确认</button>
              <button type="button" disabled={disabled || loading} onClick={() => beginEdit(item, true)}>修改正文后确认</button>
            </>}
            <button type="button" disabled={disabled || loading} onClick={() => { void mutate(item, "reject"); }}>拒绝</button>
          </>}
          {item.state === "committed" && <>
            {canWrite && <button type="button" disabled={disabled || loading} onClick={() => beginEdit(item, false)}>编辑正文</button>}
            <button type="button" disabled={disabled || loading} onClick={() => { void mutate(item, "undo"); }}>一键撤销</button>
            <button type="button" disabled={disabled || loading} onClick={() => { void mutate(item, "delete"); }}>删除</button>
          </>}
        </div>
      </article>)}
      {!loading && visibleItems.length === 0 && <p>没有符合筛选条件的长期记忆。</p>}
    </>}
  </div>;
}
