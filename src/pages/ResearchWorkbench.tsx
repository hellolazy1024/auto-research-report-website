import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Github, ShieldCheck } from "lucide-react";
import { Notice } from "./workbench-ui";
import { useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";
import { adminLocation, archivesLocation, safeResearchContext, safeNextPath, loginRouteFor, registerRouteFor, githubLoginHref } from "./workbench-navigation";
import { WorkbenchError, type Session, type WorkbenchApi } from "./workbench-api";
import WorkbenchWorkspace from "./WorkbenchWorkspace";
import WorkbenchAgentWorkspace from "./WorkbenchAgentWorkspace";
import WorkbenchAdmin from "./WorkbenchAdmin";
import WorkbenchArchives from "./WorkbenchArchives";
import "./workbench.css";
import "./workbench-agent.css";
import "./workbench-agent-layout.css";

export default function ResearchWorkbench() {
  const state = useWorkbenchSession(), location = useLocation(), navigate = useNavigate();
  const admin = location.pathname === adminLocation, archives = location.pathname === archivesLocation;
  if (!state) return <div className="workbench"><Notice>正在确认登录状态…</Notice></div>;
  const { api, session, checking, validating, message, checkError, connection, logoutRetry, checkSession, logout, research, openResearch, rememberResearch } = state;
  const safeNext = safeNextPath(location.pathname + location.search);
  if (!session) return <section className="workbench wb-login" aria-labelledby="wb-title">
    <header><span className="wb-eyebrow"><ShieldCheck size={16} />个人研究工作台</span><h1 id="wb-title">{admin ? "管理后台" : archives ? "已归档报告" : "研究查询"}</h1>
      <p>{admin ? "请先登录，只有管理员可以访问管理后台。" : "在一项研究中持续生成报告，旧报告和生成记录分别保留。"}</p></header>
    {checking ? <Notice>正在确认登录状态…</Notice> : <>
      {message && <Notice>{message}</Notice>}
      {logoutRetry !== null ? <button className="wb-primary" onClick={() => void logout(logoutRetry)}>重试退出</button>
        : <div className="wb-actions"><Link className="wb-button wb-primary" to={loginRouteFor(location.pathname, location.search)}>前往登录</Link><Link className="wb-button" to={registerRouteFor(safeNext)}>注册新账号</Link><a className="wb-button" href={githubLoginHref(safeNext)}><Github size={17} aria-hidden="true" />使用 GitHub 账号登录</a></div>}
      {checkError && <Notice error><p>{checkError}</p><button disabled={validating} onClick={() => void checkSession()}>{validating ? "正在检查…" : "重试"}</button></Notice>}
      <p className="wb-muted">开放注册，注册后即可开始研究。支持用户名和密码登录，也可使用 GitHub 账号登录。</p>
      {admin && <Link className="wb-button" to="/research">返回我的研究</Link>}
    </>}
  </section>;
  const isPersonalAgent = session.member.authz_version !== undefined;
  return <div className="workbench">
    {connection && <Notice error>{connection} <button disabled={validating} onClick={() => void checkSession()}>{validating ? "正在检查…" : "重试"}</button></Notice>}
    <SignedWorkbench key={isPersonalAgent ? `${session.member.user_id}:v4:${session.member.authz_version}` : session.member.user_id} api={api} session={session} available={!connection} research={research} openResearch={openResearch} onArchives={() => navigate(archivesLocation, { state: { researchReturn: rememberResearch() } })} onClearMemory={state.onClearMemory} notifyAuthRejected={state.notifyAuthRejected} />
  </div>;
}
function SignedWorkbench({ api: sourceApi, session, available, research, openResearch, onArchives, onClearMemory, notifyAuthRejected }: {
  api: WorkbenchApi; session: Session; available: boolean; research: { path: string; scrollY: number }; openResearch: (path: string) => void; onArchives: () => void;
  onClearMemory?: WorkbenchSessionState["onClearMemory"]; notifyAuthRejected?: WorkbenchSessionState["notifyAuthRejected"];
}) {
  const isPersonalAgent = session.member.authz_version !== undefined;
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  // Archives/admin stay mounted alongside chat. Their denials must revoke chat
  // too, including generic 403 responses the legacy SDK does not broadcast.
  const api = useMemo(() => !isPersonalAgent ? sourceApi : new Proxy(sourceApi, { get(target, key) {
    const value = Reflect.get(target, key, target);
    if (typeof value !== "function") return value;
    return (...args: unknown[]) => {
      const epoch = target.currentAuthEpoch(), owner = target.getSessionOwner();
      const result = value.apply(target, args);
      return result instanceof Promise ? result.catch(error => {
        if (alive.current && epoch === target.currentAuthEpoch() && owner === target.getSessionOwner()
          && error instanceof WorkbenchError && ([401, 403].includes(error.status) || error.code === "authz_stale")) notifyAuthRejected?.(error);
        throw error;
      }) : result;
    };
  } }), [sourceApi, isPersonalAgent, notifyAuthRejected]);
  const location = useLocation(), admin = location.pathname === adminLocation, archives = location.pathname === archivesLocation;
  const [visitedResearch, setVisitedResearch] = useState(!admin && !archives);
  const [deletedReports, setDeletedReports] = useState<ReadonlySet<string>>(new Set());
  const [visitedArchives, setVisitedArchives] = useState(archives);
  const [visitedAdmin, setVisitedAdmin] = useState(admin && session.member.is_admin);
  const context = safeResearchContext(location.state?.researchReturn) ?? research;
  useEffect(() => {
    if (!admin && !archives) setVisitedResearch(true);
    if (archives) setVisitedArchives(true);
    if (admin && session.member.is_admin) setVisitedAdmin(true);
  }, [admin, archives, session.member.is_admin]);
  useEffect(() => {
    if (admin || archives) return;
    const restore = safeResearchContext(location.state?.researchRestore);
    if (!restore) return;
    const timer = setTimeout(() => window.scrollTo(0, restore.scrollY), 0);
    return () => clearTimeout(timer);
  }, [admin, archives, location.key]);
  const search = admin || archives ? context.path.slice(context.path.indexOf("?") < 0 ? context.path.length : context.path.indexOf("?")) : location.search;
  return <>
    {(visitedResearch || (!admin && !archives)) && <div hidden={admin || archives} data-workbench-view="research">
      {isPersonalAgent ? <WorkbenchAgentWorkspace api={api} session={session} available={available} researchSearch={search} onNavigate={openResearch} onArchives={onArchives} deletedReports={deletedReports} onReportDeleted={id => setDeletedReports(old => new Set([...old, id]))} onClearMemory={onClearMemory} notifyAuthRejected={notifyAuthRejected} />
        : <WorkbenchWorkspace ownerId={session.member.user_id} api={api} available={available} researchSearch={search} onNavigate={openResearch} onArchives={onArchives} deletedReports={deletedReports} onReportDeleted={id => setDeletedReports(old => new Set([...old, id]))} />}
    </div>}
    {archives && <header className="wb-top wb-admin-heading"><div><span className="wb-eyebrow">个人研究工作台</span><h1>已归档报告</h1></div><Link className="wb-button" to={context.path} state={{ researchRestore: context }}>返回我的研究</Link></header>}
    {(visitedArchives || archives) && <div hidden={!archives} data-workbench-view="archives"><WorkbenchArchives api={api} available={available && archives} onDeleteConfirmed={id => setDeletedReports(old => new Set([...old, id]))} /></div>}
    {admin && <header className="wb-top wb-admin-heading"><div><span className="wb-eyebrow">个人研究工作台 / 管理</span><h1>管理后台</h1></div>
      <Link className="wb-button" to={context.path} state={{ researchRestore: context }}>返回我的研究</Link></header>}
    {session.member.is_admin ? (visitedAdmin || admin) && <div hidden={!admin} data-workbench-view="admin"><WorkbenchAdmin api={api} available={available} readOnly={session.member.read_only} /></div>
      : admin && <Notice error>当前账号没有管理权限。请返回本人的研究，或使用具有管理权限的账号登录。</Notice>}
  </>;
}
