import { useEffect, useRef, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { localFileError, type WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import { fileHasPublishedContent, type LocalFileRecord, type LocalFileUploadTarget } from "./workbench-local-files-types";
import type { FileTransfer } from "./useWorkbenchLocalFiles";
import WorkbenchLocalFileUpload, { FileTransfers } from "./WorkbenchLocalFileUpload";
import WorkbenchLocalFileStatus from "./WorkbenchLocalFileStatus";

type ReferenceContext = { sessionId: string; studyId: string | null };
type ReferenceUploadedFile = (file: LocalFileRecord, signal: AbortSignal) => Promise<void>;

function UploadedFile({ api, record, target, canWrite, onChanged, referenceContext, onReference }: {
  api: WorkbenchLocalFilesApi; record: LocalFileRecord; target: LocalFileUploadTarget; canWrite: boolean; onChanged: () => void; referenceContext?: ReferenceContext; onReference?: ReferenceUploadedFile;
}) {
  const [file, setFile] = useState(record), [error, setError] = useState(""), [revision, setRevision] = useState(0), [busy, setBusy] = useState(false);
  const changed = useRef(onChanged), lifetime = useRef(new AbortController()), referencePending = useRef(false);
  const [referencing, setReferencing] = useState(false);
  changed.current = onChanged;
  const context = JSON.stringify(target);
  useEffect(() => { const controller = new AbortController(); lifetime.current = controller; return () => controller.abort(); }, []);
  useEffect(() => {
    if (revision === 0 && record.state !== "processing") return;
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    setError("");
    const read = async () => {
      try {
        const next = await api.detail(record.fileId, JSON.parse(context), controller.signal);
        if (controller.signal.aborted) return;
        setFile(next); setError("");
        if (next.state === "processing") timer = setTimeout(() => void read(), 2000);
      } catch (cause) { if (!controller.signal.aborted) setError(localFileError(cause)); }
    };
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api, record.fileId, record.state, context, revision]);
  async function retry() {
    if (busy || referencePending.current || !canWrite) return;
    const controller = lifetime.current; setBusy(true); setError("");
    try {
      const next = fileHasPublishedContent(file) ? await api.retryMissing(file.fileId, controller.signal) : await api.retry(file.fileId, controller.signal);
      if (!controller.signal.aborted) { setFile(next); setRevision(value => value + 1); changed.current(); }
    } catch (cause) { if (!controller.signal.aborted) setError(localFileError(cause)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const availableInConversation = referenceContext && file.bindings.some(binding => binding.scope === "global"
    || binding.scope === "session" && binding.sessionId === referenceContext.sessionId
    || binding.scope === "study" && binding.studyId === referenceContext.studyId);
  const canReference = canWrite && onReference && availableInConversation && file.state === "ready" && !!file.parseVersion && !error;
  async function reference() {
    if (!onReference || !canReference || busy || referencePending.current) return;
    const controller = lifetime.current; referencePending.current = true; setReferencing(true); setError("");
    try { await onReference(file, controller.signal); }
    catch (cause) { if (!controller.signal.aborted) setError(localFileError(cause)); }
    finally { referencePending.current = false; if (!controller.signal.aborted) setReferencing(false); }
  }
  const incomplete = file.coverage.missing.length > 0 || file.coverage.issues.length > 0;
  return <article className="wb-file-upload-result" aria-label={file.filename}>
    <strong>{file.filename}</strong><div className="wb-file-actions"><WorkbenchLocalFileStatus file={file} compact />
    {canReference && <button type="button" disabled={busy || referencing} onClick={() => void reference()}>{referencing ? "正在核对…" : "引用到本轮"}</button>}</div>
    {file.state === "processing" && <><progress aria-label={`${file.filename} 处理进度`} /><p>解析完成并入库后即可引用，关闭此窗口不影响处理。</p></>}
    {file.error && <p role="alert">{file.error.message}</p>}
    {file.state === "ready" && <p>{incomplete ? "部分内容未识别或尚待复核，已入库的内容可引用。详细位置可在文件管理中查看。" : "解析已完成，可以在问答中引用。"}</p>}
    {canWrite && !busy && !referencing && (file.state === "failed" && file.error?.retryable !== false || file.state === "ready" && incomplete) &&
      <button type="button" onClick={() => void retry()}>{fileHasPublishedContent(file) ? "重试未完成的解析" : "重试处理"}</button>}
    {busy && <p role="status">正在请求重试…</p>}
    {error && <p role="alert">{error}<button type="button" disabled={busy || referencing} onClick={() => setRevision(value => value + 1)}>重试读取进度</button></p>}
  </article>;
}

export default function WorkbenchLocalFileUploadPanel({ api, target, targetLabel, targetOptions, canWrite, transfers, returnLabel, onReturn, onTargetChange, onUpload, onRetry, onDismiss, onChanged, referenceContext, onReference }: {
  api: WorkbenchLocalFilesApi; target: LocalFileUploadTarget; targetLabel: string; canWrite: boolean; transfers: FileTransfer[];
  targetOptions?: { scope: "session" | "study"; label: string }[]; onTargetChange?: (scope: "session" | "study") => void;
  returnLabel?: string; onReturn: () => void; onUpload: (files: File[]) => Promise<void>;
  onRetry: (transfer: FileTransfer) => void; onDismiss: (id: string) => void; onChanged: () => void; referenceContext?: ReferenceContext; onReference?: ReferenceUploadedFile;
}) {
  const [uploading, setUploading] = useState(false);
  return <section className="wb-file-upload-flow" aria-label="文献上传流程">
    {returnLabel && <button type="button" className="wb-file-back" onClick={onReturn}><ArrowLeft size={15} aria-hidden="true" />{returnLabel}</button>}
    {targetOptions && targetOptions.length > 1 ? <label className="wb-file-upload-target">上传到
      <select aria-label="上传目标" value={target.studyId ? "study" : "session"} disabled={!canWrite || uploading || transfers.length > 0} onChange={event => onTargetChange?.(event.target.value as "session" | "study")}>
        {targetOptions.map(option => <option key={option.scope} value={option.scope}>{option.label}</option>)}
      </select>
    </label> : <p className="wb-file-upload-target">上传到：<strong>{targetLabel}</strong></p>}
    <p className="wb-file-upload-help">显示“已入库”后即可用于问答和引用。</p>
    <WorkbenchLocalFileUpload api={api} disabled={!canWrite} onUpload={onUpload} onBusyChange={setUploading} />
    <div className="wb-file-upload-help">
      <p>PDF 优先提取文字层，图表或扫描区域会在 OCR 可用时识别文字，整篇纯扫描 PDF 暂不支持。</p>
      <p>AI 图像能力已配置且允许使用时，会复核不确定文字并补充图表说明；缺少相应能力时会标出未识别或待复核内容，图像说明会单独标记。</p>
    </div>
    {transfers.length > 0 && <section aria-label="本次上传进度" className="wb-file-upload-progress"><h3>本次上传</h3>
      <FileTransfers transfers={transfers} onRetry={onRetry} onDismiss={onDismiss} />
      {transfers.filter(item => item.state === "uploaded" && item.record).map(item => <UploadedFile key={item.id} api={api} record={item.record!} target={item.target} canWrite={canWrite} onChanged={onChanged} referenceContext={referenceContext} onReference={onReference} />)}
    </section>}
  </section>;
}
