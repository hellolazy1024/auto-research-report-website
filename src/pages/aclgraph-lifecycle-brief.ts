import type { AclGraphCard } from "./aclgraph-analysis";

export type EvidenceContext = { label: string; claim: string };
export function lifecycleBrief(card: AclGraphCard, context?: EvidenceContext) {
  return {
    name: card.kind === "pr" ? card.displayTitle : card.title,
    label: context?.label ?? "对本题的贡献", claim: context?.claim ?? card.summaryLine,
    result: card.kind === "paper" ? card.effectsAndLimits.performanceSummary : card.effectsAndLimits.resultSummary,
    conditions: card.effectsAndLimits.experimentalConditions, boundary: card.effectsAndLimits.limitations,
  };
}
export type LifecycleBrief = ReturnType<typeof lifecycleBrief>;
