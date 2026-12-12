type Quality = { reviewOutcome?: string; synthesisOutcome?: string; reviewStatus?: string; synthesisStatus?: string };
const reviewLabels: Record<string, string> = { approved: "审查通过", needs_revision: "需修订", needs_review: "审查结果未明确", unavailable: "审查不可用", insufficient_evidence: "证据不足" };
export const reviewLabel = (status?: string) => reviewLabels[status ?? ""] ?? (status ? "未知状态" : "未提供");
const synthesisLabels: Record<string, string> = { generated: "已生成综合分析", unavailable: "综合未生成", insufficient_evidence: "证据不足" };
export const synthesisLabel = (status?: string) => synthesisLabels[status ?? ""] ?? (status ? "未知状态" : "未提供");
export function qualityLabels(job: Quality) {
  // Keep the producer's needs_revision distinct from legacy needs_review normalization.
  const review = job.reviewOutcome ?? job.reviewStatus, synthesis = job.synthesisOutcome ?? job.synthesisStatus;
  if (!review && !synthesis) return ["质量状态未提供"];
  const labels: string[] = [];
  if (review !== "approved") labels.push(!review ? "审查状态未提供" : reviewLabel(review) === "未知状态" ? "审查状态未知" : reviewLabel(review));
  if (synthesis !== "generated") labels.push(!synthesis ? "综合状态未提供" : synthesisLabel(synthesis) === "未知状态" ? "综合状态未知" : synthesisLabel(synthesis));
  return [...new Set(labels)];
}
export type ReportInfo = { range?: { start: string; end: string }; reviewOutcome?: string; synthesisOutcome?: string;
  issues: { claim?: string; reason: string; sourceIds: string[] }[] };
const object = (value: unknown): Record<string, any> => value && typeof value === "object" && !Array.isArray(value) ? value : {};
export type QualityStatus = "sufficient" | "limited" | "insufficient" | "unavailable" | "unknown";
export type ResearchNextAction = { action: "adjust_terms" | "expand_days" | "retry_later"; label: string };
export type ResearchQuality = {
  qualityStatus: QualityStatus; bodyProduced: boolean | null;
  evidence: Partial<Record<"papersRetrieved" | "papersRead" | "directSources" | "relatedSources", number>>;
  missingRequirements: string[]; reasonCodes: string[]; nextActions: ResearchNextAction[];
};
const qualityStatuses = ["sufficient", "limited", "insufficient", "unavailable", "unknown"];
const evidenceKeys = ["papersRetrieved", "papersRead", "directSources", "relatedSources"] as const;
const safeCode = (value: unknown): value is string => typeof value === "string" && /^[a-zA-Z][a-zA-Z0-9_:.-]*$/.test(value);
const shortText = (value: unknown, limit: number) => typeof value === "string" && value.trim() && !/[\p{C}<>]|:\/\//u.test(value) ? [...value.trim()].slice(0, limit).join("") : "";
export function researchTitle(value: unknown, query: string): string {
  return shortText(value, 32) || shortText(query.replace(/\s+/g, " "), 32) || "研究结果";
}
export function parseResearchQuality(value: unknown): ResearchQuality {
  const unknown: ResearchQuality = { qualityStatus: "unknown", bodyProduced: null, evidence: {}, missingRequirements: [], reasonCodes: [], nextActions: [] };
  const data = object(value), evidence = object(data.evidence);
  if (!qualityStatuses.includes(data.qualityStatus) || data.qualityStatus === "unknown" || typeof data.bodyProduced !== "boolean"
    || evidenceKeys.some(key => !Number.isInteger(evidence[key]) || evidence[key] < 0 || evidence[key] > 2 ** 31 - 1)
    || ["missingRequirements", "reasonCodes"].some(key => !Array.isArray(data[key]) || !data[key].every(safeCode))
    || !Array.isArray(data.nextActions)) return unknown;
  // Match the producer's sufficient contract, including PR-only direct evidence.
  if (data.qualityStatus === "sufficient" && (data.bodyProduced !== true || data.missingRequirements.length > 0
    || evidence.directSources < 1 || data.reasonCodes.length > 0)) return unknown;
  const nextActions: ResearchNextAction[] = [];
  for (const raw of data.nextActions.slice(0, 8)) {
    const item = object(raw), label = shortText(item.label, 64);
    if (!["adjust_terms", "expand_days", "retry_later"].includes(item.action) || !label || nextActions.some(old => old.action === item.action)) continue;
    nextActions.push({ action: item.action, label });
  }
  return { qualityStatus: data.qualityStatus, bodyProduced: data.bodyProduced,
    evidence: Object.fromEntries(evidenceKeys.map(key => [key, evidence[key]])),
    missingRequirements: [...new Set<string>(data.missingRequirements.slice(0, 8).map((item: string) => item.slice(0, 128)))],
    reasonCodes: [...new Set<string>(data.reasonCodes.slice(0, 8).map((item: string) => item.slice(0, 128)))], nextActions };
}
export const researchQualityCopy: Record<QualityStatus, { status: string; description: string; open: string }> = {
  sufficient: { status: "研究完成，可打开报告", description: "已完成本次问题覆盖评估。证据阅读范围和限制请以报告为准。", open: "打开报告" },
  limited: { status: "已生成部分结果", description: "部分问题或要求尚未回答，请先查看缺项与已有结果。", open: "查看已有结果" },
  insufficient: { status: "证据不足", description: "现有证据不足以回答研究问题，已找到的材料仍可查看。", open: "查看已找到材料" },
  unavailable: { status: "研究未完成", description: "本次研究停止，尚未形成可核查的完整结论。", open: "查看已有材料" },
  unknown: { status: "旧版报告，尚无问题覆盖评估", description: "质量评估缺失或格式无法识别，无法确认问题是否得到充分回答。", open: "打开报告" },
};
const reasonLabels: Record<string, string> = {
  no_papers: "未检索到论文材料", no_papers_read: "论文阅读证据尚未核查", no_direct_evidence: "未找到直接支持问题的论文或材料",
  related_only_pr: "仅有间接参考，不能代替直接研究证据", empty_synthesis: "未形成有证据支持的实质正文",
  question_unanswered: "部分问题尚未回答", missing_output: "要求的研究输出尚未完成", review_not_approved: "研究正文的独立审阅尚未通过",
  source_limited: "部分来源不可用或检索范围受限", budget_exhausted: "已达到本次研究的预算或时间上限",
  source_unavailable: "检索来源不可用，研究已停止", model_unavailable: "综合或审阅未完成，研究已停止",
  papers_not_cited_in_body: "论文尚未有效支持研究正文", paper_reading_unavailable: "论文阅读核查未完成", invalid_citations: "部分来源引用未通过核查",
};
const requirementLabels: Record<string, string> = {
  papers: "论文材料", papers_read: "论文阅读核查", papers_cited_in_body: "正文中的论文证据", paper_reading_review: "论文阅读审阅",
  substantive_body: "有证据支持的正文", direct_evidence: "直接证据", valid_citations: "有效引用", research_questions: "研究问题回答",
  independent_review: "独立审阅", complete_sources: "完整来源核查", research_budget: "预算内的完整研究", research_synthesis: "研究综合与核查",
  mechanism_comparison: "机制比较", evidence_limits: "证据限制说明", minimal_validation: "最小验证方案",
};
export const researchReasonLabel = (code: string) => Object.hasOwn(reasonLabels, code) ? reasonLabels[code] : `研究限制：${code}`;
export const researchRequirementLabel = (code: string) => Object.hasOwn(requirementLabels, code) ? requirementLabels[code] : code.startsWith("question:") ? `研究问题 ${code.slice(9)} 尚未回答` : `未完成要求：${code}`;
const date = (value: unknown): value is string => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
  && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().startsWith(value);
export function parseReportInfo(value: unknown): ReportInfo {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid report metadata");
  const report = object(value), coverage = object(report.coverage), review = object(report.review);
  const checks = Array.isArray(review.checks) ? review.checks : [];
  // Prefer final issues; earlier resolved review passes are not current problems.
  const issues = Array.isArray(review.issues) ? review.issues : object(checks.at(-1)).issues;
  return {
    range: date(coverage.startDate) && date(coverage.endDate) && coverage.startDate <= coverage.endDate ? { start: coverage.startDate, end: coverage.endDate } : undefined,
    reviewOutcome: typeof review.status === "string" ? review.status : undefined,
    synthesisOutcome: typeof report.synthesisStatus === "string" ? report.synthesisStatus : undefined,
    issues: Array.isArray(issues) ? issues.flatMap((value: unknown) => {
      if (typeof value === "string") return value.trim() ? [{ reason: value, sourceIds: [] as string[] }] : [];
      const issue = object(value);
      if (typeof issue.reason !== "string" || !issue.reason.trim()) return [];
      return [{ reason: issue.reason, claim: typeof issue.claim === "string" ? issue.claim : undefined,
        sourceIds: Array.isArray(issue.sourceIds) ? issue.sourceIds.filter((id: unknown): id is string => typeof id === "string") : [] }];
    }) : [],
  };
}
