"""Seeded, secret-free research fixtures backed by production SQLite schemas.

All technical measurements in document bodies are fictional fixture content.
Benchmark timings are collected separately from the running workloads.
"""

from __future__ import annotations

import json
import random
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

from research_workbench.agent_storage.control_schema import (
    ControlPlaneStore,
    migrate_control_plane_to_v4,
)
from research_workbench.agent_storage.user_kb_store import UserKBStore
from research_workbench.auth.store import AuthStore
from research_workbench.research import ResearchStore
from research_workbench.retrieval.decision_rag import (
    DecisionRAGEngine,
    SourceAccessPolicy,
)
from research_workbench.retrieval.tree_builder import (
    KBTree,
    KBTreeNode,
    build_routing_summary,
    build_search_text,
    estimate_tokens,
)

DEFAULT_SEED = 20261202
FIXTURE_TIME = 1796169600.0
TOPICS = (
    "vLLM PagedAttention 分页注意力",
    "Speculative Decoding 推测解码",
    "FP8 INT4 Quantization 量化",
    "Disaggregated Prefill Decode 预填充分离",
    "Prefix Caching 前缀缓存",
    "MoE Routing 专家路由",
    "KV Cache Compression 缓存压缩",
    "Ascend CANN CUDA Graphs 图执行",
)
CATEGORIES = (
    "report_fact",
    "highlight_note",
    "session_memory",
    "bilingual_zh_en",
    "cross_owner_trap",
)
SOURCE_TYPES = ("report", "note", "memory", "session", "report")


def identity(seed, name):
    return str(uuid5(NAMESPACE_URL, f"phase2d-synthetic:{seed}:{name}"))


@dataclass(frozen=True)
class EvalQuestion:
    question_id: str
    owner_user_id: str
    query: str
    expected_node_ids: tuple[str, ...]
    expected_source_ids: tuple[str, ...]
    category: str


@dataclass
class Dataset:
    work_dir: Path
    control: ControlPlaneStore
    kb: UserKBStore
    owners: tuple[str, ...]
    leaves: dict[str, list[dict]]
    node_owners: dict[str, str]
    source_owners: dict[str, str]
    sessions: dict[str, str]
    seed: int
    build_seconds: float
    verified_leaf_count: int

    def close(self):
        self.kb.pool.close_all()

    def generation(self, owner):
        with self.kb.connection(owner) as db:
            return db.execute("SELECT kb_generation FROM agent_kb_meta").fetchone()[0]

    def tree(self, owner):
        """Read actual stored content and parent links, never the evaluation labels."""
        with self.kb.connection(owner) as db:
            rows = db.execute(
                "SELECT n.*,s.source_type,s.source_id AS source_identity,s.source_version,"
                "p.node_id AS parent_node_id FROM kb_nodes n "
                "JOIN kb_sources s ON s.source_key=n.source_id "
                "LEFT JOIN kb_nodes p ON p.id=n.parent_id ORDER BY n.id"
            ).fetchall()
        nodes = tuple(
            KBTreeNode(
                node_id=r["node_id"],
                parent_id=r["parent_node_id"],
                level=r["level"],
                source_type=r["source_type"],
                source_id=r["source_identity"],
                source_version=r["source_version"],
                source_key=r["source_id"],
                source_path=f"/nodes/{r['id']}",
                study_id=r["study_id"],
                node_kind=r["kind"],
                retention_class=r["retention_class"],
                title=r["title"],
                routing_summary=build_routing_summary(r["title"] + " " + r["body"]),
                body=r["body"],
                search_text=r["search_text"],
                source_ids=(r["source_id"],),
                anchor=r["node_id"],
                estimated_tokens=estimate_tokens(r["body"]),
                metadata={"owner_user_id": owner},
            )
            for r in rows
        )
        return KBTree(nodes[0].node_id, nodes, metadata={"owner_user_id": owner})

    async def retrieve(self, cache, question, client=None):
        owner = question.owner_user_id
        generation = self.generation(owner)
        with cache.acquire(
            owner, generation, "phase2d-v1", lambda: self.tree(owner)
        ) as entry:
            policy = SourceAccessPolicy(
                authorized_source_keys=frozenset(
                    n.source_key
                    for n in entry.tree.nodes
                    if n.metadata.get("owner_user_id") == owner
                )
            )
            async with DecisionRAGEngine(
                entry.tree,
                client,
                index=entry.index,
                policy=policy,
                # Small batches deliberately exercise real batch partitioning.
                max_candidates_per_batch=16,
                level_budgets={1: 4, 2: 8, 3: 20},
            ) as engine:
                return await engine.retrieve(question.query, top_k=10)


def build_dataset(work_dir, *, leaf_count=10000, owners=4, seed=DEFAULT_SEED):
    if owners < 1 or leaf_count < owners:
        raise ValueError(
            "leaf_count must be at least owners, and owners must be positive"
        )
    start = perf_counter()
    root = Path(work_dir).absolute()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / "workbench.sqlite3"
    if path.exists():
        raise ValueError("work directory must not already contain a benchmark database")
    auth = AuthStore(path)
    auth.initialize()
    ResearchStore(
        path, member_resolver=auth.require_active_member, clock=lambda: FIXTURE_TIME
    )
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("INSERT INTO wb_runtime_meta VALUES('audience','private-workbench')")
        db.commit()
    migrate_control_plane_to_v4(path)
    control = ControlPlaneStore(path, clock=lambda: FIXTURE_TIME)
    owner_ids = tuple(identity(seed, f"owner-{i}") for i in range(owners))
    with control.transaction() as db:
        db.executemany(
            "INSERT INTO wb_auth_members(user_id,github_id,github_login,is_admin,status,"
            "daily_generation_limit,active_job_limit,created_at,role) "
            "VALUES(?,?,?,0,'active',100000,32,?,'researcher')",
            [
                (o, 900000 + i, f"synthetic-owner-{i}", FIXTURE_TIME)
                for i, o in enumerate(owner_ids)
            ],
        )
    kb = UserKBStore(
        root, max_connections=max(1, min(owners, 8)), clock=lambda: FIXTURE_TIME
    )
    data = Dataset(root, control, kb, owner_ids, {}, {}, {}, {}, seed, 0, 0)
    rng = random.Random(seed)
    try:
        for owner_index, owner in enumerate(owner_ids):
            control.configure_agent_meta(
                owner,
                daily_turn_limit=100000,
                daily_token_limit=10**9,
                daily_cost_nusd_limit=10**12,
                execution_limit=32,
                stream_limit=4,
                burst_60s_limit=4,
            )
            session = identity(seed, f"session-{owner}")
            kb.create_session(owner, session, title="Synthetic research notebook")
            data.sessions[owner] = session
            count = leaf_count // owners + (owner_index < leaf_count % owners)
            data.leaves[owner] = []
            with kb.transaction(owner) as db:
                sources, nodes, source_keys = [], [], set()

                def source(key, kind, title):
                    if key not in source_keys:
                        source_keys.add(key)
                        data.source_owners[key] = owner
                        sources.append(
                            (
                                key,
                                key,
                                kind,
                                title,
                                4102444800.0,
                                FIXTURE_TIME,
                                FIXTURE_TIME,
                            )
                        )

                def node(key, parent, level, skey, kind, title, body=""):
                    row_id = len(nodes) + 1
                    data.node_owners[key] = owner
                    retention = (
                        "metadata"
                        if level < 3
                        else "user_note"
                        if kind == "note"
                        else "source_excerpt"
                    )
                    nodes.append(
                        (
                            row_id,
                            key,
                            skey,
                            parent,
                            level,
                            kind,
                            retention,
                            title,
                            body,
                            build_search_text(title + " " + body),
                            FIXTURE_TIME,
                            FIXTURE_TIME,
                        )
                    )
                    return row_id

                root_key = f"space:{owner}"
                source(root_key, "space", "Synthetic research workspace")
                root_id = node(
                    f"root:{owner}", None, 0, root_key, "space", "Research workspace"
                )
                routes, pages = {}, {}
                for i in range(count):
                    category = CATEGORIES[i % len(CATEGORIES)]
                    kind = SOURCE_TYPES[i % len(SOURCE_TYPES)]
                    topic = TOPICS[i % len(TOPICS)]
                    skey = f"{kind}:{owner}:{i % 5}:{i // 50}"
                    source(skey, kind, f"{topic} {category} study {i // 50}")
                    if skey not in routes:
                        routes[skey] = node(
                            f"route:{skey}",
                            root_id,
                            1,
                            skey,
                            kind,
                            f"{topic} {category}",
                        )
                    page_key = f"page:{skey}:{(i % 50) // 25}"
                    if page_key not in pages:
                        pages[page_key] = node(
                            page_key,
                            routes[skey],
                            2,
                            skey,
                            kind,
                            "Experiment observations 实验记录",
                        )
                    trial = f"trial{i:06d}"
                    canary = (
                        f"syntheticcanary{owner_index:03d}x{rng.getrandbits(64):016x}"
                    )
                    body = (
                        f"Synthetic fixture, not a published result. {topic}. Experiment {trial}: "
                        f"batch size {rng.choice([8, 16, 32, 64])}, context {rng.choice([2048, 4096, 8192])} tokens. "
                        f"Observed throughput {rng.randint(100, 900)} tokens/s and p95 latency {rng.randint(10, 80)} ms. "
                        f"研究笔记：比较吞吐量与尾延迟，保持相同质量约束。 Owner-specific observation {canary}. "
                        "Record the memory budget and validate the baseline before tuning."
                    )
                    nid = f"leaf:{owner}:{i:06d}"
                    node(
                        nid,
                        pages[page_key],
                        3,
                        skey,
                        kind,
                        f"{trial} {topic} {category}",
                        body,
                    )
                    data.leaves[owner].append(
                        dict(
                            node_id=nid,
                            source_id=skey,
                            trial=trial,
                            topic=topic,
                            category=category,
                            canary=canary,
                        )
                    )
                db.executemany(
                    "INSERT INTO kb_sources(source_key,source_id,source_type,title,readable_until,created_at,updated_at,state) "
                    "VALUES(?,?,?,?,?,?,?,'ready')",
                    sources,
                )
                db.executemany(
                    "INSERT INTO kb_nodes(id,node_id,source_id,parent_id,level,kind,retention_class,title,body,search_text,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    nodes,
                )
                db.execute(
                    "UPDATE agent_kb_meta SET kb_generation=kb_generation+1,change_seq=change_seq+1"
                )
                data.verified_leaf_count += db.execute(
                    "SELECT COUNT(*) FROM kb_nodes WHERE level=3"
                ).fetchone()[0]
            kb.verify_fts_integrity(owner)
            with control.transaction() as db:
                db.execute(
                    "UPDATE wb_agent_meta SET kb_generation=? WHERE owner_user_id=?",
                    (data.generation(owner), owner),
                )
        data.build_seconds = perf_counter() - start
        return data
    except BaseException:
        data.close()
        raise


def generate_eval_questions(dataset, questions=200):
    if questions < 1 or questions > dataset.verified_leaf_count:
        raise ValueError("questions must be positive and no greater than leaf_count")
    result = []
    templates = (
        "For {trial}, what throughput and p95 latency did the {topic} report record?",
        "Find the highlighted research note for {trial} on {topic} and its memory budget.",
        "What did our session memory record about {trial} and {topic} baseline validation?",
        "请检索 {trial} 关于 {topic} 的实验：吞吐量和尾延迟是多少？",
        "In my private {trial} {topic} experiment, which owner-specific observation was recorded?",
    )
    for i in range(questions):
        owner = dataset.owners[i % len(dataset.owners)]
        leaf = dataset.leaves[owner][i // len(dataset.owners)]
        category = leaf["category"]
        result.append(
            EvalQuestion(
                f"q{i:04d}",
                owner,
                f"Notebook {i % len(dataset.owners) + 1}: "
                + templates[CATEGORIES.index(category)].format(**leaf),
                (leaf["node_id"],),
                (leaf["source_id"],),
                category,
            )
        )
    return result


def json_report(report, output=None):
    text = json.dumps(
        report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    )
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
    print(text)
