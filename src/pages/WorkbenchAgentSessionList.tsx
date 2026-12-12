import { useRef, useState, type DragEvent } from "react";
import { BookOpen, ChevronDown, ChevronRight, Folder, Library, MessageSquare, PanelLeftClose, PanelLeftOpen, Pencil, Plus, Search, Trash2 } from "lucide-react";
import type { MemberRole, Study } from "./workbench-api";
import type { AgentSession } from "./workbench-agent-contracts";
import type { AgentWorkspaceState } from "./workbench-agent-state";
import WorkbenchAccount from "../shell/WorkbenchAccount";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";
import WorkbenchAgentMenu from "./WorkbenchAgentMenu";

export interface WorkbenchAgentSessionListProps {
  state: AgentWorkspaceState; memberRole?: MemberRole; disabled?: boolean; busy?: boolean; collapsed?: boolean;
  evidenceCounts?: Readonly<Record<string, number>>;
  onSearch: (query: string) => void; onToggleProject: (id: string) => void; onSelectProject: (id: string) => void;
  onSelectSession: (session: AgentSession) => void; onNewSession: (projectId: string | null) => void;
  onCreateProject: (name: string) => Promise<void>; onRenameProject: (id: string, name: string) => Promise<void>; onDeleteProject: (id: string) => Promise<void>;
  onRenameSession: (id: string, name: string) => Promise<void>; onDeleteSession: (id: string) => Promise<void>;
  onMoveSession?: (session: AgentSession) => void;
  onDropSession: (session: AgentSession, projectId: string | null) => void;
  onProjectSettings: (id: string) => void; onToggleSidebar: () => void;
  onMemory: () => void; onCloseDrawer: () => void;
}
export default function WorkbenchAgentSessionList(props: WorkbenchAgentSessionListProps) {
  const { state } = props, readonly = props.memberRole === "viewer", writeDisabled = readonly || props.disabled || props.busy;
  const [editing, setEditing] = useState<{ kind: "project" | "session" | "create"; id: string } | null>(null), [name, setName] = useState("");
  const [removing, setRemoving] = useState<{ kind: "project" | "session"; id: string; title: string } | null>(null);
  const dragging = useRef<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const dragType = "application/x-workbench-session";
  function canDrop(projectId: string | null) {
    const item = state.sessions.find(item => item.sessionId === dragging.current);
    return !writeDisabled && !!item && !item.archivedAt && item.studyId !== projectId;
  }
  function over(event: DragEvent, projectId: string | null) {
    if (!canDrop(projectId)) return;
    event.preventDefault(); event.dataTransfer.dropEffect = "move"; setDropTarget(projectId ?? "standalone");
  }
  function drop(event: DragEvent, projectId: string | null) {
    event.preventDefault(); event.stopPropagation();
    const item = state.sessions.find(session => session.sessionId === dragging.current);
    if (item && event.dataTransfer.getData(dragType) === item.sessionId && canDrop(projectId)) props.onDropSession(item, projectId);
    dragging.current = null; setDropTarget(null);
  }
  const query = state.searchQuery.trim().toLocaleLowerCase();
  const matchesSession = (session: AgentSession) => !query || session.title.toLocaleLowerCase().includes(query);
  function edit(kind: "project" | "session" | "create", id: string, title: string) { setName(kind === "create" ? "" : title); setEditing({ kind, id }); }
  function sessions(items: AgentSession[], showAll = false) {
    return <ul className="wb-agent-session-list">{items.filter(item => showAll || matchesSession(item)).map(item => <li className="wb-agent-session" data-active={state.activeSessionId === item.sessionId} key={item.sessionId} draggable={!writeDisabled && !item.archivedAt}
      onDragStart={event => { if (writeDisabled || item.archivedAt) { event.preventDefault(); return; } dragging.current = item.sessionId; event.dataTransfer.setData(dragType, item.sessionId); event.dataTransfer.effectAllowed = "move"; }}
      onDragEnd={() => { dragging.current = null; setDropTarget(null); }}>
      <button className="wb-agent-session-link" aria-current={state.activeSessionId === item.sessionId ? "page" : undefined} title={item.title} onClick={() => props.onSelectSession(item)}><MessageSquare size={15} aria-hidden="true" /><span>{item.title || "新对话"}</span></button>
      <WorkbenchAgentMenu label={`对话操作：${item.title}`}>
        <button role="menuitem" disabled={writeDisabled} aria-label={`重命名对话：${item.title}`} onClick={() => edit("session", item.sessionId, item.title)}><Pencil size={15} aria-hidden="true" />改名</button>
        {props.onMoveSession && <button role="menuitem" disabled={writeDisabled || !!item.archivedAt} aria-label={`移入项目：${item.title}`} onClick={() => props.onMoveSession?.(item)}><Folder size={15} aria-hidden="true" />移入项目…</button>}
        <button role="menuitem" className="wb-agent-danger" disabled={writeDisabled} aria-label={`删除对话：${item.title}`} onClick={() => setRemoving({ kind: "session", id: item.sessionId, title: item.title })}><Trash2 size={15} aria-hidden="true" />删除对话</button>
      </WorkbenchAgentMenu>
    </li>)}</ul>;
  }
  function projectRow(project: Study) {
    const items = state.sessions.filter(item => item.studyId === project.id), projectMatches = !query || project.name.toLocaleLowerCase().includes(query);
    if (!projectMatches && !items.some(matchesSession)) return null;
    const expanded = !!query || !state.collapsedProjectIds.has(project.id);
    return <li className="wb-agent-project" data-expanded={expanded} key={project.id}>
      <div className="wb-agent-project-heading" data-active={state.activeProjectId === project.id} data-drop-target={dropTarget === project.id}
        onDragOver={event => over(event, project.id)} onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setDropTarget(null); }} onDrop={event => drop(event, project.id)}>
        <button className="wb-agent-project-toggle" aria-expanded={expanded} aria-label={`${expanded ? "折叠" : "展开"}项目：${project.name}`} title={expanded ? "折叠项目" : "展开项目"} onClick={() => props.onToggleProject(project.id)}><ChevronRight size={14} className="wb-agent-chevron" aria-hidden="true" /></button>
        <button className="wb-agent-project-link" title={project.name} aria-current={state.activeProjectId === project.id ? "page" : undefined} onClick={() => props.onSelectProject(project.id)}><Folder size={16} aria-hidden="true" /><span>{project.name}</span></button>
        <small className="wb-project-evidence-count" aria-label={`${project.name} 证据条数`}>{props.evidenceCounts?.[project.id] ?? project.evidenceCount ?? "—"}</small>
        <WorkbenchAgentMenu label={`项目操作：${project.name}`}>
          <button role="menuitem" disabled={writeDisabled} onClick={() => props.onNewSession(project.id)}><Plus size={15} aria-hidden="true" />在此项目新建对话</button>
          <button role="menuitem" onClick={() => props.onProjectSettings(project.id)}><BookOpen size={15} aria-hidden="true" />可用资料…</button>
          <button role="menuitem" disabled={writeDisabled} aria-label={`重命名项目：${project.name}`} onClick={() => edit("project", project.id, project.name)}><Pencil size={15} aria-hidden="true" />改名</button>
          <button role="menuitem" className="wb-agent-danger" disabled={writeDisabled} onClick={() => setRemoving({ kind: "project", id: project.id, title: project.name })}><Trash2 size={15} aria-hidden="true" />删除项目</button>
        </WorkbenchAgentMenu>
      </div>
      <div hidden={!expanded}>{sessions(items, projectMatches)}</div>
    </li>;
  }
  const editLabel = editing?.kind === "create" ? "项目名称" : editing?.kind === "project" ? "重命名项目" : "重命名对话";
  return <>
    <div className="wb-agent-sidebar-rail" hidden={!props.collapsed}>
      <button className="wb-agent-icon-button" aria-label="展开侧栏" title="展开侧栏" onClick={props.onToggleSidebar}><PanelLeftOpen size={19} aria-hidden="true" /></button>
      <button className="wb-agent-icon-button" aria-label="新建对话" title="新建对话" disabled={writeDisabled} onClick={() => props.onNewSession(state.activeProjectId)}><Plus size={19} aria-hidden="true" /></button>
      <button className="wb-agent-icon-button" aria-label="我的记忆" title="我的记忆" onClick={props.onMemory}><Library size={19} aria-hidden="true" /></button>
    </div>
    <div className="wb-agent-sidebar-content" hidden={props.collapsed}>
      <header className="wb-agent-sidebar-heading"><div><h2 className="wb-agent-title">研究工作台</h2>{readonly && <span className="wb-agent-viewer-badge">只读访客</span>}</div>
        <button className="wb-agent-icon-button" aria-label={state.drawerOpen ? "关闭项目栏" : "折叠侧栏"} title={state.drawerOpen ? "关闭项目栏" : "折叠侧栏"} onClick={state.drawerOpen ? props.onCloseDrawer : props.onToggleSidebar}><PanelLeftClose size={18} aria-hidden="true" /></button></header>
      <div className="wb-agent-sidebar-tools"><div className="wb-agent-new-actions"><button className="wb-agent-primary" disabled={writeDisabled} onClick={() => props.onNewSession(state.activeProjectId)}><Plus size={17} aria-hidden="true" />新建对话</button>
        <WorkbenchAgentMenu label="选择新对话的项目" icon={<ChevronDown size={16} aria-hidden="true" />}>
          {state.projects.map(project => <button role="menuitem" disabled={writeDisabled} key={project.id} onClick={() => props.onNewSession(project.id)}>{project.name}</button>)}
          <button role="menuitem" disabled={writeDisabled} onClick={() => props.onNewSession(null)}>不归入项目</button>
        </WorkbenchAgentMenu></div>
        <div className="wb-agent-search"><Search size={15} aria-hidden="true" /><input type="search" aria-label="搜索项目和对话名称" placeholder="搜索项目和对话名称" value={state.searchQuery} onChange={event => props.onSearch(event.target.value)} /></div>
      </div>
      <div className="wb-agent-sidebar-scroll">
        {(state.projectsLoading || state.sessionsLoading) && <p role="status">正在读取项目与对话…</p>}
        {state.projectsError && <p role="alert">{state.projectsError}</p>}{state.sessionsError && <p role="alert">{state.sessionsError}</p>}
        <div className="wb-agent-project-group"><h3 className="wb-agent-group-title">项目</h3><button className="wb-agent-icon-button" aria-label="新建项目" title="新建项目" disabled={writeDisabled} onClick={() => edit("create", "", "")}><Plus size={16} aria-hidden="true" /></button></div><ul className="wb-agent-project-tree" aria-label="项目与对话">{state.projects.map(projectRow)}</ul>
        {!state.projects.length && !state.projectsLoading && <p className="wb-agent-list-empty">创建项目，整理你的研究。</p>}
        <section className="wb-agent-standalone" data-drop-target={dropTarget === "standalone"} onDragOver={event => over(event, null)} onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setDropTarget(null); }} onDrop={event => drop(event, null)}><h3 className="wb-agent-group-title">未归入项目</h3>{sessions(state.sessions.filter(item => item.studyId === null))}</section>
      </div>
      <footer className="wb-agent-sidebar-footer"><button onClick={props.onMemory}><Library size={18} aria-hidden="true" />我的记忆<ChevronRight size={15} aria-hidden="true" /></button><WorkbenchAccount /></footer>
    </div>
    {editing && <WorkbenchAgentDialog title={editing.kind === "create" ? "新建项目" : editLabel} onClose={() => setEditing(null)}>
      <form onSubmit={event => { event.preventDefault(); if (!name.trim() || writeDisabled) return;
        const operation = editing.kind === "create" ? props.onCreateProject(name.trim()) : (editing.kind === "project" ? props.onRenameProject : props.onRenameSession)(editing.id, name.trim());
        void operation.then(() => setEditing(null));
      }}><label>{editLabel}<input autoFocus value={name} maxLength={120} disabled={writeDisabled} onChange={event => setName(event.target.value)} /></label>
        <div className="wb-agent-dialog-actions"><button type="button" onClick={() => setEditing(null)}>{editing.kind === "create" ? "取消创建" : "取消改名"}</button><button className="wb-agent-primary" disabled={writeDisabled || !name.trim()}>{editing.kind === "create" ? "创建项目" : "保存名称"}</button></div></form>
    </WorkbenchAgentDialog>}
    {removing && <WorkbenchAgentDialog title="确认删除" alert onClose={() => setRemoving(null)}>
      <p>删除{removing.kind === "session" ? "对话" : "项目"}「{removing.title}」？</p>
      {removing.kind === "session" ? <p className="wb-agent-meta">将删除这段对话的消息。报告会保留。此操作不可恢复。</p> : <ul className="wb-agent-meta"><li>移除本项目，项目下的所有对话将无法再访问。</li><li>撤销本项目在线与已归档报告的读取，后台会继续删除文件。</li><li>依赖原文的摘录、引用与记忆将失效；自行填写的笔记按现有保留规则处理。</li><li>此操作不可恢复，请先保存需要的报告。</li></ul>}
      <div className="wb-agent-dialog-actions"><button autoFocus onClick={() => setRemoving(null)}>取消删除</button><button className="wb-agent-danger" disabled={writeDisabled} onClick={() => {
        const operation = removing.kind === "session" ? props.onDeleteSession : props.onDeleteProject;
        void operation(removing.id).then(() => setRemoving(null));
      }}>确认删除</button></div>
    </WorkbenchAgentDialog>}
  </>;
}
