import { useCallback, useEffect, useId, useRef, useState } from "react";
import { localFileError, type WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileContext, LocalFileQuota, LocalFileRecord, NewFileBinding } from "./workbench-local-files-types";
import { fileBytes, fileHasPublishedContent } from "./workbench-local-files-types";
import WorkbenchLocalFileStatus from "./WorkbenchLocalFileStatus";
import type { StructuredReferenceChip } from "./workbench-agent-contracts";
export function fileReference(file: LocalFileRecord): StructuredReferenceChip { return { id: `local:${file.fileId}`, kind: "local_file", label: file.filename, fileId: file.fileId, ...(file.parseVersion ? { parseVersion: file.parseVersion } : {}) }; }
export default function WorkbenchLocalFilesPanel({ api, context, projects, sessions, canWrite, onChanged, onOpen, onSelect, onUpload, uploadDisabled = false, selectedIds = [] }: {
  api: WorkbenchLocalFilesApi; context: LocalFileContext; projects: { id: string; name: string }[]; sessions: { sessionId: string; title: string }[];
  canWrite: boolean; onChanged: () => void; onOpen: (file: LocalFileRecord, context: LocalFileContext) => void;
  onSelect?: (reference: StructuredReferenceChip) => void; onUpload?: () => void; uploadDisabled?: boolean; selectedIds?: string[];
}) {
  const [files, setFiles] = useState<LocalFileRecord[]>([]), [total, setTotal] = useState(0), [loading, setLoading] = useState(true), [error, setError] = useState(""), [revision, setRevision] = useState(0), [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false), [confirm, setConfirm] = useState<{ file: LocalFileRecord; bindingId?: string }>(), [projectId, setProjectId] = useState(""), [sessionId, setSessionId] = useState("");
  const [quota, setQuota] = useState<LocalFileQuota>(), [quotaError, setQuotaError] = useState("");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const detailId = useId(), scope = JSON.stringify(context);
  const bindingLabel = (binding: LocalFileRecord["bindings"][number]) => binding.scope === "global" ? "全局" : binding.scope === "study" ? `项目：${projects.find(p => p.id === binding.studyId)?.name || "名称未载入"}` : `对话：${sessions.find(s => s.sessionId === binding.sessionId)?.title || "名称未载入"}`;
  useEffect(() => { setFiles([]); }, [scope, offset]);
  const lifetime = useRef(new AbortController());
  useEffect(() => { const controller = new AbortController(); lifetime.current = controller; return () => controller.abort(); }, [scope]);
  useEffect(() => { const refresh = () => { setRevision(value => value + 1); }; window.addEventListener("focus", refresh); return () => window.removeEventListener("focus", refresh); }, []);
  const hasProcessing = files.some(file => file.state === "processing");
  useEffect(() => { if (!hasProcessing || busy || loading) return; const timer = setTimeout(() => setRevision(value => value + 1), 2500); return () => clearTimeout(timer); }, [hasProcessing, busy, loading, revision]);
  const changed = useCallback(() => { setConfirm(undefined); setRevision(v => v + 1); onChanged(); }, [onChanged]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(""); setQuotaError("");
    const ctx = JSON.parse(scope) as LocalFileContext;
    void Promise.allSettled([
      api.list({ ...(ctx.manage ? {} : ctx), limit: 20, offset }, controller.signal),
      ctx.manage ? api.quota(controller.signal) : Promise.resolve(undefined),
    ]).then(([listing, limits]) => {
      if (controller.signal.aborted) return;
      if (listing.status === "fulfilled") { setFiles(listing.value.files); setTotal(listing.value.total); }
      else { setFiles([]); setError(localFileError(listing.reason)); }
      if (limits.status === "fulfilled") setQuota(limits.value);
      else { setQuota(undefined); setQuotaError(localFileError(limits.reason)); }
      setLoading(false);
    });
    return () => controller.abort();
  }, [api, scope, revision, offset]);
  async function mutate(work: (signal: AbortSignal) => Promise<unknown>) { if (busy) return; const controller = lifetime.current; setBusy(true); setError(""); try { await work(controller.signal); if (!controller.signal.aborted) changed(); } catch (cause) { if (!controller.signal.aborted) setError(localFileError(cause)); } finally { if (!controller.signal.aborted) setBusy(false); } }
  const bind = (file: LocalFileRecord, binding: NewFileBinding) => void mutate(signal => api.bind(file.fileId, binding, signal));
  return <section className="wb-local-files" aria-label={context.manage ? "文件管理" : "本地文献资料"}>
    <p>{context.manage ? "管理已上传的文献。撤销关联只影响对应范围；删除文件会清除所有关联并释放额度。" : context.studyId ? "这里上传的文件默认加入当前项目。全局文件也可在本项目使用。" : "这里上传的文件默认仅关联当前对话。选择文件只用于本轮引用。"}</p>
    {context.manage && quota && <p className="wb-file-quota">已用 {fileBytes(quota.usage.bytes)} / {quota.usage.files} 件；剩余 {fileBytes(quota.remaining.bytes)} / {quota.remaining.files} 件。<br />未关联或处理失败的文件也占用额度。</p>}
    {context.manage && quotaError && <p role="status">无法读取用量：{quotaError}</p>}
    <div className="wb-file-actions">{onUpload && <button type="button" disabled={!canWrite || busy || uploadDisabled} onClick={onUpload}>上传文献</button>}
      <button type="button" disabled={busy || loading} onClick={() => setRevision(v => v + 1)}>{loading ? "刷新中…" : "刷新"}</button></div>
    {loading && <p role="status">正在读取文件…</p>}{error && <p role="alert">{error}</p>}
    {!loading && !error && !files.length && <p>暂无本地文献。</p>}
    {files.map(file => <article className="wb-file-card" key={file.fileId} aria-label={file.filename}>
      <div className="wb-file-summary">
        <div className="wb-file-summary-title"><h3>{file.filename}</h3><p className="wb-file-scope" aria-label="使用范围">{file.bindings.map(bindingLabel).join(" · ") || "零关联"}</p></div>
        <WorkbenchLocalFileStatus file={file} compact />
        <button type="button" className="wb-file-expand" aria-expanded={expanded.has(file.fileId)} aria-controls={`${detailId}-${file.fileId}`} aria-label={`${expanded.has(file.fileId) ? "收起" : "展开"} ${file.filename} 详情`} onClick={() => setExpanded(previous => { const next = new Set(previous); if (next.has(file.fileId)) next.delete(file.fileId); else next.add(file.fileId); return next; })}>{expanded.has(file.fileId) ? "收起" : "展开"}</button>
      </div>
      {expanded.has(file.fileId) && <div id={`${detailId}-${file.fileId}`} className="wb-file-details">
      <p className="wb-file-size">{file.format.toUpperCase()} · {fileBytes(file.byteLength)}</p><WorkbenchLocalFileStatus file={file} detailsOnly />
      <div className="wb-file-actions">
        {fileHasPublishedContent(file) && <button type="button" disabled={busy} onClick={() => onOpen(file, context)}>阅读原文与笔记</button>}
        {onSelect && <button type="button" disabled={busy || !fileHasPublishedContent(file) || selectedIds.includes(file.fileId)} onClick={() => onSelect(fileReference(file))}>{selectedIds.includes(file.fileId) ? "已选中" : "引用本文件"}</button>}
        {canWrite && file.state === "ready" && (file.coverage.missing.length > 0 || file.coverage.issues.length > 0) && <button type="button" disabled={busy} onClick={() => void mutate(signal => api.retryMissing(file.fileId, signal))}>重试未完成的解析</button>}
        {canWrite && file.state === "failed" && file.error?.retryable !== false && <button type="button" disabled={busy} onClick={() => void mutate(signal => api.retry(file.fileId, signal))}>重试处理</button>}
      </div>
      <ul aria-label="范围关联">{file.bindings.map(binding => <li key={binding.bindingId}>
        {bindingLabel(binding)}
        {canWrite && <button type="button" disabled={busy} onClick={() => setConfirm({ file, bindingId: binding.bindingId })}>撤销关联</button>}
      </li>)}</ul>
      {file.bindings.length === 0 && <p>零关联：原件仍占额度，可重新添加关联或删除文件。</p>}
      {canWrite && <div className="wb-file-bindings">
        {!file.bindings.some(b => b.scope === "global") && <button type="button" disabled={busy} onClick={() => bind(file, { scope: "global" })}>加入全局</button>}
        <label>目标项目<select value={projectId} disabled={busy} onChange={e => setProjectId(e.target.value)}><option value="">选择项目</option>{projects.map(p => <option value={p.id} key={p.id}>{p.name}</option>)}</select></label>
        <button type="button" disabled={busy || !projectId || file.bindings.some(binding => binding.studyId === projectId)} onClick={() => bind(file, { scope: "study", studyId: projectId })}>加入项目</button>
        <label>目标对话<select value={sessionId} disabled={busy} onChange={e => setSessionId(e.target.value)}><option value="">选择对话</option>{sessions.map(s => <option value={s.sessionId} key={s.sessionId}>{s.title}</option>)}</select></label>
        <button type="button" disabled={busy || !sessionId || file.bindings.some(binding => binding.sessionId === sessionId)} onClick={() => bind(file, { scope: "session", sessionId })}>加入对话</button>
        <button type="button" className="wb-danger-text" disabled={busy} onClick={() => setConfirm({ file })}>删除文件</button>
      </div>}
      </div>}
    </article>)}
    <div className="wb-file-actions"><button type="button" disabled={busy || loading || offset === 0} onClick={() => setOffset(Math.max(0, offset - 20))}>上一页文件</button><span>{total} 件</span><button type="button" disabled={busy || loading || offset + 20 >= total} onClick={() => setOffset(offset + 20)}>下一页文件</button></div>
    {confirm && <div className="wb-file-confirm" role="alertdialog" aria-modal="false" aria-label={confirm.bindingId ? "确认撤销关联" : "确认删除文件"}>
      <p>{confirm.bindingId ? "撤销这一处关联后，该范围可能无法再打开引用和摘录。其他有效范围继续可用；原件仍占额度。" : "删除文件会撤销所有范围、清理原件和派生摘录并释放额度。历史引用和笔记的来源处将显示“来源已删除”。"}</p>
      <button type="button" disabled={busy} onClick={() => void mutate(signal => confirm.bindingId ? api.unbind(confirm.file.fileId, confirm.bindingId, signal) : api.remove(confirm.file.fileId, signal))}>{confirm.bindingId ? "确认撤销" : "确认删除文件"}</button><button type="button" disabled={busy} onClick={() => setConfirm(undefined)}>取消</button>
    </div>}
  </section>;
}
