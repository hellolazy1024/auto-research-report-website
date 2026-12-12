import { AgentHttpClient, agentObject, agentPathId, agentQuery } from "./workbench-agent-api";
import { AgentApiError } from "./workbench-agent-contracts";
import type { LocalFileAnchor, LocalFileContent, LocalFileContext, LocalFileLimits, LocalFileList, LocalFileQuota, LocalFileReaderMetadata, LocalFileRecord, LocalFileSegment, NewFileBinding } from "./workbench-local-files-types";
function fileRecord(value: unknown): LocalFileRecord {
  if (!agentObject(value) || typeof value.fileId !== "string" || typeof value.filename !== "string" || !["pdf", "txt", "md", "html"].includes(String(value.format))
    || typeof value.byteLength !== "number" || !["processing", "ready", "failed", "deleted"].includes(String(value.state)) || !Array.isArray(value.bindings) || !agentObject(value.coverage)
    || ["missing", "issues", "usablePages"].some(key => value.coverage && agentObject(value.coverage) && value.coverage[key] !== undefined && !Array.isArray(value.coverage[key]))) throw new Error("Invalid file");
  // New queue records have no coverage yet; do not require a completed parse to display processing.
  return { ...value, coverage: { ...value.coverage, totalPages: value.coverage.totalPages ?? 0, usablePages: value.coverage.usablePages ?? [], missing: value.coverage.missing ?? [], issues: value.coverage.issues ?? [] } } as unknown as LocalFileRecord;
}
function wrappedFile(value: unknown): LocalFileRecord {
  if (!agentObject(value)) throw new Error("Invalid file response"); return fileRecord(value.file);
}
function readerMetadata(value: unknown): LocalFileReaderMetadata {
  if (!agentObject(value) || !agentObject(value.file)) throw new Error("Invalid reader response");
  const file = value.file;
  if (typeof file.fileId !== "string" || !file.fileId || typeof file.filename !== "string" || !file.filename
    || !["pdf", "txt", "md", "html"].includes(String(file.format))
    || typeof file.byteLength !== "number" || !Number.isSafeInteger(file.byteLength) || file.byteLength < 0
    || (file.parseVersion !== null && (typeof file.parseVersion !== "string" || !file.parseVersion))
    || typeof file.totalPages !== "number" || !Number.isSafeInteger(file.totalPages) || file.totalPages < 0) throw new Error("Invalid reader metadata");
  return { fileId: file.fileId, filename: file.filename, format: file.format as LocalFileReaderMetadata["format"], byteLength: file.byteLength, parseVersion: file.parseVersion, totalPages: file.totalPages };
}
function wrappedLimits(value: unknown): LocalFileLimits {
  if (!agentObject(value) || !agentObject(value.limits) || !agentObject(value.limits.singleFileBytes)
    || [value.limits.accountBytes, value.limits.accountFiles, ...["pdf", "txt", "md", "html"].map(key => (value.limits as LocalFileLimits).singleFileBytes[key as keyof LocalFileLimits["singleFileBytes"]])].some(n => !Number.isSafeInteger(n) || Number(n) < 1)) throw new Error("Invalid file limits");
  return value.limits as unknown as LocalFileLimits;
}
const root = "/api/agent/local-files";
const path = (fileId: string) => `${root}/${agentPathId(fileId)}`;
export class WorkbenchLocalFilesApi extends AgentHttpClient {
  quota(signal?: AbortSignal): Promise<LocalFileQuota> { return this.request(`${root}/limits`, { signal }); }
  limits(signal?: AbortSignal): Promise<LocalFileLimits> { return this.request("/api/admin/local-files/limits", { signal, parse: wrappedLimits }); }
  saveLimits(limits: LocalFileLimits, signal?: AbortSignal): Promise<LocalFileLimits> { return this.request("/api/admin/local-files/limits", { method: "PUT", body: limits, signal, parse: wrappedLimits }); }
  list(params: { sessionId?: string; studyId?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<LocalFileList> { return this.request(`${root}${agentQuery(params)}`, { signal, parse: value => { if (!agentObject(value) || !Array.isArray(value.files) || !Number.isSafeInteger(value.total)) throw new Error("Invalid file list"); return { ...value, files: value.files.map(fileRecord) } as LocalFileList; } }); }
  detail(fileId: string, context?: LocalFileContext, signal?: AbortSignal): Promise<LocalFileRecord> { return this.request(`${path(fileId)}${agentQuery(context?.manage ? {} : context ?? {})}`, { signal, parse: wrappedFile }); }
  reader(fileId: string, context: LocalFileContext, signal?: AbortSignal): Promise<LocalFileReaderMetadata> { return this.request(`${path(fileId)}/reader${agentQuery(context.manage ? {} : context)}`, { signal, parse: readerMetadata }); }
  upload(file: File, target: { sessionId: string; studyId?: never } | { studyId: string; sessionId?: never }, key: string, progress: (loaded: number, total: number) => void, signal?: AbortSignal): Promise<{ file: LocalFileRecord; reused: boolean }> {
    if ((!target.sessionId && !target.studyId) || (target.sessionId && target.studyId)) return Promise.reject(new AgentApiError("请选择一个上传目标。", "invalid_request", 400));
    return this.request(`${root}${agentQuery({ filename: file.name, ...target })}`, { method: "POST", rawBody: file,
      headers: { "Content-Type": file.type || "application/octet-stream" }, idempotencyKey: key, onUploadProgress: progress, signal, parse: value => { if (!agentObject(value) || typeof value.reused !== "boolean") throw new Error("Invalid upload"); return { file: fileRecord(value.file), reused: value.reused }; } });
  }
  bind(fileId: string, binding: NewFileBinding, signal?: AbortSignal): Promise<LocalFileRecord> { return this.request(`${path(fileId)}/bindings`, { method: "POST", body: binding, signal, parse: wrappedFile }); }
  unbind(fileId: string, bindingId: string, signal?: AbortSignal): Promise<LocalFileRecord> { return this.request(`${path(fileId)}/bindings/${agentPathId(bindingId)}`, { method: "DELETE", signal, parse: wrappedFile }); }
  retry(fileId: string, signal?: AbortSignal): Promise<LocalFileRecord> { return this.request(`${path(fileId)}/retry`, { method: "POST", signal, parse: wrappedFile }); }
  retryMissing(fileId: string, signal?: AbortSignal): Promise<LocalFileRecord> { return this.request(`${path(fileId)}/retry`, { method: "POST", body: { retryMissing: true }, signal, parse: wrappedFile }); }
  remove(fileId: string, signal?: AbortSignal): Promise<{ fileId: string; state: "deleted" }> { return this.request(path(fileId), { method: "DELETE", signal }); }
  content(fileId: string, context: LocalFileContext, params: { parseVersion?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<LocalFileContent> { return this.request(`${path(fileId)}/content${agentQuery({ ...context, ...params })}`, { signal }); }
  location(anchor: LocalFileAnchor, context: LocalFileContext, signal?: AbortSignal): Promise<LocalFileSegment> { return this.request(`${path(anchor.fileId)}/locations/${agentPathId(anchor.locationId)}${agentQuery(context)}`, { signal, parse: value => {
      if (!agentObject(value) || !agentObject(value.segment) || value.segment.fileId !== anchor.fileId || value.segment.parseVersion !== anchor.parseVersion || value.segment.locationId !== anchor.locationId || typeof value.segment.text !== "string") throw new AgentApiError("原位置不可用，请核对解析版本。", "location_unavailable", 409);
      return value.segment as unknown as LocalFileSegment;
    } }); }
  originalUrl(fileId: string, context: LocalFileContext): string { return `${path(fileId)}/original${agentQuery(context)}`; }
  private pdfPageUrl(fileId: string, context: LocalFileContext, page: number, parseVersion: string): string {
    if (!Number.isSafeInteger(page) || page < 1 || !parseVersion) throw new AgentApiError("原位置不可用，请核对解析版本。", "location_unavailable", 409);
    return `${path(fileId)}/pages/${page}${agentQuery({ ...context, parseVersion })}`;
  }
  pdfPage(fileId: string, context: LocalFileContext, page: number, parseVersion: string, signal?: AbortSignal, priority: "auto" | "low" = "auto"): Promise<Blob> {
    return this.request(this.pdfPageUrl(fileId, context, page, parseVersion), { responseType: "blob", headers: { Accept: "application/pdf" }, signal, priority });
  }
  checkPdfPage(fileId: string, context: LocalFileContext, page: number, parseVersion: string, signal?: AbortSignal): Promise<void> {
    return this.request(this.pdfPageUrl(fileId, context, page, parseVersion), { method: "HEAD", responseType: "none", headers: { Accept: "application/pdf" }, signal });
  }
  async originalRange(fileId: string, context: LocalFileContext, begin: number, end: number, signal?: AbortSignal): Promise<Blob> {
    const blob = await this.request<Blob>(this.originalUrl(fileId, context), { headers: { Range: `bytes=${begin}-${end - 1}` }, responseType: "blob", signal });
    if (blob.size !== end - begin) throw new AgentApiError("原件分段读取失败，请重新打开文件。", "invalid_response", 502);
    return blob;
  }
  original(fileId: string, context: LocalFileContext, signal?: AbortSignal): Promise<Blob> { return this.request(this.originalUrl(fileId, context), { responseType: "blob", signal }); }
}
export function localFileError(error: unknown): string {
  if (!(error instanceof AgentApiError)) return "文件服务连接失败，请重试。";
  const messages: Record<string, string> = {
    source_deleted: "来源已删除", file_scope_unavailable: "当前范围已不可用，无法读取原文。", location_unavailable: "原位置不可用，请核对解析版本。",
    file_not_ready: "文件尚未入库，请等待处理完成。", account_bytes_exceeded: "账户剩余容量不足，请删除文件或联系管理员调整上限。",
    account_files_exceeded: "账户文件数已满，请删除文件或联系管理员调整上限。", file_too_large: "文件超过当前格式的单文件上限。",
    unsupported_format: "支持 PDF、TXT、MD、HTML 文件。", encoding_unsupported: "文本编码不支持，请使用 UTF-8 或带字节序标记的 UTF-16。",
    invalid_content: "文件内容与格式不符，请检查文件。", upload_in_progress: "同一上传仍在受理，请稍后用原上传重试。",
    unauthenticated: "请重新登录。", forbidden: "当前无权执行此操作。", not_found: "文件不可用。", csrf_failed: "登录状态已变化，请重新登录。",
  };
  return messages[error.code] || (/[^\x00-\x7F]/.test(error.message) ? error.message : `文件操作失败（${error.code}），请重试。`);
}
