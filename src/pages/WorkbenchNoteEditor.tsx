import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { AgentApiError, type NoteColor } from "./workbench-agent-contracts";
import { codePointLength } from "./WorkbenchReportSelection";
import { Notice } from "./workbench-ui";
import "./workbench-reader.css";

export type NoteEditorDraft = { highlightText: string; noteMarkdown: string; color: NoteColor; tags: string[] };

export interface WorkbenchNoteEditorProps {
  mode: "create" | "edit";
  initialHighlightText: string;
  initialNoteMarkdown: string;
  initialColor: NoteColor;
  initialTags: readonly string[];
  targetLabel: string;
  targetSectionId?: string;
  targetPending?: boolean;
  targetOptions?: readonly { sectionId: string; title: string }[];
  onTargetChange?: (sectionId: string) => void;
  archived: boolean;
  canWrite: boolean;
  busy?: boolean;
  error?: string | null;
  conflictMessage?: string | null;
  onReloadLatest?: () => void;
  onSubmit: (draft: NoteEditorDraft) => Promise<void> | void;
  onCancel: () => void;
}

const COLORS: readonly { value: NoteColor; label: string }[] = [
  { value: "yellow", label: "黄色" }, { value: "green", label: "绿色" },
  { value: "blue", label: "蓝色" }, { value: "pink", label: "粉色" },
  { value: "purple", label: "紫色" }, { value: "none", label: "无高亮" },
];

export default function WorkbenchNoteEditor(props: WorkbenchNoteEditorProps) {
  const { mode, initialHighlightText, initialNoteMarkdown, initialColor, initialTags, targetLabel,
    archived, canWrite, busy = false, error, conflictMessage, onReloadLatest, onSubmit, onCancel } = props;
  const id = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const [noteMarkdown, setNoteMarkdown] = useState(initialNoteMarkdown);
  const [color, setColor] = useState(initialColor);
  const [tagsText, setTagsText] = useState(initialTags.join(", "));
  const [validationError, setValidationError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const generation = useRef(0);
  const latest = useRef({ busy, onCancel });
  latest.current = { busy, onCancel };
  const initialTagsKey = JSON.stringify(initialTags);

  useEffect(() => {
    generation.current++;
    setNoteMarkdown(initialNoteMarkdown);
    setColor(initialColor);
    setTagsText((JSON.parse(initialTagsKey) as string[]).join(", "));
    setValidationError(null);
    setSubmitting(false);
    submittingRef.current = false;
    return () => { generation.current++; };
  }, [mode, initialNoteMarkdown, initialColor, initialTagsKey]);

  useEffect(() => {
    const cancel = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || latest.current.busy || submittingRef.current) return;
      const form = formRef.current;
      if (!form || form.closest("[hidden], [inert]") || form.checkVisibility?.() === false) return;
      event.preventDefault();
      event.stopPropagation();
      latest.current.onCancel();
    };
    document.addEventListener("keydown", cancel);
    return () => document.removeEventListener("keydown", cancel);
  }, []);

  const saving = busy || submitting;
  // Never retain a second copy of a redacted excerpt in editor state.
  const highlightText = archived ? "" : initialHighlightText;
  const tags = [...new Set(tagsText.split(/[,，\s]+/u).filter(Boolean))];
  const problem = codePointLength(highlightText) > 20000 ? "原文摘录不得超过 20000 字。"
    : codePointLength(noteMarkdown) > 50000 ? "笔记正文不得超过 50000 字。"
    : archived && !noteMarkdown.trim() ? "归档后请填写非空的自写笔记正文。"
    : !highlightText.trim() && !noteMarkdown.trim() ? "请保留原文摘录或填写笔记正文。"
    : tags.length > 32 ? "最多可添加 32 个标签。"
    : tags.some(tag => codePointLength(tag) > 64) ? "每个标签须为 1 至 64 字。" : null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canWrite || busy || submittingRef.current) return;
    setValidationError(problem);
    if (problem) return;
    const currentGeneration = generation.current;
    submittingRef.current = true;
    setSubmitting(true);
    try {
      await onSubmit({ highlightText, noteMarkdown: noteMarkdown.trim(), color, tags });
    } catch (cause) {
      if (generation.current === currentGeneration) {
        setValidationError(cause instanceof AgentApiError ? cause.message : "保存笔记失败，请重试。");
      }
    } finally {
      if (generation.current === currentGeneration) {
        submittingRef.current = false;
        setSubmitting(false);
      }
    }
  }

  return <form ref={formRef} className="wb-note-editor" aria-label={mode === "create" ? "新建私有笔记" : "编辑私有笔记"}
    aria-busy={saving} onSubmit={event => { void submit(event); }}>
    <strong>{mode === "create" ? "新建笔记" : "编辑笔记"} · 仅本人可见</strong>
    {props.targetOptions && props.onTargetChange ? <label htmlFor={`${id}-target`}>笔记位置
      <select id={`${id}-target`} aria-label="笔记位置" value={props.targetSectionId} disabled={!canWrite || saving}
        onChange={event => props.onTargetChange?.(event.target.value)}>
        {!props.targetOptions.some(option => option.sectionId === props.targetSectionId) && <option value={props.targetSectionId}>{props.targetPending ? "原章节待加载（保留当前位置）" : "原位置已失效，请重新选择"}</option>}
        {props.targetOptions.map(option => <option key={option.sectionId} value={option.sectionId}>{option.title}</option>)}
      </select><small>更改位置会解除原文摘录关联，保留自写正文、标签和颜色。</small>
    </label> : <p>笔记位置：{targetLabel}</p>}
    {archived && <Notice>原文已满 30 天归档，不再展示或写入原文摘录；仍可保存你的自写笔记正文。</Notice>}
    {!canWrite && <Notice>当前为只读状态，无法新建或编辑笔记。</Notice>}
    {conflictMessage && <Notice error>
      <p>{conflictMessage}</p>
      {onReloadLatest && <button type="button" disabled={saving} onClick={onReloadLatest}>加载最新服务器版本</button>}
    </Notice>}
    {error && <Notice error>{error}</Notice>}
    {validationError && <Notice error>{validationError}</Notice>}
    {!archived && highlightText && <div aria-label="原文摘录（只读）">
      <strong>原文摘录（只读）</strong><blockquote className="wb-structured-block">{highlightText}</blockquote>
    </div>}
    <label htmlFor={`${id}-body`}>自写笔记正文
      <textarea id={`${id}-body`} value={noteMarkdown} readOnly={!canWrite} disabled={saving}
        required={archived} aria-describedby={`${id}-rules`} onChange={event => { setNoteMarkdown(event.target.value); setValidationError(null); }} />
    </label>
    <small id={`${id}-rules`}>{archived ? "归档后必须填写自写正文；" : "摘录与正文至少填写一项；"}正文最多 50000 字。</small>
    <fieldset disabled={!canWrite || saving}>
      <legend>高亮颜色</legend>
      <div className="wb-selection-colors">
        {COLORS.map(option => <button type="button" key={option.value} aria-pressed={color === option.value}
          className={`wb-selection-swatch wb-hl-${option.value}`} onClick={() => setColor(option.value)}>{option.label}{color === option.value ? " ✓" : ""}</button>)}
      </div>
    </fieldset>
    <label htmlFor={`${id}-tags`}>标签
      <input id={`${id}-tags`} value={tagsText} readOnly={!canWrite} disabled={saving} aria-describedby={`${id}-tags-help`}
        onChange={event => { setTagsText(event.target.value); setValidationError(null); }} />
    </label>
    <small id={`${id}-tags-help`}>用逗号或空白分隔，自动去重；最多 32 个，每个 1 至 64 字。</small>
    <div className="wb-note-actions">
      <button type="submit" disabled={!canWrite || saving}>{saving ? "正在保存…" : "保存笔记"}</button>
      <button type="button" disabled={saving} onClick={onCancel}>取消</button>
    </div>
  </form>;
}
