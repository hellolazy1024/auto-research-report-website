import { useCallback, type ReactNode } from "react";
import { ResearchProgress } from "./ResearchQuery";
import type { WorkbenchApi, Job } from "./workbench-api";
import { Notice, dateText, generationWait, pending, workbenchStageLabels } from "./workbench-ui";
import { qualityLabels, reviewLabel, synthesisLabel } from "./workbench-quality";
import WorkbenchReportFiles, { type ReportFileReader, type ReportFormat } from "./WorkbenchReportFiles";
import { archivedReportNotice, purgePendingNotice, useReportDeadline } from "./workbench-retention";

import WorkbenchStructuredReport, { type WorkbenchStructuredReportProps } from "./WorkbenchStructuredReport";
import type { StructuredReportDocument } from "./workbench-report-model";

export type ReportDualView = Omit<WorkbenchStructuredReportProps, "report" | "archived"> & {
  viewMode: "sandbox" | "structured";
  onViewModeChange: (mode: "sandbox" | "structured") => void;
  canStructured: boolean;
  structuredReport: StructuredReportDocument | null;
  structuredLoading: boolean;
  structuredError: string;
  onRetryStructured: () => void;
  serverArchived?: boolean;
  serverDeleted?: boolean;
};

export default function WorkbenchReport({ api, job, available, readReport, enforceDeadline = true, formats, readAllowed = true, actions, dualView }: {
  api: WorkbenchApi; job: Job; available: boolean; readReport?: ReportFileReader;
  enforceDeadline?: boolean; formats?: ReportFormat[]; readAllowed?: boolean; actions?: ReactNode; dualView?: ReportDualView;
}) {
  const info = job.quality, coverage = job.coverage;
  const quality = { ...job, reviewOutcome: info?.reviewOutcome ?? job.reviewOutcome ?? job.reviewStatus,
    synthesisOutcome: info?.synthesisOutcome ?? job.synthesisOutcome ?? job.synthesisStatus };
  const labels = qualityLabels(quality);
  const readFile = useCallback<ReportFileReader>((format, signal) => readReport ? readReport(format, signal) : api.report(job.studyId, job.id, format, signal), [api, job.id, job.studyId, readReport]);
  const fileFormats = formats ?? (["html", "pdf", "json"] as const).filter(format => !!job.report?.[format]);
  const hasFiles = job.deleteState !== "pending" && job.deleteState !== "complete" && !(enforceDeadline && job.reportExpired) && fileFormats.length > 0;
  const readableUntil = job.userReadableUntil ?? job.reportExpiresAt;
  const timedOut = useReportDeadline(readableUntil, !!dualView && enforceDeadline);
  const effectiveArchived = !!dualView?.serverArchived || (enforceDeadline && (timedOut || !!job.reportExpired));
  const effectiveDeleted = !!dualView?.serverDeleted || job.deleteState === "pending" || job.deleteState === "complete";
  const readableUntilMs = readableUntil ? Date.parse(readableUntil) : NaN;
  const remainingHours = Number.isFinite(readableUntilMs) ? Math.max(0, Math.ceil((readableUntilMs - Date.now()) / 3600000)) : null;
  const structured = dualView && <>
    {effectiveArchived || effectiveDeleted ? actions && <div className="wb-actions wb-report-toolbar" role="group" aria-label="报告操作">{actions}</div>
      : <WorkbenchReportFiles id={job.reportId ?? job.id} formats={fileFormats} readFile={readFile} readableUntil={readableUntil} enforceDeadline={enforceDeadline} readAllowed={readAllowed} available={available} actions={actions} previewEnabled={false} />}
    {effectiveDeleted ? <Notice>报告已删除，内容不可再读。</Notice>
      : effectiveArchived ? <Notice>{archivedReportNotice}</Notice>
      : dualView.structuredLoading ? <Notice>正在按需加载结构化报告正文…</Notice>
      : dualView.structuredError ? <Notice error>{dualView.structuredError}<button type="button" onClick={dualView.onRetryStructured}>重试加载结构化报告</button></Notice>
      : dualView.structuredReport ? <WorkbenchStructuredReport
          report={dualView.structuredReport}
          highlights={dualView.highlights}
          activeSectionPointer={dualView.activeSectionPointer}
          scrollToActiveSection={dualView.scrollToActiveSection}
          activeNoteId={dualView.activeNoteId}
          canWriteNotes={dualView.canWriteNotes}
          noteBusy={dualView.noteBusy}
          noteCountBySection={dualView.noteCountBySection}
          onSelectHighlight={dualView.onSelectHighlight}
          onCreateHighlight={dualView.onCreateHighlight}
          onSelectionDismiss={dualView.onSelectionDismiss}
          onSelectionIntentReset={dualView.onSelectionIntentReset}
          onAskSection={dualView.onAskSection}
          onAskSelection={dualView.onAskSelection}
          onDeriveResearch={dualView.onDeriveResearch}
          onOpenSectionNotes={dualView.onOpenSectionNotes}
        />
      : <Notice>尚无可用的结构化报告内容。</Notice>}
  </>;
  return <div className="wb-reader">
    {dualView && <div className="wb-outline-actions">
      <span className="wb-retention-countdown" data-expiring={remainingHours !== null && remainingHours <= 24}>{effectiveArchived ? "原文已满 30 天归档" : remainingHours === null ? "在线期限未提供" : `距 30 天在线截止剩余 ${Math.floor(remainingHours / 24)} 天 ${remainingHours % 24} 小时`}</span>
      <details className="wb-report-tools"><summary>阅读选项</summary><div className="wb-view-switch" role="group" aria-label="原文阅读视图">
        <button type="button" className="wb-view-switch-btn" aria-pressed={dualView.viewMode === "sandbox"} onClick={() => dualView.onViewModeChange("sandbox")}>查看原版</button>
        <button type="button" className="wb-view-switch-btn" aria-pressed={dualView.viewMode === "structured"} disabled={!dualView.canStructured || effectiveArchived || effectiveDeleted} onClick={() => dualView.onViewModeChange("structured")}>阅读与笔记</button>
      </div></details>
    </div>}
    {dualView && (dualView.viewMode === "structured" || effectiveArchived || effectiveDeleted) ? structured : <>
    {!hasFiles && actions && <div className="wb-actions wb-report-toolbar" role="group" aria-label="报告操作">{actions}</div>}
    {job.deleteState === "pending" ? <Notice>{purgePendingNotice}</Notice> : job.deleteState === "complete" ? <Notice>报告已删除。</Notice>
      : enforceDeadline && job.reportExpired ? <Notice>{archivedReportNotice}</Notice>
      : fileFormats.length ? <WorkbenchReportFiles id={job.reportId ?? job.id} formats={fileFormats} readFile={readFile} readableUntil={job.userReadableUntil ?? job.reportExpiresAt} enforceDeadline={enforceDeadline} readAllowed={readAllowed} available={available} actions={actions} />
      : <Notice>{pending(job) ? generationWait : job.status === "failed" ? "本次生成失败，请返回本研究查看重试操作。" : "尚无可用报告文件，请刷新记录或联系管理员。"}</Notice>}
    </>}
    <details className="wb-report-tools"><summary>报告信息</summary><section className="wb-report-details" aria-label="报告信息"><p>{job.query}</p><dl className="wb-metadata"><div><dt>资料检索范围</dt><dd>本次选择：最近 {job.days} 天
      {coverage && (coverage.startDate || coverage.endDate) ? <span className="wb-report-range">报告记录：{coverage.startDate ? <time dateTime={coverage.startDate}>{coverage.startDate}</time> : "开始日期未提供"} 至 {coverage.endDate ? <time dateTime={coverage.endDate}>{coverage.endDate}</time> : "结束日期未提供"}（北京时间）</span>
        : <span className="wb-report-range">目录未提供实际起止日期。</span>}</dd></div>
    {job.createdAt && <div><dt>提交时刻</dt><dd>{dateText(job.createdAt)}</dd></div>}<div><dt>{job.status === "complete" ? "生成时刻" : "结束时刻"}</dt><dd>{dateText(job.completedAt)}</dd></div>
    <div><dt>审查状态</dt><dd>{reviewLabel(quality.reviewOutcome)}</dd></div><div><dt>证据与综合</dt><dd>{synthesisLabel(quality.synthesisOutcome)}</dd></div>
    <div><dt>本人在线截止</dt><dd>{dateText(job.userReadableUntil ?? job.reportExpiresAt)}</dd></div></dl>
    {job.status === "complete" && (labels.length > 0 || !!info?.issues.length || info?.issuesTruncated) && <section className="wb-report-quality" aria-label="报告质量说明"><h4>报告中的质量说明</h4>
      {labels.length > 0 && <p>{labels.join(" · ")}</p>}
      {info?.issues.length ? <ul>{info.issues.map((issue, index) => <li key={index}>{issue.claim && <p>相关表述：{issue.claim}</p>}<p>{issue.reason}</p>{issue.sourceIds.length > 0 && <p className="wb-meta">来源编号：{issue.sourceIds.join("、")}</p>}</li>)}</ul>
        : <p className="wb-meta">目录未提供具体问题或依据。</p>}
      {info?.issuesTruncated && <p className="wb-meta">部分质量说明已省略。</p>}
    </section>}
    {job.status !== "complete" ? <ResearchProgress job={job} /> : !!job.stageHistory?.length && <details className="wb-report-stages"><summary>执行阶段记录</summary><ol>{job.stageHistory.map((stage, index) => <li key={index}>{workbenchStageLabels[stage] ?? "阶段未提供"}</li>)}</ol></details>}
    </section></details>
  </div>;
}
