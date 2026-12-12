/** Interprets the subset used by our checked-in contracts; never generates JavaScript.
 * New schema keywords fail closed at initialization instead of silently losing validation.
 */
export type JsonSchema = boolean | {
  [keyword: string]: unknown;
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  type?: string | string[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
  additionalProperties?: JsonSchema;
  items?: JsonSchema;
  anyOf?: JsonSchema[];
  oneOf?: JsonSchema[];
  allOf?: JsonSchema[];
  if?: JsonSchema;
  then?: JsonSchema;
  else?: JsonSchema;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  minLength?: number;
  maxLength?: number;
  minItems?: number;
  maxItems?: number;
  pattern?: string;
  format?: string;
};

const keywords = new Set([
  "$schema", "$defs", "$ref", "title", "description", "default", "type", "const", "enum",
  "properties", "required", "additionalProperties", "items", "anyOf", "oneOf", "allOf", "if", "then", "else",
  "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "minItems", "maxItems", "pattern", "format",
]);
const types = new Set(["null", "boolean", "object", "array", "number", "integer", "string"]);
const own = (value: object, key: string) => Object.prototype.hasOwnProperty.call(value, key);
const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === "object" && !Array.isArray(value);
function equal(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (Array.isArray(left) && Array.isArray(right)) return left.length === right.length && left.every((item, index) => equal(item, right[index]));
  if (!object(left) || !object(right)) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every(key => own(right, key) && equal(left[key], right[key]));
}
function isType(value: unknown, type: string): boolean {
  switch (type) {
    case "null": return value === null;
    case "array": return Array.isArray(value);
    case "object": return object(value);
    case "number": return typeof value === "number" && Number.isFinite(value);
    case "integer": return typeof value === "number" && Number.isInteger(value);
    default: return typeof value === type;
  }
}

export function createSchemaValidator<T = unknown>(root: JsonSchema, options: {
  ref?: string;
  formats?: Record<string, (value: string) => boolean>;
} = {}): (value: unknown) => value is T {
  const patterns = new WeakMap<object, RegExp>();
  const checked = new WeakSet<object>();
  const references = new Map<string, JsonSchema>();
  function resolve(ref: string): JsonSchema {
    if (references.has(ref)) return references.get(ref)!;
    if (!ref.startsWith("#/")) throw new Error(`Unsupported schema reference: ${ref}`);
    let target: unknown = root;
    for (const token of ref.slice(2).split("/")) {
      const key = decodeURIComponent(token).replaceAll("~1", "/").replaceAll("~0", "~");
      if (!object(target) || !own(target, key)) throw new Error(`Missing schema reference: ${ref}`);
      target = target[key];
    }
    if (typeof target !== "boolean" && !object(target)) throw new Error(`Invalid schema reference: ${ref}`);
    references.set(ref, target);
    return target;
  }
  function check(node: JsonSchema): void {
    if (typeof node === "boolean" || checked.has(node)) return;
    checked.add(node);
    for (const keyword of Object.keys(node)) {
      if (!keywords.has(keyword)) throw new Error(`Unsupported schema keyword: ${keyword}`);
    }
    if (node.type !== undefined && !(Array.isArray(node.type) ? node.type : [node.type]).every(type => types.has(type))) {
      throw new Error(`Unsupported schema type: ${node.type}`);
    }
    if (node.format !== undefined && !own(options.formats ?? {}, node.format)) throw new Error(`Unsupported schema format: ${node.format}`);
    if (node.pattern !== undefined) patterns.set(node, new RegExp(node.pattern, "u"));
    if (node.$ref !== undefined) resolve(node.$ref);
    for (const map of [node.$defs, node.properties]) if (map) Object.values(map).forEach(check);
    for (const list of [node.anyOf, node.oneOf, node.allOf]) list?.forEach(check);
    for (const child of [node.items, node.additionalProperties, node.if, node.then, node.else]) if (child !== undefined) check(child);
  }
  check(root);
  const entry = options.ref === undefined ? root : resolve(options.ref);

  function valid(node: JsonSchema, value: unknown): boolean {
    if (typeof node === "boolean") return node;
    if (node.$ref !== undefined && !valid(resolve(node.$ref), value)) return false;
    if (node.type !== undefined && !(Array.isArray(node.type) ? node.type : [node.type]).some(type => isType(value, type))) return false;
    if (own(node, "const") && !equal(value, node.const)) return false;
    if (node.enum && !node.enum.some(item => equal(value, item))) return false;
    if (node.anyOf && !node.anyOf.some(child => valid(child, value))) return false;
    if (node.oneOf && node.oneOf.filter(child => valid(child, value)).length !== 1) return false;
    if (node.allOf && !node.allOf.every(child => valid(child, value))) return false;
    if (node.if !== undefined) {
      const branch = valid(node.if, value) ? node.then : node.else;
      if (branch !== undefined && !valid(branch, value)) return false;
    }
    if (typeof value === "number") {
      if (node.minimum !== undefined && !(value >= node.minimum)) return false;
      if (node.maximum !== undefined && !(value <= node.maximum)) return false;
      if (node.exclusiveMinimum !== undefined && !(value > node.exclusiveMinimum)) return false;
      if (node.exclusiveMaximum !== undefined && !(value < node.exclusiveMaximum)) return false;
    }
    if (typeof value === "string") {
      // JSON Schema counts Unicode code points, including astral characters.
      const length = [...value].length;
      if (node.minLength !== undefined && length < node.minLength) return false;
      if (node.maxLength !== undefined && length > node.maxLength) return false;
      if (node.pattern !== undefined && !patterns.get(node)!.test(value)) return false;
      if (node.format !== undefined && !options.formats![node.format](value)) return false;
    }
    if (Array.isArray(value)) {
      if (node.minItems !== undefined && value.length < node.minItems) return false;
      if (node.maxItems !== undefined && value.length > node.maxItems) return false;
      if (node.items !== undefined && !value.every(item => valid(node.items!, item))) return false;
    }
    if (object(value)) {
      if (node.required?.some(key => !own(value, key) || value[key] === undefined)) return false;
      for (const [key, child] of Object.entries(node.properties ?? {})) if (own(value, key) && value[key] !== undefined && !valid(child, value[key])) return false;
      for (const key of Object.keys(value)) {
        if (own(node.properties ?? {}, key)) continue;
        if (node.additionalProperties !== undefined && !valid(node.additionalProperties, value[key])) return false;
      }
    }
    return true;
  }
  return (value: unknown): value is T => valid(entry, value);
}
