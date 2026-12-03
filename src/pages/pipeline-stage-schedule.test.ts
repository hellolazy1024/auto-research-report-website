import { describe, expect, it } from "vitest";
import { buildOperatorPipelineSchedule, buildStageSchedule, buildStageTransferComparison } from "./pipeline-reordering";

describe("fixed stage and transfer comparison", () => {
  it.each([[3, 14, 10], [6, 20, 16]])("preserves two batches while comparing the S2=%s preset", (secondStage, serialTotal, pipelineTotal) => {
    const { serial, pipeline, durations } = buildStageTransferComparison(secondStage);
    expect(serial.total).toBe(serialTotal);
    expect(pipeline.total).toBe(pipelineTotal);
    expect(serial.tasks).toHaveLength(6);
    expect(pipeline.tasks).toHaveLength(6);
    for (const result of [serial, pipeline]) {
      for (const task of result.tasks) {
        expect(task.end - task.start).toBe(durations[task.stage]);
        if (task.stage > 0) expect(task.start).toBeGreaterThanOrEqual(result.tasks.find(previous => previous.batch === task.batch && previous.stage === task.stage - 1)!.end);
        if (task.batch > 0) expect(task.start).toBeGreaterThanOrEqual(result.tasks.find(previous => previous.batch === task.batch - 1 && previous.stage === task.stage)!.end);
      }
    }
    expect(serial.tasks.map(task => [task.stage, task.batch]).sort()).toEqual(pipeline.tasks.map(task => [task.stage, task.batch]).sort());
  });
  it("retains the reusable resource dependency model", () => {
    for (let transfer = 1; transfer <= 8; transfer++) {
      const durations = [3, transfer, 6];
      const result = buildStageSchedule(durations, 2);
      expect(result.total).toBe(durations.reduce((sum, n) => sum + n, 0) + Math.max(...durations));
    }
  });
  it.each([[0, 3], [-1, 3], [NaN, 3], [Infinity, 3]])("rejects invalid resource durations", (duration, secondStage) => {
    expect(() => buildStageSchedule([duration, 1, secondStage], 2)).toThrow(RangeError);
  });
});

describe("existing-operator C1 to K to C2 comparison", () => {
  it.each([[4, 3, 0, 16, 12], [3, 6, 0, 20, 16], [4, 3, 5, 16, 17]])("matches the hand-checkable preset %s/%s/%s", (c, k, penalty, serial, overlapped) => {
    expect(buildOperatorPipelineSchedule(c, k, false, penalty).total).toBe(serial);
    expect(buildOperatorPipelineSchedule(c, k, true, penalty).total).toBe(overlapped);
  });
  it("preserves data dependencies, resource exclusion and identical task identities across all controls", () => {
    for (const c of [3, 4]) for (let k = 1; k <= 8; k++) for (const penalty of [0, 5]) for (const overlap of [false, true]) {
      const result = buildOperatorPipelineSchedule(c, k, overlap, penalty);
      expect(result.tasks).toHaveLength(6);
      expect(new Set(result.tasks.map(task => task.id)).size).toBe(6);
      for (const batch of ["A", "B"]) {
        const own = result.tasks.filter(task => task.batch === batch);
        const c1 = own.find(task => task.operation === "C1")!;
        const comm = own.find(task => task.operation === "K")!;
        const c2 = own.find(task => task.operation === "C2")!;
        expect(comm.start).toBeGreaterThanOrEqual(c1.end);
        expect(c2.start).toBeGreaterThanOrEqual(comm.end);
        expect(c1.end - c1.start).toBe(c + (overlap && batch === "B" ? penalty : 0));
        expect(comm.end - comm.start).toBe(k);
        expect(c2.end - c2.start).toBe(1);
      }
      for (const lane of ["compute", "communication"]) {
        const tasks = result.tasks.filter(task => task.lane === lane).sort((a, b) => a.start - b.start);
        for (let index = 1; index < tasks.length; index++) expect(tasks[index].start).toBeGreaterThanOrEqual(tasks[index - 1].end);
      }
      expect(result.total).toBe(Math.max(...result.tasks.map(task => task.end)));
      expect(result.tasks.filter(task => task.operation === "K").map(task => task.batch)).toEqual(["A", "B"]);
    }
  });
  it.each([[0, 2, 0], [2, -1, 0], [Infinity, 3, 0], [2, 3, -1]])("rejects invalid local parameters", (c, k, penalty) => {
    expect(() => buildOperatorPipelineSchedule(c, k, true, penalty)).toThrow(RangeError);
  });
});
