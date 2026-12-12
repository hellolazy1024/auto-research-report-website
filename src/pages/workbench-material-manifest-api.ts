import { researchValidator } from "./workbench-research-validator";
import { AgentHttpClient, agentPathId } from "./workbench-agent-api";
import { AgentApiError } from "./workbench-agent-contracts";
import type { CreateMaterialManifest, MaterialManifestView } from "./workbench-research-contracts";

const validate = researchValidator<MaterialManifestView>("MaterialManifestView");

export function isManifestBillingPending(error: unknown): boolean {
  return error instanceof AgentApiError && [error.code, error.details?.code, error.details?.reason, error.details?.billingState]
    .some(code => code === "billing_reconciliation_required" || code === "unknown_pending");
}
const rebuildReasons = new Set([
  "manifest_revoked", "manifest_changed", "source_revision_changed", "dependencies_changed", "source_unavailable",
  "source_revoked", "confirmation_changed", "authz_stale", "authorization_expired", "revision_conflict", "version_conflict",
]);
export function isManifestRebuildError(error: unknown): error is AgentApiError {
  if (!(error instanceof AgentApiError) || error.status !== 409 || isManifestBillingPending(error)) return false;
  const reason = error.details?.reason;
  return rebuildReasons.has(error.code)
    || (error.code === "manifest_rebuild_required" && (reason === undefined || (typeof reason === "string" && rebuildReasons.has(reason))))
    || (error.details?.rebuildRequired === true && typeof reason === "string" && rebuildReasons.has(reason));
}
export function manifestConfirmationErrorMessage(error: unknown): string {
  if (isManifestBillingPending(error)) return "费用待核销，请稍候或联系核销；请勿重复重建确认卡。";
  if (error instanceof TypeError || (error instanceof AgentApiError && error.status === 0)) return "确认结果未能返回，请检查网络后重试。";
  if (!(error instanceof AgentApiError)) return "确认未完成，请稍后重试。";
  const messages: Partial<Record<number, string>> = {
    401: "登录授权已过期，请重新登录。", 403: "当前权限无法确认本次材料。", 404: "材料或运行已不可访问，请重新读取项目资料。",
    409: "确认状态存在冲突，请重新读取当前状态，勿重复提交。", 422: "材料或运行参数不符合要求，请检查后重试。",
    503: "科研执行器尚未接入，暂时无法启动或恢复。",
  };
  return messages[error.status] ?? "确认未完成，请稍后重试。";
}

export class WorkbenchMaterialManifestApi extends AgentHttpClient {
  private parse(value: unknown, scope: { id?: string; projectId?: string; sessionId?: string }): MaterialManifestView {
    if (!validate(value) || Object.entries(scope).some(([key, expected]) => value[key as keyof MaterialManifestView] !== expected)) {
      throw new Error("Invalid material manifest");
    }
    const manifest = value.manifest;
    if ((value.state === "revoked") !== (manifest === null)
      || (manifest && (manifest.id !== value.id || manifest.projectId !== value.projectId
        || manifest.sessionId !== value.sessionId || manifest.revision !== value.revision))
      || value.canConfirm !== (value.state === "draft" && manifest !== null)) throw new Error("Invalid manifest scope");
    return value;
  }

  create(sessionId: string, input: CreateMaterialManifest, signal?: AbortSignal): Promise<MaterialManifestView> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/material-manifests`, {
      method: "POST", body: input, signal,
      parse: value => this.parse(value, { sessionId, projectId: input.projectId }),
    });
  }

  get(id: string, signal?: AbortSignal): Promise<MaterialManifestView> {
    return this.request(`/api/agent/material-manifests/${agentPathId(id)}`, {
      signal, parse: value => this.parse(value, { id }),
    });
  }
}
