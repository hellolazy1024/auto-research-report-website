import { describe, expect, it } from "vitest";
import { ACLGRAPH_PROBLEMS } from "./aclgraph-analysis";
import { createReadingModel, readingModels, validateReadingModel } from "./aclgraph-readings";

describe("ACL Graph canonical reading content", () => {
  it.each(ACLGRAPH_PROBLEMS)("uses the calibrated JSON for $id, including every current card", problem => {
    const model = createReadingModel(problem);
    expect(model.question).toBe(problem.title);
    expect(model.background).toEqual([problem.gap.background]);
    expect(model.progress).toEqual([problem.gap.existingLimitations]);
    expect(model.assessment).toEqual(problem.assessment);
    expect(new Set(model.works.map(work => work.cardId))).toEqual(new Set([...problem.papers, ...problem.prs].map(card => card.id)));
    expect(validateReadingModel(model, problem)).toEqual([]);
    for (const work of model.works) {
      const card = [...problem.papers, ...problem.prs].find(card => card.id === work.cardId)!;
      expect(work.boundary).toBe(card.effectsAndLimits.limitations);
      expect(work.effect[1]).toBe(card.kind === "paper" ? card.effectsAndLimits.performanceSummary : card.effectsAndLimits.resultSummary);
      expect(work.measurement).toBeUndefined();
    }
  });

  it("follows edits, additions and removals without a second scientific content source", () => {
    const problem = structuredClone(ACLGRAPH_PROBLEMS[0]);
    problem.title = "Changed canonical question";
    problem.gap.background = "Changed canonical context";
    problem.papers = problem.papers.slice(0, 1);
    problem.prs = [];
    problem.papers[0].summaryLine = "Changed canonical finding";
    const model = createReadingModel(problem);
    expect(model.question).toBe(problem.title);
    expect(model.background).toEqual([problem.gap.background]);
    expect(model.works).toHaveLength(problem.papers.length);
    expect(model.works[0].intervention.action).toBe(problem.papers[0].summaryLine);
    expect(validateReadingModel(model, problem)).toEqual([]);
  });

  it("keeps no-candidate P6 and unsupported drain out of research claims", () => {
    expect(readingModels.p6.research).toEqual([]);
    expect(readingModels.p5.relations.drain).toMatchObject({ status: "constraint", future: null, experiment: null, sourceIds: [], evidenceRefIds: [] });
  });

  it("supports new unmapped material and an empty evidence set without inventing an arrow", () => {
    const problem = structuredClone(ACLGRAPH_PROBLEMS[0]);
    const extra = structuredClone(problem.papers[0]);
    extra.id = "new-unmapped-card";
    problem.papers.push(extra);
    expect(createReadingModel(problem).works.at(-problem.prs.length - 1)?.cardId).toBe(extra.id);
    expect(createReadingModel(problem).placements[extra.id]).toBeUndefined();
    problem.papers = [];
    problem.prs = [];
    const empty = createReadingModel(problem);
    expect(empty.works).toEqual([]);
    expect(empty.research).toEqual([]);
    expect(Object.values(empty.relations).every(relation => relation.status === "constraint")).toBe(true);
  });

  it("rejects nonexistent sources, evidence, relation endpoints and research annotations", () => {
    const problem = ACLGRAPH_PROBLEMS.find(problem => problem.assessment?.status === "needs_validation")!;
    const model = structuredClone(readingModels[problem.id]);
    model.research[0].sourceIds.push("missing-card");
    model.research[0].evidenceRefIds.push("missing-ref");
    model.research[0].annotations["missing-relation"] = "invalid";
    model.relations[model.research[0].entry].to = "missing-object";
    const errors = validateReadingModel(model, problem).join("\n");
    for (const invalid of ["missing-card", "missing-ref", "missing-relation", "missing-object"]) expect(errors).toContain(invalid);
  });
});
