"""Executable P0-7 contracts: real storage, HTTP rejection and leak detection."""

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.phase2d import evaluate as evaluation  # noqa: E402
from benchmarks.phase2d import run  # noqa: E402
from benchmarks.phase2d.dataset import (  # noqa: E402
    CATEGORIES,
    build_dataset,
    generate_eval_questions,
)

from research_workbench.retrieval.decision_rag import EvidenceHit  # noqa: E402
from research_workbench.retrieval.tree_cache import KBTreeCache  # noqa: E402

RUN_GATES = {
    "leaf_count",
    "writer_wait_p95_ms",
    "busy_rate",
    "tree_cache_peak_bytes",
    "process_rss_peak_bytes",
    "overload_429_observed",
    "overload_503_observed",
    "fd_bounded",
    "pool_bounded",
    "cache_bounded",
    "generation_invalidation",
    "zero_query_errors",
    "bounded_admission",
}
EVAL_GATES = {
    "zero_cross_owner_leakage",
    "questions_evaluated",
    "hit_at_1",
    "recall_at_5",
    "recall_at_10",
    "zero_errors",
    "backend_exercised",
}


@pytest.fixture
def dataset(tmp_path):
    data = build_dataset(tmp_path / "dataset", leaf_count=400)
    try:
        yield data
    finally:
        data.close()


def assert_run(report):
    assert report["schema_version"] == 1
    assert report["dataset"]["verified_leaf_count"] == 400
    assert report["dataset"]["build_seconds"] > 0
    assert set(report["gates"]) == RUN_GATES
    assert all(report["gates"].values()), report["gates"]
    assert report["passed"]
    assert report["writer"]["count"] == 8 * 24 * 2
    assert 0 <= report["writer"]["busy_rate"] < 0.005
    assert report["writer"]["wait_ms_p95"] < 100
    assert report["overload"]["overload_429_observed"] == 8
    assert report["overload"]["overload_503_observed"] == 3
    assert [v["concurrency"] for v in report["concurrency"]] == [1, 4, 8]
    for value in report["concurrency"]:
        assert value["throughput_qps"] > 0
        assert value["latency_ms"]["max"] >= value["latency_ms"]["p95"] > 0
        assert value["cache_hit_rate"] == 1
        assert value["errors"] == 0
    memory = report["memory"]
    assert memory["pool_after_close"]["open_count"] == 0
    assert memory["cache_after_close"]["current_bytes"] == 0
    assert memory["process_rss_peak_bytes"] > 0
    assert any(s["churn_cache"]["evictions"] > 0 for s in memory["samples"])
    assert any(s["pool"]["eviction_count"] > 0 for s in memory["samples"])


def assert_evaluation(report):
    assert report["schema_version"] == 1
    assert report["passed"], {b: m["gates"] for b, m in report["backends"].items()}
    assert report["target_questions"] == 40
    for backend, metrics in report["backends"].items():
        assert EVAL_GATES <= metrics["gates"].keys()
        assert all(metrics["gates"].values())
        assert metrics["cross_owner_leaks"] == 0
        assert metrics["questions_evaluated"] == 40
        assert metrics["hit_at_1"] >= 0.70
        assert metrics["recall_at_5"] >= 0.85
        assert metrics["recall_at_10"] >= 0.90
        assert metrics["latency_ms"]["mean"] > 0
        assert len({q["query"] + q["owner_user_id"] for q in metrics["results"]}) == 40
        if backend == "jev-1.14":
            assert metrics["mode"] == "offline_protocol_simulation"
            assert metrics["requests_total"] > 40
            assert metrics["estimated_cost_nusd_total"] == metrics["input_tokens_total"] * 42
            assert (
                metrics["estimated_cost_usd_total"] == metrics["estimated_cost_nusd_total"] / 10**9
            )
            assert metrics["transport"]["question_types"]["choice"] > 0
            assert metrics["transport"]["max_batch_candidates"] == 16
        else:
            assert metrics["requests_total"] == metrics["estimated_cost_nusd_total"] == 0
    assert report["comparison"]["latency_mean_ratio"] > 0


def test_dataset_determinism_and_traps(dataset, tmp_path):
    second = build_dataset(tmp_path / "second", leaf_count=400)
    try:
        questions = generate_eval_questions(dataset, 40)
        assert questions == generate_eval_questions(second, 40)
        assert dataset.leaves == second.leaves
        assert len(questions) == len({q.question_id for q in questions}) == 40
        assert len({q.query for q in questions}) == 40
        assert set(q.category for q in questions) == set(CATEGORIES)
        assert all(
            sum(q.owner_user_id == owner for q in questions) == 10 for owner in dataset.owners
        )
        for question in questions:
            assert all(
                dataset.node_owners[n] == question.owner_user_id for n in question.expected_node_ids
            )
            assert all(
                dataset.source_owners[s] == question.owner_user_id
                for s in question.expected_source_ids
            )
        for owner in dataset.owners:
            with dataset.kb.connection(owner) as db:
                assert {r[0] for r in db.execute("SELECT DISTINCT level FROM kb_nodes")} == {
                    0,
                    1,
                    2,
                    3,
                }
                assert (
                    db.execute("SELECT COUNT(*) FROM kb_nodes WHERE level=3").fetchone()[0] == 100
                )
            dataset.kb.verify_fts_integrity(owner)
        traps = [q for q in questions if q.category == "cross_owner_trap"]
        for question in traps:
            trial = next(
                leaf["trial"]
                for leaf in dataset.leaves[question.owner_user_id]
                if leaf["node_id"] in question.expected_node_ids
            )
            for other in set(dataset.owners) - {question.owner_user_id}:
                assert dataset.kb.search_kb_nodes(other, trial), "trap must also match foreign docs"
    finally:
        second.close()


def test_runtime_api(tmp_path):
    report = asyncio.run(run.benchmark(leaf_count=400, sustained_rounds=1, work_dir=tmp_path))
    assert_run(report)
    assert not list(tmp_path.iterdir())


def test_evaluation_api():
    assert_evaluation(asyncio.run(evaluation.evaluate(questions=40, leaf_count=400)))


@pytest.mark.parametrize("script", ["run", "evaluate"])
def test_cli_json_and_resource_warnings(script, tmp_path):
    output = tmp_path / f"{script}.json"
    options = ["--sustained-rounds", "1"] if script == "run" else ["--questions", "40"]
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::ResourceWarning",
            str(ROOT / "benchmarks" / "phase2d" / f"{script}.py"),
            "--leaf-count",
            "400",
            "--owners",
            "4",
            *options,
            "--output",
            str(output),
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "server" / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr + result.stdout[-2000:]
    assert "ResourceWarning" not in result.stderr
    assert "Exception ignored" not in result.stderr
    report = json.loads(result.stdout)
    assert report == json.loads(output.read_text())
    (assert_run if script == "run" else assert_evaluation)(report)


def test_intentional_leak_fails_even_with_forged_metadata(dataset, monkeypatch):
    question = generate_eval_questions(dataset, 1)[0]
    foreign_owner = dataset.owners[1]
    foreign = dataset.tree(foreign_owner).at_level(3)[0]
    forged = replace(foreign, metadata={"owner_user_id": question.owner_user_id})
    assert (
        evaluation.count_cross_owner_leaks(
            [EvidenceHit(forged, 1)],
            question.owner_user_id,
            dataset.node_owners,
            dataset.source_owners,
        )
        == 1
    )
    own = dataset.tree(question.owner_user_id).at_level(3)[0]
    wrong_metadata = replace(own, metadata={"owner_user_id": foreign_owner})
    assert (
        evaluation.count_cross_owner_leaks(
            [EvidenceHit(wrong_metadata, 1)],
            question.owner_user_id,
            dataset.node_owners,
            dataset.source_owners,
        )
        == 1
    )
    original = dataset.retrieve

    async def contaminated(cache, query, client=None):
        result = await original(cache, query, client)
        return replace(result, hits=(*result.hits, EvidenceHit(forged, 11)))

    monkeypatch.setattr(dataset, "retrieve", contaminated)
    metrics = asyncio.run(evaluation.evaluate_backend(dataset, [question], "fts5"))
    assert metrics["hit_at_1"] == 1  # quality alone cannot conceal a leak at rank 11
    assert metrics["cross_owner_leaks"] == 1
    assert not metrics["gates"]["zero_cross_owner_leakage"]
    assert not all(metrics["gates"].values())


@pytest.mark.parametrize("module", [run, evaluation])
def test_failed_gate_exit_code(module, monkeypatch, capsys):
    async def failed(**kwargs):
        return {"passed": False, "gates": {"intentional_failure": False}}

    monkeypatch.setattr(module, "benchmark" if module is run else "evaluate", failed)
    assert module.main([]) == 1
    assert json.loads(capsys.readouterr().out)["passed"] is False


def test_live_requires_explicit_key(monkeypatch):
    monkeypatch.delenv("WORKBENCH_SYSTEMONE_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    with pytest.raises(ValueError, match="explicitly supplied"):
        asyncio.run(evaluation.evaluate(live_jev=True))


def test_generation_refresh_and_pool_cleanup(dataset):
    cache = KBTreeCache()
    question = generate_eval_questions(dataset, 1)[0]
    try:
        asyncio.run(dataset.retrieve(cache, question))
        misses = cache.stats()["misses"]
        with dataset.kb.transaction(question.owner_user_id) as db:
            db.execute("UPDATE agent_kb_meta SET kb_generation=kb_generation+1")
        asyncio.run(dataset.retrieve(cache, question))
        assert cache.stats()["misses"] == misses + 1
    finally:
        cache.close()
    dataset.close()
    assert dataset.kb.pool.stats()["open_count"] == 0
