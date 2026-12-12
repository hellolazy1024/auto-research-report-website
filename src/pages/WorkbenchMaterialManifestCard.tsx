import { useRef, useState } from "react";
import type { MaterialManifestView, MaterialReceipt, MaterialSelection, ResearchRunMaterialManifest } from "./workbench-research-contracts";
import { isManifestRebuildError, manifestConfirmationErrorMessage } from "./workbench-material-manifest-api";
import { isAgentAbortError } from "./workbench-agent-contracts";
import "./workbench-material-manifest.css";

export interface WorkbenchMaterialManifestCardProps {
  view: MaterialManifestView;
  feeSummary: string;
  onConfirm: (manifest: ResearchRunMaterialManifest) => Promise<void>;
  onRebuild: () => void | Promise<void>;
  disabled?: boolean;
}

const reasons: Record<string, string> = {
  engine_materials_unsupported: "当前公开研究引擎不支持私有材料（未传输、未消费）",
  public_lookup_pending: "等待公开检索，尚未发送或消费",
  local_consumption_pending: "仅限当前账号、本项目及所列定位，等待本地处理，尚未消费",
  source_unavailable: "来源已撤销、删除或超过原文保留期",
};
const statuses: Record<MaterialReceipt["status"], string> = {
  not_sent: "未发送", received: "已接收，尚未确认消费", consumed: "已消费", excluded: "已排除", failed: "处理失败",
};

function Card({ view, feeSummary, onConfirm, onRebuild, disabled }: WorkbenchMaterialManifestCardProps) {
  const [pending, setPending] = useState(false), [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const busy = useRef(false);
  const manifest = view.manifest;
  const receipts = new Map(view.receipts.map(item => [item.evidenceId, item]));
  const materials = manifest?.materials.filter(item => item.selected) ?? [];
  const publicMaterials = materials.filter(item => item.expectedUse === "public_lookup");
  const privateMaterials = materials.filter(item => item.expectedUse === "private_context");
  const unsupported = new Set(view.unsupported.map(item => item.evidenceId));
  const invalid = conflict || view.state === "revoked";

  function list(items: MaterialSelection[]) {
    return items.length ? <ul>{items.map(item => {
      const receipt = receipts.get(item.evidenceId);
      return <li key={item.evidenceId}>
        <strong>{item.sourceKey}</strong><p>固定版本：{item.pinnedRevision}</p>
        <p>范围：{item.locator.page ? `第 ${item.locator.page} 页` : "来源元数据"}
          {item.locator.section && ` · ${item.locator.section}`}{item.locator.locationId && ` · 定位 ${item.locator.locationId}`}</p>
        <p>{receipt ? statuses[receipt.status] : "暂无消费收据"}：
          {receipt?.reason ? reasons[receipt.reason] ?? receipt.reason : "以实际消费收据为准"}</p>
      </li>;
    })}</ul> : <p>未选择</p>;
  }

  async function confirm() {
    if (busy.current || disabled || invalid || !view.canConfirm || !manifest) return;
    busy.current = true; setPending(true); setError("");
    try { await onConfirm(manifest); }
    catch (failure) {
      if (isAgentAbortError(failure)) return;
      if (isManifestRebuildError(failure)) setConflict(true);
      else setError(manifestConfirmationErrorMessage(failure));
    } finally { busy.current = false; setPending(false); }
  }

  async function rebuild() {
    if (busy.current) return;
    busy.current = true; setPending(true); setError("");
    try { await onRebuild(); }
    catch { setError("重建失败，请重试。"); }
    finally { busy.current = false; setPending(false); }
  }

  return <section className="wb-material-manifest" aria-label="材料确认清单" aria-busy={pending}>
    <h2>确认本次研究材料</h2>
    {invalid ? <div role="alert" className="wb-material-warning">
      <p>材料或权限已更新，此确认卡已失效，请重建后重新确认。</p>
      <button disabled={disabled || pending} onClick={() => void rebuild()}>重建确认卡</button>
    </div> : manifest && <>
      <p>研究问题：{manifest.query}</p><p>检索范围：{manifest.days} 天 · 清单版本 {view.revision}</p>
      <div className="wb-material-groups">
        <section aria-label="公开资料"><h3>将用于本次检索的公开资料</h3>{list(publicMaterials)}</section>
        <section aria-label="私有材料" className={unsupported.size ? "wb-material-warning" : "wb-material-private"}>
          <h3>{manifest.mode === "deep_research" ? "未发送/未消费的私有材料" : "仅限本地处理的私有材料"}</h3>
          {manifest.mode === "deep_research" && privateMaterials.length > 0
            ? <p>本次仅检索公开资料，以下私有材料未传输、未消费</p>
            : <p>私有材料仅限当前账号和本项目使用；确认卡不表示已经消费。</p>}
          {list(privateMaterials)}
        </section>
      </div>
      <p>隐私范围：{manifest.mode === "deep_research" ? "远端仅允许公开资料检索" : "本地授权范围内处理"}；私有材料不进入公开查询。</p>
      <p>费用确认：{feeSummary}</p>
      <details><summary>确认摘要</summary><code>{manifest.digest}</code></details>
      <button disabled={disabled || pending || !view.canConfirm} onClick={() => void confirm()}>
        {pending ? "正在确认…" : view.state === "confirmed" ? "已确认" : "按以上材料和费用范围确认"}
      </button>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

/** Replacing a draft clears a previous conflict without accepting stale results. */
export function WorkbenchMaterialManifestCard(props: WorkbenchMaterialManifestCardProps) {
  return <Card key={`${props.view.id}:${props.view.revision}:${props.view.manifest?.digest ?? "revoked"}`} {...props} />;
}
