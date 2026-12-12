// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { WorkbenchMaterialManifestApi, isManifestBillingPending, isManifestRebuildError, manifestConfirmationErrorMessage } from "./workbench-material-manifest-api";
import { AgentApiError } from "./workbench-agent-contracts";
import { materialManifestFixture as view } from "./workbench-material-manifest-fixtures";

const auth = { getOwnerId: () => "owner", getCsrfToken: () => "csrf", onAuthLost: vi.fn() };
const input = { projectId: "p1", query: "q", days: 7, mode: "deep_research" as const,
  selections: [{ evidenceId: "public", pinnedRevision: "v2", expectedUse: "public_lookup" as const }] };
function setup(body: unknown = view, status = 200) {
  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  return { api: new WorkbenchMaterialManifestApi(auth, { fetchImpl }), fetchImpl };
}

describe("material manifest transport", () => {
  it("creates with typed input, cookies and CSRF and reads with no cache", async () => {
    const { api, fetchImpl } = setup(view, 201);
    expect(await api.create("s1", input)).toEqual(view);
    expect(fetchImpl.mock.calls[0]).toMatchObject(["/api/agent/sessions/s1/material-manifests", {
      method: "POST", credentials: "include", cache: "no-store", body: JSON.stringify(input), headers: { "X-CSRF-Token": "csrf" },
    }]);
    expect(await api.get("m1")).toEqual(view);
    expect(fetchImpl.mock.calls[1][1]).toMatchObject({ method: "GET", cache: "no-store" });
  });
  it("surfaces a structured 409 rebuild and never retries", async () => {
    const { api, fetchImpl } = setup({ detail: { code: "manifest_rebuild_required", message: "重建", reason: "source_unavailable", rebuildRequired: true } }, 409);
    const failure = await api.create("s1", input).catch(error => error);
    expect(isManifestRebuildError(failure)).toBe(true);
    expect(failure).toMatchObject({ status: 409, code: "manifest_rebuild_required", details: { rebuildRequired: true, reason: "source_unavailable" } });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it.each([
    { code: "billing_reconciliation_required" }, { code: "unknown_pending" },
    { code: "state_conflict", reason: "billing_reconciliation_required" },
    { code: "manifest_rebuild_required", reason: "billing_reconciliation_required", rebuildRequired: true },
    { code: "state_conflict", billingState: "unknown_pending" },
  ])("gives billing reconciliation priority over a 409 rebuild: %j", async detail => {
    const { api } = setup({ detail }, 409);
    const failure = await api.create("s1", input).catch(error => error);
    expect(isManifestBillingPending(failure)).toBe(true); expect(isManifestRebuildError(failure)).toBe(false);
    expect(manifestConfirmationErrorMessage(failure)).toBe("费用待核销，请稍候或联系核销；请勿重复重建确认卡。");
  });
  it.each([
    { code: "revision_conflict" }, { code: "version_conflict" },
    { code: "manifest_rebuild_required", reason: "source_revision_changed", rebuildRequired: true },
    { code: "manifest_rebuild_required", reason: "manifest_revoked" },
  ])("rebuilds only an explicit material or version conflict: %j", async detail => {
    const { api } = setup({ detail }, 409);
    expect(isManifestRebuildError(await api.create("s1", input).catch(error => error))).toBe(true);
  });
  it.each([
    { code: "request_key_conflict" }, { code: "quota_exceeded" }, { code: "run_lease_conflict" }, { code: "state_conflict" },
    { code: "manifest_rebuild_required", reason: "request_key_conflict", rebuildRequired: true },
  ])("does not turn unrelated 409 business errors into material expiry: %j", async detail => {
    const { api } = setup({ detail }, 409);
    const failure = await api.create("s1", input).catch(error => error);
    expect(isManifestRebuildError(failure)).toBe(false); expect(manifestConfirmationErrorMessage(failure)).not.toContain("网络");
  });
  it("distinguishes executor failures and actual no-response errors", () => {
    expect(manifestConfirmationErrorMessage(new AgentApiError("unavailable", "stage_executor_unavailable", 503)))
      .toBe("科研执行器尚未接入，暂时无法启动或恢复。");
    expect(manifestConfirmationErrorMessage(new AgentApiError("offline", "network_error", 0))).toContain("检查网络");
    expect(manifestConfirmationErrorMessage(new TypeError("Failed to fetch"))).toContain("检查网络");
    expect(manifestConfirmationErrorMessage(new Error("unexpected"))).not.toContain("网络");
  });
  it.each([401, 403, 404, 422])("retains error status %s", async status => {
    const { api } = setup({ detail: { code: "rejected", message: "Rejected" } }, status);
    await expect(api.get("m1")).rejects.toMatchObject({ status, code: "rejected" });
  });
  it.each([
    { ...view, ownerId: "forged" }, { ...view, revision: "1" }, { ...view, id: "other" },
    { ...view, state: "revoked" }, { ...view, canConfirm: false },
    { ...view, manifest: { ...view.manifest!, projectId: "other" } },
  ])("rejects schema and scope drift", async body => {
    const { api } = setup(body);
    await expect(api.get("m1")).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("rejects a create response from another project or session", async () => {
    const { api } = setup(view);
    await expect(api.create("s2", input)).rejects.toMatchObject({ code: "invalid_response" });
    await expect(api.create("s1", { ...input, projectId: "p2" })).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("cancels outstanding work and ignores a late response", async () => {
    const { api, fetchImpl } = setup();
    let finish!: (response: Response) => void;
    fetchImpl.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const controller = new AbortController(), pending = api.get("m1", controller.signal);
    controller.abort(); finish(new Response(JSON.stringify(view)));
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchImpl.mock.calls[0][1]?.signal?.aborted).toBe(true);
  });
  it("accepts content-free revoked receipts", async () => {
    const revoked = { ...view, state: "revoked", manifest: null, canConfirm: false, unsupported: [], invalidationReason: "source_unavailable" };
    const { api } = setup(revoked);
    expect(await api.get("m1")).toEqual(revoked);
  });
});
