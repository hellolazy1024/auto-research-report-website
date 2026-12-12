// @vitest-environment node
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import Ajv2020 from "ajv/dist/2020.js";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import schema from "../../server/schemas/ResearchContracts.v1.schema.json";
import fixture from "../../server/tests/fixtures/research_contracts_v1.json";
import type { SkillSseEnvelope } from "./workbench-research-contracts";
import { researchValidator } from "./workbench-research-validator";

const ajv = new Ajv2020({ strict: false, allErrors: true, coerceTypes: false, useDefaults: false, removeAdditional: false });
const validators = new Map(Object.keys(schema.$defs).map(name => [name, ajv.compile({ ...schema, $ref: `#/$defs/${name}` })]));

// TypeScript must narrow the data by event, including heartbeat excluding phase.
function typedHeartbeat(event: SkillSseEnvelope): string | null {
  if (event.type !== "run.heartbeat") return null;
  // @ts-expect-error A heartbeat cannot change the run phase.
  void event.data.phase;
  return event.data.heartbeatAt;
}

describe("single-source research contracts", () => {
  it.each(fixture.cases)("$name", testCase => {
    const validate = validators.get(testCase.model)!;
    const before = JSON.stringify(testCase.value);
    expect(Boolean(validate(testCase.value)), JSON.stringify(validate.errors)).toBe(testCase.valid);
    expect(researchValidator(testCase.model as keyof typeof schema.$defs)(testCase.value)).toBe(testCase.valid);
    expect(JSON.stringify(testCase.value)).toBe(before);
  });

  it("covers the same complete model set on both sides", () => {
    expect(new Set(fixture.cases.map(item => item.model))).toEqual(new Set(Object.keys(schema.$defs)));
  });

  it("compiles every positive fixture against the generated TypeScript types", () => {
    const virtualPath = path.resolve("src/pages/__research_fixture_typecheck__.ts").replaceAll("\\", "/");
    const source = fixture.cases.filter(item => item.valid).map((item, index) =>
      `const positive${index}: import("./workbench-research-contracts").${item.model} = ${JSON.stringify(item.value)};`
    ).join("\n");
    const options: ts.CompilerOptions = { strict: true, noEmit: true, skipLibCheck: true, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler, types: [] };
    const host = ts.createCompilerHost(options);
    const originalGetSourceFile = host.getSourceFile.bind(host);
    host.getSourceFile = (fileName, ...args) => fileName === virtualPath
      ? ts.createSourceFile(fileName, source, options.target!)
      : originalGetSourceFile(fileName, ...args);
    const program = ts.createProgram([virtualPath], options, host);
    expect(ts.getPreEmitDiagnostics(program).map(item => ts.flattenDiagnosticMessageText(item.messageText, "\n"))).toEqual([]);
    expect(readFileSync(path.resolve("src/pages/workbench-research-contracts.ts"), "utf8")).toContain("DO NOT EDIT");
  });

  it("keeps the heartbeat and terminal event payloads distinct", () => {
    expect(typedHeartbeat({ schemaVersion: 1, runId: "r", seq: 1, revision: 1, type: "run.heartbeat", data: { heartbeatAt: "2026-12-10T12:00:00Z" } })).toBe("2026-12-10T12:00:00Z");
  });

  it("reconstructs the canonical UTF-8 manifest hash independently in Node", () => {
    const item = fixture.cases.find(item => item.model === "ResearchRunMaterialManifest" && item.valid)!;
    const manifest = item.value as Record<string, unknown>;
    const canonical = (value: unknown): string => {
      if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
      if (value !== null && typeof value === "object") return `{${Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([key, val]) => `${JSON.stringify(key)}:${canonical(val)}`).join(",")}}`;
      return JSON.stringify(value);
    };
    const { id: _id, digest: _digest, receipts: _receipts, materials, ...scope } = manifest;
    const selected = (materials as Record<string, unknown>[]).filter(item => item.selected).sort((a, b) => Buffer.compare(Buffer.from(canonical(a)), Buffer.from(canonical(b))));
    const digest = createHash("sha256").update(canonical({ ...scope, materials: selected }), "utf8").digest("hex");
    expect(digest).toBe(fixture.manifestDigest);
  });
});
