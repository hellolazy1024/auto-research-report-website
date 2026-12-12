"""Exercise the owner-local quota through real HTTP and the shared write primitive."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import test_notes_memory_and_rbac_api as harness
from test_notes_memory_and_rbac_api import OTHER, OWNER, note_event

api = harness.api
api_factory = harness.api_factory
database_factory = harness.database_factory
database_templates = harness.database_templates
python_signer = harness.python_signer


def seed(api, count):
    assert api.put(note_event("original")).status_code == 200
    # Model existing legacy records without 1000 expensive HTTP roundtrips.
    with api.kb.transaction(OWNER) as db:
        row = dict(db.execute("SELECT * FROM highlight_notes LIMIT 1").fetchone())
        for index in range(count - 1):
            row.update(note_id=str(uuid4()), external_note_id=f"legacy-{index}")
            db.execute(
                "INSERT INTO highlight_notes VALUES(" + ",".join("?" for _ in row) + ")",
                list(row.values()),
            )


def test_quota_boundary_idempotency_update_delete_and_owner(api):
    seed(api, 999)
    event = note_event("last")
    assert api.put(event, key="same-request").status_code == 200
    assert api.put(event, key="same-request").status_code == 200
    denied = api.put(note_event("over"))
    assert denied.status_code == 409
    assert denied.json()["error"]["code"] == "note_limit_reached"
    assert api.put(note_event("last", 2, noteMarkdown="updated")).status_code == 200
    assert api.put(note_event("another-owner"), owner=OTHER).status_code == 200
    assert api.delete("last", 3).status_code == 200
    assert api.put(note_event("after-delete")).status_code == 200


def test_quota_serializes_concurrent_creates(api):
    seed(api, 999)
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda i: api.put(note_event(f"race-{i}")).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM highlight_notes WHERE deleted_at IS NULL").fetchone()[
                0
            ]
            == 1000
        )


def test_quota_signed_batch_and_legacy_preservation(api):
    seed(api, 1001)
    result = api.batch([note_event("batch-new"), note_event("original", 2)]).json()["results"]
    assert [item["status"] for item in result] == ["note_limit_reached", "applied"]
    response = api.request("GET", "/api/notes/v1/items").json()
    assert response["quota"] == {"used": 1001, "limit": 1000, "remaining": 0}
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM highlight_notes WHERE deleted_at IS NULL").fetchone()[
                0
            ]
            == 1001
        )


def test_pull_limit_does_not_advance_cursor_or_drop_page(api):
    import pytest

    from research_workbench.agent_notes import IntegrationPrincipal, NotesError, NotesService

    seed(api, 1000)
    service = NotesService(
        member_dependency=None,
        control_store=api.control,
        kb_store=api.kb,
        clock=lambda: harness.NOW,
    )
    integration = IntegrationPrincipal(
        harness.INTEGRATION, harness.SOURCE_APP, "", "GET", "/notes/export"
    )
    page = {
        "identity": {"kind": "workbench_user_id", "value": OWNER},
        "events": [note_event("pull-new")],
        "nextCursor": "next",
        "hasMore": False,
    }
    with pytest.raises(NotesError) as error:
        service.apply_pull_page(integration, OWNER, page)
    assert error.value.code == "note_limit_reached"
    assert service.read_pull_state(OWNER, harness.INTEGRATION)["cursor"] is None
    assert api.delete("original", 2).status_code == 200
    assert service.apply_pull_page(integration, OWNER, page)["events_applied"] == 1
    assert service.read_pull_state(OWNER, harness.INTEGRATION)["cursor"] == "next"


def test_quota_migration_legacy_tombstones_and_reopen(api):
    from research_workbench.agent_storage.note_quota import QUOTA_KEY, active_note_count
    from research_workbench.agent_storage.user_kb_store import UserKBStore

    seed(api, 1002)
    with api.kb.transaction(OWNER) as db:
        # The quota seed shares one source across synthetic legacy rows. Mark a
        # tombstone directly: HTTP deletion also revokes that shared source and
        # correctly scrubs every clone on reopen, which is not this migration test.
        db.execute("UPDATE highlight_notes SET deleted_at=1 WHERE external_note_id='original'")
        # Reconstruct the previous schema, preserving active/tombstone rows.
        for name in ("insert", "update", "delete"):
            db.execute("DROP TRIGGER notes_quota_" + name)
        db.execute("DELETE FROM note_sync_cursors WHERE source_app=?", (QUOTA_KEY,))
    restored = UserKBStore(api.kb.data_dir)
    try:
        with restored.connection(OWNER) as db:
            assert active_note_count(db) == 1001
        # An already migrated owner can reopen while another writer is active.
        reopened = UserKBStore(api.kb.data_dir)
        try:
            with restored.transaction(OWNER):
                with reopened.connection(OWNER) as db:
                    assert active_note_count(db) == 1001
        finally:
            reopened.pool.close_all()
    finally:
        restored.pool.close_all()
    assert api.put(note_event("over-after-upgrade")).status_code == 409


def test_quota_transactional_soft_delete_restore_hard_delete_and_rollback(api):
    import pytest

    from research_workbench.agent_storage.note_quota import active_note_count

    seed(api, 3)
    with pytest.raises(RuntimeError, match="rollback"):
        with api.kb.transaction(OWNER) as db:
            db.execute("UPDATE highlight_notes SET deleted_at=1")
            assert active_note_count(db) == 0
            raise RuntimeError("rollback")
    with api.kb.transaction(OWNER) as db:
        assert active_note_count(db) == 3
        db.execute("UPDATE highlight_notes SET deleted_at=1 WHERE external_note_id='original'")
        assert active_note_count(db) == 2
        db.execute("UPDATE highlight_notes SET deleted_at=NULL WHERE external_note_id='original'")
        assert active_note_count(db) == 3
        db.execute("UPDATE highlight_notes SET deleted_at=1 WHERE external_note_id='original'")
        db.execute("DELETE FROM highlight_notes WHERE external_note_id='original'")
        assert active_note_count(db) == 2
        db.execute("DELETE FROM highlight_notes")
        assert active_note_count(db) == 0
