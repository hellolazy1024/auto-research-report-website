export function selectRecord(catalog, params) {
  const capture = params.get("capture");
  const ready = catalog.captures.filter(row => row.state === "ready");
  if (capture) {
    const record = ready.find(row => row.id === capture);
    if (!record) throw new Error("该批次未收录。");
    return record;
  }
  const kind = params.get("kind") || "offline";
  const workload = params.get("workload") || "all";
  const dataset = params.get("dataset") || "";
  const featured = new Set(catalog.display_catalog.deliverables.map(row => row.id));
  const classes = new Set(catalog.display_catalog.classes.map(row => row.id));
  if (!["offline", "production", "unclassified"].includes(kind) ||
      !["all", "featured"].includes(workload) && !classes.has(workload)) {
    throw new Error("未知的来源或负载类别。");
  }
  const matches = ready.filter(row => {
    const labels = row.source_labels;
    if ((labels.source_kind || "unclassified") !== kind || dataset && labels.dataset_id !== dataset) return false;
    if (workload === "featured") return featured.has(labels.dataset_id);
    if (classes.has(workload)) return labels.workload_ids?.includes(workload) &&
      (kind !== "offline" || dataset || labels.covered_dataset_ids?.length);
    return true;
  });
  return matches.sort((a, b) => Number(b.name.endsWith("--native.cbpz.json.gz")) -
    Number(a.name.endsWith("--native.cbpz.json.gz")) || (b.result_updated_at || "").localeCompare(a.result_updated_at || "") ||
    b.name.localeCompare(a.name) || b.id.localeCompare(a.id))[0];
}
