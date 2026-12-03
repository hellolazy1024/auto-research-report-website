import { useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { AgentApiError, type AgentMemoryItem, type AgentMemoryState, type AgentMemoryType,
  type WorkbenchMemoryProposalProps } from "./workbench-agent-contracts";
import { Notice } from "./workbench-ui";
import "./workbench-reader.css";

export function isMemoryUnavailable(cause: unknown): cause is AgentApiError {
  return cause instanceof AgentApiError && (
    (cause.status === 410 && (cause.code === "report_archived" || cause.code === "source_deleted"))
    || (cause.status === 409 && cause.code === "state_conflict")
    || (cause.status === 404 && cause.code === "not_found"));
}
export const MEMORY_UNAVAILABLE_NOTICE = "记忆来源已过期或删除，或记忆状态已变化；已清除旧内容，请查看最新列表。";

export function MemoryTypeBadge({ memoryType }: { memoryType?: AgentMemoryType }) {
  const label = memoryType === "conclusion" ? "结论" : memoryType === "preference" ? "偏好"
    : memoryType === "hypothesis" ? "待验证假设" : "记忆提议";
  return <>
    <span className={`wb-source-chip${memoryType ? ` wb-memory-type-${memoryType}` : ""}`}>{label}</span>
    {memoryType === "hypothesis" && <p className="wb-badge-hypothesis">此条为待验证假设，尚未证实，请勿直接当作已确认事实。</p>}
  </>;
}

export function MemorySourceRefs({ sourceRefs }: { sourceRefs: readonly string[] }) {
  if (!sourceRefs.length) return null;
  return <div aria-label="记忆来源">{sourceRefs.map((ref, index) => <span key={`${index}:${ref}`} className="wb-source-chip">{ref}</span>)}</div>;
}

type MemoryUnavailability = {
  kind: "permanent" | "conflict";
  message: string;
  latchedState: AgentMemoryState;
  latchedVersion: number | undefined;
};

const MEMORY_STATE_RANK: Record<AgentMemoryState, number> = {
  proposed: 1,
  committed: 2,
  retracted: 3,
};

type MemorySnapshot = {
  state: AgentMemoryState;
  version?: number;
  body: string;
  sourceRefs: readonly string[];
  memoryType?: AgentMemoryType;
  autoCommitted?: boolean;
};

function isRegressing(incoming: { state: AgentMemoryState; version?: number }, seen: { state: AgentMemoryState; version?: number }): boolean {
  if (incoming.state === "retracted") return false;
  return MEMORY_STATE_RANK[incoming.state] < MEMORY_STATE_RANK[seen.state]
    || (seen.version !== undefined && (incoming.version === undefined || incoming.version < seen.version));
}

export default function WorkbenchMemoryProposal(props: WorkbenchMemoryProposalProps) {
  const { memoryId, memberRole, disabled = false, onConfirm, onEditAndConfirm, onReject, onUndo, onOpenMemoryPanel } = props;
  const [editing, setEditing] = useState(false);
  const [editedBody, setEditedBody] = useState(props.state === "retracted" ? "" : props.body);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Identity latches outlive navigation; request ownership is tracked separately.
  const unavailableMapRef = useRef(new Map<string, MemoryUnavailability>());
  const retractedIdsRef = useRef(new Set<string>());
  const highWaterByIdRef = useRef(new Map<string, MemorySnapshot>());
  // Conflict reconciliation also fences off versions from rejected prop snapshots.
  const conflictVersionByIdRef = useRef(new Map<string, number>());
  const [, setMemoryRevision] = useState(0);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const currentPropsRef = useRef(props);
  const scopeGenerationRef = useRef(0);
  if (currentPropsRef.current.memoryId !== memoryId) scopeGenerationRef.current += 1;
  currentPropsRef.current = props;
  const nextRequestIdRef = useRef(0);
  const activeRequestIdRef = useRef<number | null>(null);

  function observeSnapshot(id: string, incoming: MemorySnapshot) {
    const seen = highWaterByIdRef.current.get(id);
    conflictVersionByIdRef.current.set(id, Math.max(conflictVersionByIdRef.current.get(id) ?? 0, incoming.version ?? 0));
    if (incoming.state === "retracted") {
      retractedIdsRef.current.add(id);
      highWaterByIdRef.current.set(id, { ...incoming, state: "retracted", body: "", sourceRefs: [],
        version: seen?.version !== undefined && (incoming.version === undefined || seen.version > incoming.version) ? seen.version : incoming.version });
    } else if (!retractedIdsRef.current.has(id) && (!seen || !isRegressing(incoming, seen))) {
      highWaterByIdRef.current.set(id, incoming);
    }
  }
  observeSnapshot(memoryId, { state: props.state, version: props.version, body: props.body,
    sourceRefs: props.sourceRefs ?? [], memoryType: props.memoryType, autoCommitted: props.autoCommitted });
  const highWater = highWaterByIdRef.current.get(memoryId)!;
  const { body, state, version, memoryType, sourceRefs, autoCommitted = false } = highWater;

  useLayoutEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; activeRequestIdRef.current = null; busyRef.current = false; };
  }, []);

  useLayoutEffect(() => {
    activeRequestIdRef.current = null;
    busyRef.current = false;
    setBusy(false);
    setEditing(false);
    setError(null);
  }, [memoryId]);

  const entry = unavailableMapRef.current.get(memoryId);
  const retracted = retractedIdsRef.current.has(memoryId);
  // Persist the first same-state numeric fence without unlocking that snapshot.
  if (entry?.kind === "conflict" && !retracted && entry.latchedVersion === undefined
    && entry.latchedState === "committed" && props.version !== undefined && props.state === entry.latchedState) {
    entry.latchedVersion = props.version;
  }
  // Keep the conflict fence after forward progress so stale props cannot reopen it.
  const conflictResolved = entry?.kind === "conflict" && !retracted && props.state === "committed"
    && props.version !== undefined && (entry.latchedVersion === undefined ? props.state !== entry.latchedState : props.version > entry.latchedVersion)
    && props.version >= (conflictVersionByIdRef.current.get(memoryId) ?? 0)
    && MEMORY_STATE_RANK[props.state] >= MEMORY_STATE_RANK[entry.latchedState];
  const unavailable = !!entry && (entry.kind === "permanent" || (!retracted && !conflictResolved));
  const effectiveState = highWater.state;
  const redacted = unavailable || effectiveState === "retracted";

  useLayoutEffect(() => {
    if (redacted) {
      setEditing(false); setEditedBody("");
    } else if (!editing) setEditedBody(body);
  }, [memoryId, body, state, version, editing, redacted]);

  const blocked = busy || disabled;
  const writable = memberRole !== "viewer";

  async function runAction(action: "confirm" | "edit" | "reject" | "undo") {
    if (busyRef.current || disabled || redacted) return;
    if ((action === "confirm" || action === "edit") && (!writable || effectiveState !== "proposed")) return;
    if (action === "reject" && effectiveState !== "proposed") return;
    if (action === "undo" && effectiveState !== "committed") return;
    const trimmed = editedBody.trim();
    if (action === "edit" && !trimmed) { setError("请输入非空的记忆正文。"); return; }
    if ((action === "confirm" && !onConfirm) || (action === "edit" && !onEditAndConfirm)
      || (action === "reject" && !onReject) || (action === "undo" && !onUndo)) return;
    const reqId = ++nextRequestIdRef.current;
    const capturedMemoryId = memoryId;
    const capturedScopeGen = scopeGenerationRef.current;
    activeRequestIdRef.current = reqId;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      let updated: AgentMemoryItem | void;
      if (action === "confirm") updated = await onConfirm?.(memoryId);
      else if (action === "edit") updated = await onEditAndConfirm?.(memoryId, trimmed, version ?? 1);
      else if (action === "reject") updated = await onReject?.(memoryId);
      else updated = await onUndo?.(memoryId);
      if (!mountedRef.current) return;
      const nextState = updated?.deletedAt ? "retracted" : updated?.state ?? (action === "reject" || action === "undo" ? "retracted" : "committed");
      const incoming: MemorySnapshot = { state: nextState, version: updated?.version ?? version,
        body: updated?.body ?? (action === "edit" ? trimmed : body), sourceRefs: updated?.sourceRefs ?? sourceRefs,
        memoryType: updated?.memoryType ?? memoryType, autoCommitted };
      if (nextState !== "retracted") {
        if (scopeGenerationRef.current !== capturedScopeGen || activeRequestIdRef.current !== reqId) return;
        const seen = highWaterByIdRef.current.get(capturedMemoryId);
        const currentProps = currentPropsRef.current;
        if (retractedIdsRef.current.has(capturedMemoryId) || (seen && isRegressing(incoming, seen))
          || (currentProps.memoryId === capturedMemoryId && isRegressing(incoming, currentProps))) return;
      }
      // Retraction evidence survives navigation, even when this request no longer owns the UI.
      observeSnapshot(capturedMemoryId, incoming);
      setMemoryRevision(revision => revision + 1);
      if (scopeGenerationRef.current !== capturedScopeGen || activeRequestIdRef.current !== reqId) return;
      setEditedBody("");
      setEditing(false);
    } catch (cause) {
      if (!mountedRef.current) return;
      if (isMemoryUnavailable(cause)) {
        const currentProps = currentPropsRef.current;
        const sameMemory = currentProps.memoryId === capturedMemoryId;
        if (cause.status === 409 && (!sameMemory || scopeGenerationRef.current !== capturedScopeGen)) return;
        // A 409 describes the state when it settles, including any in-flight
        // prop refresh. It can never downgrade an existing permanent latch.
        if (unavailableMapRef.current.get(capturedMemoryId)?.kind !== "permanent") {
          const hw = highWaterByIdRef.current.get(capturedMemoryId);
          unavailableMapRef.current.set(capturedMemoryId, { kind: cause.status === 409 ? "conflict" : "permanent",
            message: MEMORY_UNAVAILABLE_NOTICE, latchedState: hw && MEMORY_STATE_RANK[hw.state] > MEMORY_STATE_RANK[currentProps.state] ? hw.state : currentProps.state,
            latchedVersion: hw?.version === undefined ? currentProps.version : currentProps.version === undefined ? hw.version : Math.max(hw.version, currentProps.version) });
          setMemoryRevision(revision => revision + 1);
        }
        if (sameMemory) { setEditing(false); setEditedBody(""); setError(null); }
      } else if (activeRequestIdRef.current === reqId) setError(cause instanceof AgentApiError ? cause.message : "记忆操作失败，请重试。");
    } finally {
      if (mountedRef.current && activeRequestIdRef.current === reqId) {
        activeRequestIdRef.current = null;
        busyRef.current = false;
        setBusy(false);
      }
    }
  }

  function submitEdit(event: FormEvent<HTMLFormElement>) { event.preventDefault(); void runAction("edit"); }

  return <article className="wb-memory-proposal" aria-label="长期记忆提议" aria-busy={busy}>
    <MemoryTypeBadge memoryType={memoryType} />
    <span className="wb-source-chip">{effectiveState === "proposed" ? "待确认" : effectiveState === "retracted" ? "已撤销"
      : autoCommitted ? "已自动写入（可一键撤销）" : "已确认"}</span>
    {effectiveState === "retracted" ? <p>已撤销并清除索引</p> : !unavailable && <p>{body}</p>}
    {!redacted && <MemorySourceRefs sourceRefs={sourceRefs} />}
    {unavailable && <><p role="status">此条记忆已不可用</p><Notice error>{entry.message}</Notice></>}
    {error && <Notice error>{error}</Notice>}
    {effectiveState === "proposed" && memberRole === "viewer" && <Notice>只读角色 (Viewer)：不可确认或修改记忆，可以拒绝本人提议。</Notice>}
    {!redacted && editing && writable && effectiveState === "proposed" && <form className="wb-note-editor" onSubmit={submitEdit}>
      <label>修改记忆正文<textarea value={editedBody} disabled={blocked} required onChange={event => setEditedBody(event.target.value)} /></label>
      <div className="wb-memory-actions">
        <button type="submit" disabled={blocked || !editedBody.trim() || !onEditAndConfirm}>确认修改</button>
        <button type="button" disabled={blocked} onClick={() => { setEditing(false); setEditedBody(""); }}>取消修改</button>
      </div>
    </form>}
    <div className="wb-memory-actions">
      {!redacted && effectiveState === "proposed" && <>
        {writable && <>
          <button type="button" disabled={blocked || !onConfirm} onClick={() => { void runAction("confirm"); }}>确认</button>
          <button type="button" disabled={blocked || !onEditAndConfirm} aria-expanded={editing}
            onClick={() => { setEditing(value => !value); setEditedBody(body); setError(null); }}>修改后确认</button>
        </>}
        <button type="button" disabled={blocked || !onReject} onClick={() => { void runAction("reject"); }}>拒绝</button>
      </>}
      {!redacted && effectiveState === "committed" && <button type="button" disabled={blocked || !onUndo} onClick={() => { void runAction("undo"); }}>一键撤销</button>}
      {onOpenMemoryPanel && <button type="button" disabled={blocked} onClick={onOpenMemoryPanel}>管理全部记忆</button>}
    </div>
  </article>;
}
