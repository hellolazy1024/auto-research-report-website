import rawProblems from "./distributed-parallel-data/problems.json";
import { validateAclGraphProblems, type AclGraphProblem } from "./aclgraph-analysis";

const errors = validateAclGraphProblems(rawProblems);
if (errors.length) throw new Error(`Invalid distributed parallel data:\n${errors.join("\n")}`);
export const DISTRIBUTED_PARALLEL_PROBLEMS: readonly AclGraphProblem[] = Object.freeze(rawProblems as AclGraphProblem[]);
export const DISTRIBUTED_PARALLEL_PATH = "/topics/distributed-parallel-optimization";
export const PARALLEL_DOC_COMMIT = "7cc0ac0135df0ec20c72bbc1819e8c8e8bcb9480";
export const PARALLEL_DOC_URL = `https://github.com/vllm-project/vllm/blob/${PARALLEL_DOC_COMMIT}/docs/serving/parallelism_scaling.md`;
export const CONTEXT_DOC_URL = `https://github.com/vllm-project/vllm/blob/${PARALLEL_DOC_COMMIT}/docs/serving/context_parallel_deployment.md`;
