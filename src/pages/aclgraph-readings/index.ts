import { ACLGRAPH_PROBLEMS, type AclGraphCard, type AclGraphProblem } from "../aclgraph-analysis";
import { lifecycleLayouts, type LifecycleMap } from "../aclgraph-lifecycle-maps";
import systemLayout from "../aclgraph-system";
import { systemEvidence } from "../aclgraph-system-evidence";
import p1 from "./p1";
import p2 from "./p2";
import p3 from "./p3";
import p4 from "./p4";
import p6 from "./p6";
import works1 from "./p1-works";
import works2 from "./p2-works";
import works3 from "./p3-works";
import works4 from "./p4-works";
import works6 from "./p6-works";
import type { Placement, ReadingModel, TopicLayout, WorkLayout } from "./types";

const layouts: Record<string, TopicLayout> = { p1, p2, p3, p4, p5: systemLayout, p6 };
const studies: Record<string, WorkLayout[]> = { p1: works1, p2: works2, p3: works3, p4: works4, p6: works6 };
// These are reading placements, never new claims about combined performance.
const additionalPlacements: Record<string, string> = {
  "paper-wisp2026": "allocate", "paper-freetoken2026": "resident",
  "pr-vllm-ascend-22737": "resident", "pr-vllm-ascend-23481": "choose",
  "pr-vllm-ascend-23804": "resident", "pr-vllm-63155": "charge",
  "pr-vllm-ascend-20427": "restore",
};

function comparison(card: AclGraphCard, layout?: WorkLayout): LifecycleMap {
  const lifecycle = lifecycleLayouts.find(item => item.cardId === card.id);
  const name = card.kind === "pr" ? `${card.repository.split("/").at(-1)} #${card.number}` : layout?.name ?? card.title;
  const mechanism = card.kind === "paper" ? card.method.keyIdea : card.optimization;
  const result = card.kind === "paper" ? card.effectsAndLimits.performanceSummary : card.effectsAndLimits.resultSummary;
  const problem = card.kind === "paper" ? "question" in card.problem ? card.problem.question : card.problem.scenario : card.problem;
  const common = {
    cardId: card.id, name, question: problem, states: ["场景与约束", "材料中的机制"] as const,
    effect: [problem, result] as const, boundary: card.effectsAndLimits.limitations,
  };
  if (lifecycle) return {
    ...common, intervention: { object: lifecycle.interventionObject, action: card.summaryLine },
    outcomeObject: lifecycle.outcomeObject,
    objects: lifecycle.objects.map(object => ({ ...object,
      detail: object.id === lifecycle.interventionObject ? [problem, mechanism] as const : "机制示意对象；适用条件见本卡证据",
    })), relations: lifecycle.relations,
  };
  return {
    ...common, outcomeObject: "observer", intervention: { object: "actor", action: card.summaryLine },
    objects: [
      { id: "input", column: 1, row: 1, kind: "场景", title: layout?.input ?? "输入与场景", detail: problem },
      { id: "dependency", column: 1, row: 2, kind: "适用条件", title: layout?.dependency ?? "运行条件", detail: card.effectsAndLimits.experimentalConditions },
      { id: "actor", column: 2, row: 1, span: 2, kind: "机制", title: layout?.actor ?? "材料中的实现", detail: [problem, mechanism], tone: ["neutral", "active"] },
      { id: "observer", column: 3, row: 1, span: 2, kind: "作者报告", title: layout?.observer ?? "观察结果", detail: [problem, result] },
    ],
    relations: [
      { from: "input", to: "actor", label: layout?.links[0] ?? "输入" },
      { from: "dependency", to: "actor", label: layout?.links[1] ?? "约束" },
      { from: "actor", to: "observer", label: layout?.links[2] ?? "观察", tone: ["neutral", "active"] },
    ],
  };
}

/** All scientific prose is projected from the PR1 JSON. TS owns only topology and reading order. */
export function createReadingModel(problem: AclGraphProblem): ReadingModel {
  const layout = layouts[problem.id];
  if (!layout) throw new Error(`No reading layout for ${problem.id}`);
  const cards = [...problem.papers, ...problem.prs];
  const placements: Record<string, Placement> = {};
  for (const card of cards) {
    const study = studies[problem.id]?.find(work => work.id === card.id);
    const system = problem.id === "p5" ? systemEvidence[card.id] : undefined;
    const primary = study?.edge ?? system?.primary ?? additionalPlacements[card.id];
    if (!primary || !layout.relations[primary]) continue;
    const relationIds = system?.relations ?? [primary];
    placements[card.id] = {
      kind: card.kind === "paper" ? "论文" : "PR", primary,
      notes: Object.fromEntries(relationIds.filter(id => layout.relations[id] && id !== "drain").map(id => [id, {
        finding: card.summaryLine, limit: card.effectsAndLimits.limitations,
        evidenceRefIds: card.evidenceRefs.map(ref => ref.refId),
      }])),
    };
  }
  const relations: ReadingModel["relations"] = Object.fromEntries(Object.entries(layout.relations).map(([id, relation]) => {
    const sources = cards.filter(card => placements[card.id]?.notes[id]);
    return [id, { ...relation,
      background: { lead: `${layout.objects[relation.from].title} → ${layout.objects[relation.to].title}`, detail: problem.definition?.constraints ?? problem.gap.existingLimitations },
      status: sources.length ? "evidence" : "constraint", sourceIds: sources.map(card => card.id),
      evidenceRefIds: [...new Set(sources.flatMap(card => card.evidenceRefs.map(ref => ref.refId)))],
      future: null, experiment: null,
    }];
  }));
  const entry = Object.keys(relations).find(id => id !== "drain" && relations[id].sourceIds.length);
  const research: ReadingModel["research"] = [];
  if (entry && problem.assessment?.status === "needs_validation") {
    const assessment = problem.assessment;
    relations[entry].future = problem.gap.researchOpportunity || assessment.inference;
    relations[entry].experiment = assessment.validation;
    research.push({
      label: problem.gap.researchOpportunity || assessment.reason,
      question: problem.title, entry, sourceIds: [...relations[entry].sourceIds],
      evidenceRefIds: [...relations[entry].evidenceRefIds], evidence: assessment.observations,
      inference: assessment.inference, annotations: { [entry]: "编辑综合；定位阅读关系，候选是否成立仍待验证" },
    });
  }
  const model: ReadingModel = {
    ...layout, id: problem.id, question: problem.title, title: problem.shortTitle,
    background: [problem.gap.background], progress: [problem.gap.existingLimitations],
    limits: [problem.assessment?.reason ?? problem.gap.researchOpportunity], assessment: problem.assessment,
    relations, research, placements, defaultSource: Object.keys(placements)[0] ?? "",
    works: cards.map(card => comparison(card, studies[problem.id]?.find(work => work.id === card.id))),
  };
  const errors = validateReadingModel(model, problem);
  if (errors.length) throw new Error(errors.join("\n"));
  return model;
}

export function validateReadingModel(model: ReadingModel, problem: AclGraphProblem): string[] {
  const errors: string[] = [];
  const cards = new Map([...problem.papers, ...problem.prs].map(card => [card.id, card]));
  const refs = (sourceIds: readonly string[], evidenceRefIds: readonly string[], path: string) => {
    for (const id of sourceIds) if (!cards.has(id)) errors.push(`${path}: missing card ${id}`);
    const available = new Set(sourceIds.flatMap(id => cards.get(id)?.evidenceRefs.map(ref => ref.refId) ?? []));
    for (const id of evidenceRefIds) if (!available.has(id)) errors.push(`${path}: missing evidence ${id}`);
  };
  for (const [id, relation] of Object.entries(model.relations)) {
    for (const endpoint of [relation.from, relation.to]) if (!model.objects[endpoint]) errors.push(`${id}: missing object ${endpoint}`);
    refs(relation.sourceIds, relation.evidenceRefIds, id);
    if (relation.status === "constraint" && (relation.future || relation.experiment)) errors.push(`${id}: unsupported research claim`);
  }
  for (const [id, placement] of Object.entries(model.placements)) {
    if (!model.relations[placement.primary]) errors.push(`${id}: missing relation ${placement.primary}`);
    for (const [relation, note] of Object.entries(placement.notes)) {
      if (!model.relations[relation]) errors.push(`${id}: missing relation ${relation}`);
      refs([id], note.evidenceRefIds, id);
    }
  }
  for (const thread of model.research) {
    refs(thread.sourceIds, thread.evidenceRefIds, "research");
    for (const id of [thread.entry, ...Object.keys(thread.annotations)]) if (!model.relations[id]) errors.push(`research: missing relation ${id}`);
    if (!thread.sourceIds.length || !thread.evidenceRefIds.length) errors.push("research: missing source evidence");
  }
  for (const work of model.works) {
    if (!cards.has(work.cardId)) errors.push(`work: missing card ${work.cardId}`);
    const objects = new Set(work.objects.map(object => object.id));
    for (const relation of work.relations) for (const id of [relation.from, relation.to]) if (!objects.has(id)) errors.push(`work: missing object ${id}`);
  }
  return errors;
}

export const readingModels: Record<string, ReadingModel> = Object.fromEntries(ACLGRAPH_PROBLEMS.map(problem => [problem.id, createReadingModel(problem)]));
