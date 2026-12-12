import { useEffect, useRef, useState } from "react";
import type { WorkbenchApi } from "./workbench-api";
type Draft = { job: string; version: number; status: "not_created" | "draft" | "approved"; guidance: string; hypothesis: string; taskId: string; baselineVersion: string };

export default function ContentFeedbackImprovement({ api, job }: {api: WorkbenchApi; job: string}) {
  const [open,setOpen] = useState(false), [draft,setDraft] = useState<Draft>(), [error,setError] = useState("");
  const [busy,setBusy] = useState(false), [dirty,setDirty] = useState(false);
  const request = useRef<AbortController | null>(null);
  const path = "review/ai-jobs/" + job + "/improvement";
  useEffect(() => {
    const controller = new AbortController(); request.current = controller;
    setDraft(undefined); setError(""); setDirty(false); setBusy(false);
    if (open) api.feedback<Draft>(path,"GET",undefined,undefined,undefined,controller.signal)
      .then(value => {if (!controller.signal.aborted) setDraft(value);})
      .catch(e => {if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "草案读取失败。");});
    return () => controller.abort();
  },[api,job,open]);
  async function act(action: "save" | "approve" | "export") {
    if (!draft || busy || !request.current) return;
    const controller = request.current;
    setBusy(true); setError("");
    try {
      if (action === "export") {
        const packet = await api.feedback(path+"/export","GET",undefined,undefined,undefined,controller.signal);
        if (controller.signal.aborted) return;
        const url = URL.createObjectURL(new Blob([JSON.stringify(packet,null,2)],{type:"application/json"}));
        const link = document.createElement("a"); link.href=url; link.download="feedback-guidance-"+job+".json"; link.click();
        setTimeout(() => URL.revokeObjectURL(url),1000);
      } else {
        const body = action === "approve" ? {expectedVersion:draft.version} : {
          expectedVersion:draft.version, guidance:draft.guidance, hypothesis:draft.hypothesis,
          taskId:draft.taskId, baselineVersion:draft.baselineVersion,
        };
        const value = await api.feedback<Draft>(path+(action === "approve" ? "/approve" : ""),action === "approve" ? "POST" : "PUT",body,undefined,undefined,controller.signal);
        if (!controller.signal.aborted) {setDraft(value);setDirty(false);}
      }
    } catch(e) {
      if (!controller.signal.aborted) {setError(e instanceof Error ? e.message : "操作失败，请重新打开草案核对。"); setDirty(true);}
    } finally {if (!controller.signal.aborted) setBusy(false);}
  }
  return <section className="feedback-card">
    <button type="button" aria-expanded={open} onClick={()=>setOpen(!open)}>{open ? "收起改进草案" : "编辑生成策略草案"}</button>
    {open && <>
      <p>审核人可将建议整理为指定生成任务的指导。保存后需单独批准；批准和导出不会运行生成器或发布网站。</p>
      {error && <p role="alert">{error}</p>}
      {!draft && !error && <p role="status">正在读取草案…</p>}
      {draft && <form className="feedback-form" onSubmit={e=>{e.preventDefault();void act("save");}}>
        <p>状态：{dirty ? "有未保存修改" : draft.status === "approved" ? "已批准，未发布" : draft.status === "draft" ? "待批准" : "尚未保存"}</p>
        <fieldset disabled={busy}>
          <label>改进目标<textarea required maxLength={4000} value={draft.hypothesis} onChange={e=>{setDraft({...draft,hypothesis:e.target.value});setDirty(true);}} /></label>
          <label>审核后的生成指导<textarea required maxLength={4000} rows={6} value={draft.guidance} onChange={e=>{setDraft({...draft,guidance:e.target.value});setDirty(true);}} /></label>
          <label>生成任务 ID<input required maxLength={200} pattern="[A-Za-z0-9][A-Za-z0-9._:\-]*" value={draft.taskId} onChange={e=>{setDraft({...draft,taskId:e.target.value});setDirty(true);}} /></label>
          <p className="wb-agent-meta">摘要生成和重新选材共用指导。批准这两个阶段时填写 <code>daily-summary:bound-pair</code>。</p>
          <label>生成库基线 commit<input required pattern="[a-f0-9]{40}" maxLength={40} value={draft.baselineVersion} onChange={e=>{setDraft({...draft,baselineVersion:e.target.value});setDirty(true);}} /></label>
          <button type="submit">保存待批准草案</button>
          <button type="button" disabled={dirty || draft.status!=="draft"} onClick={()=>void act("approve")}>批准此版草案</button>
          <button type="button" disabled={dirty || draft.status!=="approved"} onClick={()=>void act("export")}>导出已批准策略</button>
        </fieldset>
        <p>再次修改会恢复为待批准。原反馈或原文失效后不可继续导出；生成端使用前仍需重新核对材料与实际版本。</p>
      </form>}
    </>}
  </section>;
}
