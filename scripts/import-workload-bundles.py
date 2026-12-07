"""Refresh the checked-in Workbench data from the source repository's verified result bundles.

Usage: python scripts/import-workload-bundles.py PATH_TO_LLM_WORKLOAD_MOD_EVIDENCE
The website builds and runs from its own source and data; this is only a data import.
"""
import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

DEST = Path(__file__).resolve().parents[1] / "public" / "workload-data"


REVIEWED_BUNDLES = (
    "examples/frontierscience-observation/bundles/frontierscience-tp2-160-run-018.cbpz.json.gz",
    "examples/hle-verified-observation/bundles/hle-verified-full25-0000-a3951ab5--native.cbpz.json.gz",
    "examples/swe-bench-pro-observation/bundles/swe-pro-v1-200-c8-20261103-run01.cbpz.json.gz",
    "examples/terminal-bench-2-1-observation/bundles/terminal-bench-15-accepted.cbpz.json.gz",
)


def write_gzip(name, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    (DEST / name).write_bytes(gzip.compress(raw, compresslevel=5, mtime=0))


def fields(record, names):
    return {name: record[name] for name in names.split() if name in record}


def public_capture(graph):
    """Keep the original charts and their measurements, without exporting runtime archives."""
    result = fields(graph, "nodes relations summary main_graph paper_panels distribution_analysis")
    batch = graph["batch_analysis"]
    public_batch = fields(batch, "schema definition_id default_view_id preferred_view_id policy limitations")
    public_batch["views"] = []
    for view in batch["views"]:
        row = fields(view, "id label mode sample_count record_count subgraph")
        row["metrics"] = {
            metric: fields(value, "unit value reducer status minimum min_effect observed total evidence_count reference_blocks")
            for metric, value in view["metrics"].items()
        }
        public_batch["views"].append(row)
    public_batch["contrasts"] = []
    result["batch_analysis"] = public_batch
    within = graph["within_class_analysis"]
    units = []
    for unit in within["units"]:
        entry = fields(unit, "unit_id metrics observed_counts reference_population configuration_stratum")
        entry["pairs"] = []
        for pair in unit["pairs"]:
            summary = fields(pair, "id left right left_role right_role left_observed right_observed n rho "
                             "status warnings candidate within_class structural_coupling base_relations "
                             "independent_units population joint_density density_coverage total_rows "
                             "displayed_points display_policy statistics_use_all_pairs causal_effect_estimated "
                             "seed_comparisons")
            summary["points"] = [fields(point, "x y targets") for point in pair.get("points", [])]
            summary["block_associations"] = [fields(block, "n rho") for block in pair.get("block_associations", [])]
            entry["pairs"].append(summary)
        units.append(entry)
    result["within_class_analysis"] = dict(fields(within, "schema policy scope_note"), units=units)
    result["capture_ingestion"] = fields(graph.get("capture_ingestion", {}), "request_count source_file_count mapped_metrics")
    result["bundle_display"] = {"notice": "公开分析包含批次指标、分布与关联统计。"}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    source = parser.parse_args().source.resolve()
    revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    sys.path.insert(0, str(source / "workload-preparation/src"))
    from llm_serving_workloads.metric_main_graph import metric_main_graph
    from llm_serving_workloads.metric_main_view import render_metric_graph
    from llm_serving_workloads.metric_display_layout import display_layer, display_phase, LIFECYCLE_BRIDGE_METRICS
    from llm_serving_workloads.observation_bundle import read_bundle
    from llm_serving_workloads.observation_website import _display_graph
    from llm_serving_workloads.observation_capture_repository import CaptureRepository
    from llm_serving_workloads.observation_sources import display_catalog
    from llm_serving_workloads.observation_delivery_status import delivery_status

    baseline = metric_main_graph()
    # The original renderer enriches the baseline with its evidence dictionary and layout.
    empty = dict(baseline, batch_analysis={"views": [{"id": "unloaded", "mode": "dataset",
        "label": "当前选择暂无分析结果", "sample_count": 0, "metrics": {},
        "subgraph": {"seeds": [], "nodes": [], "relations": []}}], "contrasts": [], "policy": {}, "limitations": []})
    html = render_metric_graph(empty)
    shared = json.loads(html.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])
    DEST.mkdir(parents=True, exist_ok=True)
    write_gzip("baseline.json.gz", shared)
    catalog = []
    paths = [source / name for name in REVIEWED_BUNDLES]
    if not paths:
        raise ValueError("No original result bundles found")
    for path in paths:
        graph, labels, digest = read_bundle(path, include_prompt=False)
        relative = path.relative_to(source).as_posix()
        key = hashlib.sha256(relative.encode()).hexdigest()[:20]
        info = CaptureRepository._presentation(graph, path)
        # A checkout's mtime is not the measurement time.
        info.pop("result_updated_at", None)
        row = dict(info, id=key, name=path.name, state="ready", revision=digest,
                   source_labels=fields(labels, "source_kind workload_ids dataset_id dataset_name"), raw_files_local=False,
                   format="precomputed-analysis-bundle")
        graph, saved = _display_graph(graph, baseline)
        nodes = [dict(n, display_stage=display_phase(n), display_layer=display_layer(n),
                      display_lifecycle_bridge=n["id"] in LIFECYCLE_BRIDGE_METRICS) for n in graph["nodes"]]
        graph["nodes"] = nodes
        graph = public_capture(graph)
        write_gzip(key + ".json.gz", {k: v for k, v in graph.items() if k not in shared or shared[k] != v})
        catalog.append(row)
        print(labels.get("dataset_id"), path.name, flush=True)
    manifest = {"sourceRevision": revision, "captures": catalog, "display_catalog": display_catalog(),
                "discovery_complete": True, "dataset_statuses": delivery_status(catalog, source, True)}
    (DEST / "catalog.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
