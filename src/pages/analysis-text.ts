import type { AclGraphProblem } from "./aclgraph-analysis";
import type { SpecDecProblem } from "./specdec-analysis";

export type AnalysisSection = { id: string; title: string; groups: { title: string; paragraphs: string[] }[] };
export type AnalysisText = { topic: string; sections: AnalysisSection[] };
export const DEFINITION_LABELS = {
  scenario: "场景", trigger: "触发条件", object: "作用对象", currentBehavior: "当前行为",
  impact: "影响", constraints: "约束", priorWorkBoundary: "已有方案与本题边界",
} as const;

export function graphSections(problems: readonly AclGraphProblem[], diagnosis = false): AnalysisSection[] {
  return problems.map(({ id, title, gap, definition, assessment }) => ({ id, title, groups: [
    { title: diagnosis ? "背景与场景" : "背景（痛点与场景）", paragraphs: [gap.background] },
    { title: assessment ? "已有进展与边界" : diagnosis ? "现有工作与进展" : "现有工作局限", paragraphs: [gap.existingLimitations] },
    { title: assessment ? "下一步判断" : diagnosis ? "研究机会" : "研究机会（Research Gap）", paragraphs: [gap.researchOpportunity.trim() || assessment?.reason || "暂无明确研究机会。"] },
    ...(gap.keyTakeaway ? [{ title: "关键判断", paragraphs: [gap.keyTakeaway] }] : []),
    ...(definition ? [{
      title: "问题边界（实施建议口径，非指南七问法原文）",
      paragraphs: Object.entries(DEFINITION_LABELS).map(([key, label]) => `${label}：${definition[key as keyof typeof definition]}`),
    }] : []),
    ...(assessment ? [
      { title: "判断依据", paragraphs: [assessment.reason] },
      { title: "A · 来源事实 / 作者报告", paragraphs: assessment.observations },
      { title: "B · 编辑综合推理", paragraphs: [assessment.inference] },
      { title: "C · 待真机验证", paragraphs: [assessment.validation] },
      { title: "停止或重开条件", paragraphs: [assessment.stopCondition] },
      ...(assessment.sourceRefs?.length ? [{ title: "源码与版本依据", paragraphs: assessment.sourceRefs.map(ref => `${ref.section}；证据版本：${ref.sourceRevision}；核验日期：${ref.checkedAt}。${ref.quoteExcerpt}`) }] : []),
    ] : []),
  ] }));
}

export function specSections(problems: readonly SpecDecProblem[]): AnalysisSection[] {
  return problems.map(({ id, title, background, limitations, opportunity }) => ({ id, title, groups: [
    { title: "背景（痛点与场景）", paragraphs: background.split("\n\n") },
    { title: "现有工作与进展", paragraphs: limitations.split("\n\n") },
    { title: "研究机会", paragraphs: opportunity.split("\n\n") },
  ] }));
}

export function analysisPointer(section: number, group?: number, paragraph?: number) {
  const base = `/analysis/${section}`;
  if (group === undefined) return base + "/title";
  return paragraph === undefined ? `${base}/${group}/title` : `${base}/${group}/${paragraph}`;
}

export function projectAnalysis(sections: AnalysisSection[]) {
  const blocks = new Map<string, string>();
  sections.forEach((section, i) => {
    blocks.set(analysisPointer(i), section.title);
    section.groups.forEach((group, j) => {
      blocks.set(analysisPointer(i, j), group.title);
      group.paragraphs.forEach((text, k) => blocks.set(analysisPointer(i, j, k), text));
    });
  });
  return blocks;
}
