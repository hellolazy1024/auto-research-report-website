import { useEffect, useRef, useState } from "react";
import { FileText, RefreshCw } from "lucide-react";
import { errorMessage, type WorkbenchApi, type OwnerReport } from "./workbench-api";
import { Notice, listDateText } from "./workbench-ui";
import { qualityLabels } from "./workbench-quality";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import { contentFailure, type ContentFailure } from "./WorkbenchContentState";
import { reportJobTitle } from "./workbench-report-presentation";
export default function WorkbenchReportOverview({ api, available, conversationId, jobId, revision, deletedReports, onOpen, onClose, onSource, onArchives }: {
  api: WorkbenchApi; available: boolean; conversationId?: string; jobId?: string; revision: number; deletedReports: ReadonlySet<string>;
  onOpen: (conversation: string, job: string) => void; onClose: () => void; onSource: (conversation: string, job?: string) => void; onArchives: () => void;
}) {
  const [rows, setRows] = useState<OwnerReport[]>([]), [loading, setLoading] = useState(true), [error, setError] = useState(""), [tick, setTick] = useState(0);
  const [cursor, setCursor] = useState<string>(), [selected, setSelected] = useState<OwnerReport>(), [readError, setReadError] = useState<ContentFailure>();
  const loadedCount = useRef(20);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError("");
    async function load() {
      const collected = new Map<string, OwnerReport>(); let cursor: string | undefined;
      do {
        const page = await api.ownerReports(cursor, controller.signal); if (controller.signal.aborted) return;
        page.items.forEach(item => collected.set(item.id, item)); cursor = page.nextCursor;
        if (!page.items.length) break;
      } while (cursor && collected.size < loadedCount.current && !controller.signal.aborted);
      if (!controller.signal.aborted) { setRows([...collected.values()]); setCursor(cursor); }
    }
    void load().catch(failure => { if (!controller.signal.aborted) setError(errorMessage(failure)); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, revision, tick]);
  useEffect(() => {
    if (loading) return; let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { clearTimeout(timer); if (!document.hidden) timer = setTimeout(() => { if (!document.hidden) setTick(value => value + 1); }, 15000); };
    schedule(); document.addEventListener("visibilitychange", schedule);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [loading, tick]);
  useEffect(() => {
    setSelected(old => old?.id === jobId ? old : undefined); setReadError(undefined); if (!jobId) return;
    const controller = new AbortController();
    api.ownerReport(jobId, controller.signal).then(job => { if (!controller.signal.aborted) {
      if (conversationId && job.conversationId !== conversationId) { setSelected(undefined); setReadError(contentFailure({ status: 404 })); } else setSelected(job);
    } }).catch(failure => { if (!controller.signal.aborted) { setSelected(undefined); setReadError(contentFailure(failure)); } });
    return () => controller.abort();
  }, [api, conversationId, jobId, revision, tick]);
  const moreController = useRef<AbortController | undefined>(undefined), alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; moreController.current?.abort(); }; }, []);
  async function more() {
    if (loading || !cursor) return; const controller = new AbortController(); moreController.current = controller; setLoading(true); setError("");
    try { const page = await api.ownerReports(cursor, controller.signal); if (!alive.current || controller.signal.aborted) return; setRows(old => { const next = [...old, ...page.items.filter(job => !old.some(item => item.id === job.id))]; loadedCount.current = Math.max(20, next.length); return next; }); setCursor(page.nextCursor); }
    catch (failure) { if (alive.current && !controller.signal.aborted) setError(errorMessage(failure)); } finally { if (alive.current && !controller.signal.aborted) setLoading(false); }
  }
  const visible = rows.filter(job => !deletedReports.has(job.reportId ?? job.id));
  return <div className={"wb-conversation-split wb-overview-split" + (jobId ? " wb-reader-open" : "")}>
    <section className="wb-overview" aria-label="本人报告总览">
      <header className="wb-conversation-heading"><div><span className="wb-meta">全部项目与独立对话</span><h2>报告总览</h2></div><button className="wb-icon-button" aria-label="刷新报告总览" onClick={() => setTick(value => value + 1)}><RefreshCw size={17} aria-hidden="true" /></button></header>
      <div className="wb-overview-body"><p className="wb-meta">直接阅读本人在线报告 · 已载入 {visible.length} 份{cursor ? "，还有更多" : ""}</p>
        {loading && <Notice>正在读取本人报告…</Notice>}{error && <Notice error>{error}<button onClick={() => setTick(value => value + 1)}>重新读取报告总览</button></Notice>}
        {!loading && !error && !visible.length && <div className="wb-conversation-empty"><FileText size={26} aria-hidden="true" /><h3>暂无在线报告</h3><p>报告生成后会出现在这里。</p></div>}
        <ul className="wb-report-overview-list">{visible.map(job => {
          const labels = qualityLabels({ ...job, reviewOutcome: job.quality?.reviewOutcome ?? job.reviewOutcome, synthesisOutcome: job.quality?.synthesisOutcome ?? job.synthesisOutcome });
          return <li key={job.id}><button className="wb-overview-report" aria-pressed={job.id === jobId} title={job.query} onClick={() => onOpen(job.conversationId || "", job.id)}><FileText size={19} aria-hidden="true" /><span className="wb-overview-report-text"><strong>{reportJobTitle(job)}</strong><span>{job.projectName || "不加入项目"} · {job.conversationName || "来源对话历史已清理"}</span><span>报告 #{job.number} · 文件已生成{labels.length > 0 && " · " + labels.join(" · ")}</span></span><time dateTime={job.completedAt ?? job.createdAt}>{listDateText(job.completedAt ?? job.createdAt)}</time></button>{job.conversationId && <button className="wb-overview-source" aria-label={"来源对话：" + job.conversationName + " · 报告 #" + job.number} onClick={() => onSource(job.conversationId!, job.id)}>来源对话</button>}</li>;
        })}</ul>
        {cursor && <button disabled={loading} onClick={() => void more()}>加载更多报告</button>}
        <p className="wb-meta">本人可在线阅读30天。到期报告仍可在<button className="wb-text-button" onClick={onArchives}>已归档报告</button>中管理。</p>
      </div>
    </section>
    {jobId && <WorkbenchReportPanel returnLabel="返回总览" api={api} available={available} job={selected} jobId={jobId} error={readError} context={selected ? (selected.projectName || "不加入项目") + " · " + (selected.conversationName || "来源对话历史已清理") : "本人报告"}
      deleted={deletedReports.has(selected?.reportId ?? jobId)} onClose={onClose} onSource={selected?.conversationId ? () => onSource(selected.conversationId!, jobId) : undefined} onRetry={() => setTick(value => value + 1)} />}
  </div>;
}
