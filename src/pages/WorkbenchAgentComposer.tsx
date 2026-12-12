import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { ArrowUp } from "lucide-react";
import type { AgentSkillName, MemberRole, ProjectKnowledgeSettings, StructuredReferenceChip } from "./workbench-agent-contracts";
import { SKILL_LABELS, type AgentWorkspaceState } from "./workbench-agent-state";
import { AGENT_SKILL_LABELS, NATURE_SKILLS, isNatureSkill, type ComposerSkill } from "./workbench-agent-skills";
import { reportDisplayTitle } from "./workbench-report-presentation";

export type ReportReferenceOption = { reference: StructuredReferenceChip; number: number; title?: string };
export interface WorkbenchAgentComposerProps {
  composer: AgentWorkspaceState["composer"]; memberRole?: MemberRole; disabled?: boolean; streaming: boolean;
  textareaRef: RefObject<HTMLTextAreaElement | null>; localReferences?: StructuredReferenceChip[]; onUpload?: () => void;
  reports: ReportReferenceOption[]; sections: StructuredReferenceChip[];
  onChange: (patch: Partial<AgentWorkspaceState["composer"]>) => void;
  onSelectSkill: (skill: ComposerSkill) => void; onAddReference: (reference: StructuredReferenceChip) => void;
  onSend: (text?: string) => void; onCancelTurn: () => void;
  settings: ProjectKnowledgeSettings; autoRetrieval?: boolean; natureSkills?: boolean;
}
type MentionOption = { id: string; label: string; description?: string; group: "操作" | "引用"; reason?: string; skill?: ComposerSkill; reference?: StructuredReferenceChip };
const skillDescriptions: Record<string, string> = { auto_retrieval: "根据问题选择本人知识库、公开资料、笔记或反馈；只读查询", feedback_lookup: "只查询本人提交的反馈、原文及处理状态", research_query: "生成一份新报告", decompose_report: "解读一份报告的结构", compare_reports: "对比本项目中的几份报告", note_lookup: "从你的笔记里找", public_daily_search: "在已发布的日报和专题报告中按关键词检索" };
export default function WorkbenchAgentComposer(props: WorkbenchAgentComposerProps) {
  const { composer, textareaRef } = props, listId = useId(), areaRef = useRef<HTMLDivElement>(null);
  const [mention, setMention] = useState<{ start: number; end: number; filter: string } | null>(null), [selected, setSelected] = useState(0), [browsing, setBrowsing] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const mentionOpen = !!mention;
  // The floating host scrolls its composer; use the top layer to escape that clip.
  useLayoutEffect(() => {
    const menu = menuRef.current, input = textareaRef.current;
    if (!props.autoRetrieval || !mentionOpen || !menu || !input) return;
    const panel = input.closest<HTMLElement>(".wb-selection-assistant-panel");
    const form = input.closest<HTMLElement>("form");
    if (!panel || !form || typeof menu.showPopover !== "function") return;
    const position = () => {
      const bounds = panel.getBoundingClientRect(), anchor = form.getBoundingClientRect();
      const heading = panel.querySelector(".wb-agent-heading")?.getBoundingClientRect();
      const ceiling = Math.max(8, heading?.bottom ?? bounds.top + 56) + 8;
      const bottom = Math.min(bounds.bottom - 8, window.innerHeight - 8);
      const roomAbove = anchor.top - 8 - ceiling;
      const maxHeight = Math.max(40, Math.min(320, roomAbove >= 120 ? roomAbove : bottom - ceiling));
      const width = Math.max(1, Math.min(448, anchor.width, bounds.width - 32, window.innerWidth - 16));
      const left = Math.max(8, Math.min(anchor.left, bounds.right - width - 16, window.innerWidth - width - 8));
      Object.assign(menu.style, { position: "fixed", inset: "auto", margin: "0", left: `${left}px`, width: `${width}px`, maxHeight: `${maxHeight}px` });
      if (!menu.matches(":popover-open")) menu.showPopover();
      const height = menu.getBoundingClientRect().height;
      menu.style.top = `${roomAbove >= 120 ? Math.max(ceiling, anchor.top - height - 8) : ceiling}px`;
    };
    const onScroll = (event: Event) => { if (!menu.contains(event.target as Node)) position(); };
    position();
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(position); observer?.observe(panel); observer?.observe(form);
    window.addEventListener("resize", position); window.addEventListener("scroll", onScroll, true);
    return () => { observer?.disconnect(); window.removeEventListener("resize", position); window.removeEventListener("scroll", onScroll, true); if (menu.matches(":popover-open")) menu.hidePopover(); };
  }, [props.autoRetrieval, mentionOpen, textareaRef]);
  const readonly = props.memberRole === "viewer", disabled = props.disabled || readonly;
  // A chip row sits above the textarea, so a changed selection can change the
  // height the draft needs even when the text itself did not change.
  useLayoutEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(200, Math.max(40, element.scrollHeight))}px`;
  }, [composer.text, composer.selectedSkill, composer.references, textareaRef]);
  // Closing the picker only closes it: the draft belongs to the user, including
  // literal @handles that never matched an option.
  function dismissMention(focus = false) {
    if (!mention) return;
    setMention(null);
    if (focus) textareaRef.current?.focus();
  }
  useEffect(() => {
    if (!mention) return;
    const outside = (event: PointerEvent) => { if (!areaRef.current?.contains(event.target as Node)) dismissMention(); };
    // Escape also cancels an IME candidate window; leave composition alone.
    const escape = (event: KeyboardEvent) => { if (event.isComposing || event.keyCode === 229) return; if (event.key === "Escape") { event.preventDefault(); dismissMention(true); } };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", escape); };
  }, [mention, composer.text]);
  const keyword = mention?.filter.toLocaleLowerCase();
  const reportsById = new Map(props.reports.map(report => [report.reference.id, report]));
  const mentionOptions: MentionOption[] = [
    ...Object.entries(SKILL_LABELS).map(([skill, label]) => ({ id: skill, label: `@${label}`, description: skillDescriptions[skill], group: "操作" as const, skill: skill as AgentSkillName,
      reason: ["decompose_report", "compare_reports"].includes(skill) && !props.settings.use_reports ? "请先在可用资料中开启项目报告" : skill === "note_lookup" && !props.settings.use_notes ? "请先在可用资料中开启笔记" : skill === "public_daily_search" && !props.settings.use_public_daily ? "请先在可用资料中开启公开资料" : undefined })),
    ...Object.entries(props.natureSkills === false ? {} : NATURE_SKILLS).map(([skill, item]) => ({ id: skill, label: `@${item.label}`, description: item.description, group: "操作" as const, skill: skill as ComposerSkill })),
    ...props.reports.map(({ reference, number, title }) => ({
      id: reference.id, label: `@报告：${title ?? reportDisplayTitle(reference.label)}`, description: `报告 #${number}`,
      group: "引用" as const, reference, reason: !props.settings.use_reports ? "请先在可用资料中开启项目报告" : undefined,
    })),
    ...(props.localReferences || []).map(reference => ({ id: reference.id, label: `@${reference.kind === "note" ? "笔记" : "文件"}：${reference.label}`, group: "引用" as const, reference, reason: reference.kind === "note" && !props.settings.use_notes ? "请先在可用资料中开启笔记" : undefined })),

    ...props.sections.map(reference => ({ id: reference.id, label: `@章节：${reference.sectionTitle || reference.label}`, group: "引用" as const, reference, reason: !props.settings.use_reports ? "请先在可用资料中开启项目报告" : undefined })),
  ];
  const options = mentionOptions.filter(option => !keyword || [
    option.label, option.reference?.label, option.reference?.kind === "report" ? option.description : undefined,
  ].some(label => label?.toLocaleLowerCase().includes(keyword)));
  const active = Math.min(selected, Math.max(0, options.length - 1));
  const skillLabel = composer.selectedSkill ? isNatureSkill(composer.selectedSkill) ? NATURE_SKILLS[composer.selectedSkill].label : AGENT_SKILL_LABELS[composer.selectedSkill] : "";
  useLayoutEffect(() => {
    if (mentionOpen) menuRef.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [mentionOpen, active, mention?.filter]);
  function detect(value: string, caret: number) {
    const match = /(?:^|\s)@([^\s@]*)$/u.exec(value.slice(0, caret));
    setMention(match ? { start: caret - match[1].length - 1, end: caret, filter: match[1] } : null); setSelected(0); setBrowsing(false);
  }
  // Sending always ships the draft verbatim. The trigger is only consumed when
  // the user explicitly picks an option, never as a side effect of pressing send.
  function submit() {
    if (disabled || props.streaming || !composer.text.trim()) return;
    setMention(null);
    props.onSend(composer.text);
  }
  function choose(option: MentionOption) {
    if (disabled || option.reason) return;
    if (mention && mention.start !== mention.end) props.onChange({ text: composer.text.slice(0, mention.start) + composer.text.slice(mention.end) });
    if (option.skill) props.onSelectSkill(option.skill);
    if (option.reference) props.onAddReference(option.reference);
    setMention(null); textareaRef.current?.focus();
  }
  return <div className="wb-agent-compose-area" ref={areaRef} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) dismissMention(); }}>
    <form className="wb-agent-composer" onSubmit={event => { event.preventDefault(); submit(); }}>
      <div className="wb-agent-reference-bar">
        {composer.references.map(reference => {
          const report = reportsById.get(reference.id);
          return <span className="wb-agent-reference-chip" data-ref-id={reference.id} data-kind={reference.kind} key={reference.id} title={reference.label}>
            {report && <small className="wb-agent-reference-number">#{report.number}</small>}
            <span>{reference.kind === "report" ? report?.title ?? reportDisplayTitle(reference.label) : reference.label}</span>
            <button className="wb-agent-reference-remove" type="button" aria-label={`移除引用：${reference.label}`}
              onClick={() => props.onChange({ references: composer.references.filter(item => item.id !== reference.id) })}>×</button>
          </span>;
        })}
      </div>
    {composer.selectedSkill === "feedback_lookup" && <fieldset disabled={disabled || props.streaming} className="wb-feedback-query-filters"><legend>本人反馈查询范围</legend>
        <label>原文或说明关键词<input maxLength={4000} value={composer.feedbackLookup?.query || ""} onChange={event => props.onChange({ feedbackLookup: { limit: 10, ...composer.feedbackLookup, offset: 0, query: event.target.value } })} /></label>
        <label>反馈状态<select value={composer.feedbackLookup?.state || ""} onChange={event => props.onChange({ feedbackLookup: { query: "", limit: 10, ...composer.feedbackLookup, offset: 0, state: event.target.value || null } })}><option value="">全部</option><option value="active">有效</option><option value="withdrawn">已撤回</option></select></label>
        <label>评价<select value={composer.feedbackLookup?.rating || ""} onChange={event => props.onChange({ feedbackLookup: { query: "", limit: 10, ...composer.feedbackLookup, offset: 0, rating: event.target.value || null } })}><option value="">全部</option><option value="helpful">有帮助</option><option value="problem">存在问题</option></select></label>
        <label>审核状态<select value={composer.feedbackLookup?.status || ""} onChange={event => props.onChange({ feedbackLookup: { query: "", limit: 10, ...composer.feedbackLookup, offset: 0, status: event.target.value || null } })}><option value="">全部</option><option value="pending">待审核</option><option value="needs_evidence">待补充证据</option><option value="accepted">已采纳</option><option value="declined">未采纳</option></select></label>
        <p>留空关键词可查询全部；输入问题后点击发送。修改问题会从第一页重新查询。</p>
      </fieldset>}
      <label className="wb-sr-only" htmlFor={`${listId}-text`}>消息</label>
      <textarea id={`${listId}-text`} ref={textareaRef} rows={1} value={composer.text} placeholder={props.autoRetrieval ? "直接提问，自动检索；@ 指定范围" : "提出问题，或输入 @ 选择技能与资料引用"} disabled={disabled}
        aria-autocomplete="list" aria-expanded={!!mention} aria-controls={mention ? listId : undefined}
        aria-activedescendant={mention && browsing && options.length ? `${listId}-${active}` : undefined}
        onChange={event => { props.onChange({ text: event.target.value }); detect(event.target.value, event.target.selectionStart); }}
        onClick={() => { if (!mention) return; const caret = textareaRef.current?.selectionStart ?? 0; if (caret < mention.start || caret > mention.end) dismissMention(); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
          if (mention && event.key === "Escape") { event.preventDefault(); event.stopPropagation(); dismissMention(true); return; }
          if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); submit(); return; }
          if (mention) {
            if (options.length && ["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); setBrowsing(true); setSelected(browsing ? (active + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length : (event.key === "ArrowDown" ? 0 : options.length - 1)); return; }
            if (options.length && (browsing || options.length === 1) && !event.ctrlKey && !event.metaKey && ["Enter", "Tab"].includes(event.key)) { event.preventDefault(); choose(options[active]); return; }
          }
        }} />
      {mention && <div id={listId} ref={menuRef} popover={props.autoRetrieval && typeof HTMLElement.prototype.showPopover === "function" ? "manual" : undefined} className="wb-agent-mention-menu" role="listbox" aria-label="技能与引用">
        {options.length ? ["操作", "引用"].map(group => <div role="group" aria-label={group} key={group}><p className="wb-agent-mention-group-label">{group}</p>{options.map((option, index) => option.group === group && <button type="button" role="option" id={`${listId}-${index}`} key={option.id}
          className="wb-agent-mention-option" aria-label={option.label} aria-description={option.reason || option.description} aria-selected={browsing && index === active} aria-disabled={disabled || !!option.reason} tabIndex={-1} disabled={disabled} title={option.reason || option.reference?.label || option.description}
          data-reference-kind={option.reference?.kind}
          onMouseDown={event => event.preventDefault()} onClick={() => choose(option)}><span className="wb-agent-mention-row"><span className="wb-agent-mention-label">{option.label}</span><small>{option.reason || option.description}</small></span></button>)}</div>) : <p role="status">没有匹配的操作或引用</p>}
      </div>}
      <div className="wb-agent-composer-controls"><div className="wb-agent-composer-tools">
        <button type="button" className="wb-agent-composer-at" title="选择技能与引用" aria-label="选择技能与引用" aria-haspopup="listbox" aria-expanded={!!mention} aria-controls={mention ? listId : undefined} disabled={disabled}
          onClick={() => { if (mention) { dismissMention(true); return; } const caret = textareaRef.current?.selectionStart ?? composer.text.length; setMention({ start: caret, end: caret, filter: "" }); setSelected(0); setBrowsing(false); textareaRef.current?.focus(); }}>@</button>
        {props.onUpload && <button type="button" disabled={disabled} onClick={props.onUpload}>上传文献</button>}
        {composer.selectedSkill && <span className="wb-agent-skill-pill" data-kind="skill">
          <span className="wb-agent-skill-pill-label">{skillLabel}</span><span className="wb-agent-skill-pill-divider" aria-hidden="true" />
          <button type="button" className="wb-agent-skill-pill-remove" aria-label={`移除技能：${skillLabel}`} onClick={() => props.onChange({ selectedSkill: null })}>×</button>
        </span>}
        </div>
        {props.streaming ? <button type="button" className="wb-agent-cancel-execution" onClick={props.onCancelTurn}>取消当前执行</button>
          : <button type="submit" className="wb-agent-primary wb-agent-send" title="发送" aria-label="发送" disabled={disabled || !composer.text.trim()}><ArrowUp size={20} strokeWidth={2.25} aria-hidden="true" /></button>}
      </div>
    </form><p className="wb-agent-composer-hint">{readonly ? "当前账号可浏览、删除自己的内容，不能新增。" : "Ctrl / ⌘ + Enter 发送"}</p></div>;
}
