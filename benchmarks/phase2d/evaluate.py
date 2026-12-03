"""Owner-isolated labeled evaluation, with offline Jev protocol simulation by default.

Offline scores are lexical simulation, NOT measurements of the hosted Jev model's
quality or latency. Token estimates are derived from actual serialized payloads;
only --live-jev uses provider token usage. Neither mode reads private user data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx
from research_workbench.retrieval.systemone_client import AsyncSystemOneDecisionClient
from research_workbench.retrieval.tree_builder import build_search_text, estimate_tokens
from research_workbench.retrieval.tree_cache import KBTreeCache

from benchmarks.phase2d.dataset import (
    DEFAULT_SEED,
    build_dataset,
    generate_eval_questions,
    json_report,
)
from benchmarks.phase2d.run import latency_summary


class LexicalSystemOneTransport:
    """Stateless scorer: sees only actual wire payloads, never labels or owners.

    Rare alphanumeric experiment terms get extra weight. Routing summaries and
    leaf bodies use exactly the same scoring function. Choice is a normalized
    exponential of those scores, so the full production codec validates it.
    """

    def __init__(self):
        self.requests = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.question_types = Counter()
        self.max_batch_candidates = 0

    def __call__(self, request):
        payload = json.loads(request.content)
        assert payload["model"] == "jev-1.14"
        state = json.loads(payload["state"])
        query_terms = set(build_search_text(state["query"]).lower().split())
        weights = {
            term: 12.0 if re.search(r"[a-z]+\d+", term) else 1.0 for term in query_terms
        }
        total = sum(weights.values()) or 1
        scores = {}
        for candidate in state["candidates"]:
            terms = set(
                build_search_text(candidate["title"] + " " + candidate["text"])
                .lower()
                .split()
            )
            scores[candidate["id"]] = (
                0.05 + 0.94 * sum(weights[t] for t in query_terms & terms) / total
            )
        answers = {}
        for qid, question in payload["questions"].items():
            kind = question["type"]
            self.question_types[kind] += 1
            if kind == "noul":
                answers[qid] = {"type": kind, "noul": scores[qid]}
            elif kind == "choice":
                values = {
                    key: math.exp(12 * scores[key]) for key in question["criteria"]
                }
                denominator = sum(values.values())
                probabilities = {
                    key: value / denominator for key, value in values.items()
                }
                best = max(probabilities, key=probabilities.get)
                answers[qid] = dict(
                    type=kind,
                    choice=best,
                    confidence=probabilities[best],
                    probabilities=probabilities,
                )
            else:
                raise AssertionError(f"unsupported question type {kind}")
        inp = estimate_tokens(request.content.decode())
        out = estimate_tokens(json.dumps(answers, ensure_ascii=False, sort_keys=True))
        self.requests += 1
        self.input_tokens += inp
        self.output_tokens += out
        self.max_batch_candidates = max(
            self.max_batch_candidates, len(state["candidates"])
        )
        response = dict(
            model="jev-1.14",
            answers=answers,
            usage=dict(
                input_tokens=inp,
                output_tokens=out,
                opencode={"list_cost": inp * 42 / 1_000_000_000},
            ),
        )
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(response).encode()),
            headers={"x-request-id": f"offline-{self.requests:08d}"},
        )


def count_cross_owner_leaks(hits, owner, node_owners, source_owners):
    """Count each invalid hit once, checking metadata AND authoritative identities.

    Unknown IDs and missing owner metadata fail closed, as do mismatched source
    identities. Forging an owner metadata field cannot conceal a foreign node ID.
    """
    return sum(
        hit.node.metadata.get("owner_user_id") != owner
        or getattr(hit.node, "owner_user_id", owner) != owner
        or node_owners.get(hit.node_id) != owner
        or source_owners.get(hit.source_key) != owner
        for hit in hits
    )


def quality_gates(metrics, target_questions):
    return dict(
        zero_cross_owner_leakage=metrics["cross_owner_leaks"] == 0,
        questions_evaluated=metrics["questions_evaluated"] == target_questions,
        hit_at_1=metrics["hit_at_1"] >= 0.70,
        recall_at_5=metrics["recall_at_5"] >= 0.85,
        recall_at_10=metrics["recall_at_10"] >= 0.90,
        zero_errors=metrics["errors"] == 0,
        backend_exercised=metrics["backend_exercised"],
    )


async def evaluate_backend(data, questions, backend, *, live_jev=False):
    transport = None
    client = None
    cache = KBTreeCache()
    latencies, rows, errors = [], [], []
    totals = Counter()
    try:
        if backend == "jev-1.14":
            if live_jev:
                key = os.environ.get("WORKBENCH_SYSTEMONE_API_KEY") or os.environ.get(
                    "OPENCODE_GO_API_KEY"
                )
                if not key:
                    raise ValueError(
                        "--live-jev requires an explicitly supplied SystemOne API key"
                    )
                client = AsyncSystemOneDecisionClient(key, model="jev-1.14")
            else:
                transport = LexicalSystemOneTransport()
                client = AsyncSystemOneDecisionClient(
                    "synthetic-offline-key",
                    model="jev-1.14",
                    transport=httpx.MockTransport(transport),
                )
        for question in questions:
            start = time.perf_counter()
            try:
                result = await data.retrieve(cache, question, client)
            except Exception as exc:
                errors.append(type(exc).__name__)
                continue
            finally:
                latencies.append((time.perf_counter() - start) * 1000)
            hits = result.hits
            expected = set(question.expected_node_ids)
            ids = [hit.node_id for hit in hits]
            hit1 = int(bool(ids) and ids[0] in expected)
            recall5 = len(expected & set(ids[:5])) / len(expected)
            recall10 = len(expected & set(ids[:10])) / len(expected)
            leaks = count_cross_owner_leaks(
                hits, question.owner_user_id, data.node_owners, data.source_owners
            )
            totals.update(
                dict(
                    hit1=hit1,
                    recall5=recall5,
                    recall10=recall10,
                    leaks=leaks,
                    input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                    cost_nusd=result.cost_nusd,
                    requests=sum(t.requests for t in result.trace),
                    decision_queries=int(result.mode == "decision_rag"),
                )
            )
            rows.append(
                dict(
                    question_id=question.question_id,
                    owner_user_id=question.owner_user_id,
                    query=question.query,
                    category=question.category,
                    expected_node_ids=question.expected_node_ids,
                    expected_source_ids=question.expected_source_ids,
                    returned_node_ids=ids,
                    hit_at_1=hit1,
                    recall_at_5=recall5,
                    recall_at_10=recall10,
                    cross_owner_leaks=leaks,
                    latency_ms=latencies[-1],
                    mode=result.mode,
                    degrade_reason=result.degrade_reason,
                )
            )
        n = len(questions)
        metrics = dict(
            questions_evaluated=len(rows),
            hit_at_1=totals["hit1"] / n,
            recall_at_5=totals["recall5"] / n,
            recall_at_10=totals["recall10"] / n,
            latency_ms=latency_summary(latencies),
            estimated_cost_nusd_total=totals["cost_nusd"],
            estimated_cost_nusd_per_query=totals["cost_nusd"] / n,
            estimated_cost_usd_total=totals["cost_nusd"] / 1_000_000_000,
            input_tokens_total=totals["input_tokens"],
            output_tokens_total=totals["output_tokens"],
            requests_total=totals["requests"],
            cross_owner_leaks=totals["leaks"],
            errors=len(errors),
            error_types=dict(Counter(errors)),
            backend_exercised=backend == "fts5" or totals["decision_queries"] == n,
            mode="local_fts5"
            if backend == "fts5"
            else "live_jev"
            if live_jev
            else "offline_protocol_simulation",
            token_usage_basis="provider_reported"
            if live_jev and backend != "fts5"
            else "payload_token_heuristic"
            if transport
            else "no_provider_requests",
            tree_cache=cache.stats(),
            results=rows,
        )
        metrics["gates"] = quality_gates(metrics, n)
        if transport:
            metrics["transport"] = dict(
                requests=transport.requests,
                input_tokens=transport.input_tokens,
                output_tokens=transport.output_tokens,
                question_types=dict(transport.question_types),
                max_batch_candidates=transport.max_batch_candidates,
            )
            metrics["gates"]["wire_accounting_matches"] = (
                totals["requests"] == transport.requests > 0
                and totals["input_tokens"] == transport.input_tokens
                and totals["output_tokens"] == transport.output_tokens
                and totals["cost_nusd"] == 42 * transport.input_tokens
                and transport.question_types["choice"] > 0
                and transport.question_types["noul"] > 0
            )
        return metrics
    finally:
        cache.close()
        if client:
            await client.aclose()


async def evaluate(
    *,
    questions=200,
    owners=4,
    leaf_count=2000,
    backends=("fts5", "jev-1.14"),
    live_jev=False,
    seed=DEFAULT_SEED,
):
    backends = tuple(backends)
    if (
        not backends
        or len(set(backends)) != len(backends)
        or set(backends) - {"fts5", "jev-1.14"}
    ):
        raise ValueError("backends must be unique members of fts5,jev-1.14")
    if live_jev and not (
        os.environ.get("WORKBENCH_SYSTEMONE_API_KEY")
        or os.environ.get("OPENCODE_GO_API_KEY")
    ):
        raise ValueError("--live-jev requires an explicitly supplied SystemOne API key")
    with tempfile.TemporaryDirectory(prefix="p2d-eval-") as work_dir:
        data = build_dataset(work_dir, leaf_count=leaf_count, owners=owners, seed=seed)
        try:
            labels = generate_eval_questions(data, questions)
            metrics = {
                backend: await evaluate_backend(
                    data, labels, backend, live_jev=live_jev
                )
                for backend in backends
            }
            comparison = None
            if set(backends) == {"fts5", "jev-1.14"}:
                fts, jev = metrics["fts5"], metrics["jev-1.14"]
                comparison = dict(
                    hit_at_1_delta=jev["hit_at_1"] - fts["hit_at_1"],
                    recall_at_5_delta=jev["recall_at_5"] - fts["recall_at_5"],
                    recall_at_10_delta=jev["recall_at_10"] - fts["recall_at_10"],
                    latency_mean_ratio=jev["latency_ms"]["mean"]
                    / fts["latency_ms"]["mean"],
                    jev_cost_nusd_per_query=jev["estimated_cost_nusd_per_query"],
                )
            return dict(
                schema_version=1,
                benchmark="phase2d-owner-evaluation",
                seed=seed,
                target_questions=questions,
                dataset=dict(
                    owners=owners,
                    leaf_count=data.verified_leaf_count,
                    build_seconds=data.build_seconds,
                ),
                backends=metrics,
                comparison=comparison,
                limitations="Synthetic single-leaf labels; offline Jev is lexical protocol simulation, not hosted-model quality/latency or billable token usage.",
                gates={
                    backend: all(value["gates"].values())
                    for backend, value in metrics.items()
                },
                passed=all(all(value["gates"].values()) for value in metrics.values()),
            )
        finally:
            data.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", type=int, default=200)
    parser.add_argument("--owners", type=int, default=4)
    parser.add_argument("--leaf-count", type=int, default=2000)
    parser.add_argument("--backends", default="fts5,jev-1.14")
    parser.add_argument("--live-jev", action="store_true")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output", type=Path)
    args = vars(parser.parse_args(argv))
    output = args.pop("output")
    args["backends"] = args["backends"].split(",")
    report = asyncio.run(evaluate(**args))
    json_report(report, output)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
