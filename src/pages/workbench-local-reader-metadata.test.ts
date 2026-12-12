// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
const metadata = { fileId: "f1", filename: "ordinary.pdf", format: "pdf", byteLength: 24000, parseVersion: "saved-v1", totalPages: 240 };
const json = (file: unknown, status = 200) => new Response(JSON.stringify(status === 200 ? { file } : { detail: { code: status === 410 ? "source_deleted" : "file_scope_unavailable", message: "unavailable" } }), { status, headers: { "Content-Type": "application/json" } });
describe("compact local-file reader metadata", () => {
  it.each([{ sessionId: "s1" } as const, { studyId: "p1" } as const, { manage: true } as const])("uses the authenticated compact route with context %j", async context => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(json(metadata));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl }), controller = new AbortController();
    expect(await api.reader("f1", context, controller.signal)).toStrictEqual(metadata);
    const query = context.manage ? "" : context.sessionId ? "?sessionId=s1" : "?studyId=p1";
    expect(fetchImpl).toHaveBeenCalledWith(`/api/agent/local-files/f1/reader${query}`, expect.objectContaining({ credentials: "include", cache: "no-store", signal: expect.any(AbortSignal) }));
  });
  it("does not add empty coverage or management fields to an unparsed legacy projection", async () => {
    const file = { ...metadata, format: "txt", totalPages: 0, parseVersion: null };
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl: vi.fn().mockResolvedValue(json(file)) });
    const result = await api.reader("f1", { manage: true });
    expect(result).toStrictEqual(file); expect(result).not.toHaveProperty("coverage"); expect(result).not.toHaveProperty("bindings"); expect(result).not.toHaveProperty("state");
  });
  it.each([{ totalPages: -1 }, { totalPages: undefined }, { byteLength: Number.NaN }, { parseVersion: undefined }])("rejects malformed metadata %j instead of guessing omitted fields", async patch => {
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl: vi.fn().mockResolvedValue(json({ ...metadata, ...patch })) });
    await expect(api.reader("f1", { manage: true })).rejects.toThrow();
  });
  it.each([403, 404, 410])("preserves source unavailability %i without retrying full detail", async status => {
    const onAuthLost = vi.fn(), fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(json(undefined, status));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "", onAuthLost }, { fetchImpl });
    await expect(api.reader("f1", { sessionId: "s1" })).rejects.toMatchObject({ status });
    expect(fetchImpl).toHaveBeenCalledOnce(); expect(onAuthLost).not.toHaveBeenCalled();
  });
});
