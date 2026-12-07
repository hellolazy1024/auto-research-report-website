import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import (  # noqa: F401
    ORIGIN,
    OWNER,
    OfflineClient,
    app_for,
    headers,
    service,
)

from research_workbench.agent_runtime.memory_extraction import MemoryExtractionConfig
from research_workbench.agent_runtime.sse import DEFAULT_SETTINGS
from research_workbench.agent_storage import ControlPlaneStore


def test_old_false_migrates_once_and_explicit_false_survives(env):
    study = env.studies[OWNER]
    env.control.upsert_project_settings(OWNER, study, use_global_memory=False)
    with env.control.transaction() as db:
        db.execute(
            "DELETE FROM wb_runtime_meta WHERE key IN ('memory_defaults:v2',?)",
            ("memory_choice:v2:" + study,),
        )
    reopened = ControlPlaneStore(env.control.database_path, clock=env.clock)
    assert reopened.get_project_settings(OWNER, study)["use_global_memory"] == 1
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert (
            client.patch(
                f"/api/agent/projects/{study}/settings", json={"use_global_memory": False}
            ).json()["use_global_memory"]
            is False
        )
        assert (
            client.patch(f"/api/agent/projects/{study}/settings", json={"use_notes": False}).json()[
                "use_global_memory"
            ]
            is False
        )
    reopened.migrate_memory_defaults()
    assert reopened.get_project_settings(OWNER, study)["use_global_memory"] == 0
    reopened.upsert_project_settings(OWNER, study, use_reports=False)
    assert reopened.get_project_settings(OWNER, study)["use_global_memory"] == 0
    with reopened.connection() as db:
        assert (
            db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key=?", ("memory_choice:v2:" + study,)
            ).fetchone()[0]
            == "0"
        )


def test_new_project_missing_settings_and_standalone_default_true(env):
    assert DEFAULT_SETTINGS["use_global_memory"] is True
    assert service(env).project_settings(OWNER, env.studies[OWNER])["use_global_memory"] is True
    env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_notes=False)
    assert env.control.get_project_settings(OWNER, env.studies[OWNER])["use_global_memory"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_items", True),
        ("max_items", 3),
        ("max_items", -1),
        ("max_input_tokens", 2049),
        ("max_output_tokens", 257),
        ("timeout_seconds", True),
        ("timeout_seconds", float("nan")),
        ("timeout_seconds", float("inf")),
        ("timeout_seconds", 6.1),
        ("timeout_seconds", -1),
    ],
)
def test_config_rejects_invalid_limits(field, value):
    with pytest.raises(ValueError):
        MemoryExtractionConfig(**{field: value})


env = runtime_tests.env


def test_actual_legacy_database_default_is_migrated_once(env):
    study = env.studies[OWNER]
    with env.control.transaction() as db:
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='wb_project_settings'"
        ).fetchone()[0]
        db.execute("ALTER TABLE wb_project_settings RENAME TO wb_project_settings_old")
        db.execute(
            sql.replace(
                "use_global_memory INTEGER NOT NULL DEFAULT 1",
                "use_global_memory INTEGER NOT NULL DEFAULT 0",
            )
        )
        db.execute("DROP TABLE wb_project_settings_old")
        db.execute(
            "INSERT INTO wb_project_settings(study_id,owner_user_id,updated_at) VALUES(?,?,?)",
            (study, OWNER, env.clock()),
        )
        assert db.execute("SELECT use_global_memory FROM wb_project_settings").fetchone()[0] == 0
        db.execute("DELETE FROM wb_runtime_meta WHERE key='memory_defaults:v2'")
    reopened = ControlPlaneStore(env.control.database_path, clock=env.clock)
    assert reopened.get_project_settings(OWNER, study)["use_global_memory"] == 1
    with reopened.connection() as db:
        assert (
            next(
                r[4]
                for r in db.execute("PRAGMA table_info(wb_project_settings)")
                if r[1] == "use_global_memory"
            )
            == "1"
        )


def test_recovery_accepts_exact_legacy_schema_but_not_partial_v2(env):
    import sqlite3
    from contextlib import closing

    from research_workbench.agent_storage.recovery import OperationError, _verify_private

    env.kb.create_session(OWNER)
    with env.kb.connection(OWNER) as original, closing(sqlite3.connect(":memory:")) as backup:
        original.backup(backup)
        backup.execute("DROP TRIGGER agent_memory_erase_meta")
        for table in (
            "agent_memory_schema",
            "agent_memory_meta",
            "agent_memory_runs",
            "agent_memory_suppressions",
        ):
            backup.execute(f"DROP TABLE {table}")
        backup.execute("ALTER TABLE agent_memories DROP COLUMN write_policy")
        _verify_private(backup, OWNER)
        backup.execute("CREATE TABLE agent_memory_meta(memory_id TEXT)")
        with pytest.raises(OperationError):
            _verify_private(backup, OWNER)
