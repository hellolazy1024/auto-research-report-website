import { renderObservatory } from "./observatory.js";
import { selectRecord } from "./selection.js";

const dataRoot = import.meta.env.BASE_URL + "workload-data/";
async function read(name, compressed = false) {
  const response = await fetch(dataRoot + name);
  if (!response.ok) throw new Error("无法读取分析数据 " + name);
  if (!compressed) return response.json();
  // Static hosts can serve .gz as a file or decode it through Content-Encoding.
  const blob = await response.blob();
  const magic = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
  if (magic[0] !== 0x1f || magic[1] !== 0x8b) return JSON.parse(await blob.text());
  return new Response(blob.stream().pipeThrough(new DecompressionStream("gzip"))).json();
}

async function openReport() {
  const params = new URLSearchParams(location.search);
  const [catalog, baseline] = await Promise.all([read("catalog.json"), read("baseline.json.gz", true)]);
  const record = selectRecord(catalog, params);
  const graph = record ? Object.assign(baseline, await read(record.id + ".json.gz", true)) : baseline;
  graph.website = {
    ...graph.website, display_catalog: catalog.display_catalog, capture_metadata: record || {},
    capture_id: record?.id, capture_revision: record?.revision ?? null, source_labels: record?.source_labels || {},
    view_selection: params.has("kind") ? {
      kind: params.get("kind"), workload: params.get("workload") || "all", dataset: params.get("dataset") || ""
    } : null
  };
  renderObservatory(graph, catalog);
  document.querySelector("#load-status").remove();
}

openReport().catch(error => {
  const status = document.querySelector("#load-status");
  status.setAttribute("role", "alert");
  status.textContent = "负载分析未能打开。" + error.message;
  const link = document.createElement("a");
  link.href = "./index.html"; link.textContent = " 返回负载分析首页";
  status.append(link);
});
