import { useEffect, useRef, useState, type ReactNode } from "react";
import { AgentApiError } from "./workbench-agent-contracts";
import { localFileError, type WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileContext, LocalFileSegment } from "./workbench-local-files-types";

/** The collapsed panel neither fetches nor renders parsed excerpts. Each expansion reauthorizes its reads. */
export default function WorkbenchLocalPdfDetails({ api, fileId, context, parseVersion, page, active, renderSegment, onUnavailable }: {
  api: WorkbenchLocalFilesApi; fileId: string; context: LocalFileContext; parseVersion: string; page: number; active: boolean;
  renderSegment: (segment: LocalFileSegment) => ReactNode; onUnavailable: (cause: unknown) => void;
}) {
  const [open, setOpen] = useState(false), [segments, setSegments] = useState<LocalFileSegment[]>();
  const [loading, setLoading] = useState(false), [error, setError] = useState(""), [revision, setRevision] = useState(0);
  const denied = useRef(onUnavailable); denied.current = onUnavailable;
  const contextKey = JSON.stringify(context);
  useEffect(() => {
    if (!open || !active) return;
    const controller = new AbortController(); setLoading(true); setError(""); setSegments(undefined);
    void (async () => {
      const group: LocalFileSegment[] = [];
      let offset = 0;
      // Published PDF units (including partial retries) are ordered by physical page.
      // The current API paginates by ordinal; read only the prefix needed to finish this page's group.
      for (;;) {
        const batch = await api.content(fileId, JSON.parse(contextKey), { parseVersion, limit: 100, offset }, controller.signal);
        if (controller.signal.aborted) return;
        group.push(...batch.segments.filter(segment => segment.location?.kind === "pdf" && segment.location.page === page));
        offset += batch.segments.length;
        if (offset >= batch.total || !batch.segments.length || batch.segments.some(segment => segment.location?.kind === "pdf" && segment.location.page > page)) break;
      }
      setSegments(group);
    })().catch(cause => {
      if (controller.signal.aborted) return;
      if (cause instanceof AgentApiError && ([401, 403, 404, 410].includes(cause.status) || ["source_deleted", "location_unavailable"].includes(cause.code))) denied.current(cause);
      else setError(localFileError(cause));
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, fileId, contextKey, parseVersion, page, open, active, revision]);
  return <details className="wb-local-parsed-details" onToggle={event => {
    const next = event.currentTarget.open;
    if (next !== open) { setSegments(undefined); setError(""); setLoading(next); setOpen(next); }
  }}>
    <summary>查看解析内容</summary>
    {open && active && <>
      <p>以下为第 {page} 页的解析内容；OCR 转写与 AI 图像说明分别标明。</p>
      {loading && <p role="status">正在读取解析内容…</p>}
      {error && <p role="alert">{error}<button type="button" onClick={() => setRevision(value => value + 1)}>重试读取解析内容</button></p>}
      {!loading && !error && segments?.length === 0 && <p>本页暂无可用解析内容，可核对上方原页。</p>}
      {!loading && !error && segments?.map(renderSegment)}
    </>}
  </details>;
}
