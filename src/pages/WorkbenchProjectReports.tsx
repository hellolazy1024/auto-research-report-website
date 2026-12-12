import { useState } from "react";
import { FileText, Search } from "lucide-react";
import type { Job, WorkbenchApi } from "./workbench-api";
import WorkbenchArchives from "./WorkbenchArchives";
import { archivedReportNotice } from "./workbench-retention";
import { reportJobTitle } from "./workbench-report-presentation";

export default function WorkbenchProjectReports({ api, projectId, jobs, status, onRetry, available, onOpen, onDeleted }: {
  status?: "loading" | "error" | "ready"; onRetry?: () => void;
  api: WorkbenchApi; projectId: string | null; jobs: Job[]; available: boolean; onOpen: (id: string) => void; onDeleted: (id: string) => void;
}) {
  const [tab, setTab] = useState<"online" | "archived">("online"), [search, setSearch] = useState("");
  const query = search.trim().toLocaleLowerCase(), now = Date.now();
  const reports = jobs.filter(job => job.status === "complete" && !job.reportExpired && job.deleteState !== "complete" && job.deleteState !== "pending"
    && (!job.userReadableUntil || Date.parse(job.userReadableUntil) > now)
    && (!query || [job.query, reportJobTitle(job)].some(label => label?.toLocaleLowerCase().includes(query))))
    .sort((a, b) => Date.parse(b.completedAt || b.createdAt) - Date.parse(a.completedAt || a.createdAt));
  return <div className="wb-project-reports">
    <div className="wb-project-report-controls"><div role="group" aria-label="报告范围"><button aria-pressed={tab === "online"} onClick={() => setTab("online")}>在线</button><button aria-pressed={tab === "archived"} onClick={() => setTab("archived")}>已归档</button></div>
      <label className="wb-agent-search"><Search size={15} aria-hidden="true" /><input type="search" aria-label={tab === "online" ? "搜索报告名称" : "搜索项目或报告编号"} placeholder={tab === "online" ? "搜索报告名称" : "搜索项目或报告编号"} value={search} onChange={event => setSearch(event.target.value)} /></label></div>
    {tab === "online" && status === "error" && <div role="alert">项目报告列表同步失败。 {onRetry && <button disabled={!available} onClick={onRetry}>重试同步</button>}</div>}
    {tab === "online" && status === "loading" && <p role="status">正在同步项目报告…</p>}
    <div className="wb-project-report-list">
      {tab === "archived" ? <><p className="wb-agent-meta">{archivedReportNotice}</p><WorkbenchArchives key={projectId || "all"} api={api} available={available} studyId={projectId || undefined} filterText={search} onDeleteConfirmed={onDeleted} /></>
        : reports.length ? <ul>{reports.map(job => {
          const title = reportJobTitle(job);
          return <li key={job.id}><button aria-label={`报告 #${job.number} · ${title}`} title={job.query} onClick={() => onOpen(job.id)}>
            <FileText size={18} aria-hidden="true" /><span><strong>{title}</strong>
              <small>报告 #{job.number} · {new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", month: "long", day: "numeric" }).format(new Date(job.completedAt || job.createdAt))}
                {job.userReadableUntil && ` · 剩余 ${Math.max(0, Math.ceil((Date.parse(job.userReadableUntil) - now) / 86400000))} 天`}</small>
            </span></button></li>;
        })}</ul>
          : status !== "loading" && status !== "error" && <div className="wb-conversation-empty"><FileText size={28} aria-hidden="true" /><h3>{query ? "没有匹配的报告" : "尚未生成报告"}</h3><p>{projectId ? "本项目的深度研究报告会保留在这里。" : "选择项目，查看该项目的报告。"}</p></div>}
    </div>
  </div>;
}
