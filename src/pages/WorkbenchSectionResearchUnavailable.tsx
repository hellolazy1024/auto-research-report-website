import { useId } from "react";
import "./workbench-section-research.css";

/** Execution v1 accepts a new query, but cannot consume a pinned report section. */
export default function WorkbenchSectionResearchUnavailable() {
  const explanationId = useId();
  return <span className="wb-section-research-unavailable">
    <button type="button" disabled aria-describedby={explanationId}>基于此节再做深度研究</button>
    <small id={explanationId}>暂不支持携带报告章节来源；可先使用“就这节提问”。</small>
  </span>;
}
