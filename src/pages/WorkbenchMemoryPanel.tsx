import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import {
  AgentApiError, isAgentAbortError, isAgentAuthLoss, type AgentMemoryItem, type AgentMemoryState,
  type AgentMemoryType, type MemoryEvidenceSource, type WorkbenchMemoryPanelProps,
} from "./workbench-agent-contracts";
import { isMemoryUnavailable, MEMORY_UNAVAILABLE_NOTICE, MemorySourceRefs } from "./WorkbenchMemoryProposal";
import { Notice, dateText } from "./workbench-ui";
import "./workbench-reader.css";
import { localizedRequestMessage } from "./WorkbenchContentState";
import { validId } from "./workbench-api";
import { validSectionParam } from "./workbench-navigation";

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
    ? { ...item, state: "retracted", status: "retracted", body: "", sourceRefs: [], evidenceSources: [] } : item;
}

function validEvidence(source: MemoryEvidenceSource) {
  return validId(source.reportId) && validId(source.studyId) && validSectionParam(source.nodeId)
    && typeof source.reportVersion === "string" && source.reportVersion.length > 0
    && source.reportVersion.length <= 128 && Date.parse(source.readableUntil) > Date.now();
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
  const { memoryApi, studyId, memberRole } = props;
  const [initialAuthKey] = useState(() => memoryAuthKey(memoryApi));
  const generationRef = useRef(0);
  const id = useId();
  const [items, setItems] = useState<AgentMemoryItem[]>([]);
  const itemsRef = useRef<AgentMemoryItem[]>([]);
  const permanentlyUnavailableRef = useRef(new Set<string>());
  const retractedBarrierRef = useRef(new Map<string, AgentMemoryItem>());
  const conflictFenceRef = useRef(new Map<string, { version: number; state: AgentMemoryState }>());
  const highWaterRef = useRef(new Map<string, { version: number; state: AgentMemoryState }>());
  const [scopeFilter, setScopeFilter] = useState("all");
  const [deleteTarget, setDeleteTarget] = useState<AgentMemoryItem | null>(null);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState<AgentMemoryType | "">("");
  const [loading, setLoading] = useState(false);
  const [listLoaded, setListLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [authStopped, setAuthStopped] = useState(false);
  const [editor, setEditor] = useState<MemoryEditor | null>(null);
  const scope = useRef<AbortController | null>(null);
  const listRequest = useRef<AbortController | null>(null);
  const busyRef = useRef(false);
  const authBlocked = useRef(false);
  const latest = useRef(props);
  latest.current = props;
  const dialog = useRef<HTMLDivElement>(null);
  const disabled = busy || props.disabled === true;
  const canWrite = memberRole !== "viewer" && !authStopped;

  function evictForAuthRotation(cause = new AgentApiError("登录状态已变更，请重新登录后管理记忆。", "authz_stale", 401)) {
    setDeleteTarget(null);
    if (authBlocked.current) return;
    authBlocked.current = true;
    scope.current?.abort(); listRequest.current?.abort(); listRequest.current = null;
    publish([]); setEditor(null);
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
    setError(localizedRequestMessage(cause, "记忆请求失败，请重试。"));
  }

  async function loadMemories(controller = scope.current, preserveError = false) {
    const generation = generationRef.current;
    if (!controller || !current(controller) || latest.current.disabled) return;
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    setLoading(true);
    setListLoaded(false);
    if (!preserveError) setError(null);
    try {
      const collected: AgentMemoryItem[] = [];
      let offset = 0;
      let hasMore: boolean;
      do {
        if (!current(controller, generation) || request.signal.aborted) return;
        const page = await memoryApi.listMemories({
          ...(scopeFilter !== "all" ? { studyId: scopeFilter === "study" ? studyId! : scopeFilter } : {}),
          status: "committed", ...(search ? { q: search } : {}), ...(typeFilter ? { kind: typeFilter === "conclusion" ? "research_finding" as const : "preference" as const } : {}), limit: 100, offset,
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
      setListLoaded(true);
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

  async function openEvidence(item: AgentMemoryItem, source: MemoryEvidenceSource) {
    const controller = scope.current, generation = generationRef.current;
    if (!controller || !current(controller) || disabled || busyRef.current || !memoryApi.getMemory || !validEvidence(source)) return;
    busyRef.current = true; setBusy(true);
    try {
      const fresh = await memoryApi.getMemory(item.memoryId, controller.signal);
      if (!current(controller, generation)) return;
      publish(itemsRef.current.map(old => old.memoryId === item.memoryId ? fresh : old));
      const accepted = itemsRef.current.find(old => old.memoryId === item.memoryId);
      const evidence = accepted?.state === "committed" && accepted.deletedAt === null && accepted.evidenceStatus === "source_supported"
        ? accepted.evidenceSources?.find(next => next.reportId === source.reportId && next.reportVersion === source.reportVersion
          && next.studyId === source.studyId && next.nodeId === source.nodeId && validEvidence(next)) : undefined;
      if (evidence) latest.current.onOpenEvidence?.(evidence);
    } catch (cause) {
      if (!current(controller, generation)) return;
      if (isMemoryUnavailable(cause) || cause instanceof AgentApiError && cause.status === 410) {
        permanentlyUnavailableRef.current.add(item.memoryId);
        publish(itemsRef.current); setEditor(null); setError(MEMORY_UNAVAILABLE_NOTICE);
      } else handleError(cause, controller);
    } finally {
      if (current(controller, generation)) { busyRef.current = false; setBusy(false); }
    }
  }

  useLayoutEffect(() => {
    authBlocked.current = false;
    permanentlyUnavailableRef.current.clear(); retractedBarrierRef.current.clear();
    conflictFenceRef.current.clear(); highWaterRef.current.clear();
    setAuthStopped(false);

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
    setListLoaded(false);
    setEditor(null);
    setError(null);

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
  }, [memoryApi, scopeFilter, search, typeFilter, props.disabled, props.refreshKey]);

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const restore: (() => void)[] = [];
    let branch: HTMLElement | null = dialog.current;
    while (branch && branch !== document.body) {
      const parent: HTMLElement | null = branch.parentElement;
      for (const sibling of Array.from(parent?.children ?? [])) {
        if (!(sibling instanceof HTMLElement) || sibling === branch || sibling === props.backdropRef?.current) continue;
        // React owns the workspace panes' inert state, including viewport changes.
        // Only acquire and release our own locks; replaying a parent's true snapshot
        // during unmount would re-disable panes React has just made interactive.
        if (sibling.inert || sibling.hasAttribute("inert")) continue;
        const inert = sibling.inert, hidden = sibling.getAttribute("aria-hidden");
        sibling.inert = true;
        sibling.setAttribute("inert", "");
        sibling.setAttribute("aria-hidden", "true");
        restore.push(() => {
          sibling.inert = inert;
          sibling.removeAttribute("inert");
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
      if (previousFocus?.isConnected && !previousFocus.closest("[inert], [hidden]")) previousFocus.focus();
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

        }, controller.signal);
      } else if (action === "confirm") updated = await memoryApi.confirmMemory(item.memoryId, controller.signal);
      else if (action === "reject") updated = await memoryApi.rejectMemory(item.memoryId, controller.signal);
      else if (action === "undo") updated = await memoryApi.undoMemory(item.memoryId, controller.signal);
      else updated = await memoryApi.deleteMemory(item.memoryId, controller.signal);
      if (!current(controller, generation)) return;
      if (updated.memoryId !== item.memoryId) permanentlyUnavailableRef.current.add(item.memoryId);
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

  function submitEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (editor) void mutate(editor.item, "edit");
  }
  const visibleItems = items.filter(item => item.state === "committed" && item.deletedAt === null);
  const hasFilters = scopeFilter !== "all" || search.length > 0 || typeFilter !== "";
  function resetFilters() {
    if (!authStillValid()) return;
    setScopeFilter("all"); setSearch(""); setTypeFilter("");
  }

  return <div ref={dialog} className="wb-memory-panel" data-drawer="true" role="dialog" aria-modal="true"
    aria-label="我的记忆" aria-busy={busy || loading} tabIndex={-1}>
    <div className="wb-memory-actions"><h2>我的记忆</h2>
      <button type="button" disabled={busy} onClick={() => { if (!busyRef.current) latest.current.onClose(); }} aria-label="关闭我的记忆">关闭</button>
    </div>
    {error && <Notice error>{error}</Notice>}
    {error && !authStopped && <button type="button" disabled={disabled || loading}
      onClick={() => { void loadMemories(); }}>重试加载记忆</button>}
    {authStopped ? <Notice>访问已停止，当前记忆列表已清空。</Notice> : <>
      {memberRole === "viewer" && <Notice>当前账号可查看、删除自己的记忆，不能新增或编辑。</Notice>}
      <div className="wb-memory-mode-box" role="group" aria-label="记忆筛选">
        {(studyId || props.projects?.length) && <label htmlFor={`${id}-scope`}>来源项目 <select id={`${id}-scope`} value={scopeFilter} disabled={disabled}
          onChange={event => { if (!authStillValid()) return; publish([]); setScopeFilter(event.target.value); }}>
          <option value="all">全部记忆</option>{props.projects?.length ? props.projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>) : <option value="study">来源于当前项目</option>}
        </select></label>}
        <label htmlFor={`${id}-search`}>搜索记忆 <input id={`${id}-search`} type="search" value={search} maxLength={200}
          onChange={event => { if (authStillValid()) setSearch(event.target.value); }} /></label>
        <label htmlFor={`${id}-type`}>类型 <select id={`${id}-type`} value={typeFilter} disabled={disabled}
          onChange={event => { if (authStillValid()) setTypeFilter(event.target.value as AgentMemoryType | ""); }}>
          <option value="">全部类型</option><option value="conclusion">研究结论</option><option value="preference">偏好与环境</option>
        </select></label>
        <button type="button" disabled={disabled || loading} onClick={() => { void loadMemories(); }}>刷新记忆</button>
        {hasFilters && <button type="button" disabled={disabled} onClick={resetFilters}>重置全部筛选</button>}
      </div>
      {loading && <Notice>正在加载长期记忆…</Notice>}
      {!loading && !error && listLoaded && <p role="status">{hasFilters ? "匹配" : "共"} {visibleItems.length} 条记忆</p>}
      {visibleItems.map(item => <article key={item.memoryId} className="wb-memory-card" aria-label="个人私有记忆">
        <span className="wb-source-chip">{item.kind === "research_finding" || item.memoryType === "conclusion" ? "研究结论" : "偏好与环境"}</span>
        {item.evidenceStatus === "conflicted" && <span>结论有分歧</span>}
        {item.manualLock && <span>手动编辑</span>}
        <span className="wb-source-chip">{item.state === "proposed" ? "待确认" : item.state === "committed" ? "已保存" : "已删除"}</span>
        {item.state === "retracted" ? <Notice>已撤销并清除索引</Notice> : <p>{item.body}</p>}
        {item.state !== "retracted" && item.deletedAt === null && <details><summary>来源详情</summary><MemorySourceRefs sourceRefs={item.sourceRefs} />
          {item.evidenceStatus === "source_supported" && item.evidenceSources?.filter(validEvidence).map(source => <div key={`${source.reportId}:${source.nodeId}`}>
            <p>报告版本 {source.reportVersion}</p><p>证据位置 {source.nodeId}</p>
            {memoryApi.getMemory && props.onOpenEvidence && <button disabled={disabled} onClick={() => void openEvidence(item, source)}>查看来源报告</button>}
          </div>)}
        </details>}
        <p className="wb-agent-meta">来源对话：{item.sourceSessionTitle || props.sourceTitles?.[item.sessionId || ""] || "未命名对话"}</p>
        {item.sourceStudyTitle && <p className="wb-agent-meta">来源项目：{item.sourceStudyTitle}</p>}
        <details><summary>记忆详情</summary><p>{item.retentionPolicy ?? RETENTION_POLICY}</p><p>记忆版本 v{item.version}</p></details>
        <small>创建：{dateText(item.createdAt)} · 更新：{dateText(item.updatedAt)}</small>
        {item.deletedAt !== null && <p>撤销：<time dateTime={item.deletedAt}>{item.deletedAt}</time></p>}
        {editor?.item.memoryId === item.memoryId && item.state !== "retracted" && canWrite && <form className="wb-note-editor" onSubmit={submitEdit}>
          <label>记忆正文<textarea value={editor.body} disabled={disabled} required
            onChange={event => { if (authStillValid()) setEditor({ ...editor, body: event.target.value }); }} /></label>
          <div className="wb-memory-actions">
            <button type="submit" disabled={disabled || !editor.body.trim()}>{editor.confirm ? "保存修改并确认" : "保存修改"}</button>
            <button type="button" disabled={disabled} onClick={() => { if (authStillValid()) setEditor(null); }}>取消编辑</button>
          </div>
        </form>}
        <div className="wb-memory-actions">
          {item.state === "committed" && <>
            {canWrite && <button type="button" disabled={disabled || loading} onClick={() => beginEdit(item, false)}>编辑正文</button>}
            <button type="button" disabled={disabled || loading} onClick={() => { if (authStillValid()) setDeleteTarget(item); }}>删除</button>
          </>}
        </div>
      </article>)}
      {!loading && !error && listLoaded && visibleItems.length === 0 && (hasFilters
        ? <div><h3>没有匹配的记忆</h3><p>试试其他关键词、来源项目或类型，或重置全部筛选查看已有记忆。</p></div>
        : <div><h3>还没有已保存的记忆</h3>
          <p>在对话中表达明确、稳定的偏好，或讨论有来源依据的研究结论。助手回答成功保存后，系统才可能在后台提炼记忆；不是每次对话都会生成，生成后可在这里查看、编辑或删除。</p>
          <p>未完成或失败的回答不会触发这次提炼。后台处理可能需要一些时间，稍后可刷新查看。</p>
          <button type="button" disabled={busy} onClick={() => latest.current.onClose()}>回到对话</button>
        </div>)}
      {deleteTarget && <div role="alertdialog" aria-modal="true" aria-label="删除记忆" className="wb-memory-mode-box"><p>删除这条记忆？正文和检索记录将永久清除，不可恢复。</p><button autoFocus disabled={disabled} onClick={() => setDeleteTarget(null)}>取消删除</button><button disabled={disabled} onClick={() => { const target = deleteTarget; setDeleteTarget(null); void mutate(target, target.state === "proposed" ? "reject" : "delete"); }}>确认删除</button></div>}
    </>}
  </div>;
}
