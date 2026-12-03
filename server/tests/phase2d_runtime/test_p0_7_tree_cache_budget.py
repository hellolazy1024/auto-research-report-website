"""Strict budgets, owner isolation, leased eviction, reuse and lifecycle fences."""

import asyncio
import importlib
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from research_workbench.retrieval.tree_builder import KBTree, build_report_tree
from research_workbench.retrieval.tree_cache import (
    MAX_CACHE_BYTES,
    KBTreeCache,
    TreeCacheCapacityError,
    estimate_tree_entry_bytes,
)

# Share the existing real-store harnesses when this nested suite runs alone.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
runtime_tests = importlib.import_module("test_agent_runtime_and_sse")

env = runtime_tests.env
OWNER = runtime_tests.OWNER


def tree(text="needle", identity="r"):
    return build_report_tree({"sections": [{"title": "Section", "body": text}]}, report_id=identity)


def test_estimate_counts_all_fields_metadata_unicode_and_fts():
    small = tree()
    leaf = small.at_level(3)[0]
    changed = replace(
        leaf,
        title="汉字" * 1000,
        routing_summary="routing" * 1000,
        body="text" * 1000,
        metadata={"nested": {"content": "meta" * 1000}},
    )
    large = KBTree(
        small.root_id, tuple(changed if n.node_id == leaf.node_id else n for n in small.nodes)
    )
    assert estimate_tree_entry_bytes(large) > estimate_tree_entry_bytes(small)
    assert estimate_tree_entry_bytes(small) > estimate_tree_entry_bytes(
        small, include_fts_estimate=False
    )
    assert estimate_tree_entry_bytes(large) == estimate_tree_entry_bytes(large)


@pytest.mark.parametrize("size", [0, 1023, MAX_CACHE_BYTES + 1, True, 1.2])
def test_budget_is_hard_at_construction(size):
    with pytest.raises(ValueError):
        KBTreeCache(max_bytes=size)


def test_owner_isolation_generation_and_reuse():
    cache = KBTreeCache()
    calls = []

    def build():
        calls.append(1)
        return tree()

    try:
        with cache.acquire("a", 1, "same", build) as first:
            index = first.index
        with cache.acquire("a", 1, "same", build) as second:
            assert second.index is index
        with cache.acquire("b", 1, "same", build) as other:
            assert other.index is not index
        with cache.acquire("a", 2, "same", build) as newer:
            assert newer.index is not index
        assert len(calls) == 3 and cache.stats()["hits"] == 1
        cache.invalidate_owner("a")
        assert cache.stats()["entry_count"] == 1
        with pytest.raises(sqlite3.ProgrammingError):
            index.search("needle")
    finally:
        cache.close()
    assert cache.stats()["current_bytes"] == 0


def test_byte_lru_eviction_and_transient_oversized_cleanup():
    value = tree()
    budget = estimate_tree_entry_bytes(value)
    cache = KBTreeCache(max_bytes=budget, max_entries=100)
    try:
        with cache.acquire("a", 1, "1", lambda: value) as first:
            index = first.index
        with cache.acquire("b", 1, "1", lambda: value):
            assert cache.stats()["current_bytes"] <= budget
        assert cache.stats()["evictions"] == 1
        with pytest.raises(sqlite3.ProgrammingError):
            index.search("needle")
    finally:
        cache.close()
    tiny = KBTreeCache(max_bytes=1024)
    with pytest.raises(TreeCacheCapacityError), tiny.acquire("a", 1, "1", lambda: value):
        pytest.fail("a 1 KiB cache cannot allocate a SQLite index")
    assert tiny.stats()["live_bytes"] == 0
    assert tiny.stats()["oversized_bypasses"] == 1
    tiny.close()


def test_pinned_entry_remains_charged_and_usable_on_invalidation():
    value = tree()
    cache = KBTreeCache(max_bytes=estimate_tree_entry_bytes(value), max_entries=1)
    with cache.acquire("a", 1, "1", lambda: value) as leased:
        cache.invalidate_owner("a")
        before = cache.stats()["current_bytes"]
        assert before > 0
        with pytest.raises(TreeCacheCapacityError), cache.acquire("b", 1, "1", lambda: value):
            pytest.fail("a full pinned cache must reject an uncharged allocation")
        assert cache.stats()["current_bytes"] == before
        assert leased.index.search("needle")
        cache.close()
        assert leased.index.search("needle")
    assert cache.stats()["current_bytes"] == 0


def test_cached_fts_queries_are_safe_across_threads():
    cache = KBTreeCache()
    try:
        with cache.acquire("a", 1, "1", tree) as entry:
            with ThreadPoolExecutor(max_workers=8) as executor:
                result = list(executor.map(lambda _: entry.index.search("needle"), range(50)))
            assert all(result) and all(rows == result[0] for rows in result)
    finally:
        cache.close()


def test_runtime_cross_query_reuse_and_cutoff_without_generation_bump(env):
    async def scenario():
        runtime_tests.add_report(env, cutoff=env.clock() + 5)
        service = runtime_tests.service(env)
        context, _ = runtime_tests.context_for(env, service)
        one = await service.skills.kb_decision_search(context, "evidence")
        assert one.data["hits"]
        first = service.tree_cache.stats()
        two = await service.skills.kb_decision_search(context, "evidence")
        assert two.data["hits"] and service.tree_cache.stats()["hits"] == first["hits"] + 1
        env.clock.now += 5
        # Start a new turn so previous evidence is not part of its lineage fence.
        fresh, _ = runtime_tests.context_for(env, service, session=context.session_id)
        expired = await service.skills.kb_decision_search(fresh, "evidence")
        assert expired.data["hits"] == []
        await service.aclose()
        assert service.tree_cache.stats()["entry_count"] == 0

    asyncio.run(scenario())


def test_node_mutation_same_generation_and_same_clock_invalidates_cache(env):
    async def scenario():
        identity = runtime_tests.add_report(env)
        service = runtime_tests.service(env)
        context, _ = runtime_tests.context_for(env, service)
        await service.skills.kb_decision_search(context, "evidence")
        before = service.tree_cache.stats()["misses"]
        env.kb.upsert_kb_node(
            OWNER,
            identity + ":leaf",
            identity,
            source_version=1,
            level=3,
            body="replacement evidence",
            study_id=env.studies[OWNER],
        )
        result = await service.skills.kb_decision_search(context, "replacement")
        assert any("replacement" in hit["text"] for hit in result.data["hits"])
        assert service.tree_cache.stats()["misses"] == before + 1
        await service.aclose()

    asyncio.run(scenario())


def test_invalidation_does_not_deadlock_a_builder_waiting_on_owner_storage():
    from threading import Event

    entered, release = Event(), Event()
    cache = KBTreeCache()

    def build():
        entered.set()
        assert release.wait(5)
        return tree()

    def query():
        with cache.acquire("a", 1, "one", build) as entry:
            return bool(entry.index.search("needle"))

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = executor.submit(query)
            assert entered.wait(5)
            invalidation = executor.submit(cache.invalidate_owner, "a")
            try:
                invalidation.result(timeout=1)
            finally:
                release.set()
            assert pending.result(timeout=5)
        assert cache.stats()["entry_count"] == 0
    finally:
        cache.close()


@pytest.mark.parametrize("context_manager", [False, True])
@pytest.mark.parametrize("iteration_error", [False, True])
def test_cold_session_reader_releases_budget_after_session_detail(
    env, monkeypatch, context_manager, iteration_error
):
    from research_workbench.agent_runtime import engine

    service = runtime_tests.service(env)
    session_id = env.kb.create_session(OWNER)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET archived_at=? WHERE session_id=?",
            (env.clock(), session_id),
        )
    released = []

    class Records:
        def __iter__(self):
            if iteration_error:
                raise RuntimeError("cold iteration failed")
            return iter(())

    class ClosableRecords(Records):
        def close(self):
            released.append(True)

    class ContextRecords(Records):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            released.append(True)

    records = ContextRecords() if context_manager else ClosableRecords()
    monkeypatch.setattr(engine, "load_cold_session", lambda *_a, **_k: records)
    try:
        if iteration_error:
            with pytest.raises(RuntimeError, match="cold iteration failed"):
                service.session_detail(OWNER, session_id)
        else:
            assert service.session_detail(OWNER, session_id)["messages"] == []
        assert released == [True]
    finally:
        asyncio.run(service.aclose())
