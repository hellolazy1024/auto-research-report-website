import asyncio
import json

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_memory_extraction import Extractor, run_turn
from test_agent_memory_extraction_security import claim_context

from research_workbench.agent_runtime.answer_llm import AnswerLLMStreamChunk
from research_workbench.agent_runtime.memory_extraction import MemoryExtractionConfig
from research_workbench.agent_runtime.memory_policy import (
    build_verified_claim_units,
    user_assertions,
)

env = runtime_tests.env
OWNER = runtime_tests.OWNER


def test_quoted_passage_cannot_become_user_preference(env):
    query = 'Translate this passage: "I prefer English. I always use bullet lists."'
    candidates = user_assertions(query, refs=(), independent=True)
    assert not candidates
    extractor = Extractor(
        '{"candidates":[{"kind":"preference","assertion_id":"u2","slot":"response.structure"}]}'
    )
    run_turn(env, extractor, query=query)
    with env.kb.connection(OWNER) as db:
        rows = [dict(r) for r in db.execute("SELECT body,state FROM agent_memories")]
    assert not rows, "Quoted external passage was stored as a global user preference"


@pytest.mark.parametrize(
    "prefix",
    [
        "The following statement is false.",
        "These results apply only to GPU X.",
    ],
)
def test_evidence_context_is_not_dropped(env, prefix):
    fact = "Model A achieves 42 tokens/s."
    runtime, state, evidence, source = claim_context(env, text=prefix + " " + fact)
    claims = build_verified_claim_units(runtime, state, fact, evidence, {source + ":leaf"})
    assert not claims, (
        "Qualified or explicitly false sentence accepted as unqualified supported claim"
    )


def test_timeout_before_send_releases_optional_reservation(env):
    from research_workbench.site_budget import SiteBudget, SiteBudgetConfig

    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("30", 1000000), clock=env.clock
    )

    class BeforeSendDelay(Extractor):
        async def stream(self, messages, *, before_send, **kwargs):
            await asyncio.sleep(10)
            before_send()
            yield AnswerLLMStreamChunk(done=True)

    async def budgeted_answer(*, context, **kwargs):
        service, state = context.runtime.service, context.state
        state.call_index += 1
        call = service.ledger.prepare_call(
            state.turn_id, state.call_index, site_tokens=100, site_cost_nusd=1000
        )
        service.ledger.mark_call_sent_unknown(call["call_id"])
        service.ledger.complete_call(
            call["call_id"], input_tokens=20, output_tokens=10, cost_nusd=100
        )
        state.main_answer_reconciled = True
        return {"text": "回答已完成。"}

    runtime, turn, data = run_turn(
        env,
        BeforeSendDelay(),
        config=MemoryExtractionConfig(timeout_seconds=2),
        generator=budgeted_answer,
    )
    with env.control.connection() as db:
        row = dict(
            db.execute(
                "SELECT * FROM wb_agent_calls WHERE call_id=?", (turn["turnId"] + ":2",)
            ).fetchone()
        )
    assert row["state"] == "not_started", (
        "Provably unsent optional call stays reserved after deadline"
    )
    assert runtime.ledger.turn(turn["turnId"])["state"] == "settled"
    assert wallet.summary()["reserved"]["cost_nusd"] == 0
    assert data[-1]["payload"]["settlementState"] == "settled"


def test_cross_project_full_source_gate(env):
    from uuid import uuid4

    from test_agent_memory_extraction import main_answer

    from research_workbench.agent_runtime.engine import SkillContext
    from research_workbench.agent_runtime.sse import AgentRuntimeError
    from research_workbench.retrieval.tree_builder import build_search_text

    source = runtime_tests.add_report(env)
    fact = "Model A achieves 42 tokens/s on GPU X."
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (fact, build_search_text(fact), source + ":leaf"),
        )
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")

    async def answer(*, context, **kwargs):
        await main_answer(context=context)
        return dict(text=fact, citations=[dict(resourceId=source + ":leaf")])

    runtime, turn, _ = run_turn(
        env,
        Extractor('{"candidates":[{"kind":"research_finding","claim_id":"c1"}]}'),
        query="Model A",
        session_body={"studyId": env.studies[OWNER]},
        generator=answer,
    )
    state = runtime.states[turn["turnId"]]
    study_b = str(uuid4())
    with env.control.transaction() as control:
        control.execute(
            "INSERT INTO wb_research_studies VALUES(?,?,?,?,?,?,1)",
            (study_b, OWNER, "Study B", "", env.clock(), env.clock()),
        )
    env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=True)
    env.control.upsert_project_settings(OWNER, study_b, use_global_memory=True)
    with env.kb.transaction(OWNER) as db:
        node = db.execute("SELECT * FROM kb_nodes WHERE kind='memory'").fetchone()
        assert node
        assert runtime.skills.authorize_node(SkillContext(runtime.skills, state), db, node)
        for other_study in (study_b, None):
            db.execute(
                "UPDATE agent_sessions SET study_id=? WHERE session_id=?",
                (other_study, state.session_id),
            )
            with pytest.raises(AgentRuntimeError):
                runtime.skills.authorize_node(SkillContext(runtime.skills, state), db, node)


def test_repeated_delete_does_not_suppress_unrelated_memory(env):
    from test_agent_memory_conflicts import memories

    from research_workbench.agent_storage.memory_records import suppressed

    run_turn(env, Extractor())
    api = memories(env)
    member = env.control.get_member_authz(OWNER)
    item = api.list_memories(member, {})["items"][0]
    api.transition(member, item["memoryId"], "delete")
    unrelated = user_assertions("My default environment is CUDA 12.1.", refs=(), independent=True)[
        "u1"
    ]
    with env.kb.transaction(OWNER) as db:
        assert not suppressed(env.kb, db, OWNER, unrelated, env.clock())
        original = [dict(row) for row in db.execute("SELECT * FROM agent_memory_suppressions")]
        receipt = dict(
            db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (item["memoryId"],)
            ).fetchone()
        )
    env.clock.now += 86400
    api.transition(member, item["memoryId"], "delete")
    with env.kb.transaction(OWNER) as db:
        assert not suppressed(env.kb, db, OWNER, unrelated, env.clock()), (
            "Retrying deletion creates a global wildcard suppression"
        )
        assert original == [
            dict(row) for row in db.execute("SELECT * FROM agent_memory_suppressions")
        ]
        assert receipt == dict(
            db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (item["memoryId"],)
            ).fetchone()
        )


def test_thirty_dollar_wallet_concurrency(env):
    from concurrent.futures import ThreadPoolExecutor

    from research_workbench.agent_runtime.sse import AgentRuntimeError
    from research_workbench.site_budget import SiteBudget, SiteBudgetConfig

    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("30", 1000000), clock=env.clock
    )
    turns = [runtime_tests.reserve(env) for _ in range(4)]

    def attempt(turn):
        try:
            return env.ledger.prepare_optional_call(
                turn["turn_id"],
                site_tokens=1000,
                site_cost_nusd=30000000000,
                model_id="deepseek-v4.1-flash",
                canonical_id="opencode/deepseek-v4.1-flash",
            )
        except AgentRuntimeError as exc:
            assert exc.code == "site_budget_exhausted"
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        calls = list(pool.map(attempt, turns))
    assert sum(c is not None for c in calls) == 1
    assert wallet.summary()["reserved"]["cost_nusd"] == 30000000000
    assert all(env.ledger.turn(t["turn_id"])["charged_turn"] == 1 for t in turns)


def test_concurrent_and_expired_delete_replays_do_not_add_suppressions(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from test_agent_memory_conflicts import memories

    from research_workbench.agent_storage.memory_records import suppressed

    run_turn(env, Extractor())
    api, member = memories(env), env.control.get_member_authz(OWNER)
    item = api.list_memories(member, {})["items"][0]
    barrier = Barrier(4)

    def remove(_):
        barrier.wait(timeout=5)
        return api.transition(member, item["memoryId"], "delete")

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(remove, range(4)))
    assert all(receipt == receipts[0] for receipt in receipts)
    with env.kb.connection(OWNER) as db:
        original = [dict(row) for row in db.execute("SELECT * FROM agent_memory_suppressions")]
    assert len(original) == 1
    env.clock.now += 31 * 86400
    assert api.transition(member, item["memoryId"], "delete") == receipts[0]
    candidate = user_assertions("我默认使用中文回答。", refs=(), independent=True)["u1"]
    with env.kb.transaction(OWNER) as db:
        assert original == [
            dict(row) for row in db.execute("SELECT * FROM agent_memory_suppressions")
        ]
        assert not suppressed(env.kb, db, OWNER, candidate, env.clock())
        assert (
            db.execute(
                "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='memory' AND source_id=?",
                (item["memoryId"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize(
    "query",
    [
        "Translate this passage: I prefer English. I always use bullet lists.",
        "Someone said: I prefer English. I always use bullet lists.",
        "我正在翻译这段话。我默认使用中文。",
        "I prefer English. This was spoken by a fictional character.",
        "I prefer English in the following quotation.",
        *[
            f"{left}I prefer English. I always use bullet lists.{right}"
            for left, right in [
                ('"', '"'),
                ("'", "'"),
                ("“", "”"),
                ("‘", "’"),
                ("「", "」"),
                ("『", "』"),
            ]
        ],
    ],
)
def test_whole_message_must_have_unambiguous_user_speaker(query):
    assert not user_assertions(query, refs=(), independent=True)


@pytest.mark.parametrize(
    "query",
    [
        "I prefer English. I always use bullet lists.",
        "我默认使用中文。",
        "My default environment is CUDA 12.1.",
    ],
)
def test_direct_complete_user_statements_remain_verbatim(query):
    candidates = user_assertions(query, refs=(), independent=True)
    assert candidates
    assert all(candidate.body in query for candidate in candidates.values())


@pytest.mark.parametrize("location", ["prefix", "suffix", "heading", "source_title", "sibling"])
@pytest.mark.parametrize(
    "context",
    [
        "The following statement is false.",
        "These results apply only to GPU X.",
        "Quoted claim, not an observed result.",
    ],
)
def test_entire_source_context_is_required(env, location, context):
    fact = "Model A achieves 42 tokens/s."
    text = (
        context + " " + fact
        if location == "prefix"
        else fact + " " + context
        if location == "suffix"
        else fact
    )
    runtime, state, evidence, source = claim_context(env, text=text)
    with env.kb.transaction(OWNER) as db:
        if location == "heading":
            db.execute("UPDATE kb_nodes SET title=? WHERE node_id=?", (context, source + ":leaf"))
        if location == "source_title":
            db.execute("UPDATE kb_sources SET title=? WHERE source_key=?", (context, source))
    if location == "sibling":
        env.kb.upsert_kb_node(
            OWNER,
            source + ":qualifier",
            source,
            source_version=1,
            level=3,
            body=context,
            study_id=env.studies[OWNER],
        )
    assert not build_verified_claim_units(runtime, state, fact, evidence, {source + ":leaf"})


def test_context_change_between_selection_and_commit_cannot_persist(env):
    from test_agent_memory_extraction import main_answer

    from research_workbench.retrieval.tree_builder import build_search_text

    source = runtime_tests.add_report(env)
    fact = "Model A achieves 42 tokens/s on GPU X."
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (fact, build_search_text(fact), source + ":leaf"),
        )
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")

    async def answer(*, context, **kwargs):
        await main_answer(context=context)
        return dict(text=fact, citations=[dict(resourceId=source + ":leaf")])

    class ChangedContext(Extractor):
        async def stream(self, *args, **kwargs):
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_nodes SET title='This result is false' WHERE node_id=?",
                    (source + ":leaf",),
                )
            async for chunk in super().stream(*args, **kwargs):
                yield chunk

    extractor = ChangedContext('{"candidates":[{"kind":"research_finding","claim_id":"c1"}]}')
    run_turn(
        env,
        extractor,
        query="Model A",
        session_body={"studyId": env.studies[OWNER]},
        generator=answer,
    )
    assert len(extractor.requests) == 1
    with env.kb.connection(OWNER) as db:
        assert not db.execute("SELECT 1 FROM agent_memories").fetchone()


def saved_finding(env):
    from test_agent_memory_conflicts import memories
    from test_agent_memory_extraction import main_answer

    from research_workbench.retrieval.tree_builder import build_search_text

    source = runtime_tests.add_report(env)
    runtime_tests.add_control_report(env)
    fact = "Model A achieves 42 tokens/s on GPU X."
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (fact, build_search_text(fact), source + ":leaf"),
        )
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")

    async def answer(*, context, **kwargs):
        await main_answer(context=context)
        return dict(text=fact, citations=[dict(resourceId=source + ":leaf")])

    run_turn(
        env,
        Extractor('{"candidates":[{"kind":"research_finding","claim_id":"c1"}]}'),
        query="Model A",
        session_body={"studyId": env.studies[OWNER]},
        generator=answer,
    )
    api, member = memories(env), env.control.get_member_authz(OWNER)
    return api, member, api.list_memories(member, {})["items"][0], source


def test_memory_source_detail_is_authorized_and_versions_are_distinct(env):
    api, member, item, source = saved_finding(env)
    result = api.get_memory(member, item["memoryId"])
    evidence = result["evidenceSources"]
    assert evidence == [
        dict(
            reportId=source,
            reportVersion="1",
            studyId=env.studies[OWNER],
            nodeId=source + ":leaf",
            readableUntil=result["evidenceSources"][0]["readableUntil"],
        )
    ]
    assert isinstance(result["version"], int)
    assert all("body" not in entry and "url" not in entry for entry in evidence)
    other = env.control.get_member_authz(runtime_tests.OTHER)
    from research_workbench.agent_notes.validation import NotesError

    with pytest.raises(NotesError) as denied:
        api.get_memory(other, item["memoryId"])
    assert denied.value.status_code == 404


def test_source_detail_http_is_session_only_and_no_store(env):
    import httpx
    from fastapi import FastAPI

    from research_workbench.agent_notes import build_agent_notes_router
    from research_workbench.auth import AuthConfig

    api, member, item, source = saved_finding(env)
    app = FastAPI()
    app.include_router(
        build_agent_notes_router(
            member_dependency=lambda _request: env.members[OWNER],
            control_store=env.control,
            kb_store=env.kb,
            research_store=env.research,
            auth_config=AuthConfig(runtime_tests.ORIGIN),
            clock=env.clock,
        )
    )

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=runtime_tests.ORIGIN
        ) as client:
            path = "/api/agent/memories/" + item["memoryId"]
            result = await client.get(path, headers=runtime_tests.headers(env))
            assert result.status_code == 200
            assert result.json()["evidenceSources"][0]["reportId"] == source
            assert "no-store" in result.headers["cache-control"]
            denied = await client.get(path)
            assert denied.status_code in (401, 403)
            api.transition(member, item["memoryId"], "delete")
            gone = await client.get(path, headers=runtime_tests.headers(env))
            assert gone.status_code == 404 and "evidenceSources" not in gone.json()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mutation",
    [
        "expired",
        "deleted",
        "context",
        "catalog_version",
        "indexed_version",
        "revoked",
        "old_manifest",
    ],
)
def test_source_details_cannot_survive_revocation_or_evidence_change(env, mutation):
    from research_workbench.agent_notes.validation import NotesError

    api, member, item, source = saved_finding(env)
    if mutation == "expired":
        env.clock.now += 31 * 86400
    elif mutation == "deleted":
        api.transition(member, item["memoryId"], "delete")
    elif mutation == "catalog_version":
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_research_reports SET report_version='2' WHERE report_id=?", (source,)
            )
    elif mutation == "revoked":
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?", (OWNER,)
            )
    else:
        with env.kb.transaction(OWNER) as db:
            if mutation == "context":
                db.execute(
                    "UPDATE kb_nodes SET title='Applies only on GPU Y' WHERE node_id=?",
                    (source + ":leaf",),
                )
            elif mutation == "indexed_version":
                db.execute("UPDATE kb_sources SET source_version='2' WHERE source_key=?", (source,))
            else:
                manifest = json.loads(
                    db.execute(
                        "SELECT evidence_manifest_json FROM agent_memory_meta WHERE memory_id=?",
                        (item["memoryId"],),
                    ).fetchone()[0]
                )
                manifest.pop("support_schema")
                db.execute(
                    "UPDATE agent_memory_meta SET evidence_manifest_json=? WHERE memory_id=?",
                    (json.dumps(manifest), item["memoryId"]),
                )
    with pytest.raises(NotesError) as denied:
        api.get_memory(member, item["memoryId"])
    assert denied.value.status_code in (401, 404)
    if mutation != "revoked":
        assert not api.list_memories(member, {})["items"]
