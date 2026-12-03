import type { MemberRole, ProjectKnowledgeSettings } from "./workbench-agent-contracts";
import { DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";

export interface WorkbenchAgentProjectSettingsProps {
  settings?: ProjectKnowledgeSettings; memberRole?: MemberRole; loading?: boolean; saving?: boolean; error?: string;
  disabled?: boolean; onChange: (patch: Partial<ProjectKnowledgeSettings>) => void;
}
const switches: [keyof ProjectKnowledgeSettings, string][] = [
  ["use_reports", "当前项目报告"], ["use_notes", "划词笔记"],
  ["use_global_memory", "个人全局跨项目记忆"], ["use_public_daily", "公开日报语料"],
];
export default function WorkbenchAgentProjectSettings({ settings = DEFAULT_PROJECT_SETTINGS, memberRole, loading, saving, error, disabled, onChange }: WorkbenchAgentProjectSettingsProps) {
  const readonly = memberRole === "viewer";
  return <section className="wb-agent-knowledge-settings" aria-label="项目知识范围" aria-busy={loading || saving}>
    <h3>项目知识范围</h3>
    {readonly && <p className="wb-agent-readonly-banner">当前为 Viewer 只读角色，无法修改项目知识范围配置。</p>}
    {loading && <p role="status">正在读取知识配置…</p>}
    {error && <p role="alert">{error}</p>}
    <div className="wb-agent-knowledge-switches">{switches.map(([key, label]) => <div className="wb-agent-switch-row" key={key}>
      <span>{label}</span><button type="button" className="wb-agent-switch" role="switch" aria-label={label}
        aria-checked={settings[key]} aria-readonly={readonly} disabled={readonly || disabled || loading || saving}
        onClick={() => onChange({ [key]: !settings[key] })} />
    </div>)}</div>
  </section>;
}
