import { useRef, useState } from "react";
import type { Study } from "./workbench-api";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";

export default function WorkbenchSessionProjectDialog({ title, projects, currentProjectId, onMove, onClose }: {
  title: string; projects: readonly Study[]; currentProjectId: string | null;
  onMove: (projectId: string | null, newProjectName?: string) => Promise<void>; onClose: () => void;
}) {
  const [target, setTarget] = useState(projects.find(project => project.id !== currentProjectId)?.id ?? "new");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const submitting = useRef(false);
  const close = () => { if (!submitting.current) onClose(); };
  return <WorkbenchAgentDialog title="移入项目" onClose={close}>
    <p>将「{title || "当前对话"}」移入项目，保留同一对话的消息和引用。之后的回答使用目标项目的资料设置。</p>
    <form className="wb-session-project-form" onSubmit={event => {
      event.preventDefault(); if (submitting.current || (target === "new" && !name.trim())) return;
      submitting.current = true; setBusy(true); setError("");
      void onMove(target === "new" || target === "" ? null : target, target === "new" ? name.trim() : undefined)
        .then(onClose).catch(cause => setError(cause instanceof Error ? cause.message : "移动失败，请重试。"))
        .finally(() => { submitting.current = false; setBusy(false); });
    }}>
      <label>目标项目<select aria-label="目标项目" value={target} disabled={busy} onChange={event => setTarget(event.target.value)}>
        {projects.filter(project => project.id !== currentProjectId).map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        {currentProjectId !== null && <option value="">未归入项目</option>}
        <option value="new">创建新项目…</option>
      </select></label>
      {target === "new" && <label>新项目名称<input value={name} maxLength={120} disabled={busy} required onChange={event => setName(event.target.value)} /></label>}
      {error && <p role="alert">{error}</p>}
      <div className="wb-agent-dialog-actions"><button type="button" disabled={busy} onClick={close}>取消移动</button>
        <button className="wb-agent-primary" disabled={busy || (target === "new" && !name.trim())}>{busy ? "正在移动…" : "确认移入"}</button></div>
    </form>
  </WorkbenchAgentDialog>;
}
