import { sanitizeHttpUrl, type ReportSourceCatalogEntry, type StructuredReportDocument } from "./workbench-report-model";

interface ReportMaterial {
  key: string;
  records: ReportSourceCatalogEntry[];
}

export function reportMaterialKey(url: string | null | undefined, pointer: string, githubPullRequestId?: string): string {
  const safeUrl = sanitizeHttpUrl(url);
  if (!safeUrl) {
    const declared = githubPullRequestId?.match(/^github:([\w.-]+\/[\w.-]+#[1-9]\d*)$/u);
    return declared ? `github-pr:${declared[1].toLowerCase()}` : `record:${pointer}`;
  }
  const parsed = new URL(safeUrl);
  // Top-level GitHub PR tabs refer to the same material. Deep links to individual commits and files can be separate evidence.
  const pull = parsed.hostname === "github.com" && !parsed.port
    && /^\/([\w.-]+\/[\w.-]+)\/pull\/([1-9]\d*)(?:\/(?:files|commits|checks))?\/?$/i.exec(parsed.pathname);
  return pull ? `github-pr:${pull[1].toLowerCase()}#${pull[2]}` : `url:${safeUrl}`;
}

export function reportSourceMaterials(
  report: StructuredReportDocument,
  sourceIds: readonly string[],
  materialUrls: readonly (string | null)[] = [],
) {
  const materials = new Map<string, ReportMaterial>();
  const unresolvedIds: string[] = [];
  const ids = new Set(sourceIds);
  for (const id of ids) {
    if (!Object.hasOwn(report.knownSources, id)) {
      unresolvedIds.push(id);
      continue;
    }
    const record = report.knownSources[id];
    const key = reportMaterialKey(record.url, record.pointer, record.githubPullRequestId);
    const material = materials.get(key);
    if (material) material.records.push(record);
    else materials.set(key, { key, records: [record] });
  }
  const materialKeys = new Set(materials.keys());
  for (const url of materialUrls) {
    if (url) materialKeys.add(reportMaterialKey(url, ""));
  }
  return { materials: [...materials.values()], materialCount: materialKeys.size, unresolvedIds, identifierCount: ids.size };
}
