import type { AclGraphAssessment } from "../aclgraph-analysis";
import type { LifecycleMap } from "../aclgraph-lifecycle-maps";

export type TopicLayout = {
  objects: Record<string, { title: string; detail: string; x: number; y: number }>;
  relations: Record<string, { from: string; to: string; verb: string }>;
};
export type ResearchThread = {
  label: string; question: string; entry: string;
  sourceIds: string[]; evidenceRefIds: string[];
  evidence: readonly string[]; inference: string; annotations: Record<string, string>;
};
export type TopicOutline = TopicLayout & {
  question: string; title: string;
  background: readonly string[]; progress: readonly string[]; limits: readonly string[];
  assessment?: AclGraphAssessment;
  relations: Record<string, TopicLayout["relations"][string] & {
    background: { lead: string; detail: string };
    status: "evidence" | "constraint";
    sourceIds: string[]; evidenceRefIds: string[];
    future: string | null; experiment: string | null;
  }>;
  research: ResearchThread[];
};
export type Placement = {
  kind: string; primary: string;
  notes: Record<string, { finding: string; limit: string; evidenceRefIds: string[] }>;
};
export type ReadingModel = TopicOutline & {
  id: string; defaultSource: string; works: LifecycleMap[]; placements: Record<string, Placement>;
};
export type WorkLayout = {
  id: string; name: string; edge: string;
  input: string; dependency: string; actor: string; observer: string;
  links: readonly [string, string, string]; states: readonly [string, string];
};
