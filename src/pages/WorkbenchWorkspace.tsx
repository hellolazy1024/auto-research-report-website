import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Files, Folder, List, MoreHorizontal, SquarePen } from "lucide-react";
import { ConversationWorkbenchApi, WorkbenchError, errorMessage, isAbort, validId, type WorkbenchApi, type Study, type Conversation, type Usage } from "./workbench-api";
import { ConfirmDialog, Notice } from "./workbench-ui";
import { deletionAcceptedNotice, studyDeletionScope } from "./workbench-retention";
import WorkbenchStudyCard from "./WorkbenchStudyCard";
import WorkbenchStudy from "./WorkbenchStudy";
import WorkbenchComposer from "./WorkbenchComposer";
import WorkbenchReportOverview from "./WorkbenchReportOverview";
import WorkbenchWorkspaceResize, { useWorkspaceWidth } from "./WorkbenchWorkspaceResize";
import WorkbenchConversationStatus from "./WorkbenchConversationStatus";
export type Draft = { query: string; days: number };
export type Operation = { key: string; query: string; days: number; retryOf?: string; state: "pending" | "unknown"; error?: string };
type CreateOperation = { key: string; draft: Draft; project: string; unknown?: boolean };

export default function WorkbenchWorkspace({ api, available, researchSearch, onNavigate, onArchives, deletedReports, onReportDeleted }: {
  api: WorkbenchApi; available: boolean; ownerId: string; researchSearch: string; onNavigate: (path: string) => void; onArchives: () => void;
  deletedReports: ReadonlySet<string>; onReportDeleted: (id: string) => void;
}) {
  const parameters = new URLSearchParams(researchSearch), overview = parameters.get("view") === "reports";
  const studies = parameters.getAll("study"), conversations = parameters.getAll("conversation"), jobs = parameters.getAll("job");
  const invalid = studies.length > 1 || conversations.length > 1 || jobs.length > 1 || (studies.length > 0 && conversations.length > 0) ||
    [...studies, ...conversations, ...jobs].some(id => !validId(id)) || (!!jobs.length && !studies.length && !conversations.length && !overview);
  const selected = invalid ? undefined : conversations[0] || (studies[0] ? "legacy-" + studies[0] : undefined);
  const selectedJob = invalid ? undefined : jobs[0];
  const conversationApi = useMemo(() => new ConversationWorkbenchApi(api), [api]), sidebarWidth = useWorkspaceWidth();
  const [items, setItems] = useState<Conversation[]>([]), [projects, setProjects] = useState<Study[]>([]), [total, setTotal] = useState(0), [search, setSearch] = useState("");
  const [current, setCurrent] = useState<Conversation>(), [revision, setRevision] = useState(0), [tick, setTick] = useState(0), [loading, setLoading] = useState(true);
  const [listError, setListError] = useState(""), [projectError, setProjectError] = useState(""), [mobileList, setMobileList] = useState(false), [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const [newDraft, setNewDraft] = useState<Draft>({ query: "", days: 30 }), [newProject, setNewProject] = useState(""), [createOp, setCreateOp] = useState<CreateOperation>();
  const [drafts, setDrafts] = useState<Record<string, Draft>>({}), [operations, setOperations] = useState<Record<string, Operation | undefined>>({}), [opErrors, setOpErrors] = useState<Record<string, string>>({});
  const [deletionMessage, setDeletionMessage] = useState(""), [projectAction, setProjectAction] = useState<{ kind: "rename" | "delete"; project: Study }>(), [projectName, setProjectName] = useState("");
  const [projectBusy, setProjectBusy] = useState(false), [actionError, setActionError] = useState("");
  const [projectCreationUnknown, setProjectCreationUnknown] = useState(false);
  const operationRef = useRef<Record<string, Operation | undefined>>({}), loadedCount = useRef({ search, count: 0 }), controllerRef = useRef<AbortController | undefined>(undefined);
  const projectCreation = useRef<{ key: string; name: string } | undefined>(undefined), mounted = useRef(true), selectedRef = useRef(selected); selectedRef.current = selected;
  if (loadedCount.current.search !== search) loadedCount.current = { search, count: 0 };
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const change = () => { if (mounted.current) setRevision(value => value + 1); };
  function navigate(next: Record<string, string>) { const params = new URLSearchParams(next); onNavigate("/research" + (params.size ? "?" + params : "")); setMobileList(false); }
  function choose(id: string, job?: string) { navigate({ conversation: id, ...(job ? { job } : {}) }); }
  function fresh() { navigate({}); if (!createOp) { setNewDraft({ query: "", days: 30 }); setNewProject(""); } }
  useEffect(() => {
    controllerRef.current?.abort(); const controller = new AbortController(); controllerRef.current = controller; setLoading(true); setListError(""); setProjectError("");
    async function loadConversations() {
      const collected = new Map<string, Conversation>(); let offset = 0, total = 0;
      do {
        const page = await api.conversations(offset, search, controller.signal); if (controller.signal.aborted) return;
        total = page.total; page.items.forEach(item => collected.set(item.id, item));
        const next = page.offset + page.items.length; if (next >= total || collected.size >= Math.max(20, loadedCount.current.count)) break;
        if (!page.items.length || next <= offset) throw new WorkbenchError("对话列表尚未完整读取。"); offset = next;
      } while (!controller.signal.aborted);
      if (!controller.signal.aborted) { setItems([...collected.values()]); setTotal(total); loadedCount.current.count = collected.size; }
    }
    async function loadProjects() {
      const collected = new Map<string, Study>(); let offset = 0;
      do {
        const page = await api.studies(offset, "", controller.signal); if (controller.signal.aborted) return;
        page.items.forEach(item => collected.set(item.id, item)); const next = page.offset + page.items.length;
        if (next >= page.total) break; if (!page.items.length || next <= offset) throw new WorkbenchError("项目列表尚未完整读取。"); offset = next;
      } while (!controller.signal.aborted);
      if (!controller.signal.aborted) setProjects([...collected.values()]);
    }
    void Promise.allSettled([loadConversations(), loadProjects()]).then(([conversations, projects]) => {
      if (controller.signal.aborted) return;
      if (conversations.status === "rejected") setListError(errorMessage(conversations.reason));
      if (projects.status === "rejected") setProjectError(errorMessage(projects.reason));
      setLoading(false);
    });
    return () => controller.abort();
  }, [api, search, revision, tick]);
  useEffect(() => {
    if (loading) return; let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { clearTimeout(timer); if (!document.hidden) timer = setTimeout(() => { if (!document.hidden) setTick(value => value + 1); }, 15000); };
    schedule(); document.addEventListener("visibilitychange", schedule);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [loading, tick, revision]);
  async function moreConversations() {
    if (loading) return; const controller = new AbortController(); controllerRef.current = controller; setLoading(true);
    try { const page = await api.conversations(items.length, search, controller.signal); if (!mounted.current || controller.signal.aborted) return;
      setItems(old => { const next = [...old, ...page.items.filter(item => !old.some(value => value.id === item.id))]; loadedCount.current.count = next.length; return next; }); setTotal(page.total);
    } catch (failure) { if (mounted.current && !controller.signal.aborted) setListError(errorMessage(failure)); }
    finally { if (mounted.current && !controller.signal.aborted) setLoading(false); }
  }
  async function generate(id: string, draft?: Draft, retryOf?: string) {
    const existing = operationRef.current[id]; if (existing?.state === "pending" || !available) return;
    const op: Operation = existing ?? { key: crypto.randomUUID(), query: draft?.query.trim() ?? "", days: draft?.days ?? 30, retryOf, state: "pending" };
    operationRef.current[id] = { ...op, state: "pending" }; setOperations(old => ({ ...old, [id]: { ...op, state: "pending", error: undefined } })); setOpErrors(old => ({ ...old, [id]: "" }));
    try {
      if (op.retryOf) await api.retryInConversation(id, op.retryOf, op.key); else await api.generateInConversation(id, op.query, op.days, op.key);
      if (!mounted.current) return; operationRef.current[id] = undefined; setOperations(old => ({ ...old, [id]: undefined }));
      if (!op.retryOf) setDrafts(old => ({ ...old, [id]: { query: "", days: op.days } })); change();
    } catch (failure) {
      if (!mounted.current || isAbort(failure)) return;
      if (failure instanceof WorkbenchError && failure.uncertain) { operationRef.current[id] = { ...op, state: "unknown", error: failure.message }; setOperations(old => ({ ...old, [id]: operationRef.current[id] })); change(); }
      else { operationRef.current[id] = undefined; setOperations(old => ({ ...old, [id]: undefined })); setOpErrors(old => ({ ...old, [id]: errorMessage(failure) })); }
    }
  }
  async function addProject(name: string) {
    if (!available) throw new WorkbenchError("连接恢复后才能创建项目。");
    const op = projectCreation.current ?? { key: crypto.randomUUID(), name: name.trim() }; projectCreation.current = op;
    try { const project = await api.createStudy(op.name, "", op.key); if (!mounted.current) return "";
      projectCreation.current = undefined; setProjectCreationUnknown(false); setProjects(old => [project, ...old.filter(value => value.id !== project.id)]); change(); return project.id;
    } catch (failure) { if (failure instanceof WorkbenchError && failure.uncertain) setProjectCreationUnknown(true); else projectCreation.current = undefined; throw failure; }
  }
  function conversationDeleted(id: string) {
    setItems(old => old.filter(item => item.id !== id)); delete operationRef.current[id];
    setDrafts(old => { const next = { ...old }; delete next[id]; return next; }); setOperations(old => ({ ...old, [id]: undefined })); setCurrent(old => old?.id === id ? undefined : old);
    setDeletionMessage(deletionAcceptedNotice); if (selectedRef.current === id) fresh(); change();
  }
  async function saveProjectAction() {
    if (!projectAction || projectBusy || !available || (projectAction.kind === "rename" && !projectName.trim())) return; setProjectBusy(true); setActionError("");
    try {
      if (projectAction.kind === "rename") await api.renameStudy(projectAction.project.id, projectName.trim()); else await api.deleteStudy(projectAction.project.id);
      if (!mounted.current) return;
      if (projectAction.kind === "delete") {
        if (current?.projectId === projectAction.project.id || items.find(item => item.id === selectedRef.current)?.projectId === projectAction.project.id) { setCurrent(undefined); fresh(); }
        setDeletionMessage(deletionAcceptedNotice);
      }
      setProjectAction(undefined); change();
    } catch (failure) { if (mounted.current) setActionError(errorMessage(failure)); }
    finally { if (mounted.current) setProjectBusy(false); }
  }
  const isNew = !selected && !overview && !invalid;
  // A late detail refresh may enrich a search hit, but cannot add a filtered-out row.
  const showCurrent = current && current.id === selected && (!search || items.some(item => item.id === selected));
  const visible = showCurrent ? [current, ...items.filter(item => item.id !== selected)] : items;
  function row(item: Conversation) { return <WorkbenchStudyCard key={item.id} compact conversation legacy={item.legacy} api={conversationApi} study={item} latestJob={item.latestJob} operation={operations[item.id]}
    available={available} selected={!overview && selected === item.id} onChoose={() => choose(item.id)} onChanged={change} onDeleted={conversationDeleted} />; }
  const draftRow = <li className="wb-new-conversation"><button aria-current="page" onClick={() => setMobileList(false)}><span>新对话</span><WorkbenchConversationStatus /></button></li>;
  return <div className="wb-layout wb-workspace-layout wb-conversation-workspace" style={sidebarWidth.style}>
    <div className="wb-sidebar"><header className="wb-workspace-heading"><span className="wb-eyebrow">个人研究工作台</span><h1>研究查询</h1></header>
      <button className="wb-mobile-toggle" aria-label="展开工作区" aria-expanded={mobileList} aria-controls="wb-studies" onClick={() => setMobileList(value => !value)}><List size={17} aria-hidden="true" />工作区 · {overview ? "报告总览" : isNew ? "新对话" : current?.name || "选择对话"}</button>
      <aside id="wb-studies" className={"wb-studies" + (mobileList ? " wb-list-open" : "")} aria-label="项目与对话">
        <div className="wb-workspace-actions"><button aria-label="新建对话" onClick={fresh}><SquarePen size={18} aria-hidden="true" />新建对话</button><button aria-current={overview ? "page" : undefined} onClick={() => navigate({ view: "reports" })}><Files size={18} aria-hidden="true" />报告总览</button></div>
        <div className="wb-study-tools"><input aria-label="搜索本人对话与项目" type="search" value={search} onChange={event => { setItems([]); setCurrent(undefined); setSearch(event.target.value); }} placeholder="搜索对话或项目" /></div>
        {loading && !items.length && <Notice>正在读取工作区…</Notice>}{listError && <Notice error>{listError}<button onClick={change}>重新读取列表</button></Notice>}{projectError && <Notice error>项目列表暂未更新。<button onClick={change}>重新读取项目</button></Notice>}
        {projects.filter(project => !search || project.name.toLocaleLowerCase().includes(search.toLocaleLowerCase()) || visible.some(item => item.projectId === project.id)).map(project => {
          const folded = collapsed.has(project.id), entries = visible.filter(item => item.projectId === project.id);
          return <section className="wb-project-group" key={project.id}><div className="wb-project-heading-row"><button className="wb-project-heading" aria-expanded={!folded} aria-controls={"wb-project-" + project.id} onClick={() => setCollapsed(old => { const next = new Set(old); if (folded) next.delete(project.id); else next.add(project.id); return next; })}>{folded ? <ChevronRight size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}<Folder size={16} aria-hidden="true" /><span title={project.name}>{project.name}</span></button>
            <details className="wb-project-more"><summary aria-label={"项目“" + project.name + "”更多操作"}><MoreHorizontal size={16} aria-hidden="true" /></summary><div><button disabled={!available} onClick={event => { event.currentTarget.closest("details")?.removeAttribute("open"); setProjectName(project.name); setProjectAction({ kind: "rename", project }); setActionError(""); }}>重命名项目</button><button disabled={!available || project.activeJobCount > 0} title={project.activeJobCount > 0 ? "项目仍有生成未结束" : undefined} onClick={event => { event.currentTarget.closest("details")?.removeAttribute("open"); setProjectAction({ kind: "delete", project }); setActionError(""); }}>删除项目</button></div></details></div>
            <ul id={"wb-project-" + project.id} hidden={folded}>{isNew && newProject === project.id && draftRow}{entries.map(row)}{!entries.length && !(isNew && newProject === project.id) && <li className="wb-project-empty">暂无对话</li>}</ul></section>;
        })}
        <section className="wb-project-group"><h2 className="wb-independent-heading">独立对话</h2><ul>{isNew && !newProject && draftRow}{visible.filter(item => item.projectId === null).map(row)}</ul></section>
        {!loading && !listError && !items.length && <p className="wb-empty">{search ? "没有匹配的对话" : "还没有对话"}</p>}
        {items.length < total && <button onClick={() => void moreConversations()} disabled={loading}>加载更多对话</button>}
        <div className="wb-workspace-footer"><button className="wb-archive-button" onClick={onArchives}>已归档报告</button><span>交互 / 报告状态</span></div>
      </aside>
    </div>
    <WorkbenchWorkspaceResize width={sidebarWidth.width} onChange={sidebarWidth.change} />
    <main className="wb-content" aria-label="研究工作区">{deletionMessage && <Notice>{deletionMessage}</Notice>}
      {invalid ? <Notice error>链接无效，请返回工作区重新打开。<button onClick={fresh}>返回工作区</button></Notice> : overview ? <WorkbenchReportOverview api={api} available={available} conversationId={selected} jobId={selectedJob} revision={revision} deletedReports={deletedReports}
        onArchives={onArchives} onSource={choose} onOpen={(conversation, job) => navigate({ view: "reports", ...(conversation ? { conversation } : {}), job })} onClose={() => navigate({ view: "reports" })} />
        : isNew ? <CreateConversation api={api} available={available} draft={newDraft} onDraft={setNewDraft} project={newProject} onProject={setNewProject} projects={projects} onAddProject={addProject} projectCreationUnknown={projectCreationUnknown}
          operation={createOp} onOperation={setCreateOp} onCreated={(conversation, draft) => { setItems(old => [conversation, ...old.filter(item => item.id !== conversation.id)]); setDrafts(old => ({ ...old, [conversation.id]: draft })); setCurrent(conversation); choose(conversation.id); void generate(conversation.id, draft); }} />
        : selected && <WorkbenchStudy key={selected} api={conversationApi} id={selected} jobId={selectedJob} revision={revision} available={available} deletedReports={deletedReports} onReportDeleted={onReportDeleted}
          onLoaded={setCurrent as (study?: Study) => void} projects={projects} project={current?.id === selected ? current.projectId ?? undefined : items.find(item => item.id === selected)?.projectId ?? undefined}
          draft={drafts[selected] ?? { query: "", days: 30 }} onDraft={draft => setDrafts(old => ({ ...old, [selected]: draft }))} operation={operations[selected]} operationError={opErrors[selected]}
          onGenerate={(draft, retry) => void generate(selected, draft, retry)} onChanged={change} onJob={job => choose(selected, job)} />}
    </main>
    {projectAction && (projectAction.kind === "delete" ? <ConfirmDialog title="删除整个项目" busy={projectBusy} onCancel={() => setProjectAction(undefined)} onConfirm={() => void saveProjectAction()}><p>{projectAction.project.name}</p><p>{studyDeletionScope.replace("整项研究", "整个项目")} 项目中的全部对话一并删除。</p>{actionError && <Notice error>{actionError}</Notice>}</ConfirmDialog>
      : <ConfirmDialog title="重命名项目" busy={projectBusy} onCancel={() => setProjectAction(undefined)} onConfirm={() => void saveProjectAction()}><label>项目名称<input value={projectName} maxLength={120} onChange={event => setProjectName(event.target.value)} /></label>{actionError && <Notice error>{actionError}</Notice>}</ConfirmDialog>)}
  </div>;
}
function CreateConversation({ api, available, draft, onDraft, project, onProject, projects, onAddProject, projectCreationUnknown, operation, onOperation, onCreated }: {
  api: WorkbenchApi; available: boolean; draft: Draft; onDraft: (draft: Draft) => void; project: string; onProject: (id: string) => void; projects: Study[];
  onAddProject: (name: string) => Promise<string>; projectCreationUnknown: boolean; operation?: CreateOperation; onOperation: (operation?: CreateOperation) => void; onCreated: (conversation: Conversation, draft: Draft) => void;
}) {
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [usage, setUsage] = useState<Usage>(), [usageError, setUsageError] = useState("");
  const alive = useRef(true), inFlight = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { const controller = new AbortController(); api.usage(controller.signal).then(next => { if (!controller.signal.aborted) setUsage(next); }).catch(() => { if (!controller.signal.aborted) setUsageError("暂时无法读取用量，提交时仍由服务端检查额度。"); }); return () => controller.abort(); }, [api]);
  async function submit() {
    if (inFlight.current || !available) return; const op = operation ?? { key: crypto.randomUUID(), draft: { ...draft, query: draft.query.trim() }, project };
    if ([...op.draft.query].length < 2 || [...op.draft.query].length > 120 || !/[\p{L}\p{N}]/u.test(op.draft.query)) return;
    inFlight.current = true; onOperation({ ...op, unknown: true }); setBusy(true); setError("");
    try { const conversation = await api.createConversation(op.draft.query, op.project || null, op.key); if (alive.current) { onOperation(undefined); onCreated(conversation, op.draft); } }
    catch (failure) { if (alive.current && !isAbort(failure)) { onOperation(failure instanceof WorkbenchError && failure.uncertain ? { ...op, unknown: true } : undefined); setError(errorMessage(failure)); } }
    finally { inFlight.current = false; if (alive.current) setBusy(false); }
  }
  return <section className="wb-new-workspace"><header className="wb-conversation-heading"><div><span className="wb-meta">{projects.find(item => item.id === project)?.name || "不加入项目"}</span><h2>新对话</h2></div></header>
    <div className="wb-conversation-empty"><SquarePen size={29} aria-hidden="true" /><h3>开始一次研究</h3><p>描述想研究的问题，发送后将异步生成报告。</p><p className="wb-meta">提问、执行进度与报告会保留在当前对话中。</p></div>
    <WorkbenchComposer draft={draft} onDraft={onDraft} available={available} usage={usage} usageError={usageError} creating projects={projects} project={project} onProject={onProject} onAddProject={onAddProject} projectCreationUnknown={projectCreationUnknown}
      creationBusy={busy} creationUnknown={!!operation?.unknown} operationError={error} onCheckCreation={() => void submit()} onGenerate={() => void submit()} />
  </section>;
}
