import { useState } from "react";
import { AgentApiError } from "./workbench-agent-contracts";
import { judgmentFieldErrors } from "./workbench-project-judgments-api";
import type { Conditions, ExperimentPlan, FalsifiableJudgmentCard, ProjectEvidenceItem, RouteFields, WriteJudgment } from "./workbench-research-contracts";
import "./workbench-project-judgments.css";

const fields: Record<keyof RouteFields, string> = { nearestWorkGap: "近邻后续工作缝隙", sourceEvidence: "原文页码证据", brokenAssumption: "打破的隐含前提", coreBarrier: "核心壁垒", criticalConditions: "仍待验证临界条件", withdrawalCriterion: "撤回假设条件" };
const experiments = { baseline: "基线", intervention: "干预", metric: "指标", decisionRule: "判定规则" } as const;
const conditionFields = ["hardware", "model", "precision", "parallelism", "workload", "memoryBudget", "baselineTuning", "metric"] as const;
type Props = {
  card: FalsifiableJudgmentCard; evidence: readonly ProjectEvidenceItem[]; history?: readonly FalsifiableJudgmentCard[];
  onSave: (input: WriteJudgment, expectedRevision: number) => Promise<unknown>;
  onDelete: (expectedRevision: number) => Promise<unknown>; readOnly?: boolean;
};
export function WorkbenchFalsifiableCard(props: Props) {
  return <CardEditor key={`${props.card.projectId}:${props.card.id}:${props.card.revision}`} {...props} />;
}
function CardEditor({ card, evidence, history = [], onSave, onDelete, readOnly = false }: Props) {
  const [claim, setClaim] = useState(card.claim);
  const [route, setRoute] = useState<RouteFields>(card.route);
  const [experiment, setExperiment] = useState<ExperimentPlan>(card.experiment ?? { baseline: "", intervention: "", metric: "", decisionRule: "", executionEvidenceIds: [] });
  const [conditions, setConditions] = useState<Conditions>(card.conditions);
  const [supporting, setSupporting] = useState(card.supportingEvidenceIds.filter(id => evidence.some(item => item.id === id && item.projectId === card.projectId)));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleted, setDeleted] = useState(false);
  const [status, setStatus] = useState(card.epistemicStatus);
  const disabled = readOnly || pending;
  function input(readiness: "draft" | "ready", lifecycle = card.lifecycle): WriteJudgment {
    return { mechanismKey: card.mechanismKey, claim, route, experiment, conditions, supportingEvidenceIds: supporting,
      counterEvidenceIds: card.counterEvidenceIds, epistemicStatus: status, lifecycle, readiness };
  }
  function validate(): Record<string, string> {
    const result: Record<string, string> = {};
    if (!claim.trim()) result.claim = "请填写判断内容";
    for (const field of Object.keys(fields) as (keyof RouteFields)[]) if (!route[field]?.trim()) result[`route.${field}`] = `请填写${fields[field]}`;
    for (const field of Object.keys(experiments) as (keyof typeof experiments)[]) if (!experiment[field].trim()) result[`experiment.${field}`] = `请填写${experiments[field]}`;
    if (!evidence.some(item => item.projectId === card.projectId && supporting.includes(item.id)
      && (item.locator.page || item.locator.section || (item.locator.locationId && item.locator.parseVersion)))) result.supportingEvidenceIds = "请选择至少一条含原文定位的可访问支持证据";
    return result;
  }
  async function perform(action: () => Promise<unknown>, success = "已保存") {
    setMessage(""); setPending(true);
    try { await action(); setMessage(success); setConfirmDelete(false); }
    catch (error) {
      setErrors(Object.fromEntries(judgmentFieldErrors(error).map(item => [item.field, item.message])));
      setMessage(error instanceof AgentApiError && error.status === 409 ? "版本冲突：已有新修订，请重新加载后再保存。" : "保存失败，请检查字段和来源权限后重试。");
    } finally { setPending(false); }
  }
  function save(readiness: "draft" | "ready", lifecycle = card.lifecycle) {
    const invalid = readiness === "ready" || status === "supported_in_scope" ? validate() : {};
    setErrors(invalid);
    if (!Object.keys(invalid).length) void perform(() => onSave(input(readiness, lifecycle), card.revision));
  }
  async function erase() {
    await onDelete(card.revision);
    setClaim(""); setRoute({}); setSupporting([]); setErrors({});
    setExperiment({ baseline: "", intervention: "", metric: "", decisionRule: "", executionEvidenceIds: [] });
    setConditions({ unknownFields: [] }); setDeleted(true);
  }
  if (deleted) return <section className="wb-judgments-panel" aria-label="判断卡删除收据"><p role="status">此判断卡及其修订记录已永久删除。</p></section>;
  const errorFor = (field: string) => errors[field] && <span id={`judgment-${card.id}-${field}-error`} role="alert">{errors[field]}</span>;
  const describedBy = (field: string) => errors[field] ? `judgment-${card.id}-${field}-error` : undefined;
  return <section className="wb-judgments-panel wb-falsifiable-card" aria-label="探新破局判断卡">
    <h2>探新破局 · 可证伪判断卡</h2>
    <p>修订 {card.revision} · {card.lifecycle === "retracted" ? "科学撤回" : "科学判断"} · {card.readiness === "ready" ? "已提交" : "草稿"}</p>
    {card.needsReview && <p role="alert">来源关联已变化，待复核：{card.dependencyIssues?.join("、")}</p>}
    <fieldset disabled={disabled}><legend>判断与六个标准字段</legend>
      <label>判断内容<textarea value={claim} onChange={e => setClaim(e.target.value)} aria-invalid={!!errors.claim} aria-describedby={describedBy("claim")} /></label>{errorFor("claim")}
      {(Object.keys(fields) as (keyof RouteFields)[]).map(field => <div key={field}><label>{fields[field]}<textarea value={route[field] ?? ""} onChange={e => setRoute({ ...route, [field]: e.target.value })} aria-invalid={!!errors[`route.${field}`]} aria-describedby={describedBy(`route.${field}`)} /></label>{errorFor(`route.${field}`)}</div>)}
      <label>科学状态<select value={status} onChange={e => setStatus(e.target.value as typeof status)}><option value="hypothesis">待验证假说</option><option value="supported_in_scope">条件内得到支持</option><option value="refuted">已被反证</option><option value="inconclusive">尚无定论</option></select></label>
    </fieldset>
    <fieldset disabled={disabled}><legend>实验设计</legend>{(Object.keys(experiments) as (keyof typeof experiments)[]).map(field => <div key={field}><label>{experiments[field]}<textarea value={experiment[field]} onChange={e => setExperiment({ ...experiment, [field]: e.target.value })} aria-invalid={!!errors[`experiment.${field}`]} aria-describedby={describedBy(`experiment.${field}`)} /></label>{errorFor(`experiment.${field}`)}</div>)}</fieldset>
    <fieldset disabled={disabled}><legend>实验条件（未填表示未知）</legend>{conditionFields.map(field => <label key={field}>{field}<input value={conditions[field] ?? ""} onChange={e => setConditions({ ...conditions, [field]: e.target.value.trim() ? e.target.value : null })} /></label>)}
      {!!conditions.unknownFields?.length && <p>未核查条件：{conditions.unknownFields.join("、")}</p>}
    </fieldset>
    <fieldset disabled={disabled}><legend>支持证据与原文定位</legend>{evidence.filter(item => item.projectId === card.projectId && !card.counterEvidenceIds.includes(item.id)).map(item => <label key={item.id}><input type="checkbox" checked={supporting.includes(item.id)} onChange={e => setSupporting(e.target.checked ? [...supporting, item.id] : supporting.filter(id => id !== item.id))} />{item.sourceKey} · 页 {item.locator.page ?? "未知"} {item.locator.section ?? item.locator.locationId}</label>)}{errorFor("supportingEvidenceIds")}</fieldset>
    {!!card.unlinkedEvidence?.length && <details><summary>已取消项目关联的来源（待复核）</summary>{card.unlinkedEvidence.map(item => <p key={item.id}>{item.sourceKey} · 版本 {item.pinnedRevision} · 页 {item.locator.page ?? "未知"} {item.locator.section ?? item.locator.locationId}</p>)}{card.unlinkedRelations?.map(item => <p key={item.evidenceId}>{item.evidenceId} · 原关系 {item.relation} {item.unknownReason}</p>)}</details>}
    <div className="wb-judgment-actions"><button disabled={disabled} onClick={() => save("draft")}>保存草稿</button><button disabled={disabled} onClick={() => save("ready")}>提交判断</button><button disabled={disabled || card.lifecycle === "retracted"} onClick={() => save(card.readiness ?? "draft", "retracted")}>科学撤回（保留历史）</button></div>
    <details><summary>科学修订历史</summary><p>科学反证和撤回保留记录及可访问来源。隐私删除会清除所有修订。</p>{history.filter(item => item.id === card.id && item.projectId === card.projectId).map(item => <article key={item.revision}><h3>修订 {item.revision} · {item.lifecycle} · {item.epistemicStatus}</h3><p>{item.claim}</p><dl>{(Object.keys(fields) as (keyof RouteFields)[]).map(field => <div key={field}><dt>{fields[field]}</dt><dd>{item.route[field]}</dd></div>)}</dl><p>支持证据：{item.supportingEvidenceIds.join("、") || "无"}</p></article>)}</details>
    <button disabled={disabled} onClick={() => setConfirmDelete(true)}>隐私彻底删除</button>
    {confirmDelete && <div role="dialog" aria-label="确认隐私删除"><p>这会永久删除所有修订、矩阵引用和关联记忆，无法恢复。</p><button disabled={pending} onClick={() => void perform(erase, "已永久删除")}>永久删除</button><button disabled={pending} onClick={() => setConfirmDelete(false)}>取消</button></div>}
    {message && <p role="status">{message}</p>}
  </section>;
}
