import type { ResearchJob } from "./research-api";
import { parseReportInfo, parseResearchQuality, researchTitle, type ReportInfo, type ResearchQuality } from "./workbench-quality";

export type MemberRole = "viewer" | "researcher" | "maintainer" | "admin";
export type Member = {
  role?: MemberRole;
  read_only?: boolean;
  authz_version?: number;
  user_id: string; auth_provider: "github" | "local"; auth_kind?: "github" | "local"; github_id: number | null; github_login: string | null;
  username: string; display_name: string; is_admin: boolean; status: string;
  local_file_bytes_limit?: number; local_file_count_limit?: number;
  daily_generation_limit: number; active_job_limit: number; created_at?: number; last_login_at?: number | null;
};
export type MemberPatch = { status?: string; daily_generation_limit?: number; active_job_limit?: number; local_file_bytes_limit?: number; local_file_count_limit?: number };
export type Session = { authenticated: true; member: Member; csrf_token: string; expires_at: string };
export type Study = {
  id: string; name: string; description: string; createdAt: string; updatedAt: string;
  expiresAt?: string; reportCount: number; activeJobCount: number; evidenceCount?: number;
};
export type Conversation = Study & { projectId: string | null; storageStudyId: string; requestCount: number; legacy: boolean; latestJob?: Job };
export type OwnerReport = Job & { projectId?: string; projectName?: string; conversationId?: string; conversationName?: string };
export type Job = ResearchJob & Partial<ResearchQuality> & {
  title?: string;
  studyId: string; number: number; createdAt: string; updatedAt?: string; completedAt?: string;
  retryOf?: string; retryable?: boolean; reportExpiresAt?: string; reportExpired?: boolean;
  reviewOutcome?: string; synthesisOutcome?: string;
  reportId?: string; reportVersion?: string; userReadableUntil?: string; reportArchived?: boolean; deleteState?: DeleteState; quality?: CatalogQuality; coverage?: CatalogCoverage;
  report?: { html: string; pdf?: string; json?: string };
};
export type Page<T> = { items: T[]; offset: number; total: number; limit: number };
export type Usage = {
  accepted: number; charged: number; refunded: number; succeeded: number; failed: number; active: number;
  dailyGenerationLimit: number; activeJobLimit: number; resetsAt?: string;
};
export type QueueItem = { id: string; studyId: string; ownerUserId: string; githubLogin?: string | null; username?: string; status: string; stage?: string; createdAt?: string; updatedAt?: string; waitSeconds?: number; runningSeconds?: number | null };
export type AdminUsage = { day: string; items: { userId: string; githubLogin?: string | null; username?: string; usage: Partial<Pick<Usage, "accepted" | "charged" | "refunded" | "succeeded" | "failed">> }[] };
export type AuditItem = { id?: string; userId?: string; actorUserId?: string; actorType?: "member" | "system" | "unknown"; actorGithubLogin?: string | null; actorUsername?: string; targetUserId?: string; targetGithubLogin?: string | null; targetUsername?: string; action: string; studyId?: string; jobId?: string; createdAt?: string; result?: string; format?: "html" | "pdf" | "json" };
export type AuditFilters = { action?: string; actor?: string; target?: string; result?: "success" | "failed" | "denied" | "unchanged" | "unknown"; from?: string; until?: string };
export type AuditPage = { items: AuditItem[]; total?: number; nextOffset?: number };
export type MemberResolution = { github_id: number; github_login: string; confirmation_token: string };

export type DeleteState = "none" | "pending" | "complete";
export type CatalogCoverage = { startDate: string | null; endDate: string | null };
export type CatalogQuality = ReportInfo & ResearchQuality & { issuesTruncated: boolean };
export type CursorPage<T> = { items: T[]; nextCursor?: string };
export type ArchivedReport = { reportId: string; studyId: string; studyName?: string; number: number; finishedAt?: string; userReadableUntil: string; archivedAt?: string; deleteState: DeleteState };
export type DeleteReceipt = { reportId: string; deleteState: "pending" | "complete"; operationId?: string };
export type AdminRecord = { id: string; userId: string; githubLogin?: string | null; username?: string; studyId: string; studyName?: string; number: number; query: string; days: number;
  status: Job["status"]; stage?: string; stageHistory?: string[]; createdAt: string; updatedAt?: string; startedAt?: string; finishedAt?: string; errorCode?: string; retryable?: boolean; reportId?: string };
export type AdminReport = { id: string; reportId: string; jobId: string; userId: string; githubLogin?: string | null; username?: string; studyId: string; studyName?: string; number: number;
  title?: string; query: string; days: number; finishedAt: string; userReadableUntil: string; reportArchived: boolean; contentState: "ready" | "unavailable" | "deleting"; reportVersion: string;
  quality?: CatalogQuality; coverage?: CatalogCoverage; formats: Partial<Record<"html" | "pdf" | "json", string>> };
export type ResearchFilters = { userId?: string; studyId?: string; status?: Job["status"]; archive?: "all" | "online" | "archived"; from?: string; until?: string };

const unavailable = "工作台暂时无法连接，请稍后重新读取。";
const uncertain = "连接中断，提交结果尚未确认。请检查本次提交结果，不要新建另一次生成。";
const obj = (value: unknown): Record<string, any> => {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new WorkbenchError(unavailable, "invalid_response");
  return value as Record<string, any>;
};
const str = (value: unknown) => typeof value === "string" ? value : "";
const optionalCount = (value: unknown) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
const seconds = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
const loginName = (value: unknown) => value === null ? null : typeof value === "string" && /^[a-zA-Z0-9-]{1,39}$/.test(value) ? value : undefined;
const localName = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9._-]{1,64}$/.test(value) ? value : undefined;
const optionalId = (value: unknown) => validId(value) ? value : undefined;
export function validUsageDay(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value + "T00:00:00Z")) && new Date(value + "T00:00:00Z").toISOString().slice(0, 10) === value;
}
const count = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0;
export const validId = (value: unknown): value is string => typeof value === "string" && /^[a-zA-Z0-9_-]{1,80}$/.test(value);
function identifier(value: unknown): string {
  if (!validId(value)) throw new WorkbenchError(unavailable, "invalid_response");
  return value;
}
export class WorkbenchError extends Error {
  constructor(message: string, readonly code = "unavailable", readonly status = 0, readonly uncertain = false, readonly account?: string) { super(message); }
}
export class TimeoutError extends WorkbenchError {
  constructor(message: string, uncertain = false) { super(message, "timeout", 0, uncertain); this.name = "TimeoutError"; }
}
export const isTimeout = (error: unknown): error is TimeoutError => error instanceof TimeoutError || (error instanceof WorkbenchError && error.code === "timeout");
export const isAbort = (error: unknown) => !isTimeout(error) && error instanceof DOMException && error.name === "AbortError";

/** Some body readers (and fetch adapters) do not reject when their signal aborts. */
function abortable<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const cleanup = () => signal.removeEventListener("abort", abort);
    const abort = () => { cleanup(); reject(new DOMException("Aborted", "AbortError")); };
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
    promise.then(value => { cleanup(); resolve(value); }, error => { cleanup(); reject(error); });
  });
}
function submissionParseError(error: unknown, creating = false) {
  return new WorkbenchError(creating
    ? "无法解析创建研究的提交响应，保存状态尚未确认。请检查本次创建结果或刷新研究列表，不要重新创建。"
    : "无法解析提交响应，任务状态尚未确认。请检查本次提交结果或刷新任务列表，不要新建另一次生成。",
  error instanceof WorkbenchError ? error.code : "invalid_response", 200, true);
}
export const errorMessage = (error: unknown) => error instanceof WorkbenchError ? error.message : unavailable;
function authErrorMessage(code: string, status = 0, retryAfter: string | null = null) {
  const messages: Record<string, string> = {
    read_only_account: "当前账号仅供浏览验收，不能修改数据或启动任务。",
    local_only: "此本地验收环境仅支持本地账号登录。",
    registration_disabled: "本地验收账号由负责人创建。",
    invalid_credentials: "用户名或密码不正确，请重新输入。", member_disabled: "当前账号已停用，请联系管理员。",
    username_taken: "该用户名已被使用，请换一个用户名。", account_locked: "登录尝试次数过多，账号暂时锁定，请稍后重试。",
    rate_limited: "操作过于频繁，请稍后重试。", origin_rejected: "无法验证请求来源，请从本站重新打开登录页面。",
    invalid_input: "输入内容不符合要求，请检查后重试。", auth_unavailable: "登录服务尚未配置完成，请联系管理员。",
    input_timeout: "提交超时，请重试。", invalid_host: "请通过固定研究工作台地址访问。",
    input_too_large: "输入内容过长，请缩短后重试。", request_too_large: "输入内容过长，请缩短后重试。",
    json_required: "请求格式不正确，请刷新页面后重试。", network_error: "无法连接登录服务，请检查网络后重试。",
    invalid_response: "登录结果未能确认，请重新检查登录状态。",
  };
  const message = messages[code] || (status === 429 ? messages.rate_limited : status >= 500 ? messages.auth_unavailable : "登录请求未完成，请稍后重试。");
  if (status !== 429 || !retryAfter) return message;
  const delay = /^\d+$/.test(retryAfter) ? Number(retryAfter) : Math.ceil((Date.parse(retryAfter) - Date.now()) / 1000);
  return Number.isSafeInteger(delay) && delay >= 0 ? `${message} 请在 ${delay} 秒后重试。` : message;
}
export function parseMember(value: unknown): Member {
  const data = obj(value);
  if (data.role !== undefined && !["viewer", "researcher", "maintainer", "admin"].includes(data.role)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  if (data.authz_version !== undefined && (typeof data.authz_version !== "number"
    || !Number.isSafeInteger(data.authz_version) || data.authz_version < 1)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  if ((data.auth_kind !== undefined && data.auth_kind !== "github" && data.auth_kind !== "local")
    || (data.auth_provider !== undefined && data.auth_provider !== "github" && data.auth_provider !== "local")
    || (data.auth_provider !== undefined && data.auth_kind !== undefined && data.auth_provider !== data.auth_kind)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  for (const key of ["local_file_bytes_limit", "local_file_count_limit"]) {
    if (data[key] !== undefined && data[key] !== null && (!Number.isSafeInteger(data[key]) || data[key] < 1)) {
      throw new WorkbenchError(unavailable, "invalid_response");
    }
  }
  const provider = data.auth_provider ?? data.auth_kind ?? (typeof data.github_id === "number" && str(data.github_login) ? "github" : undefined);
  const username = str(data.username) || (provider === "github" ? str(data.github_login) : "");
  const displayName = str(data.display_name).replace(/[\p{Cf}\p{Z}\u034F]/gu, "").trim() ? str(data.display_name).trim() : username;
  const validIdentity = provider === "local"
    ? data.github_id === null && data.github_login === null && !!localName(username)
    : provider === "github" && Number.isSafeInteger(data.github_id) && data.github_id > 0 && typeof data.github_login === "string";
  if (!validId(data.user_id) || !validIdentity
    || (data.username !== undefined && typeof data.username !== "string") || (data.display_name !== undefined && typeof data.display_name !== "string")
    || /[\u0000-\u001f\u007f]/.test(username + displayName + str(data.github_login))
    || (data.read_only !== undefined && typeof data.read_only !== "boolean")
    || typeof data.is_admin !== "boolean" || !str(data.status)
    || !Number.isInteger(data.daily_generation_limit) || !Number.isInteger(data.active_job_limit)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  return { ...(data.read_only !== undefined ? { read_only: data.read_only } : {}), ...(data.role !== undefined ? { role: data.role } : {}),
    ...(data.authz_version !== undefined ? { authz_version: data.authz_version } : {}),
    ...(data.local_file_bytes_limit != null ? { local_file_bytes_limit: data.local_file_bytes_limit } : {}),
    ...(data.local_file_count_limit != null ? { local_file_count_limit: data.local_file_count_limit } : {}),
    user_id: data.user_id, auth_provider: provider, auth_kind: provider, github_id: data.github_id, github_login: data.github_login,
    username: username || data.github_login, display_name: displayName,
    is_admin: data.is_admin, status: data.status, daily_generation_limit: data.daily_generation_limit,
    active_job_limit: data.active_job_limit, created_at: typeof data.created_at === "number" ? data.created_at : undefined,
    last_login_at: typeof data.last_login_at === "number" ? data.last_login_at : null };
}
export function parseStudy(value: unknown): Study {
  const data = obj(value);
  if (!str(data.name) || !str(data.createdAt) || !str(data.updatedAt)
    || !Number.isInteger(data.reportCount) || !Number.isInteger(data.activeJobCount)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  return { id: identifier(data.id), name: data.name, description: str(data.description), createdAt: data.createdAt,
    updatedAt: data.updatedAt, expiresAt: str(data.expiresAt) || undefined,
    reportCount: data.reportCount, activeJobCount: data.activeJobCount,
    ...(Number.isInteger(data.evidenceCount) && data.evidenceCount >= 0 ? { evidenceCount: data.evidenceCount as number } : {}) };
}
export function jobPath(studyId: string, jobId: string) {
  return `/api/research/studies/${identifier(studyId)}/jobs/${identifier(jobId)}`;
}
export function parseJob(value: unknown, studyId: string): Job {
  const data = obj(value);
  if (data.studyId !== studyId || !["queued", "running", "complete", "failed"].includes(data.status)
    || !Number.isInteger(data.number) || !str(data.createdAt) || !str(data.query)
    || ![7, 30, 90, 180, 365].includes(data.days)) throw new WorkbenchError(unavailable, "invalid_response");
  const id = identifier(data.id);
  const stages = ["searching", "supplementing_1", "supplementing_2", "synthesizing", "reviewing", "revising", "rendering"];
  const catalogQuality = parseCatalogQuality(data.quality);
  const reportVersion = str(data.reportVersion);
  const job: Job = { id, studyId, status: data.status, number: data.number, createdAt: data.createdAt,
    updatedAt: str(data.updatedAt) || undefined, completedAt: str(data.finishedAt || data.generatedAt || data.completedAt) || undefined,
    query: data.query, title: researchTitle(data.title, data.query), ...parseResearchQuality(catalogQuality ?? data), days: data.days, reportExpiresAt: str(data.userReadableUntil || data.reportExpiresAt) || undefined,
    reportId: data.reportId == null ? undefined : identifier(data.reportId),
    reportVersion: reportVersion.trim() && Array.from(reportVersion).length <= 200 && !/[\u0000-\u001f\u007f-\u009f]/u.test(reportVersion) ? reportVersion : undefined,
    userReadableUntil: optionalDate(data.userReadableUntil),
    reportArchived: data.reportArchived === true, deleteState: parseDeleteState(data.deleteState), quality: catalogQuality, coverage: parseCatalogCoverage(data.coverage),
    reviewOutcome: str(data.reviewStatus) || undefined, synthesisOutcome: str(data.synthesisStatus) || undefined,
    reportExpired: data.reportExpired === true, retryable: typeof data.retryable === "boolean" ? data.retryable : undefined, retryOf: str(data.retryOf) || undefined };
  if (job.reportId && job.reportId !== id) throw new WorkbenchError(unavailable, "invalid_response");
  if (job.userReadableUntil && job.completedAt && Date.parse(job.userReadableUntil) !== Date.parse(job.completedAt) + 30 * 86400000) throw new WorkbenchError("报告期限信息不一致，请刷新核对。", "invalid_report_deadline");
  if (job.reportArchived || (job.userReadableUntil && Date.now() >= Date.parse(job.userReadableUntil))) job.reportExpired = true;
  if (stages.includes(data.stage)) job.stage = data.stage;
  if (Array.isArray(data.stageHistory)) job.stageHistory = data.stageHistory.filter((v: unknown) => stages.includes(String(v))).slice(-32);
  if (typeof data.error === "string") job.error = data.error;
  // Preserve the exact producer outcome above and normalize needs_revision for the existing reader.
  const reviewStatus = data.reviewStatus === "needs_revision" ? "needs_review" : data.reviewStatus;
  if (["approved", "needs_review", "unavailable", "insufficient_evidence"].includes(reviewStatus)) job.reviewStatus = reviewStatus;
  if (["generated", "unavailable", "insufficient_evidence"].includes(data.synthesisStatus)) job.synthesisStatus = data.synthesisStatus;
  if (data.report && !job.reportExpired && job.deleteState === "none") {
    const formats = obj(data.report);
    const report: Record<string, string> = {};
    for (const format of ["html", "pdf", "json"]) {
      if (formats[format] == null) continue;
      const expected = `${jobPath(studyId, id)}/report.${format}`;
      if (formats[format] !== expected) throw new WorkbenchError(unavailable, "invalid_report_path");
      report[format] = expected;
    }
    if (report.html) job.report = report as Job["report"];
  }
  return job;
}
function parsePage<T>(value: unknown, key: string, parse: (value: unknown) => T): Page<T> {
  const data = obj(value);
  if (!Array.isArray(data[key]) || !Number.isInteger(data.total) || !Number.isInteger(data.offset) || !Number.isInteger(data.limit)) {
    throw new WorkbenchError(unavailable, "invalid_response");
  }
  return { items: data[key].map(parse), total: data.total, offset: data.offset, limit: data.limit };
}
export function parseUsage(value: unknown): Usage {
  const data = obj(value);
  return { accepted: count(data.accepted), charged: count(data.charged), refunded: count(data.refunded),
    succeeded: count(data.succeeded), failed: count(data.failed), active: count(data.active),
    dailyGenerationLimit: count(data.dailyGenerationLimit), activeJobLimit: count(data.activeJobLimit),
    resetsAt: str(data.resetsAt) || undefined };
}

const optionalDate = (value: unknown): string | undefined => {
  if (value == null || value === "") return undefined;
  if (typeof value !== "string" || !value.endsWith("Z") || !Number.isFinite(Date.parse(value))) throw new WorkbenchError(unavailable, "invalid_response");
  return value;
};
function requiredDate(value: unknown) { const date = optionalDate(value); if (!date) throw new WorkbenchError(unavailable, "invalid_response"); return date; }
function parseDeleteState(value: unknown): DeleteState {
  if (value == null || value === "none") return "none";
  if (value === "pending" || value === "complete") return value;
  throw new WorkbenchError(unavailable, "invalid_response");
}
function parseCatalogCoverage(value: unknown): CatalogCoverage | undefined {
  if (value == null) return undefined;
  const data = obj(value);
  if ((data.startDate != null && !validUsageDay(data.startDate)) || (data.endDate != null && !validUsageDay(data.endDate))) throw new WorkbenchError(unavailable, "invalid_response");
  return { startDate: data.startDate ?? null, endDate: data.endDate ?? null };
}
function parseCatalogQuality(value: unknown): CatalogQuality | undefined {
  if (value == null) return undefined;
  const data = value && typeof value === "object" && !Array.isArray(value) ? obj(value) : {};
  const projection = parseResearchQuality(data);
  const unknown = (): CatalogQuality => ({ ...parseReportInfo({}), ...parseResearchQuality(null), issuesTruncated: true });
  if (!("issues" in data) && !("issuesTruncated" in data)) return { ...parseReportInfo({}), ...projection, issuesTruncated: false };
  if (!Array.isArray(data.issues) || data.issues.length > 8 || typeof data.issuesTruncated !== "boolean") return unknown();
  const info = parseReportInfo({ review: { status: data.reviewStatus, issues: data.issues }, synthesisStatus: data.synthesisStatus });
  if (info.issues.some(issue => [...issue.reason].length > 512) || new TextEncoder().encode(JSON.stringify(info)).byteLength > 16384) return unknown();
  const result = { ...info, ...projection, issuesTruncated: data.issuesTruncated };
  if (new TextEncoder().encode(JSON.stringify(result)).byteLength > 16384) return unknown();
  return result;
}
const cursorValue = (value: unknown) => {
  if (value == null) return undefined;
  if (typeof value !== "string" || !value || value.length > 2048 || /[\u0000-\u0020\u007f]/.test(value)) throw new WorkbenchError(unavailable, "invalid_response");
  return value;
};
function parseCursorPage<T>(value: unknown, key: string, parse: (value: unknown) => T): CursorPage<T> {
  const data = obj(value); if (!Array.isArray(data[key]) || !("next_cursor" in data)) throw new WorkbenchError(unavailable, "invalid_response");
  return { items: data[key].map(parse), nextCursor: cursorValue(data.next_cursor) };
}
export function parseArchivedReport(value: unknown): ArchivedReport {
  const data = obj(value);
  if (!Number.isInteger(data.number) || data.number < 1) throw new WorkbenchError(unavailable, "invalid_response");
  return { reportId: identifier(data.reportId), studyId: identifier(data.studyId), studyName: str(data.studyName) || undefined, number: data.number,
    finishedAt: optionalDate(data.finishedAt), userReadableUntil: requiredDate(data.userReadableUntil), archivedAt: optionalDate(data.archivedAt), deleteState: parseDeleteState(data.deleteState) };
}
export function adminReportPath(id: string, format?: "html" | "pdf" | "json") {
  if (format !== undefined && !["html","pdf","json"].includes(format)) throw new WorkbenchError(unavailable, "invalid_report_path");
  return `/api/admin/research/reports/${identifier(id)}${format ? `/report.${format}` : ""}`;
}
export function parseAdminRecord(value: unknown): AdminRecord {
  const data = obj(value);
  if (!["queued", "running", "failed", "complete"].includes(data.status) || !Number.isInteger(data.number) || data.number < 1 || !str(data.query) || ![7,30,90,180,365].includes(data.days)) throw new WorkbenchError(unavailable, "invalid_response");
  return { id: identifier(data.id), userId: identifier(data.userId), githubLogin: loginName(data.githubLogin), username: localName(data.username), studyId: identifier(data.studyId), studyName: str(data.studyName) || undefined,
    number: data.number, query: data.query, days: data.days, status: data.status, stage: str(data.stage) || undefined,
    stageHistory: Array.isArray(data.stageHistory) ? data.stageHistory.filter((v: unknown) => typeof v === "string").slice(-32) : undefined,
    createdAt: requiredDate(data.createdAt), updatedAt: optionalDate(data.updatedAt), startedAt: optionalDate(data.startedAt), finishedAt: optionalDate(data.finishedAt),
    errorCode: typeof data.errorCode === "string" && /^[a-z0-9_]{1,80}$/.test(data.errorCode) ? data.errorCode : undefined, retryable: typeof data.retryable === "boolean" ? data.retryable : undefined,
    reportId: data.reportId == null ? undefined : identifier(data.reportId) };
}
export function parseAdminReport(value: unknown): AdminReport {
  const data = obj(value), id = identifier(data.id);
  if (data.reportId !== id || data.jobId !== id || !Number.isInteger(data.number) || data.number < 1 || !str(data.query) || ![7,30,90,180,365].includes(data.days)
    || !["ready","unavailable","deleting"].includes(data.contentState) || typeof data.reportArchived !== "boolean" || !str(data.reportVersion)) throw new WorkbenchError(unavailable, "invalid_response");
  const formats = obj(data.formats), clean: AdminReport["formats"] = {};
  for (const format of ["html","pdf","json"] as const) if (formats[format] != null) {
    const expected = adminReportPath(id, format); if (formats[format] !== expected) throw new WorkbenchError(unavailable, "invalid_report_path"); clean[format] = expected;
  }
  return { id, reportId: id, jobId: id, userId: identifier(data.userId), githubLogin: loginName(data.githubLogin), username: localName(data.username), studyId: identifier(data.studyId), studyName: str(data.studyName) || undefined,
    number: data.number, query: data.query, title: researchTitle(data.title, data.query), days: data.days, finishedAt: requiredDate(data.finishedAt), userReadableUntil: requiredDate(data.userReadableUntil), reportArchived: data.reportArchived,
    contentState: data.contentState, reportVersion: data.reportVersion, quality: parseCatalogQuality(data.quality), coverage: parseCatalogCoverage(data.coverage), formats: clean };
}
function researchFilterQuery(filters: ResearchFilters, cursor?: string) {
  const query = new URLSearchParams({ limit: "20" });
  if (filters.userId) query.set("user_id", identifier(filters.userId)); if (filters.studyId) query.set("study_id", identifier(filters.studyId));
  if (filters.status) { if (!["queued","running","failed","complete"].includes(filters.status)) throw new WorkbenchError("生成状态筛选无效。", "invalid_filter"); query.set("status", filters.status); }
  if (filters.archive) { if (!["all","online","archived"].includes(filters.archive)) throw new WorkbenchError("存档范围筛选无效。", "invalid_filter"); query.set("archive", filters.archive); }
  if (filters.from) query.set("from", requiredDate(filters.from)); if (filters.until) query.set("until", requiredDate(filters.until));
  if (filters.from && filters.until && Date.parse(filters.from) >= Date.parse(filters.until)) throw new WorkbenchError("开始日期须早于结束日期。", "invalid_filter");
  if (cursor) query.set("cursor", cursorValue(cursor)!); return query;
}

/** Only same-origin, authenticated endpoints. No dynamic endpoint discovery or anonymous fallback. */
export class WorkbenchApi {
  private csrf = "";
  private sessionOwner = "";
  private epoch = 0;
  private authEpoch = 0;
  private authController?: AbortController;
  private controllers = new Set<AbortController>();
  cancelPending() { this.epoch++; this.controllers.forEach((c) => c.abort()); this.controllers.clear(); }
  cancelAuth(): void { this.authEpoch++; this.authController?.abort(); this.authController = undefined; }
  adoptSession(next: Session): void { this.sessionOwner = next.member.user_id; this.csrf = next.csrf_token; }
  hasPendingAuth(): boolean { return !!this.authController; }
  hasCsrf(): boolean { return !!this.csrf; }
  getCsrfToken(): string { return this.csrf; }
  feedback<T>(route: string, method = "GET", body?: unknown, key?: string, query?: URLSearchParams, signal?: AbortSignal): Promise<T> {
    if (!/^(access|receipt|review\/stats|review\/ai-jobs(?:\/[a-f0-9-]{36}(?:\/(?:evaluation|reconcile|improvement(?:\/(?:approve|export))?))?)?|review\/batches(?:\/[a-f0-9-]{36})?|(?:review\/)?items(?:\/[a-f0-9-]{36}(?:\/(?:withdraw|decisions))?)?)$/.test(route)) {
      throw new Error("反馈接口路径无效。");
    }
    const params = query?.toString();
    return this.request("/api/feedback/v1/" + route + (params ? "?" + params : ""), method, body, key, signal);
  }
  getSessionOwner(): string { return this.sessionOwner; }
  notifySessionRejected(error: WorkbenchError): void { this.onSessionRejected?.(error); }
  currentAuthEpoch(): number { return this.authEpoch; }
  onSessionRejected?: (error: WorkbenchError) => void;
  clear() { this.cancelPending(); this.csrf = ""; this.sessionOwner = ""; }
  private async request(path: string, method = "GET", body?: unknown, key?: string, signal?: AbortSignal, file = false, localAuth = false): Promise<any> {
    const write = !["GET", "HEAD"].includes(method);
    if (write && !localAuth && !this.csrf) throw new WorkbenchError("请重新登录后再操作。", "authentication_required", 401);
    const epoch = this.epoch;
    const controller = new AbortController();
    // Local authentication must survive an anonymous session check clearing the previous session.
    if (!localAuth) this.controllers.add(controller);
    const abort = () => controller.abort();
    if (signal?.aborted) abort(); else signal?.addEventListener("abort", abort, { once: true });
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, write ? 30_000 : 15_000);
    const checkCancelled = () => {
      if (signal?.aborted || (!localAuth && epoch !== this.epoch)) throw new DOMException("Aborted", "AbortError");
      if (timedOut) throw new TimeoutError(localAuth ? "登录请求超时，请检查登录状态后重试。" : write
        ? "请求超时，提交结果尚未确认。请检查本次提交结果，不要新建另一次生成。"
        : file ? "读取报告文件超时，请检查网络后重试。" : "请求超时，请稍后重试。", write && !localAuth);
    };
    const headers: Record<string, string> = {};
    if (write) { if (!localAuth) headers["X-CSRF-Token"] = this.csrf; headers["Content-Type"] = "application/json"; }
    if (key) headers["Idempotency-Key"] = key;
    try {
      let response: Response;
      try {
        checkCancelled();
        response = await abortable(fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
          credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal }), controller.signal);
      } catch {
        checkCancelled();
        throw new WorkbenchError(localAuth ? authErrorMessage("network_error") : write ? uncertain : unavailable, "network_error", 0, write && !localAuth);
      }
      checkCancelled();
      if (response.status === 204) return undefined;
      if (file && response.ok) {
        const expected = path.endsWith(".pdf") ? "application/pdf" : path.endsWith(".json") ? "application/json" : "text/html";
        if (response.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== expected) throw new WorkbenchError("报告格式暂不可用，请重新读取记录。", "invalid_report_format");
        const blob = await abortable(response.blob(), controller.signal);
        checkCancelled();
        return blob;
      }
      let data: Record<string, any>;
      try { data = obj(await abortable(response.json(), controller.signal)); }
      catch {
        checkCancelled();
        if (localAuth) throw new WorkbenchError(authErrorMessage("invalid_response", response.status), "invalid_response", response.status);
        if (path !== "/api/session" && (response.status === 401 || response.status === 403)) {
          const error = new WorkbenchError("请重新登录后再操作。", "authentication_required", response.status);
          this.onSessionRejected?.(error); throw error;
        }
        throw new WorkbenchError(write ? uncertain : unavailable, "invalid_response", response.status, write && (response.ok || response.status >= 500));
      }
      checkCancelled();
      if (!response.ok) {
        const detail = typeof data.detail === "object" && data.detail ? data.detail : {};
        if (localAuth) {
          const code = str(detail.code) || "request_failed";
          throw new WorkbenchError(authErrorMessage(code, response.status, response.headers.get("Retry-After")), code, response.status);
        }
        // The website readiness middleware rejects this exact generation error
        // before acceptance. Other 5xx / missing receipts remain uncertain.
        const rejectedBeforeAcceptance = response.status === 503 && detail.code === "not_ready" && method === "POST"
          && (path.startsWith("/api/research/studies/") || path.startsWith("/api/research/conversations/")) && (path.endsWith("/jobs") || path.endsWith("/retry"));
        const error = new WorkbenchError(str(detail.message).slice(0, 500) || unavailable, str(detail.code) || "request_failed", response.status,
          write && response.status >= 500 && !rejectedBeforeAcceptance, str(detail.github_login) || undefined);
        if (path !== "/api/session" && (response.status === 401 || (response.status === 403 && (path.startsWith("/api/admin/") || /disabled|inactive|not_approved|not_admitted|not_allowed|membership/.test(error.code))))) {
          this.onSessionRejected?.(error);
        }
        throw error;
      }
      return data;
    } catch (error) { checkCancelled(); throw error; }
    finally { clearTimeout(timer); signal?.removeEventListener("abort", abort); this.controllers.delete(controller); }
  }
  async archives(cursor?: string, studyId?: string, signal?: AbortSignal) {
    const query = new URLSearchParams({ limit: "20" }); if (cursor) query.set("cursor", cursorValue(cursor)!); if (studyId) query.set("study_id", identifier(studyId));
    return parseCursorPage(await this.request(`/api/research/archives?${query}`, "GET", undefined, undefined, signal), "reports", parseArchivedReport);
  }
  async deleteArchive(reportId: string): Promise<DeleteReceipt> {
    let raw: unknown;
    try { raw = await this.request(`/api/research/archives/${identifier(reportId)}`, "DELETE"); }
    catch (failure) {
      if (failure instanceof WorkbenchError && failure.uncertain) throw new WorkbenchError("删除结果尚未确认，请检查原报告的删除结果。", failure.code, failure.status, true);
      throw failure;
    }
    let data: Record<string, any>; try { data = obj(raw); } catch { throw new WorkbenchError("删除结果待确认，请检查原删除结果。", "invalid_delete_response", 0, true); }
    if (data.reportId !== reportId || !["pending","complete"].includes(data.deleteState) || (data.operationId != null && !validId(data.operationId))) throw new WorkbenchError("删除结果待确认，请检查原删除结果。", "invalid_delete_response", 0, true);
    return { reportId, deleteState: data.deleteState, operationId: data.operationId };
  }
  async adminRecords(filters: ResearchFilters = {}, cursor?: string, signal?: AbortSignal) {
    return parseCursorPage(await this.request(`/api/admin/research/records?${researchFilterQuery(filters, cursor)}`, "GET", undefined, undefined, signal), "jobs", parseAdminRecord);
  }
  async adminRecord(id: string, signal?: AbortSignal) {
    const data = await this.request(`/api/admin/research/records/${identifier(id)}`, "GET", undefined, undefined, signal);
    const record = parseAdminRecord(data.job ?? data); if (record.id !== id) throw new WorkbenchError(unavailable, "invalid_response"); return record;
  }
  async adminReports(filters: ResearchFilters = {}, cursor?: string, signal?: AbortSignal) {
    return parseCursorPage(await this.request(`/api/admin/research/reports?${researchFilterQuery(filters, cursor)}`, "GET", undefined, undefined, signal), "reports", parseAdminReport);
  }
  async adminReport(id: string, signal?: AbortSignal) {
    const data = await this.request(adminReportPath(id), "GET", undefined, undefined, signal);
    const report = parseAdminReport(data.report ?? data); if (report.id !== id) throw new WorkbenchError(unavailable, "invalid_response"); return report;
  }
  adminReportFile(id: string, format: "html" | "pdf" | "json", signal?: AbortSignal): Promise<Blob> { return this.request(adminReportPath(id, format), "GET", undefined, undefined, signal, true); }
  async session(signal?: AbortSignal): Promise<Session> {
    return this.readSession("/api/session", signal);
  }
  async me(signal?: AbortSignal): Promise<Session> {
    return this.readSession("/auth/me", signal);
  }
  private async readSession(path: string, signal?: AbortSignal): Promise<Session> {
    const epoch = this.epoch, authEpoch = this.authEpoch;
    try {
      const data = await this.request(path, "GET", undefined, undefined, signal);
      if (epoch !== this.epoch || authEpoch !== this.authEpoch || signal?.aborted) throw new DOMException("Aborted", "AbortError");
      return this.acceptSessionPayload(data);
    } catch (error) {
      // A pre-login check cannot reject the credentials being established by local auth.
      if (authEpoch !== this.authEpoch) throw new DOMException("Aborted", "AbortError");
      throw error;
    }
  }
  async localLogin(username: string, password: string, signal?: AbortSignal): Promise<Session> {
    return this.localSession("/auth/local/login", { username, password }, signal);
  }
  async localRegister(username: string, password: string, displayName?: string, signal?: AbortSignal): Promise<Session> {
    return this.localSession("/auth/local/register", { username, password, ...(displayName?.trim() ? { displayName: displayName.trim() } : {}) }, signal);
  }
  private async localSession(path: string, body: { username: string; password: string; displayName?: string }, signal?: AbortSignal): Promise<Session> {
    this.authController?.abort();
    const myAuthEpoch = ++this.authEpoch, controller = new AbortController();
    this.authController = controller;
    const abort = () => controller.abort();
    if (signal?.aborted) abort(); else signal?.addEventListener("abort", abort, { once: true });
    try {
      const data = await this.request(path, "POST", body, undefined, controller.signal, false, true);
      // Check before mutating shared credentials, even if a transport ignored cancellation.
      if (myAuthEpoch !== this.authEpoch || controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      return this.acceptSessionPayload(obj(data));
    }
    catch (error) {
      if (error instanceof WorkbenchError && error.code === "invalid_response") throw new WorkbenchError(authErrorMessage("invalid_response"), "invalid_response");
      throw error;
    } finally {
      signal?.removeEventListener("abort", abort);
      if (this.authController === controller) this.authController = undefined;
    }
  }
  private acceptSessionPayload(data: Record<string, any>): Session {
    const member = parseMember(data.member);
    if (data.authenticated !== true || !str(data.csrf_token) || !Number.isFinite(Date.parse(data.expires_at))) {
      throw new WorkbenchError(unavailable, "invalid_response");
    }
    if (Date.parse(data.expires_at) <= Date.now()) throw new WorkbenchError("登录会话已过期，请重新登录。", "session_expired", 401);
    if (member.status !== "active") throw new WorkbenchError("当前账号无法使用研究工作台。", member.status === "disabled" ? "member_disabled" : "not_admitted", 403, false, member.github_login || undefined);
    if (this.sessionOwner !== member.user_id) this.cancelPending();
    this.sessionOwner = member.user_id; this.csrf = data.csrf_token;
    return { authenticated: true, member, csrf_token: data.csrf_token, expires_at: data.expires_at };
  }
  logout(all = false) { return this.request(`/api/session/${all ? "logout-all" : "logout"}`, "POST", {}); }
  async conversations(offset = 0, search = "", signal?: AbortSignal) {
    return parsePage(await this.request("/api/research/conversations?" + new URLSearchParams({ offset: String(offset), limit: "20", search }), "GET", undefined, undefined, signal), "conversations", parseConversation);
  }
  async conversation(id: string, signal?: AbortSignal) {
    const result = parseConversation(await this.request("/api/research/conversations/" + identifier(id), "GET", undefined, undefined, signal));
    if (result.id !== id) throw new WorkbenchError(unavailable, "invalid_response"); return result;
  }
  async createConversation(name: string, projectId: string | null, key: string) {
    const raw = await this.request("/api/research/conversations", "POST", { name, projectId }, key);
    try { const result = parseConversation(raw); if (result.projectId !== projectId) throw new WorkbenchError(unavailable, "invalid_response"); return result; } catch (failure) { throw submissionParseError(failure, true); }
  }
  async renameConversation(id: string, name: string) { return parseConversation(await this.request("/api/research/conversations/" + identifier(id), "PATCH", { name })); }
  deleteConversation(id: string) { return this.request("/api/research/conversations/" + identifier(id), "DELETE"); }
  async conversationJobs(id: string, offset = 0, signal?: AbortSignal) {
    return parsePage(await this.request("/api/research/conversations/" + identifier(id) + "/jobs?" + new URLSearchParams({ offset: String(offset), limit: "20" }), "GET", undefined, undefined, signal), "jobs", parseConversationJob);
  }
  async conversationJob(id: string, job: string, signal?: AbortSignal) {
    const result = parseConversationJob(await this.request("/api/research/conversations/" + identifier(id) + "/jobs/" + identifier(job), "GET", undefined, undefined, signal));
    if (result.id !== job) throw new WorkbenchError(unavailable, "invalid_response"); return result;
  }
  async generateInConversation(id: string, query: string, days: number, key: string) {
    const raw = await this.request("/api/research/conversations/" + identifier(id) + "/jobs", "POST", { query, days }, key);
    try { return parseConversationJob(raw); } catch (failure) { throw submissionParseError(failure); }
  }
  async retryInConversation(id: string, job: string, key: string) {
    const raw = await this.request("/api/research/conversations/" + identifier(id) + "/jobs/" + identifier(job) + "/retry", "POST", {}, key);
    try { return parseConversationJob(raw); } catch (failure) { throw submissionParseError(failure); }
  }
  deleteConversationJob(id: string, job: string) { return this.request("/api/research/conversations/" + identifier(id) + "/jobs/" + identifier(job), "DELETE"); }
  async ownerReports(cursor?: string, signal?: AbortSignal) {
    const query = new URLSearchParams({ limit: "20" }); if (cursor) query.set("cursor", cursorValue(cursor)!);
    return parseCursorPage(await this.request("/api/research/reports?" + query, "GET", undefined, undefined, signal), "reports", parseOwnerReport);
  }
  async ownerReport(id: string, signal?: AbortSignal) {
    const result = parseOwnerReport(await this.request("/api/research/reports/" + identifier(id), "GET", undefined, undefined, signal));
    if (result.id !== id) throw new WorkbenchError(unavailable, "invalid_response"); return result;
  }
  async studies(offset = 0, search = "", signal?: AbortSignal) {
    return parsePage(await this.request(`/api/research/studies?${new URLSearchParams({ offset: String(offset), limit: "20", search })}`, "GET", undefined, undefined, signal), "studies", parseStudy);
  }
  async study(id: string, signal?: AbortSignal) {
    const data = await this.request(`/api/research/studies/${identifier(id)}`, "GET", undefined, undefined, signal);
    const study = parseStudy(data.study ?? data);
    if (study.id !== id) throw new WorkbenchError(unavailable, "invalid_response");
    return study;
  }
  async createStudy(name: string, description: string, key: string) {
    const data = await this.request("/api/research/studies", "POST", { name, description }, key);
    try { return parseStudy(data?.study ?? data); }
    catch (error) { throw submissionParseError(error, true); }
  }
  async renameStudy(id: string, name: string) {
    const data = await this.request(`/api/research/studies/${identifier(id)}`, "PATCH", { name });
    return parseStudy(data.study ?? data);
  }
  deleteStudy(id: string) { return this.request(`/api/research/studies/${identifier(id)}`, "DELETE"); }
  async jobs(studyId: string, offset = 0, signal?: AbortSignal) {
    return parsePage(await this.request(`/api/research/studies/${identifier(studyId)}/jobs?offset=${offset}&limit=20`, "GET", undefined, undefined, signal), "jobs", (v) => parseJob(v, studyId));
  }
  async job(studyId: string, jobId: string, signal?: AbortSignal) {
    const data = await this.request(jobPath(studyId, jobId), "GET", undefined, undefined, signal);
    const job = parseJob(data.job ?? data, studyId);
    if (job.id !== jobId) throw new WorkbenchError(unavailable, "invalid_response");
    return job;
  }
  async generate(studyId: string, query: string, days: number, key: string) {
    const data = await this.request(`/api/research/studies/${identifier(studyId)}/jobs`, "POST", { query, days }, key);
    try { return parseJob(data?.job ?? data, studyId); }
    catch (error) { throw submissionParseError(error); }
  }
  async retry(studyId: string, jobId: string, key: string) {
    const data = await this.request(`${jobPath(studyId, jobId)}/retry`, "POST", {}, key);
    try { return parseJob(data?.job ?? data, studyId); }
    catch (error) { throw submissionParseError(error); }
  }
  deleteJob(studyId: string, jobId: string) { return this.request(jobPath(studyId, jobId), "DELETE"); }
  async usage(signal?: AbortSignal) { return parseUsage(await this.request("/api/research/usage", "GET", undefined, undefined, signal)); }
  async report(studyId: string, jobId: string, format: "html" | "pdf" | "json", signal?: AbortSignal): Promise<Blob> {
    return this.request(`${jobPath(studyId, jobId)}/report.${format}`, "GET", undefined, undefined, signal, true);
  }
  async members(offset = 0, signal?: AbortSignal): Promise<{ items: Member[]; nextOffset?: number }> {
    const data = await this.request(`/api/admin/members?limit=100&offset=${offset}`, "GET", undefined, undefined, signal);
    if (!Array.isArray(data.members)) throw new WorkbenchError(unavailable, "invalid_response");
    return { items: data.members.map(parseMember), nextOffset: typeof data.next_offset === "number" ? data.next_offset : undefined };
  }
  async resolveMember(github_login: string): Promise<MemberResolution> {
    const data = await this.request("/api/admin/members/resolve", "POST", { github_login });
    const identity = obj(data.identity);
    if (!str(identity.github_login) || typeof identity.github_id !== "number" || !str(data.confirmation_token)) throw new WorkbenchError(unavailable, "invalid_response");
    return { github_id: identity.github_id, github_login: identity.github_login, confirmation_token: data.confirmation_token };
  }
  async admit(confirmation_token: string) { return this.request("/api/admin/members", "POST", { confirmation_token }); }
  async updateMember(id: string, patch: MemberPatch): Promise<Member> {
    for (const key of ["local_file_bytes_limit", "local_file_count_limit"] as const) {
      const value = patch[key];
      if (value !== undefined && (!Number.isSafeInteger(value) || value < 1)) throw new WorkbenchError("上传额度须为正整数。", "invalid_input");
    }
    const data = await this.request(`/api/admin/members/${identifier(id)}`, "PATCH", patch);
    try {
      const member = parseMember(data?.member);
      if (member.user_id !== id) throw new Error("target mismatch");
      for (const key of ["local_file_bytes_limit", "local_file_count_limit"] as const) {
        if (patch[key] !== undefined && member[key] === undefined) throw new Error("missing upload limit confirmation");
      }
      return member;
    } catch {
      throw new WorkbenchError("保存结果待确认，请刷新核对。", "invalid_response", 200, true);
    }
  }
  async queue(offset = 0, signal?: AbortSignal): Promise<Page<QueueItem>> {
    const data = await this.request(`/api/admin/research/queue?limit=20&offset=${offset}`, "GET", undefined, undefined, signal);
    if (!Array.isArray(data.jobs) || optionalCount(data.total) === undefined) throw new WorkbenchError(unavailable, "invalid_response");
    const items = data.jobs.map((value: unknown): QueueItem => {
      const item = obj(value);
      if (!["queued", "running"].includes(item.status)) throw new WorkbenchError(unavailable, "invalid_response");
      return { id: identifier(item.id), studyId: identifier(item.studyId), ownerUserId: identifier(item.userId), githubLogin: loginName(item.githubLogin), username: localName(item.username),
        status: item.status, stage: str(item.stage) || undefined, createdAt: str(item.createdAt) || undefined, updatedAt: str(item.updatedAt) || undefined,
        waitSeconds: seconds(item.waitSeconds), runningSeconds: item.runningSeconds === null ? null : seconds(item.runningSeconds) };
    });
    return { items, total: data.total, offset, limit: 20 };
  }
  async adminUsage(day: string, signal?: AbortSignal): Promise<AdminUsage> {
    if (!validUsageDay(day)) throw new WorkbenchError("统计日期无效，请重新选择。", "invalid_input");
    const data = await this.request(`/api/admin/research/usage?${new URLSearchParams({ day })}`, "GET", undefined, undefined, signal);
    if (!Array.isArray(data.usage) || !validUsageDay(data.day) || data.day !== day) throw new WorkbenchError("用量统计日期未确认，请刷新重试。", "invalid_response");
    return { day: data.day, items: data.usage.map((value: unknown) => {
      const item = obj(value);
      if (item.day !== undefined && item.day !== data.day) throw new WorkbenchError("用量记录日期不一致，请刷新重试。", "invalid_response");
      return { userId: identifier(item.userId), githubLogin: loginName(item.githubLogin), username: localName(item.username), usage: {
        accepted: optionalCount(item.accepted), charged: optionalCount(item.charged), refunded: optionalCount(item.refunded),
        succeeded: optionalCount(item.succeeded), failed: optionalCount(item.failed),
      } };
    }) };
  }
  async audit(offset = 0, signal?: AbortSignal, filters: AuditFilters = {}): Promise<AuditPage> {
    const query = new URLSearchParams({ limit: "50", offset: String(offset) });
    for (const key of ["action", "actor", "target", "result"] as const) {
      const value = filters[key]; if (value) { if (value.length > 81) throw new WorkbenchError("筛选条件过长。", "invalid_filter"); query.set(key, value); }
    }
    if (filters.from) query.set("from", requiredDate(filters.from)); if (filters.until) query.set("until", requiredDate(filters.until));
    if (filters.from && filters.until && Date.parse(filters.from) >= Date.parse(filters.until)) throw new WorkbenchError("请选择有效的起止日期。", "invalid_filter");
    const data = await this.request("/api/admin/audit?" + query, "GET", undefined, undefined, signal);
    if (!Array.isArray(data.events) || (data.next_offset != null && (optionalCount(data.next_offset) === undefined || data.next_offset <= offset))) throw new WorkbenchError(unavailable, "invalid_response");
    return { total: optionalCount(data.total), nextOffset: data.next_offset ?? undefined, items: data.events.map((value: unknown): AuditItem => {
      const item = obj(value);
      return { id: str(item.id) || undefined, userId: optionalId(item.userId), action: str(item.action), actorType: ["member", "system", "unknown"].includes(item.actorType) ? item.actorType : undefined,
        actorUserId: optionalId(item.actorUserId), actorGithubLogin: loginName(item.actorGithubLogin), actorUsername: localName(item.actorUsername), targetUserId: optionalId(item.targetUserId), targetGithubLogin: loginName(item.targetGithubLogin), targetUsername: localName(item.targetUsername),
        studyId: optionalId(item.studyId), jobId: optionalId(item.jobId), createdAt: str(item.createdAt) || undefined, result: str(item.result) || undefined, format: ["html","pdf","json"].includes(item.format) ? item.format : undefined };
    }) };
  }
}

export function workbenchEntry(configured: string | undefined): string | undefined {
  if (!configured || /[\u0000-\u001f\u007f\\]/.test(configured)) return undefined;
  const raw = configured.trim();
  if (!/^https:\/\/[^/\s]+(?:\/)?$/i.test(raw)) return undefined;
  try {
    const url = new URL(raw);
    if (raw.replace(/\/$/, "").toLowerCase() !== url.origin.toLowerCase()) return undefined;
    const hostname = url.hostname.replace(/\.+$/, "");
    if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash
      || url.hostname.endsWith(".") || hostname === "trycloudflare.com" || hostname.endsWith(".trycloudflare.com") || url.pathname !== "/") return undefined;
    return `${url.origin}/#/research`;
  } catch { return undefined; }
}
export function workbenchLoginEntry(configured: string | undefined): string | undefined {
  const entry = workbenchEntry(configured);
  return entry ? `${new URL(entry).origin}/#/login` : undefined;
}
export function privateLocation(studyId?: string, jobId?: string) {
  const params = new URLSearchParams();
  if (studyId) params.set("study", identifier(studyId));
  if (jobId && studyId) params.set("job", identifier(jobId));
  return `/research${params.size ? `?${params}` : ""}`;
}

function parseConversationJob(value: unknown): Job {
  const data = obj(value); return parseJob(data, identifier(data.studyId));
}
export function parseConversation(value: unknown): Conversation {
  const data = obj(value), study = parseStudy(data);
  if (data.projectId !== null && !validId(data.projectId)) throw new WorkbenchError(unavailable, "invalid_response");
  if (!Number.isSafeInteger(data.requestCount) || data.requestCount < 0 || typeof data.legacy !== "boolean") throw new WorkbenchError(unavailable, "invalid_response");
  const storageStudyId = identifier(data.storageStudyId), latestJob = data.latestJob == null ? undefined : parseConversationJob(data.latestJob);
  if (latestJob && latestJob.studyId !== storageStudyId) throw new WorkbenchError(unavailable, "invalid_response");
  return { ...study, projectId: data.projectId, storageStudyId, requestCount: data.requestCount, legacy: data.legacy, latestJob };
}

/** Existing report/retention UI, with its study-shaped calls scoped to one conversation. */
export class ConversationWorkbenchApi extends WorkbenchApi {
  constructor(private readonly source: WorkbenchApi) { super(); }
  override study(id: string, signal?: AbortSignal) { return this.source.conversation(id, signal); }
  override jobs(id: string, offset = 0, signal?: AbortSignal) { return this.source.conversationJobs(id, offset, signal); }
  override job(id: string, job: string, signal?: AbortSignal) { return this.source.conversationJob(id, job, signal); }
  override generate(id: string, query: string, days: number, key: string) { return this.source.generateInConversation(id, query, days, key); }
  override retry(id: string, job: string, key: string) { return this.source.retryInConversation(id, job, key); }
  override renameStudy(id: string, name: string) { return this.source.renameConversation(id, name); }
  override deleteStudy(id: string) { return this.source.deleteConversation(id); }
  override deleteJob(id: string, job: string) { return this.source.deleteConversationJob(id, job); }
  override usage(signal?: AbortSignal) { return this.source.usage(signal); }
  override report(study: string, job: string, format: "html" | "pdf" | "json", signal?: AbortSignal) { return this.source.report(study, job, format, signal); }
  override deleteArchive(id: string) { return this.source.deleteArchive(id); }
}

function parseOwnerReport(value: unknown): OwnerReport {
  const data = obj(value), createdAt = optionalDate(data.createdAt); return { ...parseConversationJob({ ...data, createdAt: createdAt ?? data.finishedAt }), createdAt: createdAt ?? "", projectId: optionalId(data.projectId), projectName: str(data.projectName) || undefined, conversationId: optionalId(data.conversationId), conversationName: str(data.conversationName) || undefined };
}
