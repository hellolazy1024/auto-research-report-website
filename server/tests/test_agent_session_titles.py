import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
import test_agent_runtime_and_sse as fixtures
from test_agent_runtime_and_sse import (
    ORIGIN,
    OTHER,
    OWNER,
    OfflineClient,
    app_for,
    headers,
    reserve,
    service,
)

from research_workbench.agent_storage.session_titles import install_session_titles, summarize_title
from research_workbench.auth.security import fingerprint

env = fixtures.env
no_network = fixtures.no_network


def test_title_saved_with_first_message_and_manual_rename_is_sticky(env):
    sid = env.kb.create_session(OWNER, title="新对话")
    env.kb.append_message(OWNER, sid, "请帮我比较 KV cache 量化与压缩的适用场景", role="user")
    runtime = service(env)
    assert runtime.sessions.summary(OWNER, sid)["title"] == "比较 KV cache 量化与压缩的适用场景"
    from research_workbench.agent_storage import UserKBStore

    reopened = UserKBStore(env.kb.data_dir, clock=env.clock)
    try:
        with reopened.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT title FROM agent_sessions WHERE session_id=?", (sid,)
                ).fetchone()[0]
                == "比较 KV cache 量化与压缩的适用场景"
            )
    finally:
        reopened.pool.close_all()
    epoch = env.control.get_member_authz(OWNER)["authz_version"]
    runtime.sessions.rename(OWNER, sid, "新对话", epoch, fingerprint(env.tokens[OWNER]))
    env.kb.append_message(OWNER, sid, "后续话题不覆盖手动标题", role="user")
    assert runtime.sessions.summary(OWNER, sid)["title"] == "新对话"
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT title_origin FROM agent_sessions WHERE session_id=?", (sid,)
            ).fetchone()[0]
            == "manual"
        )


def test_named_creation_and_later_turns_keep_title(env):
    named = env.kb.create_session(OWNER, title="我的实验设计")
    env.kb.append_message(OWNER, named, "不要覆盖", role="user")
    assert service(env).sessions.summary(OWNER, named)["title"] == "我的实验设计"
    auto = env.kb.create_session(OWNER)
    env.kb.append_message(OWNER, auto, "分析 GPU 显存瓶颈", role="user")
    env.kb.append_message(OWNER, auto, "转向其他话题", role="user")
    assert service(env).sessions.summary(OWNER, auto)["title"] == "分析 GPU 显存瓶颈"


def test_failed_or_replayed_reservation_does_not_change_title(env):
    sid = env.kb.create_session(OWNER)
    one = reserve(env, session=sid, key="same")
    title = service(env).sessions.summary(OWNER, sid)["title"]
    assert reserve(env, session=sid, key="same")["turn_id"] == one["turn_id"]
    assert service(env).sessions.summary(OWNER, sid)["title"] == title
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM agent_messages WHERE session_id=?", (sid,)).fetchone()[
                0
            ]
            == 1
        )


def test_old_schema_migration_is_idempotent_and_custom_titles_are_preserved():
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE agent_sessions(session_id TEXT PRIMARY KEY,title TEXT)")
        db.executemany(
            "INSERT INTO agent_sessions VALUES(?,?)", [("a", "新对话"), ("b", "用户命名")]
        )
        install_session_titles(db)
        install_session_titles(db)
        assert db.execute(
            "SELECT title_origin FROM agent_sessions ORDER BY session_id"
        ).fetchall() == [("pending",), ("manual",)]
    finally:
        db.close()


@pytest.mark.parametrize(
    "text", ["\n请帮我  总结技术方向\n", "x" * 5000, "请", "", "\x00控制\x1f字符"]
)
def test_titles_are_bounded_single_line(text):
    title = summarize_title(text)
    assert 0 < len(title) <= 40
    assert not any(ord(char) < 32 for char in title)


def test_reuse_is_atomic_scoped_and_opt_in(env):
    app, _ = app_for(env)
    client = OfflineClient(app, base_url=ORIGIN, headers=headers(env))
    body = {"title": "新对话", "reuseEmpty": True}
    with ThreadPoolExecutor(max_workers=6) as pool:
        replies = list(pool.map(lambda _: client.post("/api/agent/sessions", json=body), range(12)))
    assert all(reply.status_code in (200, 201) for reply in replies)
    ids = {reply.json()["sessionId"] for reply in replies}
    assert len(ids) == 1
    sid = ids.pop()
    other_app, _ = app_for(env, owner=OTHER)
    other = OfflineClient(other_app, base_url=ORIGIN, headers=headers(env, OTHER)).post(
        "/api/agent/sessions", json=body
    )
    assert other.json()["sessionId"] != sid
    project = client.post("/api/agent/sessions", json=body | {"studyId": env.studies[OWNER]})
    assert project.json()["sessionId"] != sid
    assert client.post("/api/agent/sessions", json={"title": "新对话"}).json()["sessionId"] != sid
    assert client.post("/api/agent/sessions", json=body | {"reuseEmpty": "true"}).status_code == 400


def test_active_or_named_sessions_are_never_reused(env):
    app, _ = app_for(env)
    client = OfflineClient(app, base_url=ORIGIN, headers=headers(env))
    body = {"title": "新对话", "reuseEmpty": True}
    first = client.post("/api/agent/sessions", json=body).json()["sessionId"]
    reserve(env, session=first)
    second = client.post("/api/agent/sessions", json=body).json()["sessionId"]
    assert first != second
    assert (
        client.patch(f"/api/agent/sessions/{second}", json={"title": "新对话"}).status_code == 200
    )
    third = client.post("/api/agent/sessions", json=body).json()["sessionId"]
    assert third not in (first, second)


def test_legacy_titles_are_derived_in_summary_and_detail_without_read_writes(env):
    sid = env.kb.create_session(OWNER)
    env.kb.append_message(OWNER, sid, "比较检索方法", role="user")
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET title='新对话',title_origin='pending' WHERE session_id=?",
            (sid,),
        )
    runtime = service(env)
    assert runtime.sessions.summary(OWNER, sid)["title"] == "比较检索方法"
    assert runtime.session_detail(OWNER, sid)["title"] == "比较检索方法"
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT title FROM agent_sessions WHERE session_id=?", (sid,)).fetchone()[0]
            == "新对话"
        )


@pytest.mark.parametrize("legacy_memory", [False, True])
def test_recovery_validates_current_and_legacy_title_schema_without_mutation(env, legacy_memory):
    from contextlib import closing

    from research_workbench.agent_storage.recovery import _verify_private

    sid = env.kb.create_session(OWNER)
    env.kb.append_message(OWNER, sid, "检索备份恢复方案", role="user")
    with env.kb.connection(OWNER) as original, closing(sqlite3.connect(":memory:")) as backup:
        original.backup(backup)
        if legacy_memory:
            backup.execute("DROP TRIGGER agent_memory_erase_meta")
            for table in (
                "agent_memory_schema",
                "agent_memory_meta",
                "agent_memory_runs",
                "agent_memory_suppressions",
            ):
                backup.execute(f"DROP TABLE {table}")
            backup.execute("ALTER TABLE agent_memories DROP COLUMN write_policy")
        before = list(backup.iterdump())
        _verify_private(backup, OWNER)
        assert list(backup.iterdump()) == before
        assert backup.execute(
            "SELECT title,title_origin FROM agent_sessions WHERE session_id=?", (sid,)
        ).fetchone() == ("检索备份恢复方案", "auto")
        backup.execute("ALTER TABLE agent_sessions DROP COLUMN title_origin")
        before = list(backup.iterdump())
        _verify_private(backup, OWNER)
        assert list(backup.iterdump()) == before


@pytest.mark.parametrize(
    "definition",
    [
        "TEXT",
        "TEXT NOT NULL DEFAULT 'manual'",
        "TEXT NOT NULL DEFAULT 'pending' CHECK(title_origin IN ('manual','pending','auto'))",
        "TEXT NOT NULL DEFAULT 'manual' CHECK(title_origin IN ('manual','pending','auto','unknown'))",
    ],
)
def test_recovery_rejects_malformed_title_metadata(env, definition):
    from contextlib import closing

    from research_workbench.agent_storage.recovery import OperationError, _verify_private

    env.kb.create_session(OWNER)
    with env.kb.connection(OWNER) as original, closing(sqlite3.connect(":memory:")) as backup:
        original.backup(backup)
        backup.execute("ALTER TABLE agent_sessions DROP COLUMN title_origin")
        backup.execute(f"ALTER TABLE agent_sessions ADD COLUMN title_origin {definition}")
        with pytest.raises(OperationError, match="private_schema_invalid"):
            _verify_private(backup, OWNER)
