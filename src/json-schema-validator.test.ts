// @vitest-environment node
import Ajv from "ajv";
import Ajv2020 from "ajv/dist/2020.js";
import addFormats from "ajv-formats";
import { afterAll, describe, expect, it } from "vitest";
import schema from "../server/schemas/ResearchContracts.v1.schema.json";
import fixture from "../server/tests/fixtures/research_contracts_v1.json";
import reportSchema from "../schemas/DailyReport.schema.json";
import normalReport from "../public/data/normal/report.json";
import pendingReport from "../public/data/pending/report.json";
import { createSchemaValidator, type JsonSchema } from "./json-schema-validator";
import { isFullDate, validReport } from "./report-validator";

const ajv = new Ajv2020({ strict: false, coerceTypes: false });
type Location = (string | number)[];
type Mutation = { at: Location; value: unknown; reason: string };
/** Mutate one field at a time, keeping the rest of each real positive fixture valid. */
function* mutations(node: JsonSchema, value: unknown, at: Location = [], defs: Record<string, JsonSchema> = schema.$defs): Generator<Mutation> {
  if (typeof node === "boolean") return;
  if (node.$ref) yield* mutations(defs[node.$ref.split("/").at(-1)!], value, at, defs);
  for (const candidate of [null, false, 0, 1.5, "", " ", "\n", "invalid-value", [], {}]) yield { at, value: candidate, reason: "type/null/enum/pattern" };
  for (const keyword of ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"] as const) {
    const bound = node[keyword];
    if (bound !== undefined) for (const number of [bound - 1, bound, bound + 1]) yield { at, value: number, reason: keyword };
  }
  for (const keyword of ["minLength", "maxLength"] as const) {
    const bound = node[keyword];
    if (bound !== undefined) for (const length of [Math.max(0, bound - 1), bound, bound + 1]) {
      yield { at, value: "x".repeat(length), reason: keyword };
      yield { at, value: "😀".repeat(length), reason: `${keyword}/unicode` };
    }
  }
  if (node.enum) for (const candidate of node.enum) yield { at, value: candidate, reason: "enum/member" };
  if (Object.hasOwn(node, "const")) yield { at, value: node.const, reason: "const/member" };
  if (Array.isArray(value)) {
    for (const keyword of ["minItems", "maxItems"] as const) {
      const bound = node[keyword];
      if (bound !== undefined) for (const length of [Math.max(0, bound - 1), bound, bound + 1]) {
        yield { at, value: Array.from({ length }, () => value[0] ?? "x"), reason: keyword };
      }
    }
    if (node.items !== undefined) for (let index = 0; index < value.length; index++) yield* mutations(node.items, value[index], [...at, index], defs);
  }
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    const record = value as Record<string, unknown>;
    for (const key of node.required ?? []) {
      const missing = { ...record }; delete missing[key];
      yield { at, value: missing, reason: `required/${key}` };
    }
    if (node.additionalProperties === false) yield { at, value: { ...record, __illegal: true }, reason: "additionalProperties" };
    for (const [key, child] of Object.entries(node.properties ?? {})) {
      // Absent optional properties must also reject malformed values when supplied.
      yield* mutations(child, record[key], [...at, key], defs);
    }
  }
  for (const list of [node.anyOf, node.oneOf, node.allOf]) for (const child of list ?? []) yield* mutations(child, value, at, defs);
  for (const child of [node.if, node.then, node.else]) if (child !== undefined) yield* mutations(child, value, at, defs);
}
function replace(value: unknown, mutation: Mutation): unknown {
  if (!mutation.at.length) return structuredClone(mutation.value);
  const copy = structuredClone(value) as Record<string | number, unknown>;
  let parent = copy;
  for (const key of mutation.at.slice(0, -1)) parent = parent[key] as typeof parent;
  parent[mutation.at.at(-1)!] = structuredClone(mutation.value);
  return copy;
}
let comparisons = 0, accepted = 0, rejected = 0;
describe("CSP-safe interpreter / Ajv2020 differential contract gate", () => {
  it.each(Object.keys(schema.$defs))("matches every fixture and nested boundary mutation for %s", name => {
    const golden = ajv.compile({ ...schema, $ref: `#/$defs/${name}` });
    const safe = createSchemaValidator(schema, { ref: `#/$defs/${name}` });
    const cases = fixture.cases.filter(item => item.model === name);
    expect(cases.some(item => item.valid)).toBe(true);
    const compare = (value: unknown, label: string) => {
      const before = JSON.stringify(value), expected = Boolean(golden(value));
      expect(safe(value), `${name}: ${label} / ${JSON.stringify(golden.errors)}`).toBe(expected);
      expect(JSON.stringify(value)).toBe(before);
      comparisons++; if (expected) accepted++; else rejected++;
    };
    for (const item of cases) {
      compare(item.value, item.name);
      if (item.valid) for (const mutation of mutations(schema.$defs[name as keyof typeof schema.$defs], item.value)) {
        compare(replace(item.value, mutation), `${mutation.at.join(".")} / ${mutation.reason}`);
      }
    }
  });
  afterAll(() => {
    console.info(`CSP contract parity: ${comparisons} comparisons (${accepted} accepted, ${rejected} rejected), all 31 definitions`);
  });
});

describe("schema interpreter edge semantics and fail-closed guards", () => {
  it.each([
    true, false,
    { anyOf: [{ type: "number" }, { type: "integer" }] },
    { oneOf: [{ type: "number" }, { type: "integer" }] },
    { allOf: [{ minimum: 1 }, { maximum: 2 }] },
    { if: { type: "string" }, then: { minLength: 2 }, else: { const: null } },
    { const: { a: [1, null], b: true } },
    { enum: [[1, "x"], { b: true, a: [1, null] }] },
    { type: ["string", "null"], minLength: 1, maxLength: 2 },
    { type: "array", minItems: 1, maxItems: 2, items: { type: "integer" } },
    { type: "object", properties: { n: { type: "number" } }, additionalProperties: { type: "string" } },
    { type: "number", exclusiveMinimum: 0, exclusiveMaximum: 3 },
    { $defs: { "a/b~c": { type: "string" } }, $ref: "#/$defs/a~1b~0c", maxLength: 2 },
  ] satisfies JsonSchema[])("matches Ajv on %j", rule => {
    const golden = ajv.compile(rule), safe = createSchemaValidator(rule);
    for (const value of [null, false, true, -1, 0, 1, 1.5, 2, 3, "", "x", "😀", "😀😀", "😀😀😀", [], [1], [1, "x"], {}, { n: 2, other: "x" }, { b: true, a: [1, null] }]) {
      expect(safe(value), JSON.stringify(value)).toBe(Boolean(golden(value)));
    }
  });
  it.each(["not", "minProperties", "unevaluatedProperties", "patternProperties", "dependentRequired", "uniqueItems", "contains", "prefixItems", "multipleOf", "$dynamicRef"])("fails closed on an unimplemented keyword: %s", keyword => {
    expect(() => createSchemaValidator({ $defs: { future: { [keyword]: true } } })).toThrow(`Unsupported schema keyword: ${keyword}`);
  });
  it("rejects unresolved references, external references, unsupported types and formats", () => {
    expect(() => createSchemaValidator({ $ref: "#/$defs/missing" })).toThrow("Missing schema reference");
    expect(() => createSchemaValidator({ $ref: "https://example.test/schema" })).toThrow("Unsupported schema reference");
    expect(() => createSchemaValidator({ type: "future" })).toThrow("Unsupported schema type");
    expect(() => createSchemaValidator({ properties: { x: { format: "date-time" } } })).toThrow("Unsupported schema format");
    expect(() => createSchemaValidator({ pattern: "[" })).toThrow();
  });
  it("guards unsupported keywords across every subschema location", () => {
    for (const rule of [
      { properties: { x: { not: true } } }, { items: { not: true } }, { additionalProperties: { not: true } },
      { anyOf: [{ not: true }] }, { oneOf: [{ not: true }] }, { allOf: [{ not: true }] },
      { if: { not: true } }, { then: { not: true } }, { else: { not: true } },
    ]) expect(() => createSchemaValidator(rule)).toThrow("Unsupported schema keyword: not");
  });
  it("does not add defaults, coerce types or remove additional fields", () => {
    const safe = createSchemaValidator({ type: "object", properties: { x: { type: "number", default: 1 } }, additionalProperties: false });
    const empty = {}; expect(safe(empty)).toBe(true); expect(empty).toEqual({});
    const invalid = { x: "1", extra: true }; expect(safe(invalid)).toBe(false); expect(invalid).toEqual({ x: "1", extra: true });
  });
});

describe("finite numbers, own properties and cyclic schema initialization", () => {
  // These options define the hardened boundary for values outside JSON transport.
  const golden = new Ajv2020({ strict: false, strictNumbers: true, ownProperties: true, coerceTypes: false });
  const specialKeys = ["toString", "constructor", "__proto__"];
  it.each([NaN, Infinity, -Infinity])("rejects non-finite number %s like strictNumbers Ajv", value => {
    const safe = createSchemaValidator({ type: "number" }), reference = golden.compile({ type: "number" });
    expect(safe(value)).toBe(false); expect(safe(value)).toBe(Boolean(reference(value)));
  });
  it("keeps finite numeric boundaries valid without coercion", () => {
    const rule = { type: "number" }, safe = createSchemaValidator(rule), reference = golden.compile(rule);
    for (const value of [-Number.MAX_VALUE, -1, -0, 0, Number.MIN_VALUE, 1.5, Number.MAX_VALUE, "1", null, true]) {
      expect(safe(value)).toBe(Boolean(reference(value)));
    }
  });
  it("rejects non-finite values inside unions, properties and array items", () => {
    for (const rule of [
      { type: ["number", "null"] },
      { type: "object", properties: { n: { type: "number" } } },
      { type: "array", items: { type: "number" } },
    ]) {
      const safe = createSchemaValidator(rule), reference = golden.compile(rule);
      for (const n of [NaN, Infinity, -Infinity]) {
        const value = rule.type === "object" ? { n } : rule.type === "array" ? [n] : n;
        expect(safe(value)).toBe(false); expect(safe(value)).toBe(Boolean(reference(value)));
      }
    }
  });
  it.each(specialKeys)("requires an own, defined %s property", key => {
    const rule = { type: "object", required: [key] }, safe = createSchemaValidator(rule), reference = golden.compile(rule);
    for (const value of [{}, Object.create({ [key]: "inherited" }), { [key]: undefined }]) {
      expect(safe(value)).toBe(false); expect(safe(value)).toBe(Boolean(reference(value)));
    }
    for (const value of [{ [key]: "own" }, Object.assign(Object.create(null), { [key]: "own" }), Object.defineProperty({}, key, { value: "own" })]) {
      expect(safe(value)).toBe(true); expect(safe(value)).toBe(Boolean(reference(value)));
    }
  });
  it.each(specialKeys)("validates only own %s properties", key => {
    const constraint = { type: "string" }, rule = { type: "object", properties: { [key]: constraint } };
    // Ajv filters properties.__proto__ internally. Its equivalent pattern rule
    // checks that literal JSON key without inheriting the library's exception.
    const reference = golden.compile(key === "__proto__" ? { type: "object", patternProperties: { "^__proto__$": constraint } } : rule);
    const safe = createSchemaValidator(rule);
    for (const [value, expected] of [
      [{}, true], [Object.create({ [key]: 123 }), true], [{ [key]: "own" }, true],
      [{ [key]: 123 }, false], [{ [key]: null }, false],
    ] as const) {
      expect(safe(value)).toBe(expected); expect(safe(value)).toBe(Boolean(reference(value)));
    }
  });
  it.each(specialKeys)("checks only own enumerable %s extra properties", key => {
    for (const additionalProperties of [false, { type: "integer" }]) {
      const rule = { type: "object", properties: { declared: { type: "string" } }, additionalProperties };
      const safe = createSchemaValidator(rule), reference = golden.compile(rule);
      for (const value of [
        {}, Object.create({ [key]: "inherited" }), { [key]: "invalid extra" }, { [key]: 1 },
        Object.defineProperty({}, key, { value: "non-enumerable" }),
      ]) expect(safe(value)).toBe(Boolean(reference(value)));
    }
  });
  it("accepts JSON objects with all three special keys without changing their prototype", () => {
    const properties = Object.fromEntries(specialKeys.map(key => [key, { type: "string" }]));
    const rule = { type: "object", properties, required: specialKeys, additionalProperties: false };
    const { __proto__: protoConstraint, ...ordinaryProperties } = properties;
    const reference = golden.compile({ ...rule, properties: ordinaryProperties, patternProperties: { "^__proto__$": protoConstraint } });
    const safe = createSchemaValidator(rule), value = JSON.parse('{"toString":"own","constructor":"own","__proto__":"own"}');
    const prototype = Object.getPrototypeOf(value);
    expect(safe(value)).toBe(true); expect(safe(value)).toBe(Boolean(reference(value)));
    expect(Object.getPrototypeOf(value)).toBe(prototype); expect(Object.keys(value)).toEqual(specialKeys);
  });
  it("initializes a cyclic schema object and matches an equivalent recursive Ajv reference", () => {
    const recursive: JsonSchema = { type: "object", properties: {} };
    recursive.properties!.child = recursive;
    const safe = createSchemaValidator(recursive);
    const reference = golden.compile({ $defs: { node: { type: "object", properties: { child: { $ref: "#/$defs/node" } } } }, $ref: "#/$defs/node" });
    for (const value of [{}, { child: {} }, { child: { child: {} } }, { child: null }, { child: 1 }, null, []]) {
      expect(safe(value)).toBe(Boolean(reference(value)));
    }
  });
  it("still checks unsupported keywords after encountering a cyclic schema branch", () => {
    const recursive: JsonSchema = { type: "object", properties: {} };
    recursive.properties!.child = recursive;
    recursive.properties!.future = { not: true };
    expect(() => createSchemaValidator(recursive)).toThrow("Unsupported schema keyword: not");
  });
});

describe("legacy report validation also stays CSP safe", () => {
  const reportAjv = new Ajv({ allErrors: true }); addFormats(reportAjv);
  const golden = reportAjv.compile(reportSchema);
  it("matches ajv-formats Gregorian dates, including leap years and invalid boundaries", () => {
    const date = reportAjv.compile({ type: "string", format: "date" });
    for (const year of [0, 1900, 2000, 2024, 2025, 9999]) for (const month of [0, 1, 2, 4, 12, 13]) for (const day of [0, 1, 28, 29, 30, 31, 32]) {
      const value = `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
      expect(isFullDate(value), value).toBe(Boolean(date(value)));
    }
    for (const value of ["2024-1-01", "2024-01-1", "2024-01-01Z", "x"]) expect(isFullDate(value)).toBe(Boolean(date(value)));
  });
  it("matches report schema constraints without mutating report data", () => {
    const report = { day: "2024-02-29", synthetic: false, coverage_notice: null, summary: "", chapters: [], numbers: {}, diagram_numbers: {} };
    for (const value of [report, { ...report, day: "2025-02-29" }, { ...report, synthetic: "false" }, { ...report, numbers: { x: 1 } }, { ...report, extra: true }, { ...report, chapters: [null] }]) {
      expect(validReport(value)).toBe(Boolean(golden(value)));
    }
  });
  it.each([normalReport, pendingReport])("matches every nested mutation of a real report ($day)", report => {
    expect(validReport(report)).toBe(true);
    let count = 0;
    for (const mutation of mutations(reportSchema, report, [], reportSchema.$defs)) {
      const value = replace(report, mutation), before = JSON.stringify(value);
      expect(validReport(value), `${mutation.at.join(".")} / ${mutation.reason}`).toBe(Boolean(golden(value)));
      expect(JSON.stringify(value)).toBe(before); count++;
    }
    console.info(`Legacy report parity ${report.day}: ${count} comparisons`);
  });
});
