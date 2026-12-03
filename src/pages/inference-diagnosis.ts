import rawProblems from "./inference-diagnosis-data/problems.json";
import { validateAclGraphProblems, type AclGraphProblem } from "./aclgraph-analysis";

const errors = validateAclGraphProblems(rawProblems);
if (errors.length) throw new Error(`Invalid inference diagnosis data:\n${errors.join("\n")}`);
export const INFERENCE_DIAGNOSIS_PROBLEMS: readonly AclGraphProblem[] = Object.freeze(rawProblems as AclGraphProblem[]);
export const INFERENCE_DIAGNOSIS_PATH = "/topics/inference-diagnosis";
