import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import WorkbenchAgentDialog from "./WorkbenchAgentDialog";
import type { AgentWorkspaceState } from "./workbench-agent-state";
import type { StructuredReferenceChip } from "./workbench-agent-contracts";

type Draft = AgentWorkspaceState["composer"];
export type ExampleReport = { reference: StructuredReferenceChip; number: number; finished: string };
type Example = "question" | "generate" | "summary" | "compare";
const prompts = {
  question: "如何把一个研究方向拆成可验证的问题？",
  generate: "探索一个新的研究方向",
  summary: "总结本项目最新报告的关键结论",
  compare: "对比两份报告的主要发现",
};

const skills: Record<Example, Draft["selectedSkill"]> = { question: null, generate: "research_query", summary: "decompose_report", compare: "compare_reports" };

export default function WorkbenchAgentExamples({ projectName, reports, status, disabled, draft, onDraft, onProjects, onSources, onRetry }: {
  projectName?: string; reports: ExampleReport[]; status: "loading" | "error" | "excluded" | "ready";
  disabled: boolean; draft: Draft; onDraft: (draft: Draft) => void;
  onProjects: () => void; onSources: () => void; onRetry: () => void;
}) {
  const [pending, setPending] = useState<Example | null>(null);
  const [pair, setPair] = useState<string[]>([]);
  const hasDraft = Boolean(draft.text || draft.selectedSkill || draft.references.length);
  const online = !!projectName && status === "ready";
  const latest = reports[0];
  const selected = pair.map(id => reports.find(item => item.reference.id === id));
  const reportLabel = (item: ExampleReport) => `#${item.number} · ${item.reference.label}`;
  function apply(example: Example) {
    const references: StructuredReferenceChip[] = [];
    if (example === "summary" || example === "compare") {
      if (!online) return;
      const chosen = example === "summary" ? [latest] : selected;
      if (example === "compare" && (pair.length !== 2 || pair[0] === pair[1])) return;
      for (const item of chosen) {
        if (!item) return;
        references.push({ ...item.reference, label: reportLabel(item).slice(0, 500) });
      }
    }
    onDraft({ text: prompts[example], references, selectedSkill: skills[example] });
    setPending(null);
  }
  function start(example: Example) {
    if (example === "compare") setPair(reports.slice(0, 2).map(item => item.reference.id));
    if (example === "compare" || hasDraft) setPending(example);
    else apply(example);
  }
  const button = (label: string, action: () => void) => <button type="button" disabled={disabled} onClick={action}><span>{label}</span><ArrowUpRight size={15} aria-hidden="true" /></button>;
  const reportAction = pending === "summary" || pending === "compare";
  return <>
    <div className="wb-agent-examples">
      {button(prompts.question, () => start("question"))}
      {button("生成一份深度研究报告", () => start("generate"))}
      {!projectName ? button("选择项目以使用报告", onProjects)
        : status === "excluded" ? button("设置可用资料", onSources)
        : status === "error" ? button("重新加载项目资料", onRetry)
        : online && latest && button(prompts.summary, () => start("summary"))}
      {online && reports.length >= 2 && button(prompts.compare, () => start("compare"))}
    </div>
    <p className="wb-agent-meta" role="status">{!projectName ? "总结或对比报告前，请先选择项目。"
      : status === "loading" ? `正在读取「${projectName}」的项目资料…`
      : status === "error" ? `暂时无法读取「${projectName}」的项目资料。`
      : status === "excluded" ? `在「${projectName}」的可用资料中开启项目报告，即可引用。`
      : `「${projectName}」可引用 ${reports.length} 份在线报告，归档原文不参与总结或对比。${!latest ? "请先生成一份报告。" : reports.length === 1 ? "对比需要第二份报告。" : ""}`}</p>
    <span className="wb-agent-meta">示例会填入草稿，核对后发送</span>
    {pending && (!reportAction || online) && <WorkbenchAgentDialog title={pending === "compare" ? "选择对比报告" : "替换现有草稿"} onClose={() => setPending(null)}>
      {reportAction && <p>项目 · {projectName}</p>}
      {pending === "compare" ? pair.map((id, index) => <label key={index}>{index ? "第二份报告" : "第一份报告"}
        <select value={selected[index] ? id : ""} onChange={event => setPair(pair.map((old, i) => i === index ? event.target.value : old))}>
          <option value="" disabled>选择在线报告</option>
          {reports.map(item => <option key={item.reference.id} value={item.reference.id}>{reportLabel(item)}</option>)}
        </select></label>) : <p>{prompts[pending]}{pending === "summary" && latest && ` · ${reportLabel(latest)}`}</p>}
      {hasDraft && <p>当前草稿的文字、技能和引用将被替换。</p>}
      <div className="wb-agent-dialog-actions"><button type="button" onClick={() => setPending(null)}>取消</button>
        <button type="button" className="wb-agent-primary" disabled={disabled || (pending === "summary" && !latest) || (pending === "compare" && (pair[0] === pair[1] || selected.some(item => !item)))} onClick={() => apply(pending)}>{hasDraft ? "替换现有草稿" : "填入草稿"}</button></div>
    </WorkbenchAgentDialog>}
  </>;
}
