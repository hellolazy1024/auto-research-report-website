import { useState } from "react";
import { FileText, Search } from "lucide-react";
import type { Job, WorkbenchApi } from "./workbench-api";
import WorkbenchArchives from "./WorkbenchArchives";
import { archivedReportNotice } from "./workbench-retention";

export default function WorkbenchProjectReports({ api, projectId, jobs, available, onOpen, onDeleted }: {
  api: WorkbenchApi; projectId: string | null; jobs: Job[]; available: boolean; onOpen: (id: string) => void; onDeleted: (id: string) => void;
}) {
  const [tab, setTab] = useState<"online" | "archived">("online"), [search, setSearch] = useState("");
  const query = search.trim().toLocaleLowerCase(), now = Date.now();
  const reports = jobs.filter(job => job.status === "complete" && !job.reportExpired && job.deleteState !== "complete" && job.deleteState !== "pending"
    && (!job.userReadableUntil || Date.parse(job.userReadableUntil) > now) && (!query || job.query?.toLocaleLowerCase().includes(query)))
    .sort((a, b) => Date.parse(b.completedAt || b.createdAt) - Date.parse(a.completedAt || a.createdAt));
  return <div className="wb-project-reports">
    <div className="wb-project-report-controls"><div role="group" aria-label="报告范围"><button aria-pressed={tab === "online"} onClick={() => setTab("online")}>在线</button><button aria-pressed={tab === "archived"} onClick={() => setTab("archived")}>已归档</button></div>
      <label className="wb-agent-search"><Search size={15} aria-hidden="true" /><input type="search" aria-label={tab === "online" ? "搜索报告名称" : "搜索项目或报告编号"} placeholder={tab === "online" ? "搜索报告名称" : "搜索项目或报告编号"} value={search} onChange={event => setSearch(event.target.value)} /></label></div>
    <div className="wb-project-report-list">
      {tab === "archived" ? <><p className="wb-agent-meta">{archivedReportNotice}</p><WorkbenchArchives key={projectId || "all"} api={api} available={available} studyId={projectId || undefined} filterText={search} onDeleteConfirmed={onDeleted} /></>
        : reports.length ? <ul>{reports.map(job => <li key={job.id}><button aria-label={`报告 #${job.number} · ${job.query}`} onClick={() => onOpen(job.id)}><FileText size={18} aria-hidden="true" /><span><strong>{job.query}</strong><small>{new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", month: "long", day: "numeric" }).format(new Date(job.completedAt || job.createdAt))}
          {job.userReadableUntil && ` · 剩余 ${Math.max(0, Math.ceil((Date.parse(job.userReadableUntil) - now) / 86400000))} 天`}</small></span></button></li>)}</ul>
          : <div className="wb-conversation-empty"><FileText size={28} aria-hidden="true" /><h3>{query ? "没有匹配的报告" : "尚未生成报告"}</h3><p>{projectId ? "本项目的深度研究报告会保留在这里。" : "选择项目，查看该项目的报告。"}</p></div>}
    </div>
  </div>;
}
