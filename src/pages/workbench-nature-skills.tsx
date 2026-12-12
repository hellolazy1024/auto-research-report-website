import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AgentApiError, isAgentAbortError, type AgentClientAuthProvider, type StructuredReferenceChip } from "./workbench-agent-contracts";
import { NATURE_SKILLS, type NatureSkillKey } from "./workbench-agent-skills";
import { WorkbenchMaterialManifestApi } from "./workbench-material-manifest-api";
import { WorkbenchMaterialManifestCard } from "./WorkbenchMaterialManifestCard";
import { WorkbenchProjectEvidenceApi, type AddProjectEvidence } from "./workbench-project-evidence-api";
import { WorkbenchProjectJudgmentsApi } from "./workbench-project-judgments-api";
import { createProjectEpochGuard, skillRunErrorMessage, WorkbenchSkillRunsApi, type SkillRunInvalidation } from "./workbench-skill-runs-api";
import type { ResearchArtifactsData, ResearchArtifactsTab, WorkbenchResearchArtifactsPanelProps } from "./WorkbenchResearchArtifactsPanel";
import type { ManifestSelectionInput, MaterialManifestView, ProjectEvidenceItem, WriteJudgment } from "./workbench-research-contracts";

// A new evidence kind must declare its allowed use before it can enter a manifest.
const materialUses = {
  local_file: "private_context", report_excerpt: "private_context",
  daily: "public_lookup", topic: "public_lookup", arxiv: "public_lookup",
} satisfies Record<ProjectEvidenceItem["kind"], ManifestSelectionInput["expectedUse"]>;

type Options = {
  auth: AgentClientAuthProvider; projectId: string | null; sessionId: string | null; authzEpoch: string;
  available: boolean; canWrite: boolean;
  ensureSession: (signal: AbortSignal) => Promise<string>;
  request: <T,>(work: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal) => Promise<T>;
  onInvalidated: (notice: SkillRunInvalidation) => void;
  onStarted: () => void;
};
type Pending = { view: MaterialManifestView; skill: NatureSkillKey; query: string; references: StructuredReferenceChip[]; excludedFileIds: string[]; requestKey: string };
const aborted = () => new DOMException("Aborted", "AbortError");

/** All private bodies stay in React memory and are stamped with their requesting scope. */
export function useWorkbenchNatureSkills(options: Options) {
  const latest = useRef(options); latest.current = options;
  const { projectId, sessionId, authzEpoch, auth, available } = options;
  const [revocationEpoch, setRevocationEpoch] = useState(0);
  const [data, setData] = useState<ResearchArtifactsData>();
  const [pending, setPending] = useState<Pending>();
  const [loading, setLoading] = useState(false), [preparing, setPreparing] = useState(false);
  const [error, setError] = useState(""), [activeTab, setTab] = useState<ResearchArtifactsTab>("报告");
  const [loadError, setLoadError] = useState("");
  const [evidenceCounts, setCounts] = useState<Record<string, number>>({});
  const [guard] = useState(createProjectEpochGuard);
  const blocked = useRef(new Set<string>()), knownRuns = useRef<Record<string, Record<string, string[]>>>({});
  const busy = useRef(false), loadVersion = useRef(0);
  const loadingScope = useRef<string | null>(null);
  const scope = JSON.stringify([projectId, authzEpoch, revocationEpoch]);
  const currentScope = useRef(scope); currentScope.current = scope;
  const clients = useMemo(() => ({ evidence: new WorkbenchProjectEvidenceApi(auth), judgments: new WorkbenchProjectJudgmentsApi(auth),
    manifests: new WorkbenchMaterialManifestApi(auth), runs: new WorkbenchSkillRunsApi(auth) }), [auth]);

  const reset = useCallback((all = false) => {
    guard.advance(); loadVersion.current++; busy.current = false; loadingScope.current = null;
    for (const client of Object.values(clients)) client.clear();
    setData(undefined); setPending(undefined); setLoading(false); setPreparing(false); setError(""); setLoadError(""); setTab("报告");
    setRevocationEpoch(value => value + 1);
    if (all) { knownRuns.current = {}; blocked.current.clear(); setCounts({}); }
  }, [clients, guard]);
  const invalidate = useCallback((notice: SkillRunInvalidation) => {
    const id = latest.current.projectId;
    if (id) { blocked.current.add(id); delete knownRuns.current[id]; }
    reset(); setCounts({});
    latest.current.onInvalidated(notice);
  }, [reset]);
  const scopedRequest = useCallback(async <T,>(work: (signal: AbortSignal) => Promise<T>): Promise<T> => {
    const capturedScope = currentScope.current, token = guard.capture();
    const check = () => { if (!token.isCurrent() || capturedScope !== currentScope.current || !latest.current.available) throw aborted(); };
    check(); const result = await latest.current.request(async signal => { const value = await work(signal); check(); return value; }, token.signal);
    check(); return result;
  }, [guard]);

  const reload = useCallback(async () => {
    const id = latest.current.projectId;
    if (!id || !latest.current.available || blocked.current.has(id)) return;
    const version = ++loadVersion.current, capturedScope = currentScope.current;
    loadingScope.current = capturedScope;
    setLoading(true); setLoadError("");
    try {
      const result = await scopedRequest(async signal => {
        // Page every collection: never mistake a first-page count for the project total.
        const evidence: ProjectEvidenceItem[] = [], judgments: ResearchArtifactsData["judgments"][number][] = [];
        await Promise.all([
          (async () => { let cursor: string | undefined; const seen = new Set<string>(); do {
            const page = await clients.evidence.list(id, { limit: 100, cursor }, signal);
            evidence.push(...page.items); cursor = page.nextCursor ?? undefined;
            if (cursor && seen.has(cursor)) throw new Error("Repeated evidence cursor");
            if (cursor) seen.add(cursor);
          } while (cursor); })(),
          (async () => { let cursor: string | undefined; const seen = new Set<string>(); do {
            const page = await clients.judgments.list(id, { limit: 100, cursor, includeHistory: true }, signal);
            judgments.push(...page.items); cursor = page.nextCursor ?? undefined;
            if (cursor && seen.has(cursor)) throw new Error("Repeated judgment cursor");
            if (cursor) seen.add(cursor);
          } while (cursor); })(),
        ]);
        const matrix = await clients.judgments.matrix(id, { includeHistory: true }, signal);
        return { projectId: id, authzEpoch: latest.current.authzEpoch, revocationEpoch: JSON.parse(capturedScope)[2] as number,
          evidence, judgments, matrix: matrix.items, runIds: [] } satisfies ResearchArtifactsData;
      });
      if (version !== loadVersion.current || capturedScope !== currentScope.current) return;
      setData(result); setCounts(previous => ({ ...previous, [id]: result.evidence.length }));
    } catch (failure) {
      if (version !== loadVersion.current || capturedScope !== currentScope.current || isAgentAbortError(failure)) return;
      if (failure instanceof AgentApiError && [404, 410].includes(failure.status)) invalidate({ reason: "not_found" });
      else setLoadError("科研资料读取未完成，请重新读取；报告与对话仍可使用。");
    } finally { if (version === loadVersion.current && capturedScope === currentScope.current) { loadingScope.current = null; setLoading(false); } }
  }, [clients, scopedRequest, invalidate]);
  useLayoutEffect(() => {
    guard.advance();
    return () => { guard.advance(); for (const client of Object.values(clients)) client.clear(); };
  }, [scope, available, clients, guard]);
  // Opening a report or changing project does not imply access to research collections.
  useEffect(() => { setPending(undefined); setTab("报告"); setError(""); busy.current = false; setPreparing(false); loadingScope.current = null; }, [scope, available]);

  const matches = data?.projectId === projectId && data.authzEpoch === authzEpoch && data.revocationEpoch === revocationEpoch;
  const runIds = projectId && sessionId ? knownRuns.current[projectId]?.[sessionId] ?? [] : [];
  const visible: ResearchArtifactsData = { projectId: projectId ?? "", authzEpoch, revocationEpoch,
    evidence: matches ? data.evidence : [], judgments: matches ? data.judgments : [], matrix: matches ? data.matrix : [], runIds };

  async function prepare(skill: NatureSkillKey, query: string, references: StructuredReferenceChip[], excludedFileIds: string[] = []) {
    if (busy.current || !latest.current.canWrite || !available) return;
    if (!projectId) { setError("请先选择或新建项目，再使用科研技能。"); return; }
    if (!query) { setError("请填写本次科研问题后发送。"); return; }
    if (blocked.current.has(projectId)) { setError("材料或权限已变化，请重新读取项目资料后再确认。"); return; }
    busy.current = true; setPreparing(true); setError(""); setPending(undefined);
    const capturedScope = scope;
    try {
      const result = await scopedRequest(async signal => {
        const id = await latest.current.ensureSession(signal);
        // Refresh selections from the server, rather than confirming an old basket.
        const evidence: ProjectEvidenceItem[] = []; let cursor: string | undefined;
        const cursors = new Set<string>();
        do {
          const page = await clients.evidence.list(projectId, { limit: 100, cursor }, signal); evidence.push(...page.items);
          cursor = page.nextCursor ?? undefined;
          if (cursor && cursors.has(cursor)) throw new Error("Repeated evidence cursor");
          if (cursor) cursors.add(cursor);
        } while (cursor);
        if (references.some(ref => ref.fileId && !ref.parseVersion && !excludedFileIds.includes(ref.fileId))) throw new AgentApiError("文献尚无可确认的解析版本。", "invalid_request", 422);
        for (const ref of references.filter(item => item.fileId && item.parseVersion && !excludedFileIds.includes(item.fileId))) {
          if (!evidence.some(item => item.sourceKey === `local_file:${ref.fileId}` && item.pinnedRevision === ref.parseVersion)) {
            evidence.push(await clients.evidence.add(projectId, { sourceKey: `local_file:${ref.fileId}`, pinnedRevision: ref.parseVersion!,
              locator: { page: null, section: null, locationId: null, parseVersion: ref.parseVersion! } }, signal));
          }
        }
        return clients.manifests.create(id, { projectId, query, days: 30, mode: "local_skill", selections: evidence.filter(item => !excludedFileIds.some(fileId => item.sourceKey === `local_file:${fileId}`)).map(item => ({
          evidenceId: item.id, pinnedRevision: item.pinnedRevision, expectedUse: materialUses[item.kind],
        })) }, signal);
      });
      if (scope !== currentScope.current) return;
      setPending({ view: result, skill, query, references, excludedFileIds, requestKey: crypto.randomUUID() });
      void reload();
    } catch (failure) {
      if (capturedScope === currentScope.current && !isAgentAbortError(failure)) setError(skillRunErrorMessage(failure));
    } finally { if (capturedScope === currentScope.current) { busy.current = false; setPreparing(false); } }
  }

  async function mutate(work: (signal: AbortSignal) => Promise<unknown>) {
    if (!latest.current.canWrite || blocked.current.has(projectId ?? "")) throw aborted();
    await scopedRequest(work); setPending(undefined); await reload();
  }
  function forgetProject(id: string) {
    delete knownRuns.current[id]; blocked.current.delete(id); setCounts(previous => { const next = { ...previous }; delete next[id]; return next; });
  }
  const panelProps: Omit<WorkbenchResearchArtifactsPanelProps, "renderReportPanel"> = {
    projectId: projectId ?? "", authzEpoch, revocationEpoch, data: visible, skillRunsApi: clients.runs,
    canWrite: options.canWrite && available && !blocked.current.has(projectId ?? ""), activeTab, onTabChange: tab => {
      setTab(tab);
      if ((tab === "证据篮子" || tab === "机制矩阵与探新卡") && !matches && loadingScope.current !== scope) void reload();
    },
    onInvalidated: invalidate,
    evidenceActions: { loading, error: loadError, onRetry: () => { if (projectId) blocked.current.delete(projectId); void reload(); },
      onRemove: item => mutate(signal => clients.evidence.remove(item.projectId, item.id, item.revision, signal)) },
    judgmentActions: {
      onSave: (card, input, revision) => mutate(signal => clients.judgments.revise(card.projectId, card.id, revision, input, signal)),
      onDelete: (card, revision) => mutate(async signal => {
        await clients.judgments.remove(card.projectId, card.id, revision, signal);
        invalidate({ reason: "source_revoked" });
      }),
    },
    renderEvidenceTools: () => projectId && <ResearchEvidenceForm disabled={!options.canWrite || loading || !available || blocked.current.has(projectId)}
      onAdd={input => mutate(signal => clients.evidence.add(projectId, input, signal))} />,
    renderJudgmentTools: () => projectId && <button type="button" disabled={!options.canWrite || loading || !available || blocked.current.has(projectId)}
      onClick={() => { void mutate(signal => clients.judgments.create(projectId, { mechanismKey: "待定义机制", claim: "", conditions: {}, route: {}, experiment: null,
        epistemicStatus: "hypothesis", lifecycle: "active", readiness: "draft", supportingEvidenceIds: [], counterEvidenceIds: [] } satisfies WriteJudgment, signal)).catch(failure => {
        if (!isAgentAbortError(failure)) setError("探新卡创建未完成，请重新读取后重试。");
      }); }}>新建探新卡草稿</button>,
    status: <>{!projectId && activeTab !== "报告" && <p>请选择项目以管理证据和科研产物。</p>}{loadError && activeTab === "机制矩阵与探新卡" && <p role="alert">{loadError}</p>}
      {blocked.current.has(projectId ?? "") && <div><p role="status">来源或访问已撤销，已清除项目正文、运行态和草稿。请重新读取项目资料。</p>
        <button type="button" disabled={!available || loading} onClick={() => { if (projectId) blocked.current.delete(projectId); void reload(); }}>重新读取项目资料</button></div>}</>,
  };
  const manifestCard = pending && pending.view.projectId === projectId && <div className="wb-nature-confirmation">
    <p><strong>@{NATURE_SKILLS[pending.skill].label}</strong> · {NATURE_SKILLS[pending.skill].description}</p>
    <p>本次选用当前项目证据篮子及显式引用的本地文献；费用按所选技能的各阶段实际用量结算，恢复只执行未完成阶段。未发送的私有材料以回执为准。</p>
    <WorkbenchMaterialManifestCard view={pending.view} disabled={!options.canWrite || !available}
      feeSummary="确认后才启动分阶段科研运行；可能产生模型费用，计入当前账号配额，实际消费以逐材料回执为准。"
      onRebuild={() => prepare(pending.skill, pending.query, pending.references, pending.excludedFileIds)} onConfirm={async manifest => {
        if (busy.current || !latest.current.canWrite) return;
        const token = guard.capture(), capturedScope = currentScope.current;
        busy.current = true; setPreparing(true); setError("");
        try {
          const run = await clients.runs.createSkillRun(manifest.sessionId, { skillKey: pending.skill, workflowVersion: "v1", manifestId: manifest.id,
            requestKey: pending.requestKey }, { projectId: manifest.projectId, epoch: token, onInvalidated: invalidate });
          if (!token.isCurrent() || capturedScope !== currentScope.current) throw aborted();
          const project = knownRuns.current[projectId!] ??= {};
          project[run.sessionId] = [...new Set([...(project[run.sessionId] ?? []), run.id])];
          setPending(undefined); setTab("Skill 产物与运行"); latest.current.onStarted();
        } finally { if (token.isCurrent() && capturedScope === currentScope.current) { busy.current = false; setPreparing(false); } }
      }} />
    <button type="button" disabled={preparing} onClick={() => { setPending(undefined); setError(""); }}>取消材料确认</button>
  </div>;
  const showReport = useCallback(() => setTab("报告"), []);
  return { prepare, reset, forgetProject, evidenceCounts, panelProps, manifestCard, preparing,
    notice: error, showReport };
}

function ResearchEvidenceForm({ disabled, onAdd }: { disabled: boolean; onAdd: (input: AddProjectEvidence) => Promise<void> }) {
  const [sourceKey, setSource] = useState(""), [revision, setRevision] = useState(""), [page, setPage] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  return <details className="wb-evidence-add"><summary>加入项目证据</summary><form onSubmit={event => {
    event.preventDefault(); if (busy || disabled) return; setBusy(true); setError("");
    void onAdd({ sourceKey: sourceKey.trim(), pinnedRevision: revision.trim(), locator: { page: page ? Number(page) : null,
      section: null, locationId: null, parseVersion: sourceKey.startsWith("local_file:") ? revision.trim() : null } })
      .then(() => { setSource(""); setRevision(""); setPage(""); }).catch(() => setError("加入未完成，请检查来源、版本及访问权限后重试。"))
      .finally(() => setBusy(false));
  }}><label>来源标识<input required value={sourceKey} placeholder="arxiv:… / daily:… / local_file:…" onChange={event => setSource(event.target.value)} /></label>
    <label>固定版本<input required value={revision} onChange={event => setRevision(event.target.value)} /></label>
    <label>原文页码（可选）<input type="number" min="1" step="1" value={page} onChange={event => setPage(event.target.value)} /></label>
    <button type="submit" disabled={disabled || busy}>加入证据</button>{error && <p role="alert">{error}</p>}</form></details>;
}
