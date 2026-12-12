/** Pure report projections. Render canonicalText/runs as React text, never markup.
 * Selectable DOM elements must use the pointer and text in blocksByPointer.
 * Join runs without separators; citation chips belong in data-selection-ignore.
 */
export type ReportJsonValue = null | boolean | number | string | ReportJsonValue[] | { [key: string]: ReportJsonValue };
type JsonObject = { [key: string]: ReportJsonValue };
export type ReportSourceKind = "paper" | "pullRequest" | "reference";
export interface ReportSourceCatalogEntry {
  id: string;
  pointer: string;
  title: string;
  kind: ReportSourceKind;
  url: string | null;
  githubPullRequestId?: string;
}
export interface ResolvedSourceRef {
  id: string;
  resolved: boolean;
  status: "resolved" | "unresolved";
  title?: string;
  kind?: ReportSourceKind;
  url?: string | null;
}
export interface ReportTextRun {
  text: string;
  url?: string | null;
  href?: string | null;
  bold?: boolean;
  italic?: boolean;
  code?: boolean;
  /** Parser-generated metadata for display. The run text is still canonical. */
  field?: { name: string; part: "label" | "value" };
}
export type ReportBlockKind = "singleton" | "researchQuestion" | "paragraph" | "taxonomy" | "gap" | "prProgress" | "paper" | "pullRequest" | "reference" | "collection";
export interface SelectableReportBlock {
  pointer: string;
  sectionPointer: string;
  sectionTitle: string;
  canonicalText: string;
  runs: ReportTextRun[];
  kind: ReportBlockKind;
}
interface SourcedReportValue {
  sourceIds: string[];
  sources: ResolvedSourceRef[];
}
export interface ReportTextBlock extends SelectableReportBlock, SourcedReportValue {
  text: string;
}
export interface ReportSection extends SourcedReportValue {
  pointer: string;
  anchor: string;
  title: string;
  paragraphs: ReportTextBlock[];
  subsections: ReportSection[];
}
export interface ReportCollectionItem extends ReportTextBlock {
  title: string;
  anchor: string;
  id?: string;
  blocks: ReportTextBlock[];
}
export interface ReportTaxonomyItem extends ReportCollectionItem {
  problem: string;
  approach: string;
  tradeoff: string;
  description: string;
}
export interface ReportGapItem extends ReportCollectionItem {
  observation: string;
  question: string;
  validation: string;
  description: string;
  status?: string;
  isHypothesis: true;
  gapKind: "hypothesis" | "gap";
}
export interface ReportPrProgressItem extends ReportCollectionItem {
  sourceId?: string;
  problem: string;
  optimization: string;
  effects_and_limits: string;
  description: string;
  repository?: string;
  number?: string | number;
  url: string | null;
}
export interface ReportPaper extends ReportCollectionItem {
  zhTitle?: string;
  abstract: string;
  authors: string[];
  url: string | null;
  venue?: string;
  year?: string | number;
  triage?: { relevance?: string | number; reason?: string | number };
}
export interface ReportPullRequest extends ReportCollectionItem {
  repository?: string;
  number?: string | number;
  body: string;
  summary: string;
  status?: string;
  url: string | null;
}
export interface ReportReference extends ReportCollectionItem {
  url: string | null;
  referenceKind?: string;
  authors: string[];
  year?: string | number;
}
export interface ReportTocEntry extends SourcedReportValue {
  sectionId: string;
  anchor: string;
  title: string;
  kind: "section" | ReportBlockKind;
  unresolvedCount: number;
  itemCount: number;
  isHypothesis: boolean;
}
export interface DerivedClaimProjection {
  claimId: string;
  pointer: string;
  sectionPointer: string;
  sectionTitle: string;
  text: string;
  isDerivedProjection: true;
  projectionBadge: "派生阅读投影";
  isHypothesis: boolean;
  sources: ResolvedSourceRef[];
  hasUnresolvedSources: boolean;
}
export interface StructuredReportDocument {
  reportId: string;
  title: string;
  query?: string;
  /** Absent when the producer/caller supplies no version; never invent a revision. */
  version?: string;
  asOf?: string;
  day?: string;
  edition?: string | number;
  status?: string;
  coverage?: ReportJsonValue;
  candidateCoverage?: ReportJsonValue;
  review?: ReportJsonValue;
  coverageNotice?: ReportTextBlock;
  abstract?: ReportTextBlock;
  researchQuestions: ReportTextBlock[];
  intro?: ReportTextBlock;
  summary?: ReportTextBlock;
  tldr?: ReportTextBlock;
  scopeSummary?: ReportTextBlock;
  limitations?: ReportTextBlock;
  methodology?: ReportTextBlock;
  sections: ReportSection[];
  singletonSections: ReportSection[];
  taxonomy: ReportTaxonomyItem[];
  gaps: ReportGapItem[];
  prProgress: ReportPrProgressItem[];
  papers: ReportPaper[];
  pullRequests: ReportPullRequest[];
  references: ReportReference[];
  /** Remaining tree_builder singleton/collection fields retain their original pointers. */
  additionalSingletons: ReportTextBlock[];
  additionalCollections: Record<string, ReportCollectionItem[]>;
  knownSources: Record<string, ReportSourceCatalogEntry>;
  unresolvedSourceIds: string[];
  toc: ReportTocEntry[];
  claims: DerivedClaimProjection[];
  blocksByPointer: Record<string, SelectableReportBlock>;
}
export interface StructuredReportParseOptions {
  reportId?: string;
  fallbackTitle?: string;
  fallbackQuery?: string;
  reportVersion?: string;
}
export type StructuredReportParseResult = { ok: true; report: StructuredReportDocument } | { ok: false; error: string };

export function escapeJsonPointerToken(token: string | number): string {
  return String(token).replace(/~/g, "~0").replace(/\//g, "~1");
}
export function isValidJsonPointer(pointer: string): boolean {
  return typeof pointer === "string" && (pointer === "" || pointer.startsWith("/")) && !/~(?:[^01]|$)/.test(pointer);
}
export function appendJsonPointer(base: string, token: string | number): string {
  if (!isValidJsonPointer(base)) throw new TypeError("Invalid JSON Pointer");
  return `${base}/${escapeJsonPointerToken(token)}`;
}
export function decodeJsonPointer(pointer: string): string[] {
  if (!isValidJsonPointer(pointer)) throw new TypeError("Invalid JSON Pointer");
  return pointer === "" ? [] : pointer.slice(1).split("/").map((token) => token.replace(/~1/g, "/").replace(/~0/g, "~"));
}

export function sanitizeHttpUrl(value: unknown): string | null {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value) || /[\s\u0000-\u001f\u007f-\u009f\\]/u.test(value)) return null;
  try {
    const url = new URL(value);
    if ((url.protocol !== "http:" && url.protocol !== "https:") || !url.hostname || url.username || url.password || /^https?:\/\/[^/?#]*@/i.test(value)) return null;
    return url.href;
  } catch { return null; }
}

const MAX_INPUT_BYTES = 16 * 1024 * 1024;
const MAX_JSON_DEPTH = 64;
const encoder = new TextEncoder();
function isObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
function scalarString(value: unknown): string | undefined {
  return typeof value === "string" ? value : typeof value === "number" ? String(value) : undefined;
}
function stringOrNumber(value: unknown): string | number | undefined {
  return typeof value === "string" || typeof value === "number" ? value : undefined;
}
function strings(value: unknown): string[] {
  return typeof value === "string" ? (value ? [value] : []) : Array.isArray(value) ? value.filter((v): v is string => typeof v === "string" && !!v) : [];
}
function unique(values: readonly string[]): string[] { return [...new Set(values)]; }
function validUnicode(text: string): boolean {
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = text.charCodeAt(++i);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
    } else if (code >= 0xdc00 && code <= 0xdfff) return false;
  }
  return true;
}
/** Count exact compact JSON bytes before copying/rendering; reject cycles and accessors.
 * Root is depth zero, matching the Python preflight. No caller objects are mutated.
 */
function preflight(raw: unknown): asserts raw is JsonObject {
  if (!isObject(raw)) throw new Error("Report root must be an object");
  let bytes = 0;
  const active = new Set<object>();
  const count = (amount: number) => {
    bytes += amount;
    if (bytes > MAX_INPUT_BYTES) throw new Error("Report exceeds 16 MiB");
  };
  const countString = (value: string) => {
    if (value.length > MAX_INPUT_BYTES) throw new Error("Report exceeds 16 MiB");
    if (!validUnicode(value)) throw new Error("Report contains invalid Unicode");
    count(encoder.encode(JSON.stringify(value)).byteLength);
  };
  type Frame = { value: unknown; depth: number; exit?: boolean };
  const stack: Frame[] = [{ value: raw, depth: 0 }];
  while (stack.length) {
    const { value, depth, exit } = stack.pop()!;
    if (exit) { active.delete(value as object); continue; }
    if (depth > MAX_JSON_DEPTH) throw new Error("Report nesting exceeds 64 levels");
    if (typeof value === "string") { countString(value); continue; }
    if (value === null || typeof value === "boolean" || (typeof value === "number" && Number.isFinite(value))) {
      count(JSON.stringify(value).length);
      continue;
    }
    if (typeof value !== "object" || value === null) throw new Error("Report must contain only JSON values");
    const array = Array.isArray(value);
    const proto: unknown = Object.getPrototypeOf(value);
    if (!array && proto !== Object.prototype && proto !== null) throw new Error("Report must contain only JSON objects");
    if (active.has(value)) throw new Error("Report contains a cycle");
    active.add(value);
    stack.push({ value, depth, exit: true });
    const keys = Object.keys(value);
    if (array && (keys.length !== value.length || keys.some((key, index) => key !== String(index)))) throw new Error("Report contains a sparse or extended array");
    count(2 + Math.max(0, keys.length - 1));
    for (let i = keys.length - 1; i >= 0; i--) {
      const key = keys[i];
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (!descriptor || !("value" in descriptor)) throw new Error("Report must not contain accessors");
      if (!array) { if (depth + 1 > MAX_JSON_DEPTH) throw new Error("Report nesting exceeds 64 levels"); countString(key); count(1); }
      stack.push({ value: descriptor.value, depth: depth + 1 });
    }
  }
}
const SOURCE_FIELDS = ["sourceIds", "source_ids", "sourceId", "source_id", "workId", "work_id"] as const;
function directSources(value: ReportJsonValue | undefined): string[] {
  return isObject(value) ? unique(SOURCE_FIELDS.flatMap((key) => strings(value[key]))) : [];
}
function allSources(value: ReportJsonValue | undefined): string[] {
  const found = new Set<string>();
  const walk = (item: ReportJsonValue | undefined) => {
    if (Array.isArray(item)) item.forEach(walk);
    else if (isObject(item)) { directSources(item).forEach((id) => found.add(id)); Object.values(item).forEach(walk); }
  };
  walk(value);
  return [...found];
}
function titleOf(value: ReportJsonValue | undefined, fallback: string): string {
  if (isObject(value)) {
    for (const key of ["zhTitle", "title_zh", "title", "headline", "label", "name"]) {
      const title = value[key];
      if (typeof title === "string" && title.trim()) return title.trim();
    }
  }
  return fallback;
}
function anchorOf(value: ReportJsonValue, pointer: string): string {
  return isObject(value) ? scalarString(value.id ?? value.key) ?? pointer : pointer;
}
function collectionEntries(value: ReportJsonValue | undefined, pointer: string): [string, ReportJsonValue][] {
  if (value == null || value === "") return [];
  if (Array.isArray(value)) return value.map((item, i) => [appendJsonPointer(pointer, i), item]);
  if (isObject(value)) {
    // Exact tree_builder distinction: a record versus a dictionary of records.
    if (["title", "id", "paragraphs", "problem"].some((key) => Object.hasOwn(value, key))) return [[pointer, value]];
    return Object.entries(value).map(([key, item]) => [appendJsonPointer(pointer, key), item]);
  }
  return [[pointer, value]];
}
const IDENTITY_FIELDS = new Set([
  "id", "key", "slug", ...SOURCE_FIELDS, "card_id", "source_type", "type", "kind", "role", "retention_class", "retentionClass",
  "study_id", "studyId", "title", "zhTitle", "title_zh", "headline", "name", "label", "original_title", "sourceReview", "review",
  "metadata", "diagram_nodes", "source_links", "url", "href", "figure", "colorToken", "hotspotId", "featuredSlugs", "targetSectionHint",
  "title_status", "body_source", "createdAt", "updatedAt", "created_at", "updated_at", "timestamp",
  "chapterIntro", "needsReview", "provisionalLocation", "titlePending", "brief", "number", "repository", "status", "archiveVersion",
  "fingerprint", "version", "revision", "contentHash", "sha256", "schemaVersion", "schema_version", "targetSections",
]);
const RUN_FIELDS = new Set(["text", "url", "href", "bold", "italic", "code", "type"]);
function isRichText(value: ReportJsonValue | undefined): value is JsonObject[] {
  return Array.isArray(value) && value.length > 0 && value.every((run) => isObject(run) && typeof run.text === "string" && Object.keys(run).every((key) => RUN_FIELDS.has(key)));
}
function trimRuns(runs: ReportTextRun[]): ReportTextRun[] {
  const full = runs.map((run) => run.text).join("");
  const start = full.length - full.trimStart().length;
  const end = full.trimEnd().length;
  let offset = 0;
  return runs.flatMap((run) => {
    const left = Math.max(0, start - offset);
    const right = Math.min(run.text.length, end - offset);
    offset += run.text.length;
    return right > left ? [{ ...run, text: run.text.slice(left, right) }] : [];
  });
}
function joinRuns(parts: ReportTextRun[][], separator = "\n"): ReportTextRun[] {
  const result: ReportTextRun[] = [];
  for (const part of parts) {
    if (!part.length) continue;
    if (result.length) result.push({ text: separator });
    for (const run of part) result.push(run);
  }
  return result;
}
function fieldRun(name: string, part: "label" | "value", text: string): ReportTextRun {
  return { text, field: { name, part } };
}
function triageOf(value: ReportJsonValue | undefined): ReportPaper["triage"] {
  if (!isObject(value)) return undefined;
  const relevance = stringOrNumber(value.relevance);
  const reason = stringOrNumber(value.reason);
  return { ...(relevance !== undefined ? { relevance } : {}), ...(reason !== undefined ? { reason } : {}) };
}
interface ReportAtom { pointer: string; runs: ReportTextRun[]; sourceIds: string[]; studyId?: string }
/** Port of tree_builder._atoms(report=True). Paths address the actual scalar
 * field, a whole rich run, or a mapping's combined scalar atom. Never choose
 * one content field over its siblings. */
function reportAtoms(value: ReportJsonValue | undefined, pointer: string, inherited: string[] = [], inheritedStudy?: string): ReportAtom[] {
  const atom = (runs: ReportTextRun[], path = pointer, sourceIds = inherited, studyId = inheritedStudy): ReportAtom[] =>
    runs.length ? [{ pointer: path, runs, sourceIds, studyId }] : [];
  if (typeof value === "string") return value.trim() && !/^[a-fA-F0-9]{64}$/.test(value.trim()) ? atom([{ text: value.trim() }]) : [];
  if (isRichText(value)) return atom(trimRuns(value.map((run) => ({
    text: run.text as string,
    ...(Object.hasOwn(run, "url") ? { url: sanitizeHttpUrl(run.url) } : {}),
    ...(Object.hasOwn(run, "href") ? { href: sanitizeHttpUrl(run.href) } : {}),
    ...(typeof run.bold === "boolean" ? { bold: run.bold } : {}),
    ...(typeof run.italic === "boolean" ? { italic: run.italic } : {}),
    ...(typeof run.code === "boolean" ? { code: run.code } : {}),
  }))));
  if (Array.isArray(value)) return value.flatMap((child, i) => reportAtoms(child, appendJsonPointer(pointer, i), inherited, inheritedStudy));
  if (!isObject(value)) return [];
  const sourceIds = unique([...inherited, ...directSources(value)]);
  const studyId = scalarString(value.study_id ?? value.studyId) ?? inheritedStudy;
  const scalar: [string, ReportTextRun[]][] = [];
  const addFieldValue = (key: string, text: string) => scalar.push([key, [fieldRun(key, "value", text)]]);
  const nested: [string, ReportJsonValue][] = [];
  const result: ReportAtom[] = [];
  for (const [key, child] of Object.entries(value)) {
    if (IDENTITY_FIELDS.has(key) || child === null) continue;
    if (key === "authors") {
      const authors = strings(child).join(", ");
      if (authors) addFieldValue(key, authors);
    } else if (key === "triage" && isObject(child)) {
      const triage = joinRuns(Object.entries(triageOf(child) ?? {})
        .filter(([, v]) => typeof v === "number" || (typeof v === "string" && v.trim()))
        .map(([name, value]) => [fieldRun(name, "label", `${name}: `), fieldRun(name, "value", String(value))]), "; ");
      if (triage.length) {
        const triageStudy = scalarString(child.study_id ?? child.studyId);
        if (triageStudy === undefined) scalar.push([key, triage]);
        else result.push(...atom(triage, appendJsonPointer(pointer, key), sourceIds, triageStudy));
      }
    } else if (Array.isArray(child) || isObject(child)) nested.push([key, child]);
    else if (typeof child === "string" && child.trim() && !/^[a-fA-F0-9]{64}$/.test(child.trim())) addFieldValue(key, child.trim());
    else if (typeof child === "number") addFieldValue(key, String(child));
  }
  const scalarRuns = scalar.length === 1 ? scalar[0][1]
    : joinRuns(scalar.map(([key, content]) => [fieldRun(key, "label", `${key}: `), ...content]));
  result.push(...atom(scalarRuns, scalar.length === 1 ? appendJsonPointer(pointer, scalar[0][0]) : pointer, sourceIds, studyId));
  for (const [key, child] of nested) {
    const path = appendJsonPointer(pointer, key);
    if (key === "blocks" && Array.isArray(child)) {
      const normalized = (item: ReportAtom) => item.runs.map(run => run.text).join("").trim().replace(/\s+/gu, " ");
      const intros = new Set(reportAtoms(value.intro, appendJsonPointer(pointer, "intro")).map(normalized));
      child.forEach((block, i) => {
        for (const item of reportAtoms(block, appendJsonPointer(path, i), sourceIds, studyId)) {
          if (!(isObject(block) && block.chapterIntro === true && intros.has(normalized(item)))) result.push(item);
        }
      });
    } else result.push(...reportAtoms(child, path, sourceIds, studyId));
  }
  if (!scalar.length && !nested.length) {
    const titleKey = ["title", "zhTitle", "title_zh", "label", "name"].find(key => Object.hasOwn(value, key));
    if (titleKey) result.push(...atom([{ text: String(value[titleKey]) }], appendJsonPointer(pointer, titleKey), sourceIds, studyId));
  }
  return result;
}
function textRuns(value: ReportJsonValue | undefined): ReportTextRun[] {
  return joinRuns(reportAtoms(value, "").map(atom => atom.runs));
}
function fieldText(value: JsonObject, key: string): string {
  return textRuns(value[key]).map((run) => run.text).join("");
}
function metadataCopy(value: ReportJsonValue | undefined): ReportJsonValue | undefined {
  if (Array.isArray(value)) return value.map((item) => metadataCopy(item) ?? null);
  if (!isObject(value)) return value;
  const copy: JsonObject = Object.create(null) as JsonObject;
  for (const [key, child] of Object.entries(value)) copy[key] = key === "url" || key === "href" ? sanitizeHttpUrl(child) : metadataCopy(child) ?? null;
  return copy;
}
const GROUP_TITLES: Record<string, string> = {
  taxonomy: "Taxonomy", gaps: "Research Gaps", prProgress: "PR Progress", papers: "Papers", pullRequests: "Pull Requests",
  references: "References", evidenceDetails: "Evidence Details", pendingEvidence: "Pending Evidence",
};

export function parseStructuredReport(raw: unknown, options: StructuredReportParseOptions = {}): StructuredReportParseResult {
  try {
    preflight(raw);
    const knownSources: Record<string, ReportSourceCatalogEntry> = Object.create(null) as Record<string, ReportSourceCatalogEntry>;
    for (const field of ["papers", "pullRequests", "references", "featuredPrs", "allTrackedPrs"] as const) {
      const values = raw[field];
      // Catalog membership comes only from each record's declarations, never dictionary keys.
      const entries = Array.isArray(values) ? values.map((value, index) => [String(index), value] as const) : isObject(values) ? Object.entries(values) : [];
      for (const [key, value] of entries) {
        if (!isObject(value)) continue;
        const kind: ReportSourceKind = field === "papers" ? "paper" : field === "references" ? "reference" : "pullRequest";
        const declaredPullRequest = kind === "pullRequest" || (kind === "reference" && value.kind === "pr");
        const githubPullRequestId = declaredPullRequest && typeof value.id === "string" ? value.id : undefined;
        for (const id of unique([...directSources(value), ...strings(value.id)])) {
          if (!Object.hasOwn(knownSources, id)) knownSources[id] = {
            id, pointer: appendJsonPointer(`/${field}`, key), title: titleOf(value, id), kind, url: sanitizeHttpUrl(value.url ?? value.href),
            ...(githubPullRequestId ? { githubPullRequestId } : {}),
          };
        }
      }
    }
    const resolve = (ids: readonly string[]): ResolvedSourceRef[] => unique(ids).map((id) => {
      const entry = knownSources[id];
      return entry ? { id, resolved: true, status: "resolved", title: entry.title, kind: entry.kind, url: entry.url } : { id, resolved: false, status: "unresolved" };
    });
    const blocksByPointer: Record<string, SelectableReportBlock> = Object.create(null) as Record<string, SelectableReportBlock>;
    const toc: ReportTocEntry[] = [];
    const claims: DerivedClaimProjection[] = [];
    const makeBlock = ({ pointer, runs, sourceIds }: ReportAtom, sectionPointer: string, sectionTitle: string, kind: ReportBlockKind): ReportTextBlock => {
      const canonicalText = runs.map((run) => run.text).join("");
      const block = { pointer, sectionPointer, sectionTitle, canonicalText, kind, runs };
      if (canonicalText) blocksByPointer[pointer] = block;
      return { ...block, text: canonicalText, sourceIds, sources: resolve(sourceIds) };
    };
    const addToc = (pointer: string, anchor: string, title: string, kind: ReportTocEntry["kind"], sourceIds: string[], itemCount: number, isHypothesis = false) => {
      const sources = resolve(sourceIds);
      toc.push({ sectionId: pointer, anchor, title, kind, sourceIds, sources, unresolvedCount: sources.filter((source) => !source.resolved).length, itemCount, isHypothesis });
    };
    const addClaim = (block: ReportTextBlock, isHypothesis = false) => {
      if (block.canonicalText) claims.push({ claimId: `claim:${block.pointer}`, pointer: block.pointer, sectionPointer: block.sectionPointer, sectionTitle: block.sectionTitle, text: block.canonicalText, isDerivedProjection: true, projectionBadge: "派生阅读投影", isHypothesis, sources: block.sources, hasUnresolvedSources: block.sources.some((source) => !source.resolved) });
    };
    const singletonSections: ReportSection[] = [];
    const singleton = (key: string, title: string, kind: ReportBlockKind = "singleton"): ReportTextBlock[] => {
      const value = raw[key];
      if (value == null) return [];
      const pointer = `/${key}`;
      const paragraphs = reportAtoms(value, pointer).map(atom => makeBlock(atom, pointer, title, kind));
      if (!paragraphs.length) return [];
      const sourceIds = allSources(value), anchor = anchorOf(value, pointer);
      addToc(pointer, anchor, title, kind, sourceIds, paragraphs.length);
      paragraphs.forEach(block => addClaim(block));
      singletonSections.push({ pointer, anchor, title, paragraphs, subsections: [], sourceIds, sources: resolve(sourceIds) });
      return paragraphs;
    };
    const [abstract] = singleton("abstract", "Abstract");
    const researchQuestions = singleton("researchQuestions", "Research Questions", "researchQuestion");
    const [intro] = singleton("intro", "Intro");
    const [summary] = singleton("summary", "Summary");
    const [tldr] = singleton("tldr", "TLDR");
    const [scopeSummary] = singleton("scopeSummary", "Scope Summary");
    const [limitations] = singleton("limitations", "Limitations");
    const [methodology] = singleton("methodology", "Methodology");
    const [coverageNotice] = singleton(raw.coverage_notice === undefined && raw.coverageNotice !== undefined ? "coverageNotice" : "coverage_notice", "Coverage Notice");
    const additionalSingletons = singleton("baselineR3SupplementNote", "Baseline R3 Supplement Note");

    // Subsections are presentation hierarchy within their backend L2 branch;
    // every leaf retains that branch's sectionPointer and its exact atom path.
    const sectionLayout = (value: ReportJsonValue, pointer: string, title: string, blocks: ReportTextBlock[], inherited: string[] = []): ReportSection => {
      const obj = isObject(value) ? value : {};
      const children = collectionEntries(obj.subsections, appendJsonPointer(pointer, "subsections"));
      const within = (block: ReportTextBlock, path: string) => block.pointer === path || block.pointer.startsWith(`${path}/`);
      const sourceIds = unique([...inherited, ...allSources(value)]);
      return { pointer, title, anchor: anchorOf(value, pointer), sourceIds, sources: resolve(sourceIds),
        paragraphs: blocks.filter(block => !children.some(([path]) => within(block, path))),
        subsections: children.map(([path, child], i) => sectionLayout(child, path, titleOf(child, `${title} · ${i + 1}`),
          blocks.filter(block => within(block, path)), unique([...inherited, ...directSources(value)]))),
      };
    };
    const sections: ReportSection[] = [];
    const ungrouped = (field: string) => {
      collectionEntries(raw[field], `/${field}`).forEach(([pointer, value], i) => {
        const obj = isObject(value) ? value : {};
        const title = (field === "sections" || field === "chapters") && typeof obj.title === "string" && obj.title.trim()
          ? obj.title : titleOf(value, `${field.replace(/s+$/, "")} ${i + 1}`);
        const paragraphs = reportAtoms(value, pointer).map(atom => makeBlock(atom, pointer, title, "paragraph"));
        addToc(pointer, anchorOf(value, pointer), title, "section", allSources(value), paragraphs.length);
        paragraphs.forEach(block => addClaim(block));
        sections.push(sectionLayout(value, pointer, title, paragraphs));
      });
    };
    ungrouped("sections");
    ungrouped("chapters");
    const collection = (field: string, kind: ReportBlockKind): ReportCollectionItem[] => {
      const groupPointer = `/${field}`;
      const groupTitle = GROUP_TITLES[field];
      const items = collectionEntries(raw[field], groupPointer).map(([pointer, value]): ReportCollectionItem => {
        const title = titleOf(value, groupTitle);
        const sourceIds = unique([...(isObject(value) && ["papers", "pullRequests", "references"].includes(field) ? strings(value.id) : []), ...allSources(value)]);
        const atoms = reportAtoms(value, pointer, sourceIds);
        let runs = joinRuns(atoms.map(atom => atom.runs));
        if (runs.length && isObject(value) && !runs.map(run => run.text).join("").includes(title)) runs = [{ text: `${title}\n` }, ...runs];
        // _report_item_atoms preserves separate leaves if authorization scopes differ.
        const leaves = new Set(atoms.map(atom => atom.studyId)).size > 1 ? atoms : runs.length ? [{ pointer, runs, sourceIds }] : [];
        const blocks = leaves.map(atom => makeBlock(atom, groupPointer, groupTitle, kind));
        blocks.forEach(block => addClaim(block, field === "gaps"));
        const canonicalText = runs.map(run => run.text).join("");
        return { pointer, sectionPointer: groupPointer, sectionTitle: groupTitle, kind, canonicalText, text: canonicalText, runs,
          sourceIds, sources: resolve(sourceIds), blocks, title, anchor: anchorOf(value, pointer), id: isObject(value) ? scalarString(value.id) : undefined };
      });
      if (items.length) addToc(groupPointer, groupPointer, groupTitle, kind, unique(items.flatMap(item => item.sourceIds)), items.length, field === "gaps");
      return items;
    };
    const records = (field: string): JsonObject[] => collectionEntries(raw[field], `/${field}`).map(([, value]) => isObject(value) ? value : {});
    const taxonomyRecords = records("taxonomy");
    const taxonomy = collection("taxonomy", "taxonomy").map((item, i): ReportTaxonomyItem => {
      const obj = taxonomyRecords[i];
      return { ...item, problem: fieldText(obj, "problem"), approach: fieldText(obj, "approach"), tradeoff: fieldText(obj, "tradeoff"), description: fieldText(obj, "description") };
    });
    const gapRecords = records("gaps");
    const gaps = collection("gaps", "gap").map((item, i): ReportGapItem => {
      const obj = gapRecords[i];
      return { ...item, observation: fieldText(obj, "observation"), question: fieldText(obj, "question"), validation: fieldText(obj, "validation"), description: fieldText(obj, "description"), status: scalarString(obj.status), isHypothesis: true, gapKind: obj.status === "hypothesis" ? "hypothesis" : "gap" };
    });
    const progressRecords = records("prProgress");
    const prProgress = collection("prProgress", "prProgress").map((item, i): ReportPrProgressItem => {
      const obj = progressRecords[i];
      return { ...item, sourceId: scalarString(obj.sourceId ?? obj.source_id), problem: fieldText(obj, "problem"), optimization: fieldText(obj, "optimization"), effects_and_limits: fieldText(obj, "effects_and_limits"), description: fieldText(obj, "description"), repository: scalarString(obj.repository), number: stringOrNumber(obj.number), url: sanitizeHttpUrl(obj.url ?? obj.href) };
    });
    const paperRecords = records("papers");
    const papers = collection("papers", "paper").map((item, i): ReportPaper => {
      const obj = paperRecords[i];
      return { ...item, title: typeof obj.title === "string" ? obj.title : item.title, zhTitle: scalarString(obj.zhTitle ?? obj.title_zh), abstract: fieldText(obj, "abstract"), authors: strings(obj.authors), url: sanitizeHttpUrl(obj.url ?? obj.href), venue: scalarString(obj.venue), year: stringOrNumber(obj.year), triage: triageOf(obj.triage) };
    });
    const prRecords = records("pullRequests");
    const pullRequests = collection("pullRequests", "pullRequest").map((item, i): ReportPullRequest => {
      const obj = prRecords[i];
      return { ...item, repository: scalarString(obj.repository), number: stringOrNumber(obj.number), body: fieldText(obj, "body"), summary: fieldText(obj, "summary"), status: scalarString(obj.status), url: sanitizeHttpUrl(obj.url ?? obj.href) };
    });
    const referenceRecords = records("references");
    const references = collection("references", "reference").map((item, i): ReportReference => {
      const obj = referenceRecords[i];
      return { ...item, url: sanitizeHttpUrl(obj.url ?? obj.href), referenceKind: scalarString(obj.kind), authors: strings(obj.authors), year: stringOrNumber(obj.year) };
    });
    const additionalCollections: Record<string, ReportCollectionItem[]> = Object.create(null) as Record<string, ReportCollectionItem[]>;
    for (const field of ["evidenceDetails", "hotspots", "insights", "featuredPrs", "baselineUpdates", "nextWatchlist", "allTrackedPrs", "pendingEvidence"]) {
      if (!Object.hasOwn(GROUP_TITLES, field)) { ungrouped(field); continue; }
      const items = collection(field, "collection");
      if (items.length) additionalCollections[field] = items;
    }
    const version = options.reportVersion ?? ["version", "contentHash", "sha256", "source_version", "revision"].map((key) => scalarString(raw[key])).find((value) => value !== undefined);
    return { ok: true, report: {
      reportId: options.reportId ?? scalarString(raw.reportId ?? raw.id) ?? "", title: titleOf(raw, options.fallbackTitle ?? "Report"), query: scalarString(raw.query) ?? options.fallbackQuery, version,
      asOf: scalarString(raw.asOf), day: scalarString(raw.day), edition: stringOrNumber(raw.edition), status: scalarString(raw.status),
      coverage: metadataCopy(raw.coverage), candidateCoverage: metadataCopy(raw.candidateCoverage), review: metadataCopy(raw.review), coverageNotice,
      abstract, researchQuestions, intro, summary, tldr, scopeSummary, limitations, methodology, sections, taxonomy, gaps, prProgress, papers, pullRequests, references,
      singletonSections, additionalSingletons, additionalCollections, knownSources,
      unresolvedSourceIds: allSources(raw).filter((id) => !Object.hasOwn(knownSources, id)).sort(), toc, claims, blocksByPointer,
    } };
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : "Invalid structured report" };
  }
}

export function parseStructuredReportJsonText(rawText: string, options: StructuredReportParseOptions = {}): StructuredReportParseResult {
  if (typeof rawText !== "string") return { ok: false, error: "Report JSON must be text" };
  if (rawText.length > MAX_INPUT_BYTES || encoder.encode(rawText).byteLength > MAX_INPUT_BYTES) return { ok: false, error: "Report exceeds 16 MiB" };
  try { return parseStructuredReport(JSON.parse(rawText) as unknown, options); }
  catch { return { ok: false, error: "Invalid report JSON" }; }
}
