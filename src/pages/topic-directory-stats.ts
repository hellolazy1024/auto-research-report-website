// Build-side aggregation: no full evidence or guide content in the directory bundle.
import { formatRepositoryLabel, getAclGraphAnalysisStats, getAclGraphRepositoryCounts, loadProblems } from "./aclgraph-analysis";
import { PIPELINE_TITLE, PIPELINE_DESCRIPTION, PIPELINE_PATH, pipelineSections, pipelineStats } from "./pipeline-reordering";
import { specDecProblems } from "./specdec-analysis";
import { specDecEvidence } from "./specdec-evidence";
import { kvQuantizationProblems } from "./kv-quantization-data";
import { KV_EVICTION_TITLE, KV_EVICTION_DESCRIPTION, KV_EVICTION_PATH, KV_EVICTION_PROBLEMS } from "./kv-eviction-data";
import { pdProblems } from "./pd-disaggregation-data";
import { sparseKvProblems, sparseKvStats } from "./sparse-kv-data";
import { DISTRIBUTED_PARALLEL_PROBLEMS } from "./distributed-parallel";
import { INFERENCE_DIAGNOSIS_PROBLEMS } from "./inference-diagnosis";
import { rsiPath, rsiProblemGroups, rsiRepositoryCounts, rsiStats } from "./rsi-analysis";
import sloMaterial from "../../topics/slo-inference-execution/problems.json";
import operatorMaterial from "../../topics/operator-optimization/problems.json";

export function getTopicDirectoryStats() {
  const specCards = Object.values(specDecEvidence);
  return {
    acl: getAclGraphAnalysisStats(),
    specDec: { problems: specDecProblems.length, papers: specCards.filter(card => card.kind === "paper").length, prs: specCards.filter(card => card.kind === "pr").length },
    pipeline: { title: PIPELINE_TITLE, description: PIPELINE_DESCRIPTION, path: PIPELINE_PATH, sections: pipelineSections, stats: pipelineStats },
    slo: getAclGraphAnalysisStats(loadProblems([sloMaterial])),
    operator: getAclGraphAnalysisStats(loadProblems([operatorMaterial])),
    kvQuantization: getAclGraphAnalysisStats(kvQuantizationProblems),
    kvEviction: { title: KV_EVICTION_TITLE, description: KV_EVICTION_DESCRIPTION, path: KV_EVICTION_PATH, stats: getAclGraphAnalysisStats(KV_EVICTION_PROBLEMS), repositories: getAclGraphRepositoryCounts(KV_EVICTION_PROBLEMS) },
    pd: getAclGraphAnalysisStats(pdProblems),
    sparseKv: { stats: sparseKvStats, repositories: { SGLang: getAclGraphRepositoryCounts(sparseKvProblems)["sgl-project/sglang"], "vllm-ascend": sparseKvStats.ascendPrs } },
    parallel: { stats: getAclGraphAnalysisStats(DISTRIBUTED_PARALLEL_PROBLEMS), repositories: Object.fromEntries(Object.entries(getAclGraphRepositoryCounts(DISTRIBUTED_PARALLEL_PROBLEMS)).map(([repository, count]) => [repository === "vllm-project/vllm" ? "vllm" : repository === "vllm-project/vllm-ascend" ? "vllm-ascend" : formatRepositoryLabel(repository), count])) },
    diagnosis: getAclGraphAnalysisStats(INFERENCE_DIAGNOSIS_PROBLEMS),
    rsi: { path: rsiPath, groups: rsiProblemGroups.length, stats: rsiStats, repositories: rsiRepositoryCounts },
  };
}
