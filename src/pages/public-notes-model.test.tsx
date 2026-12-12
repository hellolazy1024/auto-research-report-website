import { describe, expect, it } from "vitest";
import { AgentApiError, type PrivateNoteItem } from "./workbench-agent-contracts";
import {
  buildPublicNoteUpsert,
  checkPublicNoteSize,
  explainNotesError,
  groupPublicNotes,
  newPublicNoteId,
  publicNoteView,
  receiptProblem,
  sliceCodePoints,
} from "./public-notes-model";

const VERSION_A = "a".repeat(64);
const VERSION_B = "b".repeat(64);
const IDENTITY_A = `daily:2026-12-03@${VERSION_A}`;
const IDENTITY_B = `daily:2026-12-03@${VERSION_B}`;

function note(id: string, dailyReportId: string, updatedAt: string, noteMarkdown = "笔记"): PrivateNoteItem {
  return {
    operation: "upsert",
    externalNoteId: id,
    sourceApp: "workbench-web",
    version: 1,
    visibility: "private",
    createdAt: "2026-12-03T09:00:00.000Z",
    updatedAt,
    target: { dailyReportId, anchor: "pub-sel:v1?ptr=/sections/0/paragraphs/0&s=0&e=4" },
    highlightText: "原文片段",
    noteMarkdown,
    tags: ["kv"],
    color: "yellow",
    noteId: `note-${id}`,
    indexState: "indexed",
  };
}

describe("public notes model", () => {
  it("projects only notes with a public daily target", () => {
    expect(publicNoteView(note("n1", IDENTITY_A, "2026-12-03T10:00:00.000Z"))).toMatchObject({
      externalNoteId: "n1",
      dailyReportId: IDENTITY_A,
      highlightText: "原文片段",
      noteMarkdown: "笔记",
    });
    const reportTarget: PrivateNoteItem = {
      ...note("n2", IDENTITY_A, "2026-12-03T10:00:00.000Z"),
      target: { reportId: "r1", sectionId: "s1", anchor: "a1" },
    } as unknown as PrivateNoteItem;
    expect(publicNoteView(reportTarget)).toBeNull();
  });

  it("splits current-version notes from other versions of the same document", () => {
    const groups = groupPublicNotes(
      [
        note("old", IDENTITY_A, "2026-12-03T08:00:00.000Z"),
        note("new", IDENTITY_A, "2026-12-03T11:00:00.000Z"),
        note("version-b", IDENTITY_B, "2026-12-03T12:00:00.000Z"),
        note("other-day", `daily:2026-12-02@${VERSION_A}`, "2026-12-03T12:00:00.000Z"),
      ],
      IDENTITY_A,
    );
    expect(groups.current.map((view) => view.externalNoteId)).toEqual(["new", "old"]);
    expect(groups.otherVersions.map((view) => view.externalNoteId)).toEqual(["version-b"]);
  });

  it("builds a daily target upsert without private target fields", () => {
    const event = buildPublicNoteUpsert({
      externalNoteId: "n1",
      version: 2,
      createdAt: "2026-12-03T09:00:00.000Z",
      updatedAt: "2026-12-03T10:00:00.000Z",
      target: { dailyReportId: IDENTITY_A, anchor: "pub-sel:v1?ptr=/sections/0&s=0&e=4", title: "标题" },
      highlightText: "原文片段",
      draft: { noteMarkdown: "正文", color: "green", tags: ["a"] },
    });
    expect(event).toMatchObject({
      operation: "upsert",
      sourceApp: "workbench-web",
      visibility: "private",
      version: 2,
      target: { dailyReportId: IDENTITY_A, title: "标题" },
      noteMarkdown: "正文",
      color: "green",
    });
    expect(event.target).not.toHaveProperty("reportId");
  });

  it("maps receipt statuses to user-facing explanations", () => {
    const receipt = (status: "applied" | "duplicate" | "version_conflict" | "source_deleted") => ({
      requestId: "r",
      externalNoteId: "n1",
      sourceApp: "workbench-web",
      version: 2,
      status,
      noteId: "note-1",
      indexState: "indexed" as const,
    });
    expect(receiptProblem(receipt("applied"))).toBeNull();
    expect(receiptProblem(receipt("duplicate"))).toBeNull();
    expect(receiptProblem(receipt("version_conflict"))).toContain("重新加载");
    expect(receiptProblem(receipt("source_deleted"))).toContain("已删除");
  });

  it("explains auth loss and missing source versions", () => {
    expect(explainNotesError(new AgentApiError("no", "unauthenticated", 401))).toContain("登录");
    expect(explainNotesError(new AgentApiError("missing", "not_found", 404))).toContain("原文版本不可用");
    expect(explainNotesError(new Error("boom"))).toContain("稍后重试");
  });

  it("maps HTTP conflicts, gone sources, oversize bodies and idempotency clashes", () => {
    expect(explainNotesError(new AgentApiError("conflict", "version_conflict", 409))).toContain("重新加载最新版本");
    expect(explainNotesError(new AgentApiError("gone", "source_deleted", 410))).toContain("已归档或删除");
    expect(explainNotesError(new AgentApiError("huge", "payload_too_large", 413))).toContain("128 KiB");
    expect(explainNotesError(new AgentApiError("retry", "idempotency_conflict", 409))).toContain("刷新列表");
  });

  it("rejects payloads over the 128 KiB server limit before sending", () => {
    const event = buildPublicNoteUpsert({
      externalNoteId: "n1",
      version: 1,
      createdAt: "2026-12-03T09:00:00.000Z",
      updatedAt: "2026-12-03T10:00:00.000Z",
      target: { dailyReportId: IDENTITY_A, anchor: "pub-sel:v1?ptr=/sections/0&s=0&e=4" },
      highlightText: "中".repeat(50000),
      draft: { noteMarkdown: "中".repeat(50000), color: "yellow", tags: [] },
    });
    expect(checkPublicNoteSize(event)).toContain("128 KiB");
    expect(sliceCodePoints("a😀b", 2)).toBe("a😀…");
  });

  it("generates ids that pass the notes identity rules", () => {
    for (let index = 0; index < 20; index += 1) {
      const id = newPublicNoteId();
      expect(id.length).toBeGreaterThan(4);
      expect(id.length).toBeLessThanOrEqual(200);
      expect(id).not.toMatch(/[/\\\u0000-\u001f]/);
    }
  });
});
