"""Regression checks for CI collection partitioning and worker manifests."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from ci_backend_shard import fingerprint, partition, verify_manifests


def test_partition_is_deterministic_and_file_affine():
    ids = [
        "tests/test_a.py::test_x",
        "tests/test_a.py::test_y",
        "tests/test_b.py::test_x",
        "tests/test_c.py::test_x",
    ]
    shards = partition(ids, 2)
    assert shards == partition(list(reversed(ids)), 2)
    assert sorted(node for shard in shards for node in shard) == sorted(ids)
    assert any(set(ids[:2]).issubset(shard) for shard in shards)
    with pytest.raises(ValueError):
        partition(ids + ids, 2)
    with pytest.raises(ValueError):
        partition(ids, 4)


def test_verify_rejects_invalid_union_and_missing_workers(tmp_path):
    ids = ["tests/test_a.py::test_x", "tests/test_b.py::test_x"]
    for i, selected in enumerate(partition(ids, 2)):
        for w in range(2):
            (tmp_path / f"shard-{i}-gw{w}.json").write_text(
                json.dumps(
                    {
                        "index": i,
                        "count": 2,
                        "worker": f"gw{w}",
                        "fullCount": len(ids),
                        "fullDigest": fingerprint(ids),
                        "selected": selected,
                    }
                ),
                encoding="utf-8",
            )
    assert verify_manifests(tmp_path, 2, 2) == (2, [1, 1])
    path = tmp_path / "shard-0-gw1.json"
    original = path.read_text(encoding="utf-8")
    path.unlink()
    with pytest.raises(ValueError):
        verify_manifests(tmp_path, 2, 2)
    path.write_text(original, encoding="utf-8")
    for w in range(2):
        path = tmp_path / f"shard-0-gw{w}.json"
        row = json.loads(path.read_text(encoding="utf-8"))
        row["selected"] = partition(ids, 2)[1]
        path.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(ValueError):
        verify_manifests(tmp_path, 2, 2)


def test_real_xdist_workers_collect_disjoint_shards(tmp_path):
    suite = tmp_path / "tests"
    suite.mkdir()
    for i in range(4):
        (suite / f"test_{i}.py").write_text(
            "import pytest\n@pytest.mark.parametrize('x', [0, 1, 2])\n"
            "def test_case(x):\n    assert x >= 0\n",
            encoding="utf-8",
        )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    manifests = tmp_path / "manifests"
    for index in range(2):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "ci_backend_shard",
                "-n",
                "2",
                "--dist=loadfile",
                "--max-worker-restart=0",
                "--ci-shard-index",
                str(index),
                "--ci-shard-count",
                "2",
                "--ci-shard-manifest-dir",
                str(manifests),
                str(suite),
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert verify_manifests(manifests, 2, 2) == (12, [6, 6])
