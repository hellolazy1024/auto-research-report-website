"""Per-member upload quotas through actual auth, admission and isolated v4 upgrades."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as harness
import test_local_files as local_file_tests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_local_files import SAMPLE, ready, upload
from test_workbench_auth import ControlledGitHub

from research_workbench.agent_storage import ControlPlaneStore, verify_control_plane_v4
from research_workbench.app import create_app
from research_workbench.auth import AuthConfig, AuthService, AuthStore
from research_workbench.auth.models import GitHubIdentity
from research_workbench.config import WorkbenchConfig
from research_workbench.local_files.service import DEFAULT_LIMITS

OWNER, OTHER, ADMIN = harness.OWNER, harness.OTHER, harness.ADMIN
env = harness.env
files = local_file_tests.files
no_network = harness.no_network
FIELDS = ("local_file_bytes_limit", "local_file_count_limit")


@pytest.fixture
def admin(env):
    github = ControlledGitHub()
    github.accounts["createdb"] = GitHubIdentity(999174, "createdb")
    auth = AuthService(
        AuthConfig(harness.ORIGIN, "controlled", "controlled", bootstrap_github_id=9003),
        AuthStore(env.control.database_path, clock=env.clock),
        github=github,
    )
    app = FastAPI()
    auth.install(app)
    with TestClient(app, base_url=harness.ORIGIN, headers=harness.headers(env, ADMIN)) as client:
        yield client, auth.store


def patch(admin, owner=OWNER, **changes):
    response = admin[0].patch(f"/api/admin/members/{owner}", json=changes)
    assert response.status_code == 200, response.text
    return response.json()["member"]


def site_limits(service, **changes):
    settings = json.loads(json.dumps(DEFAULT_LIMITS))
    settings.update(changes)
    service.set_limits(settings)
    return settings


def assert_released(service):
    assert service.usage(OWNER)["usage"]["reservedBytes"] == 0
    assert service.usage(OWNER)["usage"]["reservedFiles"] == 0
    with service.directory(OWNER) as descriptor:
        import os

        assert not any(name.endswith(".part") for name in os.listdir(descriptor))


def test_member_page_and_combined_save_are_isolated_and_audited(admin, env, monkeypatch):
    client, store = admin

    def no_private_libraries(*args, **kwargs):
        pytest.fail("member pagination must not open any private knowledge library")

    monkeypatch.setattr(env.kb, "connection", no_private_libraries)
    rows, offset = [], 0
    while offset is not None:
        response = client.get("/api/admin/members", params=dict(limit=2, offset=offset))
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        page = response.json()
        rows.extend(page["members"])
        offset = page["next_offset"]
    assert len({row["user_id"] for row in rows}) == len(rows)
    assert all(
        (row[FIELDS[0]], row[FIELDS[1]])
        == (DEFAULT_LIMITS["accountBytes"], DEFAULT_LIMITS["accountFiles"])
        for row in rows
    )
    before = store.require_active_member(OTHER).public()
    result = patch(
        admin,
        daily_generation_limit=23,
        active_job_limit=3,
        local_file_bytes_limit=2048,
        local_file_count_limit=7,
    )
    assert [result[key] for key in ("daily_generation_limit", "active_job_limit", *FIELDS)] == [
        23,
        3,
        2048,
        7,
    ]
    listed = client.get("/api/admin/members").json()["members"]
    assert next(row for row in listed if row["user_id"] == OWNER)[FIELDS[0]] == 2048
    assert store.require_active_member(OTHER).public() == before
    assert patch(admin, local_file_count_limit=8)[FIELDS[0]] == 2048
    result = patch(admin, local_file_bytes_limit=4096)
    assert result[FIELDS[0]] == 4096 and result[FIELDS[1]] == 8
    patch(admin, local_file_bytes_limit=4096)
    with store.connection() as db:
        actions = db.execute(
            "SELECT action,result FROM wb_auth_audit WHERE actor_user_id=? AND target_user_id=? "
            "ORDER BY rowid",
            (ADMIN, OWNER),
        ).fetchall()
    assert actions[-4:] == [
        ("member.limits.update", "success"),
        ("member.limits.update", "success"),
        ("member.limits.update", "success"),
        ("member.update", "unchanged"),
    ]
    assert client.get("/api/session", headers=harness.headers(env, OWNER)).status_code == 200


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [None, 0, -1, True, "123", 1.5, 2**63])
def test_upload_overrides_reject_invalid_values_atomically(admin, field, value):
    response = admin[0].patch(
        f"/api/admin/members/{OWNER}", json={field: value, "daily_generation_limit": 99}
    )
    assert response.status_code == 422
    member = admin[1].require_active_member(OWNER)
    assert member.daily_generation_limit == 10


@pytest.mark.parametrize(
    "field", ["role", "is_admin", "status", "daily_generation_limit", "active_job_limit"]
)
def test_existing_member_fields_still_reject_null(admin, field):
    response = admin[0].patch(
        f"/api/admin/members/{OWNER}", json={field: None, "local_file_count_limit": 3}
    )
    assert response.status_code == 422
    assert (
        next(
            row
            for row in admin[0].get("/api/admin/members").json()["members"]
            if row["user_id"] == OWNER
        )[FIELDS[1]]
        == DEFAULT_LIMITS["accountFiles"]
    )


def test_admin_auth_csrf_and_missing_member_are_preserved(admin, env):
    client = admin[0]
    url = f"/api/admin/members/{OWNER}"
    assert (
        client.patch(url, json={FIELDS[0]: 10}, headers=harness.headers(env, OWNER)).status_code
        == 403
    )
    assert (
        client.patch(url, json={FIELDS[0]: 10}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    )
    assert client.patch(url, json={"unknown_limit": 1}).status_code == 422
    assert client.patch(f"/api/admin/members/{uuid4()}", json={FIELDS[0]: 10}).status_code == 404


def test_creation_snapshot_registration_and_invitation_keep_existing_unlogged_members(admin, files):
    client, store = admin
    service = files[1]
    initial_a = site_limits(service, accountBytes=1000, accountFiles=10)
    with TestClient(client.app, base_url=harness.ORIGIN) as new_client:
        registered = new_client.post(
            "/auth/local/register",
            json=dict(username="CreatedA", password="created-A-password-12345"),
            headers={"Origin": harness.ORIGIN},
        )
        assert registered.status_code == 201, registered.text
        a = registered.json()["member"]["user_id"]
    initial_b = site_limits(service, accountBytes=2000, accountFiles=20)
    initial_b["singleFileBytes"]["txt"] = 777
    service.set_limits(initial_b)
    resolved = client.post("/api/admin/members/resolve", json=dict(github_login="createdb"))
    assert resolved.status_code == 200, resolved.text
    admitted = client.post(
        "/api/admin/members", json=dict(confirmation_token=resolved.json()["confirmation_token"])
    )
    assert admitted.status_code == 200, admitted.text
    b = admitted.json()["member"]["user_id"]
    with store.connection() as db:
        assert (
            db.execute(
                "SELECT last_login_at FROM wb_auth_members WHERE user_id=?", (b,)
            ).fetchone()[0]
            is None
        )
        assert db.execute(
            "SELECT local_file_bytes_limit,local_file_count_limit FROM wb_auth_members WHERE user_id=?",
            (a,),
        ).fetchone() == (1000, 10)
        assert db.execute(
            "SELECT local_file_bytes_limit,local_file_count_limit FROM wb_auth_members WHERE user_id=?",
            (b,),
        ).fetchone() == (2000, 20)
    assert service.limits(a) == initial_b | dict(accountBytes=1000, accountFiles=10)
    assert service.limits(b) == initial_b
    assert service.limits(OWNER)["accountBytes"] == DEFAULT_LIMITS["accountBytes"]
    latest = site_limits(service, accountBytes=3000, accountFiles=30)
    assert service.limits(a) == latest | dict(accountBytes=1000, accountFiles=10)
    assert service.limits(b) == latest | dict(accountBytes=2000, accountFiles=20)
    saved = patch(
        admin,
        owner=a,
        local_file_bytes_limit=4444,
        local_file_count_limit=44,
        daily_generation_limit=17,
    )
    assert (saved[FIELDS[0]], saved[FIELDS[1]]) == (4444, 44)
    assert service.limits(a) == latest | dict(accountBytes=4444, accountFiles=44)
    assert service.limits(b) == latest | dict(accountBytes=2000, accountFiles=20)
    assert service.limits() == latest
    # Re-admitting an existing identity after changing defaults must not reset it.
    resolved = client.post("/api/admin/members/resolve", json=dict(github_login="createdb"))
    assert (
        client.post(
            "/api/admin/members",
            json=dict(confirmation_token=resolved.json()["confirmation_token"]),
        ).status_code
        == 200
    )
    assert service.limits(b)["accountBytes"] == 2000
    # Its first OAuth login after defaults changed must preserve the invited values.
    from test_workbench_auth import login

    with TestClient(client.app, base_url=harness.ORIGIN, follow_redirects=False) as first_browser:
        login(first_browser, client.app.state.workbench_auth.github, "createdb")
        assert first_browser.get("/api/session").status_code == 200
    assert service.limits(b)["accountBytes"] == 2000
    assert service.limits(b)["accountFiles"] == 20
    assert initial_a["accountFiles"] == 10


@pytest.mark.parametrize(
    "field,error", [(FIELDS[0], "account_bytes_exceeded"), (FIELDS[1], "account_files_exceeded")]
)
def test_member_capacity_rejects_new_content_but_keeps_original_read_and_dedup(
    admin, files, field, error
):
    client, service = files[:2]
    raw = SAMPLE.encode()
    patch(admin, **{field: len(raw) if field == FIELDS[0] else 1})
    key = str(uuid4())
    file = ready(files, key=key)
    patch(admin, **{field: 1})
    assert (
        client.get(
            f"/api/agent/local-files/{file['fileId']}/original", params=dict(sessionId=files[-1])
        ).content
        == raw
    )
    assert service.content(OWNER, file["fileId"], session_id=files[-1])["segments"]
    service.bind(OWNER, file["fileId"], dict(scope="global"))
    for duplicate_key in (key, str(uuid4())):
        repeated = upload(files, key=duplicate_key)
        assert repeated.status_code == 202 and repeated.json()["reused"]
        assert repeated.json()["file"]["fileId"] == file["fileId"]
    denied = upload(files, text="distinct new content")
    assert denied.status_code == 413 and denied.json()["detail"]["code"] == error
    assert service.usage(OWNER)["usage"]["files"] == 1
    assert_released(service)


@pytest.mark.parametrize(
    "field,error", [(FIELDS[0], "account_bytes_exceeded"), (FIELDS[1], "account_files_exceeded")]
)
def test_accepted_member_limit_snapshot_survives_lowering_during_transfer(
    admin, files, field, error
):
    service = files[1]
    ready(files)
    raw = b"new transfer content"
    patch(admin, **{field: 10000 if field == FIELDS[0] else 2})
    admission = service.begin(
        OWNER,
        "second.txt",
        "text/plain",
        str(uuid4()),
        dict(scope="session", sessionId=files[-1]),
        len(raw),
    )
    with service.directory(OWNER) as descriptor:
        import os

        fd = os.open(
            admission["uploadId"] + ".part",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=descriptor,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
    patch(admin, **{field: 1})
    try:
        result = service.finish(OWNER, admission, hashlib.sha256(raw).hexdigest(), len(raw))
        assert result["file"]["byteLength"] == len(raw)
    finally:
        service.abort(OWNER, admission)
    assert service.usage(OWNER)["usage"]["files"] == 2
    denied = upload(files, text="new request after lowering")
    assert denied.status_code == 413 and denied.json()["detail"]["code"] == error
    assert_released(service)


def test_member_reservations_concurrent_finish_and_idempotent_retry_snapshot(admin, files):
    service = files[1]
    patch(admin, local_file_bytes_limit=100, local_file_count_limit=1)
    admissions = []
    for index in range(2):
        raw = f"new concurrent content {index}".encode()
        request = service.begin(
            OWNER,
            f"new-{index}.txt",
            "text/plain",
            str(uuid4()),
            dict(scope="session", sessionId=files[-1]),
            len(raw),
        )
        import os

        with service.directory(OWNER) as descriptor:
            fd = os.open(
                request["uploadId"] + ".part",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=descriptor,
            )
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
        admissions.append((request, raw))
    usage = service.usage(OWNER)["usage"]
    assert usage["reservedFiles"] == 1 and usage["reservedBytes"] == sum(
        len(raw) for _, raw in admissions
    )

    def finish(item):
        request, raw = item
        try:
            return service.finish(OWNER, request, hashlib.sha256(raw).hexdigest(), len(raw))
        except Exception as exc:
            assert exc.status_code == 413 and exc.detail["code"] == "account_files_exceeded"
            return None
        finally:
            service.abort(OWNER, request)

    with ThreadPoolExecutor(2) as executor:
        assert sum(result is not None for result in executor.map(finish, admissions)) == 1
    assert_released(service)
    key = str(uuid4())
    patch(admin, local_file_count_limit=3)
    target = dict(scope="session", sessionId=files[-1])
    request = service.begin(OWNER, "retry.txt", "text/plain", key, target, 5)
    service.abort(OWNER, request)
    patch(admin, local_file_count_limit=1)
    retry = service.begin(OWNER, "retry.txt", "text/plain", key, target, 5)
    assert retry["limits"]["accountFiles"] == 3
    assert service.usage(OWNER)["usage"]["reservedFiles"] == 1
    service.abort(OWNER, retry)
    fresh = service.begin(OWNER, "retry.txt", "text/plain", str(uuid4()), target, 5)
    assert fresh["limits"]["accountFiles"] == 1
    assert service.usage(OWNER)["usage"]["reservedFiles"] == 0
    service.abort(OWNER, fresh)
    assert_released(service)


class QuietDispatcher:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass


def test_existing_v4_upgrade_and_normal_app_start_preserve_sessions_and_values(env):
    path = env.control.database_path
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER wb_auth_member_file_limits_insert")
        db.execute("DROP TRIGGER wb_auth_member_file_limits_update")
        db.execute("DELETE FROM wb_runtime_meta WHERE key='@local-files:member-limits:v2'")
        for field in FIELDS:
            db.execute(f"ALTER TABLE wb_auth_members DROP COLUMN {field}")
        db.execute("DELETE FROM wb_runtime_meta WHERE key='@local-files:member-limits:v1'")
        before = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in (
                "wb_auth_members",
                "wb_auth_sessions",
                "wb_auth_local_credentials",
                "wb_agent_meta",
            )
        }
    ControlPlaneStore(path, clock=env.clock)
    for table, rows in before.items():
        with closing(sqlite3.connect(path)) as db:
            actual = db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        assert (
            [row[:-2] for row in actual] == rows if table == "wb_auth_members" else actual == rows
        )
    config = WorkbenchConfig(harness.ORIGIN, path.parent, minimum_free_bytes=0)
    app = create_app(
        config=config,
        auth_config=AuthConfig(
            harness.ORIGIN, "controlled", "controlled", bootstrap_github_id=9003
        ),
        dispatcher_factory=QuietDispatcher,
        engine_client=object(),
        clock=env.clock,
    )
    with TestClient(app, base_url=harness.ORIGIN, headers=harness.headers(env, ADMIN)) as client:
        assert client.get("/api/session").status_code == 200
        member = next(
            row
            for row in client.get("/api/admin/members").json()["members"]
            if row["user_id"] == OWNER
        )
        assert (member[FIELDS[0]], member[FIELDS[1]]) == (
            DEFAULT_LIMITS["accountBytes"],
            DEFAULT_LIMITS["accountFiles"],
        )
        response = client.patch(
            f"/api/admin/members/{OWNER}", json={FIELDS[0]: 12345, FIELDS[1]: 4}
        )
        assert response.status_code == 200, response.text
        effective = client.get(
            "/api/agent/local-files/limits", headers=harness.headers(env, OWNER)
        ).json()["limits"]
        assert effective["accountBytes"] == 12345 and effective["accountFiles"] == 4
    verify_control_plane_v4(path)
    before_bytes = path.read_bytes()
    ControlPlaneStore(path, clock=env.clock)
    assert path.read_bytes() == before_bytes
    stored = AuthStore(path).list_members(ADMIN)["members"]
    member = next(row for row in stored if row["user_id"] == OWNER)
    assert member[FIELDS[0]] == 12345 and member[FIELDS[1]] == 4


def test_v1_upgrade_freezes_mixed_effective_values_for_disabled_and_never_logged_members(
    admin, files, env
):
    service = files[1]
    site_limits(service, accountBytes=1717, accountFiles=17)
    with env.control.transaction() as db:
        db.execute("DROP TRIGGER wb_auth_member_file_limits_insert")
        db.execute("DROP TRIGGER wb_auth_member_file_limits_update")
        db.execute("DELETE FROM wb_runtime_meta WHERE key='@local-files:member-limits:v2'")
        db.execute(
            "UPDATE wb_auth_members SET local_file_bytes_limit=55,local_file_count_limit=NULL,last_login_at=NULL WHERE user_id=?",
            (OWNER,),
        )
        db.execute(
            "UPDATE wb_auth_members SET local_file_bytes_limit=NULL,local_file_count_limit=4,status='disabled',last_login_at=NULL WHERE user_id=?",
            (OTHER,),
        )
        db.execute(
            "UPDATE wb_auth_members SET local_file_bytes_limit=NULL,local_file_count_limit=NULL WHERE user_id=?",
            (ADMIN,),
        )
    ControlPlaneStore(env.control.database_path, clock=env.clock)
    assert service.limits(OWNER) == DEFAULT_LIMITS | dict(accountBytes=55, accountFiles=17)
    assert service.limits(OTHER) == DEFAULT_LIMITS | dict(accountBytes=1717, accountFiles=4)
    assert service.limits(ADMIN) == DEFAULT_LIMITS | dict(accountBytes=1717, accountFiles=17)
    site_limits(service, accountBytes=9999, accountFiles=99)
    ControlPlaneStore(env.control.database_path, clock=env.clock)
    assert service.limits(OWNER)["accountFiles"] == 17
    assert service.limits(OTHER)["accountBytes"] == 1717
    with env.control.connection() as db:
        assert db.execute(
            "SELECT status,last_login_at FROM wb_auth_members WHERE user_id=?", (OTHER,)
        ).fetchone()[:] == ("disabled", None)
        assert (
            db.execute(
                "SELECT count(*) FROM wb_auth_members WHERE local_file_bytes_limit IS NULL OR local_file_count_limit IS NULL"
            ).fetchone()[0]
            == 0
        )
    with pytest.raises(sqlite3.IntegrityError):
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_auth_members SET local_file_bytes_limit=NULL WHERE user_id=?", (OWNER,)
            )


@pytest.mark.parametrize("entry", ["bootstrap", "manage"])
def test_both_offline_local_admin_creation_entries_snapshot_defaults(files, env, entry):
    from research_workbench.auth.local_admin import manage_local_admin
    from research_workbench.local_admin import bootstrap

    service = files[1]
    site_limits(service, accountBytes=3456, accountFiles=34)
    path = env.control.database_path
    output = path.parent / (entry + "-admin-password.txt")
    if entry == "bootstrap":
        result = bootstrap(database=path, password_file=output, username="CreatedCliAdmin")
        user_id = result["user_id"]
    else:
        result = manage_local_admin(path.parent, "CreatedCliAdmin", password_out=output)
        user_id = result["userId"]
    assert service.limits(user_id) == DEFAULT_LIMITS | dict(accountBytes=3456, accountFiles=34)
    site_limits(service, accountBytes=4567, accountFiles=45)
    assert service.limits(user_id)["accountBytes"] == 3456
    assert service.limits(user_id)["accountFiles"] == 34
    with env.control.connection() as db:
        assert (
            db.execute(
                "SELECT last_login_at FROM wb_auth_members WHERE user_id=?", (user_id,)
            ).fetchone()[0]
            is None
        )
