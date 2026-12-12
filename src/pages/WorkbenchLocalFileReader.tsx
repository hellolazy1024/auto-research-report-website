import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { ArrowLeft, Download } from "lucide-react";
import { AgentApiError, type NotesClientLike } from "./workbench-agent-contracts";
import type { LocalFileAnchor, LocalFileContext, LocalFileLocation, LocalFileReaderMetadata, LocalFileSegment } from "./workbench-local-files-types";
import { localFileError, type WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import PublicContentSelection from "./PublicContentSelection";
import WorkbenchLocalPdfDetails from "./WorkbenchLocalPdfDetails";
import PublicNotesDrawer from "./PublicNotesDrawer";
import { originalText, textSegmentRanges } from "./workbench-local-file-text";
import type { LocalFileNotesProps } from "./WorkbenchLocalFileNotes";
import type { OriginalTextSelection } from "./LocalFileContentSelection";
const PdfPage = lazy(() => import("./WorkbenchLocalPdfPage"));

export default function WorkbenchLocalFileReader({ api, notesApi, fileId, context, anchor, canWrite, onChanged, onBack, backLabel = "文件管理", active: visible = true }: {
  api: WorkbenchLocalFilesApi; notesApi: NotesClientLike; fileId: string; context: LocalFileContext; anchor?: LocalFileAnchor; canWrite: boolean; onChanged: () => void; onBack?: () => void; backLabel?: string; active?: boolean;
}) {
  const [file, setFile] = useState<LocalFileReaderMetadata>(), [segments, setSegments] = useState<LocalFileSegment[]>([]), [active, setActive] = useState<LocalFileSegment>();
  const [raw, setRaw] = useState(""), [error, setError] = useState(""), [loading, setLoading] = useState(true), [revision, setRevision] = useState(0);
  const [total, setTotal] = useState(0), [loaded, setLoaded] = useState(0), [moreBusy, setMoreBusy] = useState(false);
  const [jump, setJump] = useState(anchor), [jumpSession, setJumpSession] = useState<string>(), [highlight, setHighlight] = useState<{ start: number; end: number }>();
  const [notesOpen, setNotesOpen] = useState(false), [toolbar, setToolbar] = useState<HTMLSpanElement | null>(null), [pending, setPending] = useState<LocalFileNotesProps["selection"]>();
  const [downloadBusy, setDownloadBusy] = useState(false);
  const readController = useRef<AbortController | undefined>(undefined), downloadController = useRef<AbortController | undefined>(undefined);
  const originalCache = useRef<{ fileId: string; text: string } | undefined>(undefined), index = useRef<{ version: string; segments: LocalFileSegment[]; loaded: number; total: number; offset: number } | undefined>(undefined);
  const contextKey = JSON.stringify(jumpSession ? { sessionId: jumpSession } : context), anchorKey = JSON.stringify(jump);
  const rawNode = useRef<HTMLDivElement>(null), sheet = useRef<HTMLElement>(null), readingScroll = useRef(0), landed = useRef<string | undefined>(undefined);
  const [startOffset, setStartOffset] = useState(0);
  const [pdfPosition, setPdfPosition] = useState<{ fileId: string; version: string; contextKey: string; location: Extract<LocalFileLocation, { kind: "pdf" }> }>();
  const pdfLocation = pdfPosition?.fileId === fileId && pdfPosition.contextKey === contextKey ? pdfPosition.location : undefined;
  useEffect(() => { setJump(anchor); setJumpSession(undefined); setPending(undefined); setHighlight(undefined); setNotesOpen(false); }, [fileId, JSON.stringify(context), JSON.stringify(anchor)]);
  function unavailable(cause: unknown) {
    readController.current?.abort(); downloadController.current?.abort(); originalCache.current = undefined; index.current = undefined;
    setFile(undefined); setSegments([]); setActive(undefined); setPdfPosition(undefined); setRaw(""); setPending(undefined); setNotesOpen(false); setError(localFileError(cause)); setLoading(false);
  }
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController(); readController.current = controller; setPending(undefined); setError(""); setLoading(true);
    const ctx = JSON.parse(contextKey) as LocalFileContext, requested = anchorKey ? JSON.parse(anchorKey) as LocalFileAnchor : undefined;
    void (async () => {
      const detail = await api.reader(fileId, ctx, controller.signal); if (controller.signal.aborted) return;
      const version = requested?.parseVersion || detail.parseVersion || undefined;
      const known = requested ? await api.location(requested, ctx, controller.signal) : undefined;
      if (controller.signal.aborted) return;
      if (requested?.location?.kind === "pdf" && known?.location?.kind === "pdf") {
        const supplied = requested.location, stored = known.location;
        if (supplied.page !== stored.page) throw new AgentApiError("原位置不可用。", "location_unavailable", 409);
        if (supplied.bbox) {
          const box = supplied.bbox, bounds = stored.bbox || [0, 0, stored.pageWidth || 0, stored.pageHeight || 0];
          if (box.every(Number.isFinite) && bounds[0] <= box[0] && bounds[1] <= box[1] && box[0] < box[2] && box[1] < box[3] && box[2] <= bounds[2] && box[3] <= bounds[3]) known.location = { ...stored, bbox: box };
          else throw new AgentApiError("原位置不可用。", "location_unavailable", 409);
        } else known.location = { ...stored, bbox: undefined };
      }
      if (detail.format === "pdf") {
        if (!version) throw new AgentApiError("文件尚未入库。", "file_not_ready", 409);
        if (requested && (known?.location?.kind !== "pdf" || !Number.isSafeInteger(known.location.page) || known.location.page < 1 || known.location.page > detail.totalPages)) throw new AgentApiError("原位置不可用。", "location_unavailable", 409);
        // Only permission and location validation block the original page. Parsed text is fetched on expansion.
        setPdfPosition(previous => ({ fileId, version, contextKey, location: known?.location?.kind === "pdf" ? known.location
          : previous?.fileId === fileId && previous.version === version && previous.contextKey === contextKey ? previous.location : { kind: "pdf", page: 1 } }));
        index.current = undefined; setSegments([]); setTotal(0); setLoaded(0); setRaw(""); setHighlight(undefined); setActive(known); setFile(detail);
        return;
      }
      const requestedOffset = known?.location?.kind === "text" && detail.format !== "txt" ? Math.floor(((known.location.paragraph || 1) - 1) / 20) * 20 : 0;
      const cached = index.current;
      const cache = cached && cached.version === version && (detail.format === "txt" || !known || cached.segments.some(item => item.locationId === known.locationId)) ? cached : undefined;
      const page = cache ? { segments: cache.segments, total: cache.total } : await api.content(fileId, ctx, { parseVersion: version, limit: detail.format === "txt" ? 100 : 20, ...(requestedOffset ? { offset: requestedOffset } : {}) }, controller.signal);
      if (controller.signal.aborted) return;
      index.current = { version: version || "", segments: page.segments, loaded: cache?.loaded || requestedOffset + page.segments.length, total: page.total, offset: cache?.offset ?? requestedOffset };
      setStartOffset(index.current.offset);
      let text = "";
      if (detail.format === "txt") {
        if (originalCache.current?.fileId === fileId) text = originalCache.current.text;
        else {
          text = await originalText(await api.original(fileId, ctx, controller.signal));
          if (controller.signal.aborted) return;
          originalCache.current = { fileId, text };
        }
      }
      if (controller.signal.aborted) return;
      setFile(detail); setRaw(text); setSegments(page.segments); setTotal(page.total); setLoaded(index.current.loaded); setActive(previous => known || (cache && previous?.fileId === fileId && previous.parseVersion === version ? previous : page.segments[0]));
      if (detail.format === "txt" && requested) {
        const range = requested.textSelection || (() => {
          const mapped = textSegmentRanges(text, [known!])[0];
          if (!mapped) return undefined;
          if (requested.selection) return { start: mapped.start + requested.selection.start, end: mapped.start + requested.selection.end };
          if (requested.location?.kind === "text" && requested.location.charStart !== undefined && requested.location.charEnd !== undefined) {
            const base = known?.location?.kind === "text" ? known.location.charStart || 0 : 0;
            const start = requested.location.charStart - base, end = requested.location.charEnd - base;
            if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start || end > [...known!.text].length) throw new AgentApiError("原位置不可用。", "location_unavailable", 409);
            return { start: mapped.start + start, end: mapped.start + end };
          }
          return { start: mapped.start, end: mapped.end };
        })();
        setHighlight(range);
      } else if (!requested) setHighlight(undefined);
    })().catch(cause => { if (!controller.signal.aborted) unavailable(cause); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); downloadController.current?.abort(); };
  }, [api, fileId, contextKey, anchorKey, revision, visible]);
  useEffect(() => {
    const focus = () => { if (visible) setRevision(value => value + 1); };
    window.addEventListener("focus", focus); return () => window.removeEventListener("focus", focus);
  }, [visible]);
  useEffect(() => {
    if (loading || !visible) return;
    const frame = requestAnimationFrame(() => {
      const token = JSON.stringify([fileId, contextKey, anchorKey]);
      const target = sheet.current?.querySelector("[data-file-highlight]");
      if (target && landed.current !== token) target.scrollIntoView?.({ block: "center" });
      else if (sheet.current) sheet.current.scrollTop = readingScroll.current;
      landed.current = token;
    });
    return () => cancelAnimationFrame(frame);
  }, [highlight, loading, visible, anchorKey, active?.locationId, fileId, contextKey]);

  async function more() {
    if (moreBusy || !file || !index.current || index.current.loaded >= index.current.total) return;
    setMoreBusy(true);
    try {
      const controller = readController.current!;
      const page = await api.content(fileId, JSON.parse(contextKey), { parseVersion: index.current.version, limit: 100, offset: index.current.loaded }, controller.signal);
      if (controller.signal.aborted) return;
      index.current = { ...index.current, segments: [...index.current.segments, ...page.segments], loaded: index.current.loaded + page.segments.length, total: page.total };
      setSegments(index.current.segments); setLoaded(index.current.loaded); setTotal(page.total);
    } catch (cause) { unavailable(cause); }
    finally { setMoreBusy(false); }
  }
  async function previous() {
    if (moreBusy || !index.current || index.current.offset === 0) return;
    setMoreBusy(true);
    try {
      const controller = readController.current!, offset = Math.max(0, index.current.offset - 20);
      const page = await api.content(fileId, JSON.parse(contextKey), { parseVersion: index.current.version, limit: index.current.offset - offset, offset }, controller.signal);
      if (controller.signal.aborted) return;
      index.current = { ...index.current, offset, segments: [...page.segments, ...index.current.segments] };
      setSegments(index.current.segments); setStartOffset(offset);
    } catch (cause) { unavailable(cause); }
    finally { setMoreBusy(false); }
  }
  async function addTextNote(selection: OriginalTextSelection) {
    if (!file || !context.sessionId || !canWrite) return;
    if ([...selection.text].length > 20000) throw new Error("原文摘录不得超过 20000 字。");
    const find = () => textSegmentRanges(raw, index.current?.segments || []).find(item => item.end > selection.start && item.start < selection.end);
    let mapped = find();
    while (!mapped && index.current && index.current.loaded < index.current.total) {
      const before = index.current.loaded; await more(); if (!visible || before === index.current?.loaded) break; mapped = find();
    }
    if (!mapped) throw new Error("所选位置尚未入库，请选择可引用的正文。");
    setPending({ segment: mapped.segment, text: selection.text, start: 0, end: 0, textSelection: { start: selection.start, end: selection.end }, nonce: Date.now() }); setNotesOpen(true);
  }
  async function download() {
    if (!file || downloadBusy) return;
    const controller = new AbortController(); downloadController.current = controller; setDownloadBusy(true);
    try {
      const blob = await api.original(fileId, JSON.parse(contextKey), controller.signal); if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob), link = document.createElement("a"); link.href = url; link.download = file.filename; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) { if (!controller.signal.aborted) unavailable(cause); }
    finally { if (!controller.signal.aborted) setDownloadBusy(false); }
  }
  const codepoints = [...raw], selectedText = highlight && highlight.start >= 0 && highlight.end <= codepoints.length ? highlight : undefined;
  function parsedText(segment: LocalFileSegment) {
    if (!jump || segment.locationId !== active?.locationId) return segment.text;
    const text = [...segment.text];
    const base = segment.location?.kind === "text" ? segment.location.charStart || 0 : 0;
    const start = jump.selection?.start ?? (jump.location?.kind === "text" && jump.location.charStart !== undefined ? jump.location.charStart - base : 0);
    const end = jump.selection?.end ?? (jump.location?.kind === "text" && jump.location.charEnd !== undefined ? jump.location.charEnd - base : text.length);
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start || end > text.length) return segment.text;
    return <>{text.slice(0, start).join("")}<mark data-file-highlight>{text.slice(start, end).join("")}</mark>{text.slice(end).join("")}</>;
  }
  const renderParsed = (segment: LocalFileSegment) => <div className="wb-local-parsed" key={segment.locationId}>
    {segment.representation !== "native" && <small>{segment.representation === "visual_description" ? "AI 图像说明（非逐字原文）" : `OCR 转写${segment.aiReviewed ? " · 经 AI 复核" : " · 待复核"}`}</small>}
    <PublicContentSelection local={{ enabled: canWrite && !!context.sessionId && segment.representation !== "visual_description", identity: `${fileId}:${segment.locationId}`, onAddNote: selected => {
      setPending({ segment, text: selected.text, start: selected.start, end: selected.end, nonce: Date.now() }); setNotesOpen(true);
    } }}><p className="wb-file-source-text">{parsedText(segment)}</p></PublicContentSelection>
    {segment.representation === "visual_description" && canWrite && context.sessionId && <button type="button" onClick={() => { setPending({ segment, text: "", start: 0, end: 0, nonce: Date.now() }); setNotesOpen(true); }}>为此图写批注</button>}
  </div>;
  return <section className="wb-local-reader" aria-label="本地文献原文" aria-busy={loading} data-notes-open={notesOpen}>
    <header className="wb-local-reader-bar"><button type="button" className="wb-file-back" onClick={onBack}><ArrowLeft size={16} aria-hidden="true" />{backLabel}</button>
      <span className="wb-local-reader-actions"><span ref={setToolbar} /><button type="button" aria-label="下载原件" title="下载原件" disabled={!file || loading || downloadBusy} onClick={() => void download()}><Download size={17} aria-hidden="true" /></button></span>
    </header>
    {loading && <p role="status">正在核对范围并读取原文…</p>}
    {error && <p role="alert">{error}<button type="button" onClick={() => setRevision(value => value + 1)}>重试读取原文</button></p>}
    {file && <div className="wb-local-reader-body" hidden={loading}>
      <article ref={sheet} className="wb-local-reader-sheet" onScroll={event => { if (visible && !loading) readingScroll.current = event.currentTarget.scrollTop; }}><h2>{file.filename}</h2>
        {file.format === "txt" ? <PublicContentSelection local={{ enabled: canWrite && !!context.sessionId, identity: `${fileId}:${contextKey}`, onAddNote: addTextNote }}>
          <div ref={rawNode} className="wb-file-original-text" role="document" aria-label="完整 TXT 原文" data-original-file={fileId}>{selectedText ? <>{codepoints.slice(0, selectedText.start).join("")}<mark data-file-highlight>{codepoints.slice(selectedText.start, selectedText.end).join("")}</mark>{codepoints.slice(selectedText.end).join("")}</> : raw}</div>
        </PublicContentSelection> : file.format === "pdf" ? <>
          {pdfLocation && <Suspense fallback={<p role="status">正在加载 PDF 阅读器…</p>}><PdfPage api={api} file={file} context={JSON.parse(contextKey)} location={pdfLocation} parseVersion={pdfPosition?.version} active={visible && !loading} onUnavailable={unavailable} /></Suspense>}
          <div className="wb-file-actions"><button type="button" disabled={!pdfLocation || pdfLocation.page <= 1} onClick={() => { setActive(undefined); setPdfPosition(value => value && { ...value, location: { kind: "pdf", page: value.location.page - 1 } }); }}>上一页</button>
            <button type="button" disabled={!pdfLocation || pdfLocation.page >= file.totalPages} onClick={() => { setActive(undefined); setPdfPosition(value => value && { ...value, location: { kind: "pdf", page: value.location.page + 1 } }); }}>下一页</button></div>
          {pdfLocation && pdfPosition && <WorkbenchLocalPdfDetails key={JSON.stringify([fileId, pdfPosition.version, contextKey, pdfLocation.page, revision])} api={api} fileId={fileId} context={JSON.parse(contextKey)} parseVersion={pdfPosition.version} page={pdfLocation.page} active={visible && !loading} renderSegment={renderParsed} onUnavailable={unavailable} /> }
        </> : <>{startOffset > 0 && <button type="button" disabled={moreBusy} onClick={() => void previous()}>读取前文</button>}{segments.map(renderParsed)}{loaded < total && <button type="button" disabled={moreBusy} onClick={() => void more()}>继续阅读</button>}</>}
      </article>
      <PublicNotesDrawer local={{ notesApi, fileId, context: JSON.parse(contextKey), canWrite, title: file.filename, open: notesOpen && visible && !loading, disabled: loading || !visible, onOpenChange: setNotesOpen, toolbar,
        selection: pending, onSelectionHandled: () => setPending(undefined), onSaved: onChanged, onUnavailable: unavailable,
        onJump: (next, originalSession) => { landed.current = undefined; setJump(next); setJumpSession(originalSession); setNotesOpen(false); setPending(undefined); setRevision(value => value + 1); } }} />
    </div>}
  </section>;
}
