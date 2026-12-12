import type { Topic, TopicIndex } from "./TopicPages";

export type DirectoryTopic = Pick<Topic, "id" | "title" | "description" | "labels" | "coverage" | "counts" | "report" | "academicPaper"> & { entryCount: number };
export type DirectoryIndex = { schemaVersion: TopicIndex["schemaVersion"]; topics: DirectoryTopic[] };

// Dedicated cards do not render archived reports, manuscript assets or evidence entries.
const dedicatedCards = new Set([
  "aclgraph", "speculative-decoding", "distributed-inference-control-plane",
  "inference-diagnosis", "slo-inference-execution", "kv-quantization",
  "distributed-parallel-optimization", "pd-disaggregation", "rsi", "sparse-kv", "kv-eviction",
  "operator-optimization",
]);

export function projectTopicDirectoryIndex(index: TopicIndex): DirectoryIndex {
  if (![1, 2].includes(index.schemaVersion) || !Array.isArray(index.topics)) throw new Error("Unsupported topic index format");
  return {
    schemaVersion: index.schemaVersion,
    topics: index.topics.map(({ id, title, description, labels, coverage, counts, entries, report, academicPaper }) => ({
      id, title, description, labels, coverage, counts, entryCount: entries.length,
      ...(!dedicatedCards.has(id) ? { report, academicPaper } : {}),
    })),
  };
}
