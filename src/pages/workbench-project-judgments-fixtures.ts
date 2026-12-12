import corpus from "../../server/tests/fixtures/research_contracts_v1.json";
import type { FalsifiableJudgmentCard, MechanismMatrixEntry, ProjectEvidenceItem, WriteJudgment } from "./workbench-research-contracts";

function example(name: string): unknown { return structuredClone(corpus.cases.find(item => item.model === name && item.valid)!.value); }
export const judgmentFixture = example("FalsifiableJudgmentCard") as FalsifiableJudgmentCard;
export const judgmentEvidenceFixture = example("ProjectEvidenceItem") as ProjectEvidenceItem;
export const judgmentInputFixture = example("WriteJudgment") as WriteJudgment;
export const matrixFixture = example("MechanismMatrixEntry") as MechanismMatrixEntry;
