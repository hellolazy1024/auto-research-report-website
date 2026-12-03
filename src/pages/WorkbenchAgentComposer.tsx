import { useId, useState, type RefObject } from "react";
import type { AgentSkillName, MemberRole, StructuredReferenceChip } from "./workbench-agent-contracts";
import { SKILL_LABELS, type AgentWorkspaceState } from "./workbench-agent-state";

export interface WorkbenchAgentComposerProps {
  composer: AgentWorkspaceState["composer"]; memberRole?: MemberRole; disabled?: boolean; streaming: boolean;
  textareaRef: RefObject<HTMLTextAreaElement | null>; reports: StructuredReferenceChip[]; sections: StructuredReferenceChip[];
  onChange: (patch: Partial<AgentWorkspaceState["composer"]>) => void;
  onSelectSkill: (skill: AgentSkillName) => void; onAddReference: (reference: StructuredReferenceChip) => void;
  onSend: () => void; onCancelTurn: () => void;
}
type MentionOption = { id: string; label: string; skill?: AgentSkillName; reference?: StructuredReferenceChip };
export default function WorkbenchAgentComposer(props: WorkbenchAgentComposerProps) {
  const { composer, textareaRef } = props, listId = useId();
  const [mention, setMention] = useState<{ start: number; end: number; filter: string } | null>(null), [selected, setSelected] = useState(0);
  const readonly = props.memberRole === "viewer", disabled = props.disabled || readonly;
  const options: MentionOption[] = [
    ...Object.entries(SKILL_LABELS).map(([skill, label]) => ({ id: skill, label: `@${label}`, skill: skill as AgentSkillName })),
    ...props.reports.map(reference => ({ id: reference.id, label: `@report:${reference.label}`, reference })),
    ...props.sections.map(reference => ({ id: reference.id, label: `@section:${reference.sectionTitle || reference.label}`, reference })),
  ].filter(option => !mention?.filter || option.label.toLocaleLowerCase().includes(mention.filter.toLocaleLowerCase()));
  const active = Math.min(selected, Math.max(0, options.length - 1));
  function detect(value: string, caret: number) {
    const match = /(?:^|\s)@([^\s@]*)$/u.exec(value.slice(0, caret));
    setMention(match ? { start: caret - match[1].length - 1, end: caret, filter: match[1] } : null); setSelected(0);
  }
  function choose(option: MentionOption) {
    if (disabled) return;
    if (mention && mention.start !== mention.end) props.onChange({ text: composer.text.slice(0, mention.start) + composer.text.slice(mention.end) });
    if (option.skill) props.onSelectSkill(option.skill);
    if (option.reference) props.onAddReference(option.reference);
    setMention(null); textareaRef.current?.focus();
  }
  return <div className="wb-agent-compose-area"><form className="wb-agent-composer" onSubmit={event => { event.preventDefault(); if (!disabled && !props.streaming && composer.text.trim()) props.onSend(); }}>
    <div className="wb-agent-reference-bar">
      {composer.selectedSkill && <span className="wb-agent-reference-chip" data-kind="skill"><span>@{SKILL_LABELS[composer.selectedSkill] || composer.selectedSkill}</span><button type="button" aria-label="移除技能" onClick={() => props.onChange({ selectedSkill: null })}>×</button></span>}
      {composer.references.map(reference => <span className="wb-agent-reference-chip" data-ref-id={reference.id} data-kind={reference.kind} key={reference.id}><span>{reference.label}</span>
        <button className="wb-agent-reference-remove" type="button" aria-label={`移除引用：${reference.label}`} onClick={() => props.onChange({ references: composer.references.filter(item => item.id !== reference.id) })}>×</button></span>)}
    </div>
    <label className="wb-sr-only" htmlFor={`${listId}-text`}>Agent 消息</label>
    <textarea id={`${listId}-text`} ref={textareaRef} value={composer.text} placeholder="提出问题，或输入 @ 选择技能与报告引用" disabled={disabled}
      aria-autocomplete="list" aria-expanded={!!mention} aria-controls={mention ? listId : undefined}
      aria-activedescendant={mention && options.length ? `${listId}-${active}` : undefined}
      onChange={event => { props.onChange({ text: event.target.value }); detect(event.target.value, event.target.selectionStart); }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing) return;
        if (mention) {
          if (event.key === "Escape") { event.preventDefault(); setMention(null); return; }
          if (options.length && ["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); setSelected((active + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length); return; }
          if (options.length && ["Enter", "Tab"].includes(event.key)) { event.preventDefault(); choose(options[active]); return; }
        }
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); if (!disabled && !props.streaming && composer.text.trim()) props.onSend(); }
      }} />
    {mention && <div id={listId} className="wb-agent-mention-menu" role="listbox" aria-label="技能与引用">
      {options.length ? options.map((option, index) => <button type="button" role="option" id={`${listId}-${index}`} key={option.id}
        className="wb-agent-mention-option" aria-selected={index === active} tabIndex={-1} disabled={disabled}
        onMouseDown={event => event.preventDefault()} onClick={() => choose(option)}>{option.label}</button>) : <p role="status">没有匹配的技能或引用</p>}
    </div>}
    <div className="wb-agent-composer-controls"><button type="button" aria-label="选择技能与引用" aria-haspopup="listbox" aria-expanded={!!mention} disabled={disabled}
      onClick={() => { const caret = textareaRef.current?.selectionStart ?? composer.text.length; setMention({ start: caret, end: caret, filter: "" }); setSelected(0); textareaRef.current?.focus(); }}>@</button>
      {props.streaming ? <button type="button" className="wb-agent-cancel-execution" onClick={props.onCancelTurn}>取消当前执行</button>
        : <button type="submit" className="wb-agent-primary" disabled={disabled || !composer.text.trim()}>{composer.selectedSkill === "research_query" ? "准备研究草稿" : "发送"}</button>}
    </div>
  </form><p className="wb-agent-composer-hint">{readonly ? "Viewer 角色为只读权限，不可发送 Agent 对话或发起研究。" : "Ctrl / ⌘ + Enter 发送。研究查询须单独确认后才消耗 Track 1 额度。"}</p></div>;
}
