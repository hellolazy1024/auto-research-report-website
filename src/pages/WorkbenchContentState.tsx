import { FileQuestion, Archive, CircleAlert } from "lucide-react";
import { loginRouteFor } from "./workbench-navigation";
import { archivedReportNotice } from "./workbench-retention";

export interface ContentFailure { kind: "login" | "missing" | "archived" | "forbidden" | "retry"; message: string; retryable: boolean; }
export function contentFailure(error: unknown): ContentFailure {
  const value = error && typeof error === "object" ? error as { status?: number; code?: string } : {};
  if (value.status === 401 || ["authentication_required", "authz_stale", "session_expired"].includes(value.code || "")) return { kind: "login", message: "登录已过期，请重新登录", retryable: false };
  if (value.status === 410 || ["report_archived", "source_archived", "source_deleted"].includes(value.code || "")) return { kind: "archived", message: archivedReportNotice, retryable: false };
  if (value.status === 404) return { kind: "missing", message: "找不到这条内容，可能已被删除", retryable: false };
  if (value.status === 403) return { kind: "forbidden", message: "当前账号暂时无法查看这条内容", retryable: false };
  return { kind: "retry", message: "加载失败，请稍后重试", retryable: true };
}
/** Keep transport diagnostics out of the normal reading and editing flow. */
export function localizedRequestMessage(error: unknown, fallback = "加载失败，请稍后重试"): string {
  const value = error && typeof error === "object" ? error as { status?: number; code?: string; message?: string } : {};
  if ([401, 403, 404, 410].includes(value.status || 0) || (value.status || 0) >= 500) return contentFailure(error).message;
  return value.message && /[\u3400-\u9fff]/.test(value.message) ? value.message : fallback;
}
export default function WorkbenchContentState({ failure, onRetry, retryLabel = "重新读取记录" }: { failure: ContentFailure; onRetry?: () => void; retryLabel?: string }) {
  const empty = failure.kind === "missing" || failure.kind === "archived";
  const Icon = failure.kind === "archived" ? Archive : empty ? FileQuestion : CircleAlert;
  return <div className={empty ? "wb-content-empty" : "wb-content-notice"} role={empty ? "status" : "alert"}>
    <Icon size={empty ? 28 : 18} aria-hidden="true" /><p>{failure.message}</p>
    {failure.kind === "login" && <a className="wb-button" href={`#${loginRouteFor("/research", "")}`}>重新登录</a>}
    {failure.retryable && onRetry && <button onClick={onRetry}>{retryLabel}</button>}
  </div>;
}
