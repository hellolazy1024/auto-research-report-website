import {
  AgentApiError,
  type NoteColor,
  type PrivateNoteItem,
  type PrivateNoteUpsertEvent,
  type PrivateNoteWriteReceipt,
} from "./workbench-agent-contracts";
import type { PublicTarget } from "./public-content-source";

/** Notes v1 writes from the public reader use the same source app as the private reader. */
export const PUBLIC_NOTES_SOURCE_APP = "workbench-web";

export type UpsertNoteItem = Extract<PrivateNoteItem, { operation: "upsert" }>;

export interface PublicNoteView {
  externalNoteId: string;
  version: number;
  createdAt: string;
  updatedAt: string;
  dailyReportId: string;
  anchor: string;
  title?: string;
  highlightText: string;
  noteMarkdown: string;
  tags: string[];
  color: NoteColor;
}

export function isUpsertNote(item: PrivateNoteItem): item is UpsertNoteItem {
  return item.operation === "upsert";
}

/** Project a Notes item onto the public-reader shape; non-public targets return null. */
export function publicNoteView(item: PrivateNoteItem): PublicNoteView | null {
  if (!isUpsertNote(item)) return null;
  const target = item.target as { dailyReportId?: unknown; anchor?: unknown; title?: unknown };
  if (typeof target.dailyReportId !== "string" || typeof target.anchor !== "string") return null;
  return {
    externalNoteId: item.externalNoteId,
    version: item.version,
    createdAt: item.createdAt,
    updatedAt: item.updatedAt,
    dailyReportId: target.dailyReportId,
    anchor: target.anchor,
    ...(typeof target.title === "string" && target.title ? { title: target.title } : {}),
    highlightText: item.highlightText,
    noteMarkdown: item.noteMarkdown,
    tags: [...item.tags],
    color: item.color,
  };
}

export interface PublicNotesGroups {
  current: PublicNoteView[];
  otherVersions: PublicNoteView[];
}

/** Split notes for this exact version from notes left on another version of the same document. */
export function groupPublicNotes(items: readonly PrivateNoteItem[], identity: string): PublicNotesGroups {
  const document = documentPart(identity);
  const current: PublicNoteView[] = [];
  const otherVersions: PublicNoteView[] = [];
  for (const item of items) {
    const view = publicNoteView(item);
    if (!view) continue;
    if (view.dailyReportId === identity) current.push(view);
    else if (documentPart(view.dailyReportId) === document) otherVersions.push(view);
  }
  const newestFirst = (a: PublicNoteView, b: PublicNoteView) => b.updatedAt.localeCompare(a.updatedAt);
  return { current: current.sort(newestFirst), otherVersions: otherVersions.sort(newestFirst) };
}

function documentPart(identity: string): string {
  const at = identity.lastIndexOf("@");
  return at < 0 ? identity : identity.slice(0, at);
}

export function newPublicNoteId(): string {
  const crypto = globalThis.crypto;
  if (crypto && typeof crypto.randomUUID === "function") return `pub-${crypto.randomUUID()}`;
  return `pub-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export interface PublicNoteUpsertInput {
  externalNoteId: string;
  version: number;
  createdAt: string;
  updatedAt: string;
  target: PublicTarget;
  highlightText: string;
  draft: { noteMarkdown: string; color: NoteColor; tags: string[] };
}

export function buildPublicNoteUpsert(input: PublicNoteUpsertInput): PrivateNoteUpsertEvent {
  return {
    operation: "upsert",
    externalNoteId: input.externalNoteId,
    sourceApp: PUBLIC_NOTES_SOURCE_APP,
    version: input.version,
    visibility: "private",
    createdAt: input.createdAt,
    updatedAt: input.updatedAt,
    target: {
      dailyReportId: input.target.dailyReportId,
      anchor: input.target.anchor,
      ...(input.target.title ? { title: input.target.title } : {}),
    },
    highlightText: input.highlightText,
    noteMarkdown: input.draft.noteMarkdown,
    tags: [...input.draft.tags],
    color: input.draft.color,
  };
}

/** Null means the write landed (or is already applied); otherwise a user-facing explanation. */
export function receiptProblem(receipt: PrivateNoteWriteReceipt): string | null {
  switch (receipt.status) {
    case "applied":
    case "deleted":
    case "duplicate":
      return null;
    case "version_conflict":
      return "这条笔记已在别处更新，请重新加载最新版本后再保存。";
    case "ignored_stale":
      return "保存被忽略：笔记版本已经变化，请重新加载最新版本。";
    case "source_deleted":
      return "原文版本已删除，这条笔记不能再修改。";
    case "report_archived":
      return "原文已归档，这条笔记不能再修改。";
    default:
      return "保存失败，请稍后重试。";
  }
}

/** The notes API rejects request bodies above 128 KiB (UTF-8, not code points). */
export const NOTE_BODY_BYTE_LIMIT = 131072;

/** UTF-8 byte length without depending on TextEncoder (unavailable in some test DOMs). */
function utf8Length(text: string): number {
  let bytes = 0;
  for (const char of text) {
    const codePoint = char.codePointAt(0) ?? 0;
    bytes += codePoint <= 0x7f ? 1 : codePoint <= 0x7ff ? 2 : codePoint <= 0xffff ? 3 : 4;
  }
  return bytes;
}

export function publicNotePayloadBytes(event: PrivateNoteUpsertEvent): number {
  return utf8Length(JSON.stringify(event));
}

/** Null means the payload fits; otherwise a user-facing reason to shorten it first. */
export function checkPublicNoteSize(event: PrivateNoteUpsertEvent): string | null {
  const bytes = publicNotePayloadBytes(event);
  if (bytes <= NOTE_BODY_BYTE_LIMIT) return null;
  return `内容过长：请求约 ${Math.ceil(bytes / 1024)} KiB，超过服务端 128 KiB 上限，请精简正文或摘录。`;
}

/** Slice by code point so surrogate pairs (emoji) are never split. */
export function sliceCodePoints(text: string, max: number): string {
  const chars = Array.from(text);
  return chars.length <= max ? text : `${chars.slice(0, max).join("")}…`;
}

export function explainNotesError(error: unknown): string {
  if (error instanceof AgentApiError) {
    if (error.authLost) return "登录已失效，请重新登录工作台后再试。";
    if (error.status === 404) return "原文版本不可用，可能已被替换或删除。";
    if (error.status === 403) return "当前账号没有保存笔记的权限。";
    if (error.status === 422) return "笔记内容不符合保存要求，请检查后重试。";
    if (error.code === "idempotency_conflict") {
      return "上次保存的结果尚未确认，请刷新列表后重试。";
    }
    if (error.code === "note_limit_reached") return "已达到每人 1000 条笔记上限，请删除不需要的笔记后再新增。已有笔记仍可编辑。";
    if (error.status === 409 || error.code === "version_conflict") {
      return "这条笔记已在别处更新，请重新加载最新版本后再保存。";
    }
    if (error.status === 410 || error.code === "source_deleted" || error.code === "report_archived") {
      return "原文版本已归档或删除，这条笔记不能再修改。";
    }
    if (error.status === 413 || error.code === "payload_too_large") {
      return "内容过长（超过服务端 128 KiB 上限），请精简后保存。";
    }
  }
  return "操作失败，请稍后重试。";
}
