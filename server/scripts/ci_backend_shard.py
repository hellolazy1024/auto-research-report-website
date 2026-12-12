"""File-affine pytest sharding and exact collection verification for Website CI."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import pytest

# Extra weight for modules with consistently slow calls in the December 10–11
# Website runs. Counts alone underestimate these I/O-heavy modules.
SLOW_MODULE_WEIGHT = {
    "test_phase2b_fault_matrix_e2e.py": 350,
    "test_notes_hardening_regressions.py": 180,
    "test_p0_4_upgrade_rollback.py": 180,
    "test_phase2c_backend_glue.py": 100,
    "test_agent_turn_recovery.py": 100,
}


def fingerprint(ids):
    return hashlib.sha256(json.dumps(sorted(ids), ensure_ascii=False).encode()).hexdigest()


def partition(ids, count):
    """Balance whole test modules, never split module-scoped fixtures."""
    if count < 1 or len(ids) != len(set(ids)):
        raise ValueError("Invalid shard count or duplicate pytest node IDs")
    groups = defaultdict(list)
    for node in ids:
        groups[node.split("::", 1)[0]].append(node)
    if len(groups) < count:
        raise ValueError("Not enough test modules for nonempty shards")
    weights = {
        path: len(nodes) + SLOW_MODULE_WEIGHT.get(Path(path).name, 0)
        for path, nodes in groups.items()
    }
    shards = [[] for _ in range(count)]
    loads = [0] * count
    for path in sorted(groups, key=lambda key: (-weights[key], key)):
        index = min(range(count), key=lambda i: (loads[i], i))
        shards[index].extend(groups[path])
        loads[index] += weights[path]
    return [sorted(shard) for shard in shards]


def pytest_addoption(parser):
    group = parser.getgroup("website-ci-shard")
    group.addoption("--ci-shard-index", type=int)
    group.addoption("--ci-shard-count", type=int)
    group.addoption("--ci-shard-manifest-dir", type=Path)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    index = config.getoption("ci_shard_index")
    count = config.getoption("ci_shard_count")
    directory = config.getoption("ci_shard_manifest_dir")
    if index is None and count is None and directory is None:
        return
    if index is None or count is None or directory is None or not 0 <= index < count:
        raise pytest.UsageError("All shard options must be valid and supplied together")
    ids = [item.nodeid for item in items]
    selected = partition(ids, count)[index]
    keep = set(selected)
    deselected = [item for item in items if item.nodeid not in keep]
    items[:] = [item for item in items if item.nodeid in keep]
    config.hook.pytest_deselected(items=deselected)
    worker = getattr(config, "workerinput", {}).get("workerid", "main")
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {
        "index": index,
        "count": count,
        "worker": worker,
        "fullCount": len(ids),
        "fullDigest": fingerprint(ids),
        "selected": selected,
    }
    (directory / f"shard-{index}-{worker}.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )


def verify_manifests(directory, count, workers):
    """Fail closed on a missing worker, divergent collection, overlap or omission."""
    manifests = {}
    for path in sorted(directory.rglob("shard-*.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        key = (manifest["index"], manifest["worker"])
        if key in manifests or manifest["count"] != count:
            raise ValueError(f"Unexpected or duplicate manifest: {path}")
        manifests[key] = manifest
    expected = {(i, f"gw{w}") for i in range(count) for w in range(workers)}
    if set(manifests) != expected:
        raise ValueError(f"Missing or unexpected worker manifests: {set(manifests) ^ expected}")
    full = {(m["fullCount"], m["fullDigest"]) for m in manifests.values()}
    if len(full) != 1:
        raise ValueError("Full pytest collection differs across shards or workers")
    full_count, full_digest = full.pop()
    selected = []
    for index in range(count):
        first = manifests[index, "gw0"]["selected"]
        if not first or any(
            manifests[index, f"gw{w}"]["selected"] != first for w in range(workers)
        ):
            raise ValueError(f"Empty shard or worker disagreement: {index}")
        selected.append(first)
    union = [node for shard in selected for node in shard]
    if len(union) != full_count or len(set(union)) != full_count:
        raise ValueError("Shard union has missing or duplicate tests")
    if fingerprint(union) != full_digest or partition(union, count) != selected:
        raise ValueError("Shard union or file-affine partition differs from full collection")
    return full_count, [len(shard) for shard in selected]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--workers", type=int, required=True)
    args = parser.parse_args()
    total, sizes = verify_manifests(args.directory, args.count, args.workers)
    print(f"Verified exact backend collection: {total} tests across shards {sizes}")
