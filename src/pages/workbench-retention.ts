import { useEffect, useReducer } from "react";

export const reportRetentionNotice = "本人可在线阅读30天，期满转为管理员可读的长期存档；本人可删除在线及归档报告。";
export const archivedReportNotice = "这份报告已超过 30 天，原文不再在线提供；摘要和你的笔记仍保留";
export const reportDeletionScope = "删除这份报告的在线内容、冷存档、全部格式和私有内容快照。确认后管理员也不能再读取，当前研究和其他报告保留。";
export const studyDeletionScope = "删除整项研究及其在线和归档报告、全部格式和私有内容快照。确认后管理员也不能再读取其中的报告。";
export const deletionAcceptedNotice = "删除已确认，所有角色的新读取已撤销；文件清理由后台继续处理。";
export const purgePendingNotice = "删除已确认，所有角色的新读取已撤销；文件清理仍在处理中。";

/** UI expiry is defense in depth; the website authorizes every actual read. */
export function deadlineReached(deadline: string | undefined, now = Date.now()): boolean {
  const until = deadline ? Date.parse(deadline) : NaN;
  return !Number.isFinite(until) || !Number.isFinite(now) || now >= until;
}

/** Timer caps handle 30 days without the browser's signed 32-bit timeout overflow. */
export function useReportDeadline(deadline: string | undefined, enforce = true): boolean {
  const [revision, refresh] = useReducer((value: number) => value + 1, 0);
  useEffect(() => {
    if (!enforce) return;
    const update = () => refresh();
    window.addEventListener("focus", update);
    window.addEventListener("pageshow", update);
    document.addEventListener("visibilitychange", update);
    const remaining = deadline ? Date.parse(deadline) - Date.now() : NaN;
    const timer = Number.isFinite(remaining) && remaining > 0 ? setTimeout(update, Math.min(remaining, 2147483647)) : undefined;
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", update);
      window.removeEventListener("pageshow", update);
      document.removeEventListener("visibilitychange", update);
    };
  }, [deadline, enforce, revision]);
  return enforce && deadlineReached(deadline);
}
