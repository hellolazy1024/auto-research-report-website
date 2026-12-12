// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { WorkbenchProjectJudgmentsApi, judgmentFieldErrors } from "./workbench-project-judgments-api";
import { judgmentFixture as card, judgmentInputFixture as input, matrixFixture as entry } from "./workbench-project-judgments-fixtures";

const auth = { getOwnerId: () => "owner", getAuthEpoch: () => 1, getCsrfToken: () => "csrf", onAuthLost: vi.fn() };
function setup(body: unknown, status = 200) {
  const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(new Response(status === 204 ? null : JSON.stringify(body), { status }));
  return { api: new WorkbenchProjectJudgmentsApi(auth, { fetchImpl }), fetchImpl };
}
describe("project judgments API", () => {
  it("requests typed pages with cookie transport and filters", async () => {
    const { api, fetchImpl } = setup({ items: [card], nextCursor: "next" });
    expect((await api.list(card.projectId, { includeHistory: true, limit: 2, mechanismKey: card.mechanismKey })).items).toEqual([card]);
    expect(fetchImpl.mock.calls[0][0]).toContain("includeHistory=true");
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ credentials: "include", cache: "no-store" });
  });
  it("creates candidates and revises with If-Match plus expectedRevision", async () => {
    const create = setup(card, 201);
    expect(await create.api.create(card.projectId, input)).toEqual(card);
    const revise = setup({ ...card, revision: card.revision + 1 });
    await revise.api.revise(card.projectId, card.id, card.revision, input);
    expect(revise.fetchImpl.mock.calls[0][1]).toMatchObject({ method: "PATCH", headers: { "If-Match": `"${card.revision}"` } });
    expect(JSON.parse(revise.fetchImpl.mock.calls[0][1]!.body as string).expectedRevision).toBe(card.revision);
  });
  it("deletes privately with the current revision and no write retry", async () => {
    const { api, fetchImpl } = setup(null, 204);
    await api.remove(card.projectId, card.id, 2);
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "DELETE", headers: { "If-Match": '"2"' } });
    expect(() => api.remove(card.projectId, card.id, 0)).toThrow();
    expect(fetchImpl).toHaveBeenCalledOnce();
  });
  it("reads matrix without merging relations or conditions", async () => {
    const { api, fetchImpl } = setup({ items: [entry] });
    expect((await api.matrix(card.projectId, { hardware: "gpu", includeHistory: true })).items).toEqual([entry]);
    expect(fetchImpl.mock.calls[0][0]).toContain("mechanism-matrix?hardware=gpu");
    expect(fetchImpl.mock.calls[0][0]).toContain("includeHistory=true");
  });
  it.each([409, 422])("keeps structured %i errors", async status => {
    const errors = [{ field: "route.coreBarrier", code: "required", message: "Required" }];
    const { api, fetchImpl } = setup({ detail: { code: status === 409 ? "version_conflict" : "judgment_validation", errors } }, status);
    let caught: unknown;
    try { await api.revise(card.projectId, card.id, 1, input); } catch (error) { caught = error; }
    expect(caught).toMatchObject({ status });
    expect(judgmentFieldErrors(caught)).toEqual(status === 422 ? errors : []);
    expect(fetchImpl).toHaveBeenCalledOnce();
  });
  it("rejects contract drift and other-project responses", async () => {
    const { api } = setup({ items: [{ ...card, projectId: "other" }], nextCursor: null });
    await expect(api.list(card.projectId)).rejects.toMatchObject({ code: "invalid_response" });
    const matrix = setup({ items: [{ ...entry, relation: false }] });
    await expect(matrix.api.matrix(card.projectId)).rejects.toMatchObject({ code: "invalid_response" });
  });
});
