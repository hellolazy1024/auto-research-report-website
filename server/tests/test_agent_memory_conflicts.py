from dataclasses import replace

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_memory_extraction import Extractor, run_turn

from research_workbench.agent_notes.memories_api import MemoriesService
from research_workbench.agent_notes.service import NotesService
from research_workbench.agent_runtime.memory_policy import finding_keys, user_assertions
from research_workbench.agent_storage.memory_records import (
    erase_memory,
    meta_readable,
    suppress_memory,
    suppressed,
)

env = runtime_tests.env
OWNER = runtime_tests.OWNER


def memories(env):
    return MemoriesService(
        NotesService(
            member_dependency=lambda: env.members[OWNER],
            control_store=env.control,
            kb_store=env.kb,
            clock=env.clock,
        )
    )


def test_new_preference_replaces_old_identity_and_erases_old_indexes(env):
    run_turn(env, Extractor())
    with env.kb.connection(OWNER) as db:
        old = dict(db.execute("SELECT * FROM agent_memories WHERE state='committed'").fetchone())
    run_turn(env, Extractor(), query="从现在我的默认回答改为英文。")
    with env.kb.connection(OWNER) as db:
        current = db.execute("SELECT * FROM agent_memories WHERE state='committed'").fetchall()
        assert len(current) == 1 and current[0]["memory_id"] != old["memory_id"]
        assert (
            db.execute(
                "SELECT body FROM agent_memories WHERE memory_id=?", (old["memory_id"],)
            ).fetchone()[0]
            == ""
        )
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE memory_id=?", (old["memory_id"],)
        ).fetchone()
        assert (
            db.execute("SELECT supersedes_id FROM agent_memory_meta").fetchone()[0]
            == old["memory_id"]
        )
        assert not db.execute("SELECT 1 FROM agent_memory_suppressions").fetchone()


def test_manual_edit_uses_new_id_and_cannot_be_overwritten(env):
    run_turn(env, Extractor())
    api = memories(env)
    member = env.control.get_member_authz(OWNER)
    item = api.list_memories(member, {})["items"][0]
    changed = api.patch_memory(
        member,
        item["memoryId"],
        dict(body="我默认使用英文回答。", version=item["version"], memoryType="conclusion"),
    )
    assert changed["memoryId"] != item["memoryId"] and changed["manualLock"]
    assert changed["kind"] == "preference" and changed["evidenceStatus"] == "manual"
    extractor = Extractor()
    run_turn(env, extractor, query="从现在我的默认回答改为中文。")
    assert not extractor.requests
    assert api.list_memories(member, {})["items"][0]["body"] == "我默认使用英文回答。"
    with pytest.raises(Exception):
        api.patch_memory(member, item["memoryId"], dict(body="stale", version=item["version"]))


def test_delete_suppresses_semantic_slot_across_sessions_and_expires(env):
    run_turn(env, Extractor())
    api = memories(env)
    member = env.control.get_member_authz(OWNER)
    item = api.list_memories(member, {})["items"][0]
    api.transition(member, item["memoryId"], "delete")
    extractor = Extractor()
    run_turn(env, extractor, query="我一直喜欢英文回答。")
    assert not extractor.requests and not api.list_memories(member, {})["items"]
    candidate = user_assertions("我默认使用英文回答。", refs=(), independent=True)["u1"]
    with env.kb.transaction(OWNER) as db:
        assert suppressed(env.kb, db, OWNER, candidate, env.clock())
        assert not suppressed(
            env.kb, db, OWNER, replace(candidate, condition="device:other"), env.clock()
        )
        assert not suppressed(env.kb, db, OWNER, candidate, env.clock() + 31 * 86400)
        assert db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='memory' AND source_id=?",
            (item["memoryId"],),
        ).fetchone()
    journals = list(env.kb.data_dir.rglob("revocations.jsonl"))
    assert journals
    assert all("我默认" not in path.read_text() for path in journals)


def test_durable_delete_and_suppression_replay_after_database_rollback(env):
    run_turn(env, Extractor())
    with env.kb.connection(OWNER) as db:
        identity = db.execute("SELECT memory_id FROM agent_memories").fetchone()[0]
    with pytest.raises(RuntimeError):
        with env.kb.transaction(OWNER) as db:
            suppress_memory(env.kb, db, OWNER, identity, env.clock())
            erase_memory(env.kb, db, OWNER, identity, now=env.clock())
            raise RuntimeError("simulated crash after durable denial")
    with env.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT body,state FROM agent_memories WHERE memory_id=?", (identity,)
        ).fetchone()[:] == ("", "retracted")
        assert db.execute("SELECT count(*) FROM agent_memory_suppressions").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM agent_memory_meta").fetchone()


def test_missing_v2_metadata_fails_closed(env):
    run_turn(env, Extractor())
    with env.kb.transaction(OWNER) as db:
        identity = db.execute("SELECT memory_id FROM agent_memories").fetchone()[0]
        db.execute("DELETE FROM agent_memory_meta")
        assert not meta_readable(db, identity, management=True)
    assert not memories(env).list_memories(env.control.get_member_authz(OWNER), {})["items"]


def test_old_proposals_are_erased_not_committed(env):
    session = env.kb.create_session(OWNER)
    identity = env.kb.propose_memory(OWNER, session, "old unverified proposal")
    run_turn(env, Extractor(), query="请总结论文。")
    with env.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT body,state FROM agent_memories WHERE memory_id=?", (identity,)
        ).fetchone()[:] == ("", "retracted")


def test_conflict_keys_preserve_conditions_and_pair_negation():
    a, condition_a = finding_keys("Model A achieves 42 tokens/s on GPU X")
    b, condition_b = finding_keys("Model A achieves 35 tokens/s on GPU X")
    c, condition_c = finding_keys("Model A achieves 35 tokens/s on GPU Y")
    assert a == b == c and condition_a == condition_b != condition_c
    assert (
        finding_keys("Model A supports FP8")[0] == finding_keys("Model A does not support FP8")[0]
    )


def test_different_environment_conditions_coexist(env):
    response = (
        '{"candidates":[{"kind":"environment","assertion_id":"u1","slot":"environment.baseline"}]}'
    )
    for machine in ("gpu-a", "gpu-b"):
        run_turn(
            env,
            Extractor(response),
            query=f"My default environment on {machine} machine is CUDA 12.1.",
        )
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM agent_memories WHERE state='committed'").fetchone()[0]
            == 2
        )
        assert {r[0] for r in db.execute("SELECT condition_key FROM agent_memory_meta")} == {
            "device:gpu-a",
            "device:gpu-b",
        }


def test_late_older_turn_cannot_replace_newer_preference(env):
    from research_workbench.agent_storage.history_refs import history_ref
    from research_workbench.agent_storage.memory_records import commit_auto_candidates

    older, turn, _ = run_turn(env, Extractor())
    run_turn(env, Extractor(), query="从现在我的默认回答改为英文。")
    with env.kb.transaction(OWNER) as db:
        message = db.execute(
            "SELECT * FROM agent_messages WHERE turn_id=? AND role='user'", (turn["turnId"],)
        ).fetchone()
        candidate = user_assertions(
            message["body"], refs=(history_ref(db, message),), independent=True
        )["u1"]
        commit_auto_candidates(
            older, older.states[turn["turnId"]], (replace(candidate, replace=True),)
        )
        rows = db.execute("SELECT body FROM agent_memories WHERE state='committed'").fetchall()
        assert [row[0] for row in rows] == ["从现在我的默认回答改为英文。"]


def test_research_keys_preserve_subject_model_versions_and_recognize_same_metric():
    assert (
        finding_keys("Llama 3 achieves 42 tokens/s")[0]
        != finding_keys("Llama 4 achieves 42 tokens/s")[0]
    )
    assert (
        finding_keys("Model A v2 achieves 42 tokens/s")[0]
        != finding_keys("Model A v3 achieves 42 tokens/s")[0]
    )
    assert (
        finding_keys("Model A achieves 42 tokens/s")[0]
        == finding_keys("Model A measures 35 tokens/s")[0]
    )


@pytest.mark.parametrize("full", [False, True])
def test_opposing_reports_are_quarantined_even_when_new_body_cannot_fit(env, monkeypatch, full):
    from test_agent_memory_extraction import main_answer

    from research_workbench.agent_storage import memory_records
    from research_workbench.retrieval.tree_builder import build_search_text

    env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=False)

    def research_turn(identity, value):
        source = runtime_tests.add_report(env, identity)
        fact = f"Model A achieves {value} tokens/s on GPU X."
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
                (fact, build_search_text(fact), source + ":leaf"),
            )
            db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")

        async def answer(*, context, **kwargs):
            await main_answer(context=context)
            return dict(text=fact, citations=[dict(resourceId=source + ":leaf")])

        extractor = Extractor('{"candidates":[{"kind":"research_finding","claim_id":"c1"}]}')
        result = run_turn(
            env,
            extractor,
            query="Model A",
            session_body={"studyId": env.studies[OWNER]},
            generator=answer,
        )
        assert len(extractor.requests) == 1
        return result

    research_turn("first-report", 42)
    with env.kb.connection(OWNER) as db:
        before = dict(db.execute("SELECT * FROM agent_memories WHERE state='committed'").fetchone())
    if full:
        monkeypatch.setattr(memory_records, "MAX_REPORT_MEMORY_CHARS", len(before["body"]))
    research_turn("second-report", 35)
    with env.kb.connection(OWNER) as db:
        rows = db.execute(
            "SELECT m.*,x.evidence_status FROM agent_memories m JOIN agent_memory_meta x USING(memory_id) WHERE m.state='committed'"
        ).fetchall()
        assert len(rows) == (1 if full else 2)
        assert all(row["evidence_status"] == "conflicted" for row in rows)
        assert all(not meta_readable(db, row["memory_id"], env.studies[OWNER]) for row in rows)
        old = next(row for row in rows if row["memory_id"] == before["memory_id"])
        assert old["body"] == before["body"] and old["version"] == before["version"] + 1
        if full:
            assert all("35 tokens/s" not in row["body"] for row in rows)
