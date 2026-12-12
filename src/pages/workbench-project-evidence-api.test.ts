// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { WorkbenchProjectEvidenceApi } from "./workbench-project-evidence-api";
import { projectEvidenceFixture as item } from "./workbench-project-evidence-fixtures";

const auth = { getOwnerId: () => "owner", getAuthEpoch: () => 1, getCsrfToken: () => "csrf", onAuthLost: vi.fn() };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
function setup(value: Response) {
  const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(value);
  const api = new WorkbenchProjectEvidenceApi(auth, { fetchImpl });
  return { fetchImpl, api };
}
describe("project evidence transport", () => {
  it("passes typed filters, cookies and cancellation through the shared transport", async () => {
    const { api, fetchImpl } = setup(response({ items: [item], nextCursor: "next" }));
    const controller = new AbortController();
    expect((await api.list("p1", { kind: "arxiv", arxivId: "2610.35868", prKey: "Owner/Repo#1", limit: 5, cursor: "old" }, controller.signal)).items).toEqual([item]);
    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toContain("/api/agent/projects/p1/evidence?");
    expect(new URL(String(url), "https://local").searchParams.get("prKey")).toBe("Owner/Repo#1");
    expect(init).toMatchObject({ credentials: "include", cache: "no-store", method: "GET" });
  });
  it("posts only the input projection with CSRF", async () => {
    const { api, fetchImpl } = setup(response(item, 201));
    const input = { sourceKey: item.sourceKey, pinnedRevision: "v2", locator: item.locator };
    expect(await api.add("p1", input)).toEqual(item);
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "POST", body: JSON.stringify(input), headers: { "X-CSRF-Token": "csrf" } });
  });
  it("sends the quoted revision as If-Match and accepts an empty 204", async () => {
    const { api, fetchImpl } = setup(new Response(null, { status: 204 }));
    await api.remove("p1", "e1", 3);
    expect(fetchImpl.mock.calls[0]).toMatchObject(["/api/agent/projects/p1/evidence/e1", { method: "DELETE", headers: { "If-Match": '"3"', "X-CSRF-Token": "csrf" } }]);
    expect(() => api.remove("p1", "e1", 0)).toThrow();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it.each([401, 403, 404, 409, 422])("retains backend status %s without retrying", async status => {
    const { api, fetchImpl } = setup(response({ detail: { code: "test_error", message: "Rejected" } }, status));
    await expect(api.list("p1")).rejects.toMatchObject({ status, code: "test_error" });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it.each([{ ...item, ownerId: "intruder" }, { ...item, revision: 0 }, { ...item, projectId: "p2" }, { ...item, paperIdentity: { ...item.paperIdentity, version: "2" } }])("rejects contract drift and another project's response", async invalid => {
    const { api } = setup(response({ items: [invalid], nextCursor: null }));
    await expect(api.list("p1")).rejects.toMatchObject({ code: "invalid_response" });
  });
});
