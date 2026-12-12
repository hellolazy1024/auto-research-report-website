import { useEffect, useRef, useState } from "react";
import { getDocument, GlobalWorkerOptions, PDFDataRangeTransport } from "pdfjs-dist";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { AgentApiError } from "./workbench-agent-contracts";
import type { LocalFileContext, LocalFileLocation, LocalFileReaderMetadata } from "./workbench-local-files-types";
import { localFileError, type WorkbenchLocalFilesApi } from "./workbench-local-files-api";

GlobalWorkerOptions.workerSrc = workerUrl;
type PdfLocation = Extract<LocalFileLocation, { kind: "pdf" }>;
type PdfFile = Pick<LocalFileReaderMetadata, "fileId" | "byteLength" | "parseVersion"> & ({ totalPages: number } | { coverage: { totalPages: number } });
type OpenPdf = { api: WorkbenchLocalFilesApi; source: string; document: PDFDocumentProxy; signal: AbortSignal; physicalPage?: number };
type PageResult = { opened: OpenPdf; page: number; requestedRotation: number | undefined; ratio: number; rotation: number; error?: string };

export function rotatedFileBox(location: PdfLocation): { left: number; top: number; width: number; height: number } | null {
  const w = location.pageWidth, h = location.pageHeight;
  if (!location.bbox || !w || !h || !Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return null;
  const [x0, y0, x1, y1] = location.bbox;
  if (!location.bbox.every(Number.isFinite) || x0 < 0 || y0 < 0 || x1 > w || y1 > h || x0 >= x1 || y0 >= y1) return null;
  const rotation = ((location.rotation ?? 0) % 360 + 360) % 360;
  let left = x0, top = y0, right = x1, bottom = y1, vw = w, vh = h;
  if (rotation === 90) { left = h - y1; right = h - y0; top = x0; bottom = x1; vw = h; vh = w; }
  else if (rotation === 180) { left = w - x1; right = w - x0; top = h - y1; bottom = h - y0; }
  else if (rotation === 270) { left = y0; right = y1; top = w - x1; bottom = w - x0; vw = h; vh = w; }
  else if (rotation !== 0) return null;
  // Percentages keep the crop-relative, top-left source geometry aligned at any CSS/canvas scale.
  return { left: left / vw * 100, top: top / vh * 100, width: (right - left) / vw * 100, height: (bottom - top) / vh * 100 };
}

type CachedPage = { api: WorkbenchLocalFilesApi; source: string; page: number; blob: Blob };
function unavailablePage(cause: unknown): boolean {
  return cause instanceof AgentApiError && ([401, 403, 404, 410].includes(cause.status) || ["source_deleted", "location_unavailable"].includes(cause.code));
}
function skipPrefetch(): boolean {
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string; downlink?: number } }).connection;
  return document.hidden || !!connection?.saveData || /^(slow-2g|2g|3g)$/.test(connection?.effectiveType || "")
    || (connection?.downlink !== undefined && connection.downlink <= 1);
}

export default function WorkbenchLocalPdfPage({ api, file, context, location, parseVersion, active = true, onUnavailable }: {
  api: WorkbenchLocalFilesApi; file: PdfFile; context: LocalFileContext; location: PdfLocation;
  parseVersion?: string; active?: boolean; onUnavailable: (cause: unknown) => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null), section = useRef<HTMLElement>(null), highlight = useRef<HTMLDivElement>(null);
  const rendering = useRef<RenderTask | undefined>(undefined), denied = useRef(onUnavailable);
  const cache = useRef<CachedPage | undefined>(undefined), stopDocument = useRef<(() => void) | undefined>(undefined);
  const [loaded, setLoaded] = useState<OpenPdf>(), [pageResult, setPageResult] = useState<PageResult>();
  const [failure, setFailure] = useState<{ api: WorkbenchLocalFilesApi; source: string; page?: number; message: string }>();
  const [rangeFallback, setRangeFallback] = useState<{ api: WorkbenchLocalFilesApi; source: string }>();
  denied.current = onUnavailable;
  const version = parseVersion ?? file.parseVersion ?? undefined;
  const totalPages = "totalPages" in file ? file.totalPages : file.coverage.totalPages;
  const contextKey = JSON.stringify(context), source = JSON.stringify([file.fileId, file.byteLength, contextKey, version]);
  const locationKey = JSON.stringify(location), pageNumber = location.page, requestedRotation = location.rotation;
  // Older callers without a parse version or the page API keep their controlled Range transport.
  const singlePage = !!version && typeof api.pdfPage === "function" && !(rangeFallback?.api === api && rangeFallback.source === source);
  const requestedDocumentPage = singlePage ? pageNumber : 0;
  const opened = active && loaded?.api === api && loaded.source === source && !loaded.signal.aborted
    && (loaded.physicalPage === undefined || loaded.physicalPage === pageNumber) ? loaded : undefined;

  // Only one spare page is kept, in this reader's memory and permission scope.
  useEffect(() => () => { cache.current = undefined; }, [api, source, active]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let task: PDFDocumentLoadingTask | undefined, pageRequestFinished = false;
    setLoaded(undefined); setFailure(undefined);
    const destroy = () => { controller.abort(); void task?.destroy().catch(() => undefined); };
    stopDocument.current = destroy;
    class PrivateRange extends PDFDataRangeTransport {
      requestDataRange(begin: number, end: number) {
        void api.originalRange(file.fileId, JSON.parse(contextKey), begin, Math.min(end, file.byteLength), controller.signal).then(async blob => {
          const data = new Uint8Array(await blob.arrayBuffer());
          if (!controller.signal.aborted) this.onDataRange(begin, data);
        }).catch(cause => {
          if (controller.signal.aborted) return;
          setFailure({ api, source, message: localFileError(cause) });
          destroy(); denied.current(cause);
        });
      }
      abort() { controller.abort(); }
    }
    void (async () => {
      if (singlePage) {
        const saved = cache.current;
        cache.current = undefined;
        let blob: Blob;
        if (saved?.api === api && saved.source === source && saved.page === requestedDocumentPage) {
          // Cached bytes never grant access: reauthorize before handing them to PDF.js.
          await api.checkPdfPage(file.fileId, JSON.parse(contextKey), requestedDocumentPage, version!, controller.signal);
          blob = saved.blob;
        } else blob = await api.pdfPage(file.fileId, JSON.parse(contextKey), requestedDocumentPage, version!, controller.signal);
        pageRequestFinished = true;
        if (controller.signal.aborted) return;
        const data = new Uint8Array(await blob.arrayBuffer());
        if (controller.signal.aborted) return;
        // This is a complete, independent one-page PDF; PDF.js has no original URL to fetch.
        task = getDocument({ data, disableRange: true, disableAutoFetch: true, disableStream: true, isEvalSupported: false, useSystemFonts: true });
      } else {
        cache.current = undefined;
        const range = new PrivateRange(file.byteLength, new Uint8Array(), true);
        task = getDocument({ range, length: file.byteLength, disableAutoFetch: true, disableStream: true, rangeChunkSize: 65536, isEvalSupported: false, useSystemFonts: true });
      }
      const document = await task.promise;
      if (controller.signal.aborted) return;
      if (singlePage && document.numPages !== 1) throw new AgentApiError("PDF 单页内容不可用，请重试。", "invalid_response", 502);
      setLoaded({ api, source, document, signal: controller.signal, ...(singlePage ? { physicalPage: requestedDocumentPage } : {}) });
    })().catch(cause => {
      if (controller.signal.aborted) return;
      // A completed 503 is the only page-endpoint response that permits original Range fallback.
      // End the page channel before starting the Range effect, so the two never download together.
      if (singlePage && !pageRequestFinished && cause instanceof AgentApiError && cause.status === 503) {
        destroy(); setRangeFallback({ api, source }); return;
      }
      setFailure({ api, source, ...(singlePage ? { page: requestedDocumentPage } : {}), message: cause instanceof AgentApiError ? localFileError(cause) : "PDF 无法读取，请重试或下载原件核对。" });
      destroy();
      if (unavailablePage(cause)) denied.current(cause);
    });
    return () => { destroy(); if (stopDocument.current === destroy) stopDocument.current = undefined; };
  }, [api, file.fileId, file.byteLength, contextKey, source, version, singlePage, requestedDocumentPage, active]);

  useEffect(() => {
    if (!opened) return;
    let cancelled = false, render: RenderTask | undefined;
    const target = canvas.current;
    setPageResult(undefined);
    void (async () => {
      const page = await opened.document.getPage(opened.physicalPage === undefined ? pageNumber : 1);
      if (cancelled || opened.signal.aborted || !target) return;
      // PDF.js must release the previous render before the same canvas can be used again.
      const previous = rendering.current;
      if (previous) { previous.cancel(); await previous.promise.catch(() => undefined); }
      if (cancelled || opened.signal.aborted) return;
      const viewport = page.getViewport({ scale: 1.3, rotation: requestedRotation ?? page.rotate });
      target.width = viewport.width; target.height = viewport.height;
      render = page.render({ canvas: target, viewport }); rendering.current = render;
      await render.promise;
      if (!cancelled && !opened.signal.aborted) setPageResult({ opened, page: pageNumber, requestedRotation, ratio: viewport.width / viewport.height, rotation: viewport.rotation });
    })().catch(() => {
      if (!cancelled && !opened.signal.aborted) setPageResult({ opened, page: pageNumber, requestedRotation, ratio: 1, rotation: 0, error: "PDF 目标页读取失败，请重试或下载原件核对。" });
    });
    return () => {
      cancelled = true; render?.cancel();
      if (target) { target.width = 0; target.height = 0; }
    };
  }, [opened, pageNumber, requestedRotation]);

  const currentPage = opened && pageResult?.opened === opened && pageResult.page === pageNumber && pageResult.requestedRotation === requestedRotation ? pageResult : undefined;
  const error = failure?.api === api && failure.source === source && (failure.page === undefined || failure.page === pageNumber) ? failure.message : currentPage?.error;
  const ready = !!currentPage && !error, loading = active && !error && !ready;
  const box = ready ? rotatedFileBox({ ...location, rotation: currentPage.rotation }) : null;
  useEffect(() => {
    if (!ready) return;
    const frame = requestAnimationFrame(() => {
      if (highlight.current) highlight.current.scrollIntoView?.({ block: "center" });
      else section.current?.scrollIntoView?.({ block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [ready, currentPage, locationKey]);

  useEffect(() => {
    if (!ready || !singlePage || !version || skipPrefetch()) return;
    const next = pageNumber < totalPages ? pageNumber + 1 : pageNumber > 1 ? pageNumber - 1 : undefined;
    if (!next || (cache.current?.api === api && cache.current.source === source && cache.current.page === next)) return;
    const controller = new AbortController();
    let secondFrame = 0, idle: number | undefined, timer: number | undefined;
    const prefetch = () => {
      if (controller.signal.aborted || skipPrefetch()) return;
      void api.pdfPage(file.fileId, JSON.parse(contextKey), next, version, controller.signal, "low").then(blob => {
        if (!controller.signal.aborted) cache.current = { api, source, page: next, blob };
      }).catch(cause => {
        if (controller.signal.aborted || !unavailablePage(cause)) return;
        cache.current = undefined; stopDocument.current?.(); setLoaded(undefined);
        setFailure({ api, source, message: localFileError(cause) }); denied.current(cause);
      });
    };
    // Give the highlighted page a paint, then start at most one neighbor during idle time.
    const firstFrame = requestAnimationFrame(() => {
      secondFrame = requestAnimationFrame(() => {
        if (window.requestIdleCallback) idle = window.requestIdleCallback(prefetch);
        else timer = window.setTimeout(prefetch, 200);
      });
    });
    return () => {
      controller.abort(); cancelAnimationFrame(firstFrame); cancelAnimationFrame(secondFrame);
      if (idle !== undefined) window.cancelIdleCallback(idle);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [api, source, contextKey, file.fileId, totalPages, pageNumber, version, singlePage, ready]);

  return <section ref={section} className="wb-file-pdf" aria-label={`PDF 第 ${pageNumber} 页`} aria-busy={loading}>
    {loading && <p role="status">正在优先渲染第 {pageNumber} 页…</p>}{error && <p role="alert">{error}</p>}
    <div className="wb-file-pdf-page" hidden={!!error} style={{ aspectRatio: currentPage?.ratio ?? 1, visibility: ready ? "visible" : "hidden" }}>
      <canvas ref={canvas} aria-label={`原件第 ${pageNumber} 页`} />
      {box && <div ref={highlight} className="wb-file-pdf-highlight" aria-label="引用原文区域" style={{ left: `${box.left}%`, top: `${box.top}%`, width: `${box.width}%`, height: `${box.height}%` }} />}
    </div>
  </section>;
}
