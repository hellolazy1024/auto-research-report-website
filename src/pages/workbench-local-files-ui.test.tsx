// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import WorkbenchLocalFileUploadPanel from "./WorkbenchLocalFileUploadPanel";
import WorkbenchLocalFilesPanel from "./WorkbenchLocalFilesPanel";
import { useWorkbenchLocalFiles, type FileTransfer } from "./useWorkbenchLocalFiles";
import { AgentApiError } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileQuota, LocalFileRecord } from "./workbench-local-files-types";

const quota: LocalFileQuota = { limits: { singleFileBytes: { pdf: 20971520, txt: 2097152, md: 2097152, html: 2097152 }, accountBytes: 209715200, accountFiles: 100 }, usage: { bytes: 42, files: 1 }, remaining: { bytes: 209715158, files: 99 } };
const file: LocalFileRecord = { fileId: "f1", filename: "研究样例.txt", format: "txt", byteLength: 42, state: "ready", phase: "complete", parseVersion: "v1", error: null, bindings: [], coverage: { totalPages: 0, usablePages: [], missing: [], issues: [] }, createdAt: 0, updatedAt: 0 };
const apiFixture = () => ({
  quota: vi.fn().mockResolvedValue(quota), list: vi.fn().mockResolvedValue({ files: [file], total: 1 }),
  detail: vi.fn<WorkbenchLocalFilesApi["detail"]>().mockResolvedValue(file), upload: vi.fn<WorkbenchLocalFilesApi["upload"]>(),
  retry: vi.fn().mockResolvedValue({ ...file, state: "processing", phase: "queued" }), retryMissing: vi.fn(),
  bind: vi.fn().mockResolvedValue(file), unbind: vi.fn(), remove: vi.fn(),
});
const asApi = (api: ReturnType<typeof apiFixture>) => api as unknown as WorkbenchLocalFilesApi;
const common = () => ({ target: { sessionId: "s1" }, targetLabel: "对话 · A", canWrite: true, returnLabel: "返回对话", onReturn: vi.fn(), onUpload: vi.fn().mockResolvedValue(undefined), onRetry: vi.fn(), onDismiss: vi.fn(), onChanged: vi.fn() });
afterEach(cleanup);

describe("upload view", () => {
  it("only shows upload limits and capability conditions, without loading the existing library", async () => {
    const api = apiFixture();
    render(<WorkbenchLocalFileUploadPanel api={asApi(api)} transfers={[]} {...common()} />);
    await screen.findByText(/TXT 2.0 MiB/);
    expect(screen.getByText(/整篇纯扫描 PDF 暂不支持/)).toBeTruthy();
    expect(screen.getByText(/OCR 可用时/)).toBeTruthy(); expect(screen.getByText(/AI 图像能力已配置且允许使用时/)).toBeTruthy();
    expect(screen.getByText("显示“已入库”后即可用于问答和引用。")).toBeTruthy();
    expect(api.list).not.toHaveBeenCalled(); expect(api.detail).not.toHaveBeenCalled();
    expect(screen.queryByText(file.filename)).toBeNull();
    expect(screen.queryByText(/已存原件|无关联或处理失败|全部原件/)).toBeNull();
    expect(screen.queryByRole("button", { name: /刷新/ })).toBeNull();
    expect(screen.getByLabelText("选择本地文献文件").tabIndex).toBe(-1);
  });

  it("locks the upload target while refreshing limits before the first transfer", async () => {
    const api = apiFixture(), props = common();
    let limits!: (value: LocalFileQuota) => void;
    api.quota.mockResolvedValueOnce(quota).mockReturnValueOnce(new Promise(resolve => { limits = resolve; }));
    render(<WorkbenchLocalFileUploadPanel {...props} api={asApi(api)} transfers={[]} targetOptions={[{ scope: "session", label: "对话 A" }, { scope: "study", label: "项目 P" }]} />);
    await screen.findByText(/TXT 2.0 MiB/);
    fireEvent.change(screen.getByLabelText("选择本地文献文件"), { target: { files: [new File(["x"], "x.txt")] } });
    expect((screen.getByRole("combobox", { name: "上传目标" }) as HTMLSelectElement).disabled).toBe(true);
    expect(props.onUpload).not.toHaveBeenCalled();
    await act(async () => limits(quota));
    await waitFor(() => expect(props.onUpload).toHaveBeenCalledOnce());
  });

  it("keeps real transfer progress, retry identity, and only this batch's processing result", async () => {
    const api = apiFixture(), props = common(), uploaded = { ...file, fileId: "new", filename: "本次.txt", state: "processing" as const, phase: "queued" as const, parseVersion: null };
    let accept!: (value: { file: LocalFileRecord; reused: boolean }) => void, ready!: (value: LocalFileRecord) => void;
    api.upload.mockRejectedValueOnce(new AgentApiError("上传连接中断", "network_error", 0));
    api.upload.mockImplementationOnce((_file, _target, _key, progress) => {
      progress(2, 4); return new Promise(resolve => { accept = resolve; });
    });
    api.detail.mockReturnValue(new Promise(resolve => { ready = resolve; }));
    function Harness() {
      const files = useWorkbenchLocalFiles(asApi(api), "s1", true);
      return <WorkbenchLocalFileUploadPanel {...props} api={asApi(api)} transfers={files.transfers.filter(item => item.batchId === "this")}
        onUpload={selected => files.upload(selected, { sessionId: "s1" }, "this")} onRetry={item => void files.retryTransfer(item)} onDismiss={files.dismissTransfer} />;
    }
    render(<Harness />); await screen.findByText(/TXT 2.0 MiB/);
    const selected = new File(["test"], "本次.txt");
    fireEvent.change(screen.getByLabelText("选择本地文献文件"), { target: { files: [selected] } });
    await screen.findByText(/上传失败：上传连接中断/);
    fireEvent.click(screen.getByRole("button", { name: "重试上传" }));
    const progress = await screen.findByRole("progressbar", { name: "本次.txt 上传进度" });
    expect(progress.getAttribute("value")).toBe("2"); expect(progress.getAttribute("max")).toBe("4");
    expect(api.upload.mock.calls[1][2]).toBe(api.upload.mock.calls[0][2]);
    expect(api.upload.mock.calls[1][0]).toBe(selected); expect(api.upload.mock.calls[1][1]).toEqual({ sessionId: "s1" });
    await act(async () => accept({ file: uploaded, reused: false }));
    await screen.findByText(/处理中 · 排队中/); expect(screen.getByRole("progressbar", { name: "本次.txt 处理进度" })).toBeTruthy();
    expect(screen.queryByText(file.filename)).toBeNull();
    await act(async () => ready({ ...uploaded, state: "ready", phase: "complete", parseVersion: "v1" }));
    await screen.findByText("解析已完成，可以在问答中引用。");
    expect(screen.queryByRole("progressbar")).toBeNull(); expect(api.upload).toHaveBeenCalledTimes(2);
    expect(api.detail).toHaveBeenCalledWith("new", { sessionId: "s1" }, expect.any(AbortSignal));
    expect(props.onChanged).not.toHaveBeenCalled();
  });

  it("offers the completed record and actual parse version only after processing finishes", async () => {
    const api = apiFixture(), onReference = vi.fn().mockResolvedValue(undefined);
    const processing: LocalFileRecord = { ...file, state: "processing", phase: "queued", parseVersion: null,
      bindings: [{ bindingId: "b1", scope: "session", sessionId: "s1" }] };
    let complete!: (record: LocalFileRecord) => void;
    api.detail.mockReturnValue(new Promise(resolve => { complete = resolve; }));
    render(<WorkbenchLocalFileUploadPanel {...common()} api={asApi(api)} referenceContext={{ sessionId: "s1", studyId: null }} onReference={onReference}
      transfers={[{ id: "t", file: new File(["x"], file.filename), key: "key", state: "uploaded", record: processing, loaded: 1, total: 1, target: { sessionId: "s1" } }]} />);
    expect(screen.queryByRole("button", { name: "引用到本轮" })).toBeNull();
    const published = { ...processing, state: "ready" as const, phase: "complete" as const, parseVersion: "parse-7" };
    await act(async () => complete(published));
    fireEvent.click(await screen.findByRole("button", { name: "引用到本轮" }));
    expect(onReference).toHaveBeenCalledWith(published, expect.any(AbortSignal));
  });

  it.each([
    ["processing", "v1", "session", "s1", true, true, false],
    ["failed", "v1", "session", "s1", true, true, false],
    ["deleted", "v1", "session", "s1", true, true, false],
    ["ready", null, "session", "s1", true, true, false],
    ["ready", "v1", "session", "other", true, true, false],
    ["ready", "v1", "study", "other", true, true, false],
    ["ready", "v1", "session", "s1", false, true, false],
    ["ready", "v1", "study", "p1", true, false, false],
    ["ready", "v1", "study", "p1", true, true, true],
    ["ready", "v1", "global", "", true, true, true],
  ] as const)("gates %s/%s in %s:%s, writable=%s, conversation=%s", async (state, version, scope, id, canWrite, hasConversation, visible) => {
    const api = apiFixture();
    const record: LocalFileRecord = { ...file, state, parseVersion: version,
      bindings: [{ bindingId: "b", scope, ...(scope === "session" ? { sessionId: id } : scope === "study" ? { studyId: id } : {}) }] };
    // Keep processing records in processing rather than completing during this visibility check.
    api.detail.mockResolvedValue(record);
    render(<WorkbenchLocalFileUploadPanel {...common()} canWrite={canWrite} api={asApi(api)}
      referenceContext={hasConversation ? { sessionId: "s1", studyId: "p1" } : undefined} onReference={vi.fn()}
      transfers={[{ id: "t", file: new File(["x"], file.filename), key: "key", state: "uploaded", record, loaded: 1, total: 1, target: { studyId: "p1" } }]} />);
    await screen.findByText(/TXT 2.0 MiB/);
    expect(!!screen.queryByRole("button", { name: "引用到本轮" })).toBe(visible);
  });

  it("prevents repeated clicks while checking, reports loss of scope and aborts when closed", async () => {
    const api = apiFixture(), onReference = vi.fn();
    let reject!: (error: unknown) => void;
    onReference.mockReturnValue(new Promise((_resolve, fail) => { reject = fail; }));
    const record: LocalFileRecord = { ...file, bindings: [{ bindingId: "b1", scope: "session", sessionId: "s1" }] };
    const { unmount } = render(<WorkbenchLocalFileUploadPanel {...common()} api={asApi(api)} referenceContext={{ sessionId: "s1", studyId: null }} onReference={onReference}
      transfers={[{ id: "t", file: new File(["x"], file.filename), key: "key", state: "uploaded", record, loaded: 1, total: 1, target: { sessionId: "s1" } }]} />);
    const button = screen.getByRole("button", { name: "引用到本轮" }); fireEvent.click(button); fireEvent.click(button);
    expect(onReference).toHaveBeenCalledTimes(1); expect((button as HTMLButtonElement).disabled).toBe(true);
    await act(async () => reject(new AgentApiError("范围已撤销", "file_scope_unavailable", 403)));
    expect(await screen.findByText(/当前范围已不可用/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "引用到本轮" })).toBeNull();
    const signal = onReference.mock.calls[0][1] as AbortSignal; unmount(); expect(signal.aborted).toBe(true);
  });

  it("shows a concrete non-retryable processing failure without a misleading retry action", async () => {
    const api = apiFixture(), failed: LocalFileRecord = { ...file, state: "failed", phase: "failed", parseVersion: null, error: { code: "pure_scan_unsupported", message: "暂不支持整篇纯扫描 PDF，请换用带文字层的 PDF。", retryable: false } };
    const transfer: FileTransfer = { id: "t", file: new File(["x"], file.filename), key: "key", state: "uploaded", record: failed, loaded: 1, total: 1, target: { sessionId: "s1" } };
    render(<WorkbenchLocalFileUploadPanel api={asApi(api)} transfers={[transfer]} {...common()} />);
    expect(screen.getByRole("alert").textContent).toContain("请换用带文字层");
    expect(screen.queryByRole("button", { name: "重试处理" })).toBeNull();
    expect(api.upload).not.toHaveBeenCalled();
  });

  it("retries a recoverable parse without re-uploading, and does not notify every completion", async () => {
    const api = apiFixture(), props = common();
    const failed: LocalFileRecord = { ...file, state: "failed", phase: "failed", parseVersion: null, error: { message: "索引提交失败，请重试。", retryable: true } };
    render(<WorkbenchLocalFileUploadPanel api={asApi(api)} transfers={[{ id: "t", file: new File(["x"], file.filename), key: "key", state: "uploaded", record: failed, loaded: 1, total: 1, target: { sessionId: "s1" } }]} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "重试处理" }));
    await screen.findByText("解析已完成，可以在问答中引用。");
    expect(api.retry).toHaveBeenCalledWith("f1", expect.any(AbortSignal)); expect(api.upload).not.toHaveBeenCalled();
    expect(props.onChanged).toHaveBeenCalledTimes(1);
  });
});

describe("collapsed file library", () => {
  it("shows every actual scope and zero bindings, hiding size, issues and actions until expanded", async () => {
    const api = apiFixture(), open = vi.fn(), select = vi.fn(), upload = vi.fn();
    const issue = { code: "vision_unconfigured", category: "configuration", message: "图像尚未复核。", page: 8 };
    const bound = { ...file, format: "pdf" as const, byteLength: 76561, bindings: [
      { bindingId: "b1", scope: "session" as const, sessionId: "s1" }, { bindingId: "b2", scope: "session" as const, sessionId: "s2" },
      { bindingId: "b3", scope: "study" as const, studyId: "p1" }, { bindingId: "b4", scope: "global" as const },
    ], coverage: { totalPages: 10, usablePages: [1, 2], missing: [issue, issue, { ...issue, page: 7 }], issues: [issue] } };
    api.list.mockResolvedValue({ files: [bound, { ...file, fileId: "f2", filename: "未关联.txt" }], total: 2 });
    render(<WorkbenchLocalFilesPanel api={asApi(api)} context={{ sessionId: "s1" }} projects={[{ id: "p1", name: "项目 P" }]}
      sessions={[{ sessionId: "s1", title: "对话 A" }, { sessionId: "s2", title: "对话 B" }]} canWrite onChanged={vi.fn()} onOpen={open} onSelect={select} onUpload={upload} />);
    const card = await screen.findByRole("article", { name: file.filename });
    expect(within(card).getByText("对话：对话 A · 对话：对话 B · 项目：项目 P · 全局")).toBeTruthy();
    expect(within(screen.getByRole("article", { name: "未关联.txt" })).getByText("零关联")).toBeTruthy();
    expect(within(card).queryByText(/74.8 KiB/)).toBeNull(); expect(within(card).queryByText(/图像尚未复核/)).toBeNull();
    expect(within(card).queryByRole("button", { name: "删除文件" })).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: /展开/ }));
    expect(within(card).getByText("PDF · 74.8 KiB")).toBeTruthy();
    expect(within(card).getAllByText(/图像尚未复核/)).toHaveLength(1);
    expect(within(card).getByText(/第 7、8 页/)).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "阅读原文与笔记" }));
    expect(open).toHaveBeenCalledWith(bound, { sessionId: "s1" });
    fireEvent.click(within(card).getByRole("button", { name: "引用本文件" }));
    expect(select).toHaveBeenCalledWith({ id: "local:f1", kind: "local_file", label: file.filename, fileId: "f1", parseVersion: "v1" });
    fireEvent.click(within(card).getByRole("button", { name: /收起/ }));
    expect(within(card).queryByRole("button", { name: "删除文件" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "上传文献" })); expect(upload).toHaveBeenCalledOnce();
    expect(api.quota).not.toHaveBeenCalled();
  });

  it("keeps dynamic account usage in management and refreshes it with the file list", async () => {
    const api = apiFixture();
    render(<WorkbenchLocalFilesPanel api={asApi(api)} context={{ manage: true }} projects={[]} sessions={[]} canWrite onChanged={vi.fn()} onOpen={vi.fn()} />);
    await screen.findByText(/已用 42 B \/ 1 件；剩余 200.0 MiB \/ 99 件/);
    expect(screen.getByText(/未关联或处理失败的文件也占用额度/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /展开/ }));
    api.list.mockResolvedValue({ files: [{ ...file, state: "failed", phase: "failed", bindings: [{ bindingId: "new-global", scope: "global" }] }], total: 1 });
    api.quota.mockResolvedValue({ ...quota, usage: { bytes: 0, files: 0 }, remaining: { bytes: 209715200, files: 100 } });
    await waitFor(() => expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await screen.findByText(/已用 0 B \/ 0 件；剩余 200.0 MiB \/ 100 件/);
    expect(api.quota).toHaveBeenCalledTimes(2); expect(api.list).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText("使用范围").textContent).toBe("全局"); expect(screen.getByText("处理失败")).toBeTruthy();
    expect(screen.getByRole("button", { name: /收起/ }).getAttribute("aria-expanded")).toBe("true");
    expect(api.detail).not.toHaveBeenCalled(); expect(api.retry).not.toHaveBeenCalled();
  });

  it("keeps details expanded across a scope mutation and never offers citation selection in management", async () => {
    const api = apiFixture();
    render(<WorkbenchLocalFilesPanel api={asApi(api)} context={{ manage: true }} projects={[]} sessions={[]} canWrite onChanged={vi.fn()} onOpen={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /展开/ }));
    fireEvent.click(screen.getByRole("button", { name: "加入全局" }));
    await waitFor(() => expect(api.bind).toHaveBeenCalledWith("f1", { scope: "global" }, expect.any(AbortSignal)));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: /收起/ }).getAttribute("aria-expanded")).toBe("true");
    expect(screen.queryByRole("button", { name: "引用本文件" })).toBeNull();
  });
});
