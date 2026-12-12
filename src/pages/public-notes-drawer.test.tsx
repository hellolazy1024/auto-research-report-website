// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import PublicNotesDrawer from "./PublicNotesDrawer";
import { AgentApiError } from "./workbench-agent-contracts";
import type { PublicSelection } from "./public-content-source";

const mocks = vi.hoisted(() => ({
  listItems: vi.fn(),
  upsertItem: vi.fn(),
  deleteItem: vi.fn(),
  clear: null as null | (() => void),
  session: { current: null as null | { member: { role: string; user_id?: string } } },
}));

vi.mock("./WorkbenchSession", () => ({
  useWorkbenchSession: () => ({
    api: { marker: "test-api" },
    session: mocks.session.current,
    onClearMemory: (fn: () => void) => { mocks.clear=fn; return () => { mocks.clear=null; }; },
  }),
}));

vi.mock("./workbench-notes-api", () => ({
  WorkbenchNotesApi: class {
    listItems = mocks.listItems;
    upsertItem = mocks.upsertItem;
    deleteItem = mocks.deleteItem;
  },
}));

const VERSION = "a".repeat(64);
const IDENTITY = `daily:2026-12-03@${VERSION}`;
const source = { kind: "daily" as const, id: "2026-12-03", version: VERSION };
const ANCHOR = "pub-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=0&e=4";
const selection: PublicSelection = {
  source,
  target: { dailyReportId: IDENTITY, anchor: ANCHOR },
  highlightText: "原文片段",
  blockPointer: "/sections/0/paragraphs/0",
  start: 0,
  end: 4,
};

function storedNote(overrides: Record<string, unknown> = {}) {
  return {
    operation: "upsert",
    externalNoteId: "note-1",
    sourceApp: "workbench-web",
    version: 1,
    visibility: "private",
    createdAt: "2026-12-03T09:00:00.000Z",
    updatedAt: "2026-12-03T10:00:00.000Z",
    target: { dailyReportId: IDENTITY, anchor: selection.target.anchor },
    highlightText: "原文片段",
    noteMarkdown: "已有笔记",
    tags: ["kv"],
    color: "yellow",
    noteId: "n-1",
    indexState: "indexed",
    ...overrides,
  };
}

function receipt(status: string) {
  return {
    requestId: "r1",
    externalNoteId: "note-1",
    sourceApp: "workbench-web",
    version: 1,
    status,
    noteId: "n-1",
    indexState: "indexed",
  };
}

beforeEach(() => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  mocks.session.current = { member: { role: "researcher" } };
  mocks.listItems.mockReset().mockResolvedValue({ items: [storedNote()], nextCursor: null, hasMore: false });
  mocks.upsertItem.mockReset().mockResolvedValue(receipt("applied"));
  mocks.deleteItem.mockReset().mockResolvedValue(receipt("deleted"));
});

afterEach(() => {
  cleanup();
  vi.unstubAllEnvs();
});

describe("public notes drawer", () => {
  it("lists notes for the current document version", async () => {
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "笔记" }));
    expect(await screen.findByText("已有笔记")).toBeTruthy();
    expect(mocks.listItems).toHaveBeenCalledWith(expect.objectContaining({ sourceApp: "workbench-web" }), expect.any(AbortSignal));
    expect(screen.getByText("查看原文")).toBeTruthy();
    expect(screen.queryByText(/^版本 \d+$/)).toBeNull();
  });

  it("opens a create editor from a capture and saves a private upsert", async () => {
    const handled = vi.fn();
    render(<PublicNotesDrawer source={source} selection={selection} onSelectionHandled={handled} />);
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "新笔记正文" } });
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    await waitFor(() => expect(mocks.upsertItem).toHaveBeenCalledTimes(1));
    const [event, options] = mocks.upsertItem.mock.calls[0];
    expect(event).toMatchObject({
      operation: "upsert",
      sourceApp: "workbench-web",
      visibility: "private",
      version: 1,
      noteMarkdown: "新笔记正文",
      target: { dailyReportId: IDENTITY },
    });
    expect(options.idempotencyKey).toMatch(/^pub-note-/);
    await waitFor(() => expect(handled).toHaveBeenCalled());
  });

  it("recovers from a real 409 by loading the latest version and retrying", async () => {
    mocks.upsertItem.mockRejectedValueOnce(new AgentApiError("conflict", "version_conflict", 409));
    mocks.listItems
      .mockResolvedValueOnce({ items: [storedNote()], nextCursor: null, hasMore: false })
      .mockResolvedValueOnce({ items: [storedNote({ version: 2 })], nextCursor: null, hasMore: false });
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "笔记" }));
    fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "改过的正文" } });
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    expect(await screen.findByText(/这条笔记已在别处更新。已读取最新记录/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "加载最新服务器版本" })).toBeTruthy();
    expect(screen.getByLabelText("自写笔记正文")).toBeTruthy();

    mocks.upsertItem.mockResolvedValueOnce(receipt("applied"));
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    await waitFor(() => expect(mocks.upsertItem).toHaveBeenCalledTimes(2));
    expect(mocks.upsertItem.mock.calls[1][0].version).toBe(3);
    expect(mocks.upsertItem.mock.calls[1][0].externalNoteId).toBe("note-1");
  });

  it("reuses the same idempotency key and body when retrying an unchanged draft", async () => {
    mocks.upsertItem.mockRejectedValueOnce(new AgentApiError("boom", "storage_unavailable", 500));
    render(<PublicNotesDrawer source={source} selection={selection} onSelectionHandled={() => {}} />);
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "正文" } });
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    await waitFor(() => expect(mocks.upsertItem).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    await waitFor(() => expect(mocks.upsertItem).toHaveBeenCalledTimes(2));
    const [firstBody, firstOptions] = mocks.upsertItem.mock.calls[0];
    const [secondBody, secondOptions] = mocks.upsertItem.mock.calls[1];
    expect(secondBody).toEqual(firstBody);
    expect(secondOptions.idempotencyKey).toBe(firstOptions.idempotencyKey);
  });

  it("refuses an oversized payload before sending it", async () => {
    render(<PublicNotesDrawer source={source} selection={selection} onSelectionHandled={() => {}} />);
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "中".repeat(49000) } });
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    expect(await screen.findByText(/128 KiB/)).toBeTruthy();
    expect(mocks.upsertItem).not.toHaveBeenCalled();
  });

  it("clears an open editor when the document version changes", async () => {
    const { rerender } = render(<PublicNotesDrawer source={source} selection={selection} onSelectionHandled={() => {}} />);
    expect(await screen.findByLabelText("自写笔记正文")).toBeTruthy();
    const nextVersion = "b".repeat(64);
    rerender(<PublicNotesDrawer source={{ ...source, version: nextVersion }} selection={null} onSelectionHandled={() => {}} />);
    await waitFor(() => expect(screen.queryByLabelText("自写笔记正文")).toBeNull());
  });

  it("lets a signed-out visitor close the temporary drawer", async () => {
    mocks.session.current = null;
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "笔记" }));
    expect(await screen.findByText(/后使用笔记/)).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "原文笔记" })).toBeTruthy();
    expect(document.body.classList.contains("public-notes-open")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "返回阅读" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "原文笔记" })).toBeNull());
    expect(screen.getByRole("button", { name: "笔记" }).getAttribute("aria-expanded")).toBe("false");
  });

  it("closes on Escape without modifying the reading column", async () => {
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "笔记" }));
    expect(screen.getByRole("dialog", { name: "原文笔记" })).toBeTruthy();
    expect(document.body.classList.contains("public-notes-open")).toBe(false);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "原文笔记" })).toBeNull());
  });

  it("opens the requested note from an in-article marker", async () => {
    const handled = vi.fn();
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}}
      requestedNotes={["note-1"]} onRequestedNotesHandled={handled} />);
    expect(await screen.findByLabelText("自写笔记正文")).toBeTruthy();
    expect(handled).toHaveBeenCalled();
  });

  it("opens the paragraph list when a marker groups several notes", async () => {
    const handled = vi.fn();
    mocks.listItems.mockResolvedValue({
      items: [storedNote(), storedNote({ externalNoteId: "note-2", noteId: "n-2", noteMarkdown: "同段第二条" })],
      nextCursor: null,
      hasMore: false,
    });
    render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={() => {}}
      requestedNotes={["note-1", "note-2"]} onRequestedNotesHandled={handled} />);
    expect(await screen.findByText("本段落共 2 条笔记")).toBeTruthy();
    expect(screen.getByText("同段第二条")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "返回全部笔记" }));
    expect(screen.queryByText("本段落共 2 条笔记")).toBeNull();
    expect(handled).toHaveBeenCalled();
  });
});

it("clears private state immediately and ignores a late list response after logout", async()=>{
  let resolve!: (value: unknown)=>void;
  mocks.listItems.mockImplementationOnce(()=>new Promise(r=>{resolve=r;}));
  render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={()=>{}} />);
  fireEvent.click(screen.getByRole("button",{name:"笔记"}));
  await waitFor(()=>expect(mocks.listItems).toHaveBeenCalled());
  act(()=>mocks.clear?.());
  await act(async()=>resolve({items:[storedNote()],hasMore:false}));
  expect(screen.queryByText("已有笔记")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
});
it("aborts a pending deletion and ignores its response after identity changes", async()=>{
  let resolve!: (value: unknown)=>void;
  mocks.deleteItem.mockImplementationOnce(()=>new Promise(r=>{resolve=r;}));
  vi.spyOn(window,"confirm").mockReturnValue(true);
  const {rerender}=render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={()=>{}} />);
  fireEvent.click(screen.getByRole("button",{name:"笔记"}));
  fireEvent.click(await screen.findByRole("button",{name:"删除"}));
  const signal=mocks.deleteItem.mock.calls[0][1].signal;
  mocks.session.current={member:{role:"researcher",user_id:"other"}};
  mocks.listItems.mockResolvedValue({items:[],hasMore:false});
  rerender(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={()=>{}} />);
  expect(signal.aborted).toBe(true);
  await act(async()=>resolve(receipt("deleted")));
  expect(screen.queryByText("已有笔记")).toBeNull();
  vi.restoreAllMocks();
});

it("collapses on outside pointer interaction without losing an unsaved note",async()=>{
  render(<><button>页面空白</button><PublicNotesDrawer source={source} selection={selection} onSelectionHandled={()=>{}} /></>);
  fireEvent.change(screen.getByLabelText("自写笔记正文"),{target:{value:"还未保存的草稿"}});
  fireEvent.pointerDown(screen.getByLabelText("自写笔记正文"));
  expect(screen.getByRole("dialog",{name:"原文笔记"})).toBeTruthy();
  fireEvent.pointerDown(screen.getByText("页面空白"));
  expect(screen.queryByRole("dialog",{name:"原文笔记"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:/^笔记/}));
  expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("还未保存的草稿");
  expect(mocks.upsertItem).not.toHaveBeenCalled();
});
it("resizes with keyboard controls and clamps to a narrow viewport",()=>{
  render(<PublicNotesDrawer source={source} selection={selection} onSelectionHandled={()=>{}} />);
  const handle=screen.getByRole("separator",{name:"调整笔记面板宽度"});
  fireEvent.keyDown(handle,{key:"ArrowLeft"});expect(handle.getAttribute("aria-valuenow")).toBe("412");
  fireEvent.keyDown(handle,{key:"Home"});expect(handle.getAttribute("aria-valuenow")).toBe("380");
  const original=window.innerWidth;
  Object.defineProperty(window,"innerWidth",{configurable:true,value:300});fireEvent(window,new Event("resize"));
  expect(handle.getAttribute("aria-valuenow")).toBe("300");
  fireEvent.keyDown(handle,{key:"ArrowLeft"});expect(handle.getAttribute("aria-valuenow")).toBe("300");
  Object.defineProperty(window,"innerWidth",{configurable:true,value:original});
});

it("keeps the notes tab with an explicit empty state, without hiding load failures",async () => {
  mocks.listItems.mockResolvedValueOnce({items:[],nextCursor:null,hasMore:false});
  render(<PublicNotesDrawer source={source} selection={null} onSelectionHandled={()=>{}}/>);
  const tab=screen.getByRole("button",{name:"笔记"});fireEvent.click(tab);
  expect(await screen.findByText(/当前没有笔记/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button",{name:"关闭笔记面板"}));expect(tab.isConnected).toBe(true);
  mocks.listItems.mockRejectedValueOnce(new Error("network"));fireEvent.click(tab);
  await screen.findByRole("alert");expect(screen.queryByText(/当前没有笔记/)).toBeNull();
});
