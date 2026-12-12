import type { AgentSkillName } from "./workbench-agent-contracts";

export const NATURE_SKILLS = {
  paper_reading: { label: "精读论文", description: "背景–问题–机制–实验因果链与组会 PPT 大纲" },
  problem_definition: { label: "定义问题", description: "现实边界线、限制墙与六字段破局路线卡" },
  method_design: { label: "设计方法", description: "同预算强基线与最小先否证实验计划" },
  review_diagnosis: { label: "审稿诊断", description: "主张–证据盘点与审稿诊断" },
} as const;
export type NatureSkillKey = keyof typeof NATURE_SKILLS;
// Composer modes are separate from the ordinary chat tool wire contract.
export type ComposerSkill = AgentSkillName | NatureSkillKey;
export function isNatureSkill(value: unknown): value is NatureSkillKey {
  return typeof value === "string" && Object.hasOwn(NATURE_SKILLS, value);
}
export function natureSkillRequest(text: string, selected: ComposerSkill | null) {
  const match = /^\s*@(精读论文|定义问题|设计方法|审稿诊断)(?=\s|$)\s*/u.exec(text);
  const skill = match ? (Object.keys(NATURE_SKILLS) as NatureSkillKey[]).find(key => NATURE_SKILLS[key].label === match[1])! : selected;
  return isNatureSkill(skill) ? { skill, query: (match ? text.slice(match[0].length) : text).trim() } : null;
}

export const AGENT_SKILL_LABELS: Record<AgentSkillName, string> = {
  auto_retrieval: "自动检索", feedback_lookup: "查询我的反馈",
  kb_decision_search: "检索知识库", report_section_reader: "阅读报告章节", public_daily_search: "检索公开日报",
  research_query: "深度研究", decompose_report: "拆解报告", compare_reports: "跨报告对比", note_lookup: "检索笔记",
};

export function normalizeRequestedSkill(value: unknown): AgentSkillName | null {
  return typeof value === "string" && Object.hasOwn(AGENT_SKILL_LABELS, value) ? value as AgentSkillName : null;
}
