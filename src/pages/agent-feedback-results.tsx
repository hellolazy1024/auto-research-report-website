import "./agent-feedback-results.css";
import { Link } from "react-router-dom";
import { parseSourceIdentity, publicSelectionPath, type PublicTarget } from "./public-content-source";

export interface FeedbackLookupArguments { query: string; offset: number; limit: number; state?: string | null; rating?: string | null; status?: string | null; feedbackId?: string | null; }
export interface FeedbackLookupItem { id: string; revision: number; state: string; rating: string; assessment: string; note: string; result: string; highlightText: string; target: PublicTarget; textTruncated: boolean; }
export interface FeedbackLookupPage { items: FeedbackLookupItem[]; filteredTotal: number; scannedItems: number; hasMore: boolean; nextOffset: number | null; lookup: Omit<FeedbackLookupArguments, "offset">; }
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const integer = (v: unknown, max = 1_000_000_000): v is number => Number.isSafeInteger(v) && (v as number) >= 0 && (v as number) <= max;
export function feedbackLookupPage(v: unknown): FeedbackLookupPage | undefined {
  if (!object(v) || v.countScope !== "filters_without_keyword_or_id" || !Array.isArray(v.items) || v.items.length > 20 || v.returnedItems !== v.items.length || !integer(v.filteredTotal) || !integer(v.scannedItems, 100) || typeof v.hasMore !== "boolean" || (v.hasMore ? !integer(v.nextOffset, 1_000_000) || v.nextOffset === 0 : v.nextOffset !== null) || !object(v.lookup)) return;
  const a = v.lookup;
  if (typeof a.query !== "string" || [...a.query].length > 4000 || !integer(a.limit, 20) || a.limit === 0 || ![null, undefined, "active", "withdrawn"].includes(a.state as string | null | undefined) || ![null, undefined, "helpful", "problem"].includes(a.rating as string | null | undefined) || ![null, undefined, "pending", "needs_evidence", "accepted", "declined"].includes(a.status as string | null | undefined) || (a.feedbackId != null && (typeof a.feedbackId !== "string" || a.feedbackId.length > 100))) return;
  const items: FeedbackLookupItem[] = [];
  for (const item of v.items) {
    if (!object(item) || typeof item.id !== "string" || !/^[a-f0-9-]{36}$/i.test(item.id) || !integer(item.revision) || item.revision === 0 || !["active", "withdrawn"].includes(String(item.state)) || !["helpful", "problem"].includes(String(item.rating)) || !["pending", "needs_evidence", "accepted", "declined"].includes(String(item.assessment)) || ![item.note, item.result, item.highlightText].every(t => typeof t === "string" && [...t].length <= 1000) || !object(item.target) || typeof item.target.dailyReportId !== "string" || !parseSourceIdentity(item.target.dailyReportId) || typeof item.target.anchor !== "string" || item.target.anchor.length > 10000) return;
    items.push(item as unknown as FeedbackLookupItem);
  }
  return { items, filteredTotal: v.filteredTotal, scannedItems: v.scannedItems, hasMore: v.hasMore, nextOffset: v.nextOffset as number | null, lookup: a as unknown as FeedbackLookupPage["lookup"] };
}
const labels: Record<string, string> = { active: "有效", withdrawn: "已撤回", helpful: "有帮助", problem: "存在问题", pending: "待审核", needs_evidence: "待补充证据", accepted: "已采纳", declined: "未采纳" };
export function FeedbackLookupCard({ page, disabled, onNext }: { page: FeedbackLookupPage; disabled?: boolean; onNext?: () => void }) {
  return <section className="wb-agent-note-results" aria-label="本人反馈查询结果">
    <p>筛选范围共 {page.filteredTotal} 条；本次扫描 {page.scannedItems} 条，匹配 {page.items.length} 条。总数未按关键词或单条 ID 过滤。</p>
    {page.items.map(item => <article key={item.id}><p>{labels[item.rating]} · {labels[item.state]} · {labels[item.assessment]}</p>
      <blockquote>{item.highlightText}</blockquote><p>{item.note || "未填写说明"}</p><p>处理结果：{item.result || "尚无处理结果"}</p>
      {item.textTruncated && <p>长文本仅显示部分，请查看详情。</p>}
      <Link to={`/feedback?id=${encodeURIComponent(item.id)}`}>查看反馈详情</Link>{" · "}<Link to={publicSelectionPath(item.target)}>查看原文</Link>
    </article>)}
    {!page.items.length && <p>本次扫描未找到匹配反馈。</p>}
    <p>已采纳不代表已修改或发布。反馈发生变化后，请重新查询最新状态。</p>
    {page.hasMore && <button type="button" disabled={disabled || !onNext} onClick={onNext}>准备查询下一页反馈</button>}
  </section>;
}
