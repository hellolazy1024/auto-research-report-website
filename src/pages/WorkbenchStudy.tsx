import { useEffect, useRef, useState } from "react";
import { PanelRightOpen, RefreshCw } from "lucide-react";
import { WorkbenchError, errorMessage, type WorkbenchApi, type Job, type Study, type Usage } from "./workbench-api";
import { ConfirmDialog, Notice, dateText, pending } from "./workbench-ui";
import type { Draft, Operation } from "./WorkbenchWorkspace";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import WorkbenchComposer from "./WorkbenchComposer";
import type { WorkspaceProject } from "./workbench-projects";
import WorkbenchJobCard from "./WorkbenchJobCard";
import WorkbenchContentState, { contentFailure, type ContentFailure } from "./WorkbenchContentState";
import { deletionAcceptedNotice, purgePendingNotice, reportDeletionScope } from "./workbench-retention";
export default function WorkbenchStudy({ api, id, jobId, revision, available, draft, onDraft, operation, operationError, onGenerate, onChanged, onJob, onLoaded, onJobsLoaded, projects, project, deletedReports, onReportDeleted }: {
  api: WorkbenchApi; id: string; projects: WorkspaceProject[]; project?: string; onJobsLoaded?: (id: string, jobs: Job[]) => void; jobId?: string; revision: number; available: boolean; draft: Draft; onDraft: (draft: Draft) => void;
  operation?: Operation; operationError?: string; onGenerate: (draft?: Draft, retryOf?: string) => void;
  onChanged: () => void; onJob: (id?: string) => void; onLoaded: (study?: Study) => void; deletedReports: ReadonlySet<string>; onReportDeleted: (id: string) => void;
}) {
  const [study, setStudy] = useState<Study>(), [jobs, setJobs] = useState<Job[]>([]), [total, setTotal] = useState(0), [usage, setUsage] = useState<Usage>();
  const [error, setError] = useState(""), [usageError, setUsageError] = useState(""), [loading, setLoading] = useState(true), [refresh, setRefresh] = useState(0);
  const [reportJob, setReportJob] = useState<Job>(), [jobError, setJobError] = useState<ContentFailure | undefined>();
  const [readFailure, setReadFailure] = useState<ContentFailure>();
  const [panelOpen, setPanelOpen] = useState(!!jobId);
  useEffect(() => { setPanelOpen(!!jobId); }, [jobId]);
  useEffect(() => { onJobsLoaded?.(id, jobs); }, [id, jobs, onJobsLoaded]);
  const [remove, setRemove] = useState<Job>();
  const [deletionMessage, setDeletionMessage] = useState("");
  const [deleteAttempts, setDeleteAttempts] = useState<Record<string, { job: Job; state: "pending" | "unknown" }>>({});
  const [busy, setBusy] = useState(false), [actionError, setActionError] = useState(""), [copyMessage, setCopyMessage] = useState("");
  const jobIdRef = useRef(jobId); jobIdRef.current = jobId;
  const loadedJobCountRef = useRef(0), jobsController = useRef<AbortController | undefined>(undefined);
  const [studyBusy, setStudyBusy] = useState(true), [jobBusy, setJobBusy] = useState(false);
  const historyPosition = useRef<number | undefined>(undefined);
  const mounted = useRef(true); useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    jobsController.current?.abort();
    const controller = new AbortController(); jobsController.current = controller;
    setError(""); setStudyBusy(true);
    const target = Math.max(20, loadedJobCountRef.current);
    async function loadJobs() {
      const collected = new Map<string, Job>(); let offset = 0, total = 0;
      do {
        const page = await api.jobs(id, offset, controller.signal);
        if (controller.signal.aborted) return;
        total = page.total; page.items.forEach(job => collected.set(job.id, job));
        const nextOffset = page.offset + page.items.length;
        if (!page.items.length || nextOffset <= offset) break;
        offset = nextOffset;
      } while (collected.size < target && offset < total);
      return { items: [...collected.values()], total };
    }
    // A failed read must not release the polling guard while its sibling is still in flight.
    Promise.allSettled([api.study(id, controller.signal), loadJobs()]).then(([next, page]) => {
      if (controller.signal.aborted) return;
      if (next.status === "rejected") throw next.reason;
      if (page.status === "rejected") throw page.reason;
      if (!page.value) return;
      loadedJobCountRef.current = page.value.items.length;
      setStudy(next.value); setJobs(page.value.items); setTotal(page.value.total);
    }).catch((error) => { if (!controller.signal.aborted) { setError(errorMessage(error)); setReadFailure(contentFailure(error));
      if (error instanceof WorkbenchError && [404, 410].includes(error.status)) { setStudy(undefined); setJobs([]); setReportJob(undefined); }
    } }).finally(() => { if (!controller.signal.aborted) { setLoading(false); setStudyBusy(false); } });
    api.usage(controller.signal).then((next) => { if (!controller.signal.aborted) { setUsage(next); setUsageError(""); } })
      .catch(() => { if (!controller.signal.aborted) { setUsage(undefined); setUsageError("暂时无法读取用量，提交时仍由服务端检查额度。"); } });
    return () => controller.abort();
  }, [api, id, revision, refresh]);
  useEffect(() => {
    if (studyBusy || jobBusy || busy || (!jobs.some(pending) && !study?.activeJobCount && !(reportJob && pending(reportJob)))) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (!document.hidden) timer = setTimeout(() => { if (!document.hidden) setRefresh(v => v + 1); }, 5000);
    };
    schedule(); document.addEventListener("visibilitychange", schedule);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [jobs, study?.activeJobCount, reportJob, refresh, studyBusy, jobBusy, busy]);
  useEffect(() => {
    setReportJob((old) => old?.id === jobId ? old : undefined); setJobError(undefined);
    if (!jobId) { setJobBusy(false); return; }
    const controller = new AbortController(); setJobBusy(true);
    api.job(id, jobId, controller.signal).then((job) => { if (!controller.signal.aborted) setReportJob(job); })
      .catch((error) => { if (!controller.signal.aborted) setJobError(contentFailure(error)); })
      .finally(() => { if (!controller.signal.aborted) setJobBusy(false); });
    return () => controller.abort();
  }, [api, id, jobId, revision, refresh]);
  function openJob(next?: string) {
    if (next) historyPosition.current = window.scrollY;
    onJob(next);
  }
  useEffect(() => {
    if (jobId || historyPosition.current === undefined) return;
    const top = historyPosition.current;
    const timer = setTimeout(() => window.scrollTo(0, top), 0);
    return () => clearTimeout(timer);
  }, [jobId]);
  async function moreJobs() {
    if (busy || studyBusy) return;
    const controller = new AbortController(); jobsController.current = controller;
    setBusy(true); setActionError("");
    try {
      const page = await api.jobs(id, jobs.length, controller.signal);
      if (mounted.current && !controller.signal.aborted) {
        setJobs(old => {
          const next = [...old, ...page.items.filter(j => !old.some(v => v.id === j.id))];
          loadedJobCountRef.current = next.length; return next;
        });
        setTotal(page.total);
      }
    } catch (error) { if (mounted.current && !controller.signal.aborted) setActionError(errorMessage(error)); }
    finally { if (mounted.current) setBusy(false); }
  }
  useEffect(() => () => jobsController.current?.abort(), []);
  async function deleteContent(target: Job | undefined = remove) {
    if (!target || busy || !available) return; setBusy(true); setActionError("");
    try {
      const receipt = target.reportId ? await api.deleteArchive(target.reportId) : (await api.deleteJob(id, target.id), undefined);
      if (mounted.current) {
        if (receipt) {
          onReportDeleted(receipt.reportId);
          setDeleteAttempts(old => { const next = { ...old }; if (receipt.deleteState === "pending") next[target.id] = { job: target, state: "pending" }; else delete next[target.id]; return next; });
        }
        setDeletionMessage(receipt?.deleteState === "complete" ? "删除及文件清理已完成。" : receipt ? "" : target.status === "complete" ? deletionAcceptedNotice : "生成记录删除已确认。");
        if (jobIdRef.current === target.id) onJob(); setRemove(undefined); onChanged();
      }
    } catch (error) {
      if (mounted.current) {
        setRemove(undefined);
        if (target.reportId && error instanceof WorkbenchError && error.uncertain) setDeleteAttempts(old => ({ ...old, [target.id]: { job: target, state: "unknown" } }));
        else setActionError(errorMessage(error));
      }
    } finally { if (mounted.current) setBusy(false); }
  }
  async function copy(job?: string) {
    const url = new URL(window.location.href); url.search = ""; url.hash = "/research?conversation=" + encodeURIComponent(id) + (job ? "&job=" + encodeURIComponent(job) : "");
    try { await navigator.clipboard.writeText(url.href); if (mounted.current) setCopyMessage(job ? "报告链接已复制，仅本人登录后可访问。" : "研究链接已复制，仅本人登录后可访问。"); }
    catch { if (mounted.current) setCopyMessage("复制不可用，请复制浏览器地址。链接只供本人登录后定位。"); }
  }
  useEffect(() => { onLoaded(study); }, [study, onLoaded]);
  if (loading) return <Notice>正在读取当前研究…</Notice>;
  if (!study) return <WorkbenchContentState failure={readFailure ?? contentFailure(undefined)} onRetry={() => setRefresh(v => v + 1)} retryLabel="重新读取研究" />;
  const unavailableQuota = !!usage && (usage.charged >= usage.dailyGenerationLimit || usage.active >= usage.activeJobLimit);
  const visibleJobs = jobs.filter(job => !deletedReports.has(job.reportId ?? job.id));
  const reports = visibleJobs.filter(job => job.status === "complete");
  function closeReport() { setPanelOpen(false); openJob(); }
  function toggleReport() { if (panelOpen) closeReport(); else { setPanelOpen(true); const latest = [...reports].sort((a,b) => b.number - a.number)[0]; if (latest) openJob(latest.id); } }
  return <div className={"wb-conversation-split" + (panelOpen ? " wb-reader-open" : "")}>
    <section className="wb-conversation-main" aria-label="当前研究对话">
      <header className="wb-conversation-heading"><div><span className="wb-meta">{projects.find(p => p.id === project)?.name || "不加入项目"}</span><h2>{study.name}</h2></div><div className="wb-conversation-heading-actions">
        <button className="wb-refresh wb-icon-button" aria-label="刷新状态" title="刷新状态" onClick={() => setRefresh(v => v + 1)}><RefreshCw size={17} aria-hidden="true" /></button><button aria-expanded={panelOpen} onClick={toggleReport}><PanelRightOpen size={17} aria-hidden="true" />报告 {reports.length}</button></div></header>
      <div className="wb-message-history">
        <div className="wb-conversation-info"><span>{total} 次报告请求</span><span>对话保留至 {dateText(study.expiresAt)}</span>{study.description && <details><summary>研究说明</summary><p>{study.description}</p></details>}</div>
        {copyMessage && <p role="status" className="wb-meta">{copyMessage}</p>}
        {deletionMessage && <Notice>{deletionMessage}</Notice>}
        {Object.values(deleteAttempts).map(attempt => <Notice key={attempt.job.id} error={attempt.state === "unknown"}>报告 #{attempt.job.number}：{attempt.state === "pending" ? purgePendingNotice : "删除结果尚未确认；检查将沿用原报告和同一删除操作。"}<button disabled={!available || busy} onClick={() => void deleteContent(attempt.job)}>{attempt.state === "pending" ? "检查清理状态" : "检查删除结果"}</button></Notice>)}
        {error && <Notice error>状态暂未更新：{error}<button onClick={() => setRefresh(v => v + 1)}>恢复读取</button></Notice>}{actionError && <Notice error>{actionError}</Notice>}
        {!visibleJobs.length && <div className="wb-conversation-empty"><h3>开始一次研究</h3><p>发送报告请求，真实执行进度和结果会显示在这里。</p></div>}
        {jobs.length < total && <button disabled={busy || studyBusy} onClick={() => void moreJobs()}>加载更多生成记录</button>}
        <ol className="wb-job-list wb-conversation-turns" aria-label="报告请求与执行记录">{visibleJobs.sort((a,b) => a.number - b.number).map(job => <WorkbenchJobCard key={job.id} api={api} job={job} conversation available={available} busy={busy} interrupted={!!error}
          retryDisabled={!available || !!operation || unavailableQuota} onOpen={() => { setPanelOpen(true); openJob(job.id); }} onRemove={() => setRemove(job)} onRetry={() => onGenerate(undefined, job.id)} />)}</ol>
        {operation && <div className="wb-submission-receipt" role="status"><p>{operation.query || "重试报告请求"}</p><span>{operation.state === "pending" ? "正在提交报告请求…" : "提交结果待确认，尚不能确认任务状态。"}</span></div>}
      </div>
      <WorkbenchComposer draft={draft} onDraft={onDraft} available={available} operation={operation} operationError={operationError} usage={usage} usageError={usageError} projects={projects} project={project}
        onGenerate={() => onGenerate(operation ? undefined : draft)} onRefresh={() => setRefresh(v => v + 1)} />
    </section>
    {panelOpen && <WorkbenchReportPanel api={api} available={available} job={reportJob} jobId={jobId} jobs={visibleJobs} context={"当前对话 · " + reports.length + " 份报告"} error={jobError}
      deleted={!!jobId && deletedReports.has(reportJob?.reportId ?? jobId)} onClose={closeReport} onSelect={id => openJob(id)} onRetry={() => setRefresh(v => v + 1)} onCopy={() => void copy(jobId)} />}
    {remove && <ConfirmDialog title={remove.status === "complete" ? "删除这份报告" : "删除这条生成记录"} busy={busy} onCancel={() => setRemove(undefined)} onConfirm={() => void deleteContent()}>
      <p>#{remove.number} · {remove.query}</p><p>{remove.status === "complete" ? reportDeletionScope : "只删除选中的终态生成记录及其提问。本研究和其他报告保留。"}</p><p>已登记的生成用量和不含正文的操作记录继续保留。</p>
    </ConfirmDialog>}
  </div>;
}
