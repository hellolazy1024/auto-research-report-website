import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { AgentApiError, isAgentAbortError } from "./workbench-agent-contracts";
import {
  createProjectEpochGuard, isSkillRunBillingPending, skillRunErrorMessage,
  type SkillRunInvalidation, type WorkbenchSkillRunsApi,
} from "./workbench-skill-runs-api";
import type { SkillArtifact, SkillRunView, SkillSseEnvelope } from "./workbench-research-contracts";
import "./workbench-research-artifacts.css";

/** Literal React text: no arbitrary HTML, remote images, or HTML injection. */
export function renderSafeSkillMarkdown(markdown: string): ReactNode {
  return <pre className="wb-research-plain-text">{markdown}</pre>;
}

export type WorkbenchSkillRunPanelProps = {
  projectId: string;
  authzEpoch: string | number;
  revocationEpoch?: string | number;
  runIds: readonly string[];
  api: WorkbenchSkillRunsApi;
  canWrite?: boolean;
  renderMarkdown?: (markdown: string) => ReactNode;
  onInvalidated?: (notice: SkillRunInvalidation) => void;
};
const skillLabels: Record<SkillRunView["skillKey"], string> = {
  paper_reading: "@精读论文", problem_definition: "@定义问题", method_design: "@设计方法",
  review_diagnosis: "@审稿诊断", deep_research: "@深度研究（运行记录）",
};
const stateLabels: Record<SkillRunView["state"], string> = {
  queued: "排队中", running: "运行中", partial: "部分完成", completed: "已完成", failed: "失败", cancelled: "已取消", revoked: "已撤销",
};
const artifactLabels: Record<SkillArtifact["kind"], string> = {
  reading_note: "精读笔记", ppt_outline: "组会 PPT 大纲", review: "审稿诊断", route_card: "问题路线卡", experiment_plan: "实验设计", research_report: "研究报告",
};
const receiptLabels: Record<SkillRunView["receipts"][number]["status"], string> = {
  consumed: "已消费", not_sent: "未传输、未消费", received: "已接收，尚未确认消费", excluded: "已排除，未消费", failed: "处理失败",
};
function artifactUnavailable(artifact: SkillArtifact): boolean {
  return artifact.state === "revoked" || !artifact.markdown.trim()
    || (artifact.readableUntil !== null && Date.parse(artifact.readableUntil) <= Date.now());
}
/** Normal completion and either scope's cancellation release the same timer/listeners. */
export function waitForSkillRunReconnect(...signals: readonly AbortSignal[]): Promise<void> {
  return new Promise(resolve => {
    const finish = () => {
      clearTimeout(timer);
      for (const signal of signals) signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, 1000);
    for (const signal of signals) signal.addEventListener("abort", finish, { once: true });
    if (signals.some(signal => signal.aborted)) finish();
  });
}

/** Keyed scopes erase even the first rendered frame when owner/project permissions change. */
export function WorkbenchSkillRunPanel(props: WorkbenchSkillRunPanelProps) {
  const key = JSON.stringify([props.projectId, props.authzEpoch, props.revocationEpoch ?? 0]);
  return <SkillRunPanel key={key} {...props} />;
}
function SkillRunPanel({ projectId, runIds, api, canWrite = false, renderMarkdown, onInvalidated }: WorkbenchSkillRunPanelProps) {
  const [guard] = useState(createProjectEpochGuard);
  const [runs, setRuns] = useState<Record<string, SkillRunView>>({});
  const [artifacts, setArtifacts] = useState<Record<string, SkillArtifact>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const [billingBlocked, setBillingBlocked] = useState<Record<string, boolean>>({});
  const [erased, setErased] = useState<SkillRunInvalidation["reason"] | null>(null);
  const [reload, setReload] = useState(0);
  const busy = useRef(new Set<string>()), currentRuns = useRef<Record<string, SkillRunView>>({});
  const artifactIndexes = useRef<Record<string, { runId: string; revision: number; state: "partial" | "ready" | "revoked" }>>({});
  const invalidatedCallback = useRef(onInvalidated);
  invalidatedCallback.current = onInvalidated;
  const idsKey = JSON.stringify([...new Set(runIds)].sort());

  useLayoutEffect(() => () => { guard.advance(); currentRuns.current = {}; busy.current.clear(); }, [guard]);
  function erase(notice: SkillRunInvalidation) {
    guard.advance(); currentRuns.current = {}; artifactIndexes.current = {}; busy.current.clear();
    setRuns({}); setArtifacts({}); setErrors({}); setPending({}); setBillingBlocked({}); setErased(notice.reason);
    invalidatedCallback.current?.(notice);
  }
  function applySnapshot(view: SkillRunView) {
    if (view.projectId !== projectId) return false;
    if (view.state === "revoked" || view.sourceRedacted || view.artifacts.some(index => index.state === "revoked")) {
      erase({ reason: "source_revoked", runId: view.id }); return false;
    }
    if ((currentRuns.current[view.id]?.revision ?? 0) > view.revision) return false;
    for (const [id, index] of Object.entries(artifactIndexes.current)) {
      if (index.runId === view.id && !view.artifacts.some(artifact => artifact.id === id)) artifactIndexes.current[id] = { ...index, state: "revoked" };
    }
    for (const index of view.artifacts) {
      if ((artifactIndexes.current[index.id]?.revision ?? 0) <= index.revision) artifactIndexes.current[index.id] = { ...index, runId: view.id };
    }
    currentRuns.current = { ...currentRuns.current, [view.id]: view };
    setRuns(currentRuns.current);
    // Remove indexes that have been redacted or disappeared from the durable snapshot.
    setArtifacts(previous => Object.fromEntries(Object.entries(previous).filter(([, artifact]) => artifact.runId !== view.id
      || view.artifacts.some(index => index.id === artifact.id && index.state !== "revoked"))));
    return true;
  }

  useEffect(() => {
    if (erased) return;
    const ids = JSON.parse(idsKey) as string[], token = guard.capture(), controller = new AbortController();
    const options = { signal: controller.signal, epoch: token, projectId, onInvalidated: erase };
    const active = () => token.isCurrent() && !controller.signal.aborted;
    const check = () => { if (!active()) throw new DOMException("Aborted", "AbortError"); };
    // Removing a run from the host's list also removes its cached body.
    currentRuns.current = Object.fromEntries(Object.entries(currentRuns.current).filter(([id]) => ids.includes(id)));
    setRuns(currentRuns.current);
    setArtifacts(previous => Object.fromEntries(Object.entries(previous).filter(([, artifact]) => ids.includes(artifact.runId))));
    async function loadArtifact(runId: string, id: string) {
      const artifact = await api.getSkillArtifact(runId, id, options); check();
      // Losing any dependent body also invalidates report/draft previews in the host.
      if (artifactUnavailable(artifact)) { erase({ reason: "source_revoked", runId }); return; }
      const index = artifactIndexes.current[id];
      if (!index || index.runId !== runId || index.state === "revoked" || artifact.revision < index.revision) return;
      setArtifacts(previous => {
        if ((previous[id]?.revision ?? 0) > artifact.revision) return previous;
        return { ...previous, [id]: artifact };
      });
    }
    function receive(view: SkillRunView) {
      check(); const accepted = applySnapshot(view); check();
      if (!accepted) return;
      // Reads run alongside the stream, so a slow body cannot delay privacy receipts.
      void Promise.all(view.artifacts.filter(index => index.state !== "revoked").map(index => loadArtifact(view.id, index.id))).catch(error => {
        if (active() && !isAgentAbortError(error)) setErrors(previous => ({ ...previous, [view.id]: skillRunErrorMessage(error) }));
      });
    }
    async function refresh(id: string) { const view = await api.getSkillRun(id, options); await receive(view); return view; }
    function event(frame: SkillSseEnvelope) {
      check();
      const previous = currentRuns.current[frame.runId];
      if (!previous) return;
      if (frame.type === "artifact.updated" && frame.data.state === "revoked") {
        erase({ reason: "source_revoked", runId: frame.runId }); return;
      }
      if (frame.revision < previous.revision) return;
      if (frame.type === "run.phase" || frame.type === "run.heartbeat") {
        const next = { ...previous, revision: frame.revision,
          ...(frame.type === "run.phase" ? { phase: frame.data.phase, state: "running" as const } : { heartbeatAt: frame.data.heartbeatAt }) };
        currentRuns.current = { ...currentRuns.current, [frame.runId]: next }; setRuns(currentRuns.current);
      } else if (frame.type === "artifact.updated") {
        if ((artifactIndexes.current[frame.data.artifactId]?.revision ?? 0) > frame.data.artifactRevision) return;
        artifactIndexes.current[frame.data.artifactId] = { runId: frame.runId, revision: frame.data.artifactRevision, state: frame.data.state };
        void loadArtifact(frame.runId, frame.data.artifactId).catch(report);
      } else if (frame.type === "run.terminal") void refresh(frame.runId).catch(report);
      function report(error: unknown) {
        if (active() && !isAgentAbortError(error)) setErrors(previous => ({ ...previous, [frame.runId]: skillRunErrorMessage(error) }));
      }
    }
    async function watch(id: string) {
      try {
        await refresh(id); check();
        let lastEventId: string | null = null;
        while (active()) {
          const result = await api.streamSkillRunEvents(id, { ...options, lastEventId, onEvent: event, onSnapshot: receive }); check();
          lastEventId = result.lastEventId;
          if (result.reason === "source_revoked") return;
          const view = await refresh(id); check();
          if (view.state !== "queued" && view.state !== "running") return;
          // Reconnect reads only; an interrupted stream never resubmits paid work.
          await waitForSkillRunReconnect(controller.signal, token.signal); check();
        }
      } catch (error) {
        if (active() && !isAgentAbortError(error)) setErrors(previous => ({ ...previous, [id]: skillRunErrorMessage(error) }));
      }
    }
    for (const id of ids) void watch(id);
    return () => { controller.abort(); };
    // The serialized IDs intentionally avoid restarting streams on array identity changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, projectId, idsKey, guard, reload, erased]);

  useLayoutEffect(() => {
    const values = Object.values(artifacts), unavailable = values.find(artifactUnavailable);
    if (unavailable) { erase({ reason: "source_revoked", runId: unavailable.runId }); return; }
    const deadlines = values.filter(artifact => artifact.readableUntil !== null)
      .map(artifact => Date.parse(artifact.readableUntil!)).filter(Number.isFinite);
    if (!deadlines.length) return;
    const token = guard.capture();
    let timer: ReturnType<typeof setTimeout>;
    const cleanup = () => { clearTimeout(timer); token.signal.removeEventListener("abort", cleanup); };
    const expire = () => {
      if (!token.isCurrent()) return;
      const expired = values.find(artifactUnavailable);
      if (expired) { erase({ reason: "source_revoked", runId: expired.runId }); return; }
      timer = setTimeout(expire, Math.min(2_147_483_647, Math.max(0, Math.min(...deadlines) - Date.now())));
    };
    token.signal.addEventListener("abort", cleanup, { once: true });
    expire();
    return cleanup;
  }, [artifacts, guard]);

  async function act(run: SkillRunView, action: "resume" | "cancel") {
    if (!canWrite || busy.current.has(run.id) || (action === "resume" && (billingBlocked[run.id] || isSkillRunBillingPending(run.errorCode)))) return;
    const token = guard.capture();
    busy.current.add(run.id); setPending(previous => ({ ...previous, [run.id]: true }));
    setErrors(previous => ({ ...previous, [run.id]: "" }));
    try {
      const options = { epoch: token, projectId, onInvalidated: erase };
      const view = action === "resume"
        ? await api.resumeSkillRun(run.id, { expectedRevision: run.revision, requestKey: `resume-${crypto.randomUUID()}` }, options)
        : await api.cancelSkillRun(run.id, { expectedRevision: run.revision }, options);
      if (!token.isCurrent()) return;
      applySnapshot(view);
      // A new explicit action starts a fresh read/watch cycle, with no stage retry loop.
      setReload(value => value + 1);
    } catch (error) {
      if (token.isCurrent() && !isAgentAbortError(error)) {
        setErrors(previous => ({ ...previous, [run.id]: skillRunErrorMessage(error) }));
        if (error instanceof AgentApiError && isSkillRunBillingPending(error.code)) setBillingBlocked(previous => ({ ...previous, [run.id]: true }));
      }
    } finally {
      busy.current.delete(run.id);
      if (token.isCurrent()) setPending(previous => ({ ...previous, [run.id]: false }));
    }
  }
  return <section className="wb-skill-runs" aria-label="科研 Skill 运行控制台">
    <h2>Skill 产物与运行</h2>
    {erased ? <p role="status">{erased === "authorization_expired" ? "登录授权已过期，已清除本地内容。" : erased === "not_found"
      ? "运行不存在或已无权访问，已清除本地内容。" : "已撤销：原始来源已过期或删除，已清除产物正文与预览。"}</p> : <>
      {!runIds.length && <p>暂无运行记录。四大科研 Skill 的运行与深度研究记录将在这里显示。</p>}
      {!!runIds.length && <button type="button" onClick={() => { setErrors({}); setReload(value => value + 1); }}>重新读取运行状态</button>}
      {Object.entries(errors).filter(([id]) => !runs[id]).map(([id, message]) => <p key={id} role="alert">{message}</p>)}
      {Object.values(runs).map(run => {
        const blocked = billingBlocked[run.id] || isSkillRunBillingPending(run.errorCode);
        const resumable = !!run.nextStage && ["partial", "failed", "running", "queued"].includes(run.state) && run.skillKey !== "deep_research";
        return <article key={run.id} className="wb-skill-run" aria-label={`${skillLabels[run.skillKey]} ${run.id}`}>
          <h3>{skillLabels[run.skillKey]}</h3>
          <p>状态：<strong>{stateLabels[run.state]}</strong> <code>{run.state}</code> · 修订 {run.revision}</p>
          <dl className="wb-skill-status">
            <div><dt>当前阶段 phase</dt><dd>{run.phase ?? "尚未开始"}</dd></div>
            <div><dt>最近心跳 heartbeatAt</dt><dd>{run.heartbeatAt ?? "暂无"}</dd></div>
            <div><dt>已完成阶段 completedStages</dt><dd>{run.completedStages.join("、") || "暂无"}</dd></div>
            <div><dt>下一阶段 nextStage</dt><dd>{run.nextStage ?? "无"}</dd></div>
            <div><dt>错误代码 errorCode</dt><dd>{run.errorCode ?? "无"}</dd></div>
          </dl>
          {blocked && <p role="alert" className="wb-research-warning">费用待核销，已禁止自动重跑。请等待费用核销。</p>}
          <div className="wb-research-actions">
            {resumable && <button type="button" disabled={!canWrite || pending[run.id] || blocked} onClick={() => void act(run, "resume")}>从下一阶段恢复（Resume）</button>}
            {!["completed", "revoked", "cancelled"].includes(run.state) && <button type="button" disabled={!canWrite || pending[run.id]} onClick={() => void act(run, "cancel")}>取消运行</button>}
          </div>
          {errors[run.id] && <p role="alert">{errors[run.id]}</p>}
          <details open><summary>逐材料消费回执</summary><ul>{run.receipts.map(receipt => <li key={receipt.evidenceId}>
            <strong>{receipt.evidenceId}</strong>：{receiptLabels[receipt.status]} <code>{receipt.status}</code>
            {receipt.reason && <p>{receipt.reason === "engine_materials_unsupported" ? "私有 PDF 未发送到远端，未传输、未消费。" : `原因：${receipt.reason}`}</p>}
            {receipt.consumerStage && <p>消费阶段：{receipt.consumerStage}</p>}
          </li>)}</ul>{!run.receipts.length && <p>暂无消费回执；选中材料不表示已读。</p>}</details>
          {Object.values(artifacts).filter(artifact => artifact.runId === run.id).map(artifact => {
            const unavailable = artifactUnavailable(artifact);
            return <section key={artifact.id} className="wb-skill-artifact" aria-label={artifactLabels[artifact.kind]}>
              <h4>{artifactLabels[artifact.kind]} · {artifact.state === "partial" ? "部分产物" : "产物"}</h4>
              {unavailable ? <p>正文已撤销或超过保留期，当前无法读取。</p> : <>
                {!!artifact.readLimitations.length && <ul className="wb-research-warning" aria-label="阅读局限">{artifact.readLimitations.map((text, i) => <li key={i}><strong>{text}</strong></li>)}</ul>}
                <div className="wb-research-markdown">{(renderMarkdown ?? renderSafeSkillMarkdown)(artifact.markdown)}</div>
              </>}
            </section>;
          })}
        </article>;
      })}
    </>}
  </section>;
}
