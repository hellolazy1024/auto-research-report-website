import type { MemberRole, ProjectKnowledgeSettings } from "./workbench-agent-contracts";
import { DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";

export interface WorkbenchAgentProjectSettingsProps {
  settings?: ProjectKnowledgeSettings; memberRole?: MemberRole; loading?: boolean; saving?: boolean; error?: string;
  disabled?: boolean; onChange: (patch: Partial<ProjectKnowledgeSettings>) => void;
}
const switches: [keyof ProjectKnowledgeSettings, string][] = [
  ["use_reports", "项目报告"], ["use_notes", "笔记"],
  ["use_public_daily", "公开日报"], ["use_global_memory", "我的记忆"],
];
const descriptions: Record<keyof ProjectKnowledgeSettings, string> = { use_reports: "本项目的深度研究报告", use_notes: "你在报告里划线写下的内容", use_public_daily: "每日大模型推理日报", use_global_memory: "在本项目中参考你保存过的记忆；不会影响记忆的保存与删除" };
export default function WorkbenchAgentProjectSettings({ settings = DEFAULT_PROJECT_SETTINGS, memberRole, loading, saving, error, disabled, onChange }: WorkbenchAgentProjectSettingsProps) {
  const readonly = memberRole === "viewer";
  return <section className="wb-agent-knowledge-settings" aria-label="可用资料" aria-busy={loading || saving}>
    {readonly && <p className="wb-agent-readonly-banner">当前账号可浏览资料，不能修改项目设置。</p>}
    {loading && <p role="status">正在读取知识配置…</p>}
    {error && <p role="alert">{error}</p>}
    <div className="wb-agent-knowledge-switches">{switches.map(([key, label]) => <div className="wb-agent-switch-row" key={key}>
      <span>{label}<small>{descriptions[key]}</small></span><button type="button" className="wb-agent-switch" role="switch" aria-label={label}
        aria-checked={settings[key]} aria-readonly={readonly} disabled={readonly || disabled || loading || saving}
        onClick={() => onChange({ [key]: !settings[key] })} />
    </div>)}</div>
  </section>;
}
