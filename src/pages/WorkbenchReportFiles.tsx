import { useEffect, useRef, useState, type ReactNode } from "react";
import { WorkbenchError, isAbort } from "./workbench-api";
import WorkbenchContentState, { contentFailure, type ContentFailure } from "./WorkbenchContentState";
import { Notice } from "./workbench-ui";
import { deadlineReached, useReportDeadline } from "./workbench-retention";
export type ReportFormat = "html" | "pdf" | "json";
export type ReportFileReader = (format: ReportFormat, signal?: AbortSignal) => Promise<Blob>;

/** The caller supplies an authorized same-origin reader, never a disk path or arbitrary URL. */
type ReportFilesProps = {
  id: string; formats: ReportFormat[]; readFile: ReportFileReader; readableUntil?: string;
  enforceDeadline?: boolean; readAllowed?: boolean; available: boolean; actions?: ReactNode;
  previewEnabled?: boolean;
};
export default function WorkbenchReportFiles(props: ReportFilesProps) {
  return <ReportFiles key={`${props.id}:${props.enforceDeadline !== false}`} {...props} />;
}
function ReportFiles({ id, formats, readFile, readableUntil, enforceDeadline = true, readAllowed = true, available, actions, previewEnabled = true }: ReportFilesProps) {
  const timedOut = useReportDeadline(readableUntil, enforceDeadline);
  const [serverArchived, setServerArchived] = useState(false), serverExpiry = useRef(false);
  const expired = timedOut || serverArchived;
  const [preview, setPreview] = useState(""), [previewContent, setPreviewContent] = useState(""), [error, setError] = useState<ContentFailure>(), [busy, setBusy] = useState(false), [attempt, setAttempt] = useState(0);
  const [failedFormat, setFailedFormat] = useState<ReportFormat | null>(null);
  const alive = useRef(true), download = useRef<AbortController | undefined>(undefined);
  const html = formats.includes("html");
  const expiredNow = () => enforceDeadline && (serverExpiry.current || deadlineReached(readableUntil));
  function failureMessage(failure: unknown, format: ReportFormat | null = null) {
    if (enforceDeadline && failure instanceof WorkbenchError && failure.code === "report_archived") { serverExpiry.current = true; setServerArchived(true); setFailedFormat(null); return; }
    setFailedFormat(format); setError(contentFailure(failure));
  }
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; download.current?.abort(); };
  }, []);
  useEffect(() => { if (expired || !readAllowed) download.current?.abort(); }, [expired, readAllowed]);
  useEffect(() => {
    setPreview(""); setPreviewContent(""); setError(undefined); setFailedFormat(null);
    if (expired || !readAllowed || !html || !previewEnabled) return;
    const controller = new AbortController(); let url = "";
    readFile("html", controller.signal).then(async blob => {
      if (controller.signal.aborted || expiredNow()) return;
      const text = await blob.text();
      if (controller.signal.aborted || expiredNow()) return;
      const policy = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">`;
      url = URL.createObjectURL(new Blob([policy, text], { type: "text/html;charset=utf-8" })); setPreviewContent(policy + text); setPreview(url);
    }).catch(failure => { if (!controller.signal.aborted && !isAbort(failure)) failureMessage(failure); });
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [id, readFile, readableUntil, enforceDeadline, expired, readAllowed, html, previewEnabled, attempt]);
  async function save(format: ReportFormat) {
    if (busy || !available || !readAllowed || expiredNow() || !formats.includes(format)) return;
    const controller = new AbortController(); download.current = controller; setBusy(true); setError(undefined); setFailedFormat(null);
    try {
      const blob = await readFile(format, controller.signal);
      if (!alive.current || controller.signal.aborted || expiredNow()) return;
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = `report-${id}.${format}`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) { if (alive.current && !controller.signal.aborted && !isAbort(failure)) failureMessage(failure, format); }
    finally { if (alive.current) setBusy(false); if (download.current === controller) download.current = undefined; }
  }
  const navigation = actions && <div className="wb-actions wb-report-toolbar" role="group" aria-label="报告操作">{actions}</div>;
  if (enforceDeadline && (!readableUntil || !Number.isFinite(Date.parse(readableUntil)))) return <>{navigation}<Notice>报告在线期限尚未提供，请刷新记录后再读取。</Notice></>;
  if (expired) return <>{navigation}<WorkbenchContentState failure={contentFailure({ status: 410 })} /></>;
  if (!readAllowed || !formats.length) return <>{navigation}<Notice>报告文件不可用，请刷新记录或联系管理员。</Notice></>;
  return <>
    <details className="wb-report-tools"><summary aria-label="更多报告操作" title="更多报告操作">更多报告操作</summary><div className="wb-actions wb-report-toolbar" role="group" aria-label="报告操作">{actions}<div className="wb-report-downloads" role="group" aria-label="报告格式下载">{formats.map(format => <button key={format} disabled={busy || !available} onClick={() => void save(format)}>下载 {format.toUpperCase()}</button>)}</div></div></details>
    {previewEnabled && !formats.includes("pdf") && html && <p className="wb-muted">PDF 暂不可用，HTML 仍可阅读和下载。</p>}
    {previewEnabled && (preview ? <iframe title="当前报告预览" src={preview} srcDoc={previewContent} sandbox="allow-popups allow-popups-to-escape-sandbox" referrerPolicy="no-referrer" /> : html && !error && <Notice>正在读取报告正文…</Notice>)}
    {error && <WorkbenchContentState failure={error} onRetry={available && !busy ? () => failedFormat ? void save(failedFormat) : setAttempt(value => value + 1) : undefined} retryLabel={failedFormat ? `重试下载 ${failedFormat.toUpperCase()}` : "重新读取报告"} />}
  </>;
}
