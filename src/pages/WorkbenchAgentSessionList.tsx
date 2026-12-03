import { useState } from "react";
import type { Job, MemberRole, Study } from "./workbench-api";
import type { AgentSession, ProjectKnowledgeSettings } from "./workbench-agent-contracts";
import type { AgentWorkspaceState } from "./workbench-agent-state";
import WorkbenchAgentProjectSettings from "./WorkbenchAgentProjectSettings";
import WorkbenchAgentUsage from "./WorkbenchAgentUsage";

export interface WorkbenchAgentSessionListProps {
  state: AgentWorkspaceState; memberRole?: MemberRole; disabled?: boolean; busy?: boolean;
  onSearch: (query: string) => void; onToggleProject: (id: string) => void; onSelectProject: (id: string) => void;
  onSelectSession: (session: AgentSession) => void; onNewSession: (projectId: string | null) => void;
  onCreateProject: (name: string) => Promise<void>; onRenameProject: (id: string, name: string) => Promise<void>; onDeleteProject: (id: string) => Promise<void>;
  onRenameSession: (id: string, name: string) => Promise<void>; onDeleteSession: (id: string) => Promise<void>;
  onSettingsChange: (patch: Partial<ProjectKnowledgeSettings>) => void; onRefreshUsage: () => void;
  onOpenReport: (id: string) => void; onOverview: () => void; onArchives: () => void; onMemory: () => void; onCloseDrawer: () => void;
}
function RenameTitle({ title, label, disabled, onRename }: { title: string; label: string; disabled?: boolean; onRename: (name: string) => Promise<void> }) {
  const [editing, setEditing] = useState(false), [name, setName] = useState(title);
  return editing ? <form onSubmit={event => { event.preventDefault(); if (name.trim() && !disabled) void onRename(name.trim()).then(() => setEditing(false)); }}>
    <label>{label}<input autoFocus value={name} maxLength={120} disabled={disabled} onChange={event => setName(event.target.value)} /></label>
    <button disabled={disabled || !name.trim()}>保存名称</button><button type="button" onClick={() => setEditing(false)}>取消改名</button>
  </form> : <button type="button" aria-label={`${label}：${title}`} disabled={disabled} onClick={() => { setName(title); setEditing(true); }}>改名</button>;
}
export default function WorkbenchAgentSessionList(props: WorkbenchAgentSessionListProps) {
  const { state } = props, readonly = props.memberRole === "viewer", writeDisabled = readonly || props.disabled || props.busy;
  const [creating, setCreating] = useState(false), [name, setName] = useState("");
  const [removing, setRemoving] = useState<{ kind: "project" | "session"; id: string; title: string } | null>(null);
  const query = state.searchQuery.trim().toLocaleLowerCase();
  const matchesSession = (session: AgentSession) => !query || session.title.toLocaleLowerCase().includes(query);
  function sessions(items: AgentSession[], showAll = false) {
    return <ul className="wb-agent-session-list">{items.filter(item => showAll || matchesSession(item)).map(item => <li className="wb-agent-session" data-active={state.activeSessionId === item.sessionId} key={item.sessionId}>
      <button className="wb-agent-session-link" aria-current={state.activeSessionId === item.sessionId ? "page" : undefined} onClick={() => props.onSelectSession(item)}><span>{item.title || "新对话"}</span></button>
      <div className="wb-agent-actions"><RenameTitle title={item.title} label="重命名对话" disabled={writeDisabled} onRename={name => props.onRenameSession(item.sessionId, name)} />
        <button disabled={writeDisabled} aria-label={`删除对话：${item.title}`} onClick={() => setRemoving({ kind: "session", id: item.sessionId, title: item.title })}>删除</button></div>
    </li>)}</ul>;
  }
  function projectRow(project: Study) {
    const items = state.sessions.filter(item => item.studyId === project.id), projectMatches = !query || project.name.toLocaleLowerCase().includes(query);
    if (!projectMatches && !items.some(matchesSession)) return null;
    const expanded = !state.collapsedProjectIds.has(project.id);
    return <li className="wb-agent-project" data-expanded={expanded} key={project.id}>
      <div className="wb-agent-project-heading"><button className="wb-agent-project-toggle" aria-expanded={expanded} aria-label={`${expanded ? "折叠" : "展开"}项目：${project.name}`} onClick={() => props.onToggleProject(project.id)}>{expanded ? "▾" : "▸"}</button>
        <button aria-current={state.activeProjectId === project.id ? "page" : undefined} onClick={() => props.onSelectProject(project.id)}>{project.name}</button></div>
      <div hidden={!expanded}>{sessions(items, projectMatches)}
        <button disabled={writeDisabled} onClick={() => props.onNewSession(project.id)}>在项目中新建对话</button>
        <div className="wb-agent-actions"><RenameTitle title={project.name} label="重命名项目" disabled={writeDisabled} onRename={name => props.onRenameProject(project.id, name)} />
          <button aria-label={`删除项目：${project.name}`} disabled={writeDisabled} onClick={() => setRemoving({ kind: "project", id: project.id, title: project.name })}>删除项目</button></div>
      </div>
    </li>;
  }
  const reports: Job[] = state.reader.projectJobs.filter(job => job.status === "complete" && job.deleteState !== "complete");
  return <>
    <header className="wb-agent-sidebar-heading"><div><h2 className="wb-agent-title">研究工作台</h2>{readonly && <span className="wb-agent-viewer-badge">只读访客</span>}</div>
      <button className="wb-agent-drawer-toggle" aria-label="关闭项目栏" onClick={props.onCloseDrawer}>关闭</button></header>
    <div className="wb-agent-sidebar-scroll"><div className="wb-agent-actions"><button disabled={writeDisabled} onClick={() => props.onNewSession(null)}>新建对话</button><button disabled={writeDisabled} onClick={() => setCreating(true)}>新建项目</button></div>
      {creating && <form onSubmit={event => { event.preventDefault(); if (name.trim() && !writeDisabled) void props.onCreateProject(name.trim()).then(() => { setCreating(false); setName(""); }); }}>
        <label>项目名称<input autoFocus value={name} maxLength={120} disabled={writeDisabled} onChange={event => setName(event.target.value)} /></label><button disabled={writeDisabled || !name.trim()}>创建项目</button><button type="button" onClick={() => setCreating(false)}>取消创建</button>
      </form>}
      <label>搜索项目与对话<input type="search" value={state.searchQuery} onChange={event => props.onSearch(event.target.value)} /></label>
      {(state.projectsLoading || state.sessionsLoading) && <p role="status">正在读取项目与对话…</p>}
      {state.projectsError && <p role="alert">{state.projectsError}</p>}{state.sessionsError && <p role="alert">{state.sessionsError}</p>}
      <ul className="wb-agent-project-tree" aria-label="项目与对话">{state.projects.map(projectRow)}</ul>
      <section className="wb-agent-standalone"><h3 className="wb-agent-standalone-heading">独立会话</h3>{sessions(state.sessions.filter(item => item.studyId === null))}</section>
      {state.activeProjectId && <WorkbenchAgentProjectSettings settings={state.projectSettingsById[state.activeProjectId]} memberRole={props.memberRole}
        loading={state.settingsLoading} saving={state.settingsSaving} error={state.settingsError} disabled={props.disabled || !state.projectSettingsById[state.activeProjectId]} onChange={props.onSettingsChange} />}
      <section aria-label="历史报告"><h3>历史报告</h3><ul>{reports.map(job => <li key={job.id}><button onClick={() => props.onOpenReport(job.id)}>报告 #{job.number} · {job.query}</button></li>)}</ul>
        <button onClick={props.onOverview}>报告总览</button><button onClick={props.onArchives}>已归档报告</button></section>
      {removing && <div role="alertdialog" aria-modal="true" aria-label="确认删除" onKeyDown={event => { if (event.key === "Escape") setRemoving(null); }}>
        <p>删除{removing.kind === "session" ? "对话" : "项目"}「{removing.title}」？</p>
        <p>{removing.kind === "session" ? "将删除此 Agent 对话历史；Track 1 研究任务和报告会保留。" : "将删除此研究项目及其关联记录。此操作不可撤销，请先确认需要保留的报告。"}</p>
        <button autoFocus onClick={() => setRemoving(null)}>取消删除</button><button disabled={writeDisabled} onClick={() => {
          const operation = removing.kind === "session" ? props.onDeleteSession : props.onDeleteProject;
          void operation(removing.id).then(() => setRemoving(null));
        }}>确认删除</button>
      </div>}
    </div>
    <footer className="wb-agent-sidebar-footer"><button onClick={props.onMemory}>个人知识库与记忆</button>
      <WorkbenchAgentUsage usage={state.usage} error={state.usageError} onRefresh={props.onRefreshUsage} /></footer>
  </>;
}
