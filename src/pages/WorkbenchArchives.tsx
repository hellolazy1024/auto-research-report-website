import { useEffect, useRef, useState } from "react";
import { WorkbenchError, errorMessage, isAbort, type ArchivedReport, type DeleteReceipt, type WorkbenchApi } from "./workbench-api";
import WorkbenchArchiveDirectory, { type ArchiveDeletionEntry } from "./WorkbenchArchiveDirectory";
import { ConfirmDialog, Notice } from "./workbench-ui";
import { deadlineReached, purgePendingNotice, reportDeletionScope, useReportDeadline } from "./workbench-retention";
type Removal = DeleteReceipt | { reportId: string; deleteState: "unknown" };
export default function WorkbenchArchives({ api, available, onDeleteConfirmed, studyId, filterText = "" }: { api: WorkbenchApi; available: boolean; onDeleteConfirmed: (id: string) => void; studyId?: string; filterText?: string }) {
  const [reports, setReports] = useState<ArchivedReport[]>([]), [cursor, setCursor] = useState<string>(), [loading, setLoading] = useState(true), [error, setError] = useState(""), [revision, setRevision] = useState(0);
  const [selection, setSelection] = useState<ArchiveDeletionEntry>(), [busy, setBusy] = useState(false), [results, setResults] = useState<Record<string, Removal>>({});
  const alive = useRef(true), epoch = useRef(0), pageController = useRef<AbortController | undefined>(undefined);
  useEffect(() => { alive.current = true; return () => { alive.current = false; epoch.current++; pageController.current?.abort(); }; }, []);
  useEffect(() => {
    const controller = new AbortController(), current = ++epoch.current; pageController.current = controller;
    if (!available) { setLoading(false); return () => controller.abort(); }
    setLoading(true); setError("");
    api.archives(undefined, studyId, controller.signal).then(page => { if (!controller.signal.aborted && current === epoch.current) { setReports(page.items); setCursor(page.nextCursor); } })
      .catch(failure => { if (!controller.signal.aborted && current === epoch.current && !isAbort(failure)) setError(errorMessage(failure)); })
      .finally(() => { if (!controller.signal.aborted && current === epoch.current) setLoading(false); });
    return () => controller.abort();
  }, [api, available, revision, studyId]);
  async function more() {
    if (!cursor || loading || !available) return; const controller = new AbortController(), current = epoch.current; pageController.current = controller; setLoading(true); setError("");
    try { const page = await api.archives(cursor, studyId, controller.signal); if (!controller.signal.aborted && current === epoch.current) { setReports(old => [...old.filter(row => !page.items.some(next => next.reportId === row.reportId)), ...page.items]); setCursor(page.nextCursor); } }
    catch (failure) { if (!controller.signal.aborted && current === epoch.current && !isAbort(failure)) setError(errorMessage(failure)); }
    finally { if (!controller.signal.aborted && current === epoch.current) setLoading(false); }
  }
  async function remove(id: string) {
    if (busy || !available) return; setBusy(true); setError("");
    try {
      const receipt = await api.deleteArchive(id); if (!alive.current) return;
      epoch.current++; pageController.current?.abort();
      onDeleteConfirmed(id); setResults(old => ({ ...old, [id]: receipt })); setSelection(undefined);
      if (receipt.deleteState === "complete") setReports(old => old.filter(row => row.reportId !== id));
      else setReports(old => old.map(row => row.reportId === id ? { ...row, deleteState: "pending" } : row));
      setRevision(value => value + 1);
    } catch (failure) {
      if (!alive.current || isAbort(failure)) return;
      if (failure instanceof WorkbenchError && failure.uncertain) setResults(old => ({ ...old, [id]: { reportId: id, deleteState: "unknown" } }));
      else setError(errorMessage(failure));
      setSelection(undefined);
    } finally { if (alive.current) setBusy(false); }
  }
  // The shared deletion API can also contain online reports; this view is the archive directory.
  const nextDeadline = reports.filter(row => !deadlineReached(row.userReadableUntil)).map(row => row.userReadableUntil).sort()[0];
  useReportDeadline(nextDeadline);
  const rows: ArchiveDeletionEntry[] = reports.filter(row => (!filterText.trim() || `${row.studyName || ""} ${row.number}`.toLocaleLowerCase().includes(filterText.trim().toLocaleLowerCase())) && row.deleteState !== "complete" && results[row.reportId]?.deleteState !== "complete"
    && (row.deleteState === "pending" || !!row.archivedAt || deadlineReached(row.userReadableUntil))).map(row => ({ id: row.reportId, studyId: row.studyId, studyName: row.studyName, number: row.number,
    finishedAt: row.finishedAt, readableUntil: row.userReadableUntil, archivedAt: row.archivedAt,
    deleting: row.deleteState === "pending" || results[row.reportId]?.deleteState === "pending", deletionUncertain: results[row.reportId]?.deleteState === "unknown" }));
  return <>
    {Object.values(results).map(result => <Notice key={result.reportId} error={result.deleteState === "unknown"}>
      {result.deleteState === "complete" ? "删除及文件清理已完成。" : result.deleteState === "pending" ? purgePendingNotice : "删除结果尚未确认；检查将沿用原报告和同一删除操作。"}
      {result.deleteState !== "complete" && <button disabled={!available || busy} onClick={() => void remove(result.reportId)}>{result.deleteState === "unknown" ? "检查删除结果" : "检查清理状态"}</button>}
    </Notice>)}
    <WorkbenchArchiveDirectory entries={rows} hasMore={!!cursor} loading={loading} available={available && !busy} error={error} onRefresh={() => setRevision(value => value + 1)} onMore={() => void more()} onDelete={setSelection} />
    {selection && <ConfirmDialog title="删除归档报告" busy={busy} onCancel={() => setSelection(undefined)} onConfirm={() => void remove(selection.id)}>
      <p>{selection.studyName || "原研究"} · #{selection.number}</p><p>{reportDeletionScope}</p><p>已登记的用量和必要删除事实保留。</p>
    </ConfirmDialog>}
  </>;
}
