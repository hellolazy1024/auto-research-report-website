"""Phase 2D recovery acceptance and fault injection."""

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OWNER, current_baseline

from research_workbench.agent_storage import (
    ControlPlaneStore,
    UserKBStore,
    migrate_control_plane_to_v4,
    replay_revocations,
)
from research_workbench.agent_storage.revocation_log import (
    write_recovery_layout,
)


@pytest.fixture
def private(tmp_path):
    store = UserKBStore(tmp_path / "data", clock=lambda: NOW)
    try:
        yield store
    finally:
        store.pool.close_all()


@pytest.fixture
def control(tmp_path):
    path = tmp_path / "data" / "workbench.sqlite3"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    current_baseline(path)
    migrate_control_plane_to_v4(path, clock=lambda: NOW)
    store = ControlPlaneStore(path, clock=lambda: NOW)
    with store.transaction() as db:
        for owner, admin in ((OWNER, False), (ADMIN, True)):
            db.execute(
                "INSERT INTO wb_auth_members(user_id,auth_provider,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,role) VALUES(?,?,?,?,?,'active',10,1,?,?)",
                (
                    owner,
                    "github",
                    2 if admin else 1,
                    "test",
                    int(admin),
                    NOW,
                    "admin" if admin else "researcher",
                ),
            )
    return store


@pytest.fixture
def enrolled(control):
    write_recovery_layout(control.database_path.parent)
    assert replay_revocations(control.database_path.parent)["ready"]
    return control
