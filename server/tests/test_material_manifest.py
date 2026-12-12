"""Real-cookie, real-SQLite offline confirmation and consumption security tests."""

import copy
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_project_evidence as pins
from fastapi import HTTPException, Request

from research_workbench.agent_runtime.sse import AgentRuntimeError
from research_workbench.agent_skills.material_manifest import (
    ManifestWriterContext,
    MaterialManifestStore,
)
from research_workbench.agent_skills.material_manifest_api import build_material_manifest_router
from research_workbench.agent_storage import apply_report_cold_archive, purge_deleted_report
from research_workbench.auth.security import cookie, fingerprint
from research_workbench.public_content_source import PublicSourceResolver
from research_workbench.research_contracts import compute_manifest_digest

env, evidence, no_network = pins.env, pins.evidence, pins.no_network
OWNER, OTHER, ADMIN, VIEWER = pins.OWNER, pins.OTHER, pins.ADMIN, pins.VIEWER


@pytest.fixture
def manifests(evidence, env):
    def member(request: Request):
        token = cookie(request, "__Host-workbench_session")
        with env.control.connection() as db:
            row = db.execute(
                "SELECT user_id FROM wb_auth_sessions WHERE token_hash=?",
                (fingerprint(token or ""),),
            ).fetchone()
        return env.members[row[0]] if row else None

    runtime = SimpleNamespace(
        authenticate=evidence.store.authenticate,
        service=SimpleNamespace(
            kb_store=env.kb,
            ledger=evidence.store.ledger,
            control_store=env.control,
        ),
    )
    router = build_material_manifest_router(
        runtime_router=runtime,
        member_dependency=member,
        research_store=env.research,
        public_resolver=PublicSourceResolver(evidence.static),
        clock=env.clock,
    )
    evidence.client.app.include_router(router)
    evidence.manifests = router.service
    evidence.session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    return evidence


def selection(item, use="public_lookup"):
    return dict(evidenceId=item["id"], pinnedRevision=item["pinnedRevision"], expectedUse=use)


def create(manifests, items=None, *, owner=OWNER, session=None, **patch):
    items = [selection(pins.pin(manifests))] if items is None else items
    body = (
        dict(
            projectId=manifests.env.studies[OWNER],
            query="public research question",
            days=7,
            selections=items,
            mode="deep_research",
        )
        | patch
    )
    return pins.call(
        manifests,
        "POST",
        f"/api/agent/sessions/{session or manifests.session}/material-manifests",
        owner=owner,
        json=body,
    )


def draft(manifests, *args, **kwargs):
    response = create(manifests, *args, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


def read(manifests, view, **kwargs):
    return pins.call(manifests, "GET", f"/api/agent/material-manifests/{view['id']}", **kwargs)


def gate(
    manifests, view, *, consume=False, digest=None, revision=None, key="confirm-once", epoch=1
):
    env = manifests.env
    with manifests.manifests.writer_transaction(
        owner=OWNER, authz_version=epoch, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        context = dict(writer=writer, owner=OWNER)
        args = (
            view["id"],
            digest or view["manifest"]["digest"],
            revision if revision is not None else view["revision"],
        )
        method = (
            manifests.manifests.verify_manifest_before_consume
            if consume
            else manifests.manifests.confirm_manifest
        )
        return method(*args, **context) if consume else method(*args, key, **context)


def assert_conflict(action):
    with pytest.raises(HTTPException) as caught:
        action()
    assert caught.value.status_code == 409
    assert caught.value.detail["rebuildRequired"] is True


def test_phase_one_receipts_and_scope_never_copy_pdf_into_query(manifests, env):
    file_id, body = pins.local_source(env)
    private, public = pins.pin(manifests, **body), pins.pin(manifests)
    view = draft(manifests, [selection(private, "private_context"), selection(public)])
    assert view["state"] == "draft" and view["canConfirm"]
    assert view["manifest"]["query"] == "public research question"
    assert view["unsupported"] == [
        dict(
            evidenceId=private["id"],
            status="not_sent",
            reason="engine_materials_unsupported",
            consumedDigest=None,
            consumerStage=None,
        )
    ]
    assert all(r["status"] == "not_sent" for r in view["receipts"])
    gate(manifests, view)
    verified = gate(manifests, view, consume=True)
    eligible = [m for m in verified.manifest.materials if m.exclusionReason is None]
    assert [m.evidenceId for m in eligible] == [public["id"]]
    assert verified.manifest.query == "public research question"
    with env.kb.connection(OWNER) as db:
        dependencies = db.execute(
            "SELECT * FROM agent_research_dependencies WHERE target_kind='manifest'"
        ).fetchall()
        assert {r["source_key"] for r in dependencies} == {
            private["sourceKey"],
            public["sourceKey"],
        }
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert file_id not in verified.manifest.query


def test_local_skill_authorizes_only_fixed_locator_without_claiming_consumption(manifests, env):
    _, body = pins.local_source(env)
    item = pins.pin(manifests, **body)
    view = draft(manifests, [selection(item, "private_context")], mode="local_skill")
    assert view["unsupported"] == []
    gate(manifests, view)
    result = gate(manifests, view, consume=True)
    assert result.manifest.materials[0].locator.model_dump() == item["locator"]
    assert result.manifest.materials[0].exclusionReason is None
    assert result.receipts[0].status == "not_sent"
    assert result.receipts[0].reason == "local_consumption_pending"
    assert result.receipts[0].consumerStage == "local_skill"
    assert create(manifests, [selection(item)]).status_code == 422


def test_digest_same_inputs_different_order_and_server_ids(manifests):
    one = pins.pin(manifests)
    two = pins.pin(manifests, sourceKey="arxiv:2610.35869")
    a = draft(manifests, [selection(one), selection(two)])
    b = draft(manifests, [selection(two), selection(one)])
    assert a["id"] != b["id"]
    assert a["manifest"]["digest"] == b["manifest"]["digest"]
    for field, value in [
        ("query", "other"),
        ("days", 8),
        ("revision", 2),
        ("authzVersion", 2),
        ("mode", "local_skill"),
        ("ownerId", OTHER),
        ("projectId", "other"),
        ("sessionId", "other"),
    ]:
        changed = copy.deepcopy(a["manifest"])
        changed[field] = value
        assert compute_manifest_digest(changed) != a["manifest"]["digest"]
    for field, value in [
        ("pinnedRevision", "v3"),
        ("sourceKey", "other"),
        ("contentDigest", "b" * 64),
        ("expectedUse", "private_context"),
        ("locator", pins.LOCATOR | {"page": 2}),
        ("selected", False),
    ]:
        changed = copy.deepcopy(a["manifest"])
        changed["materials"][0][field] = value
        assert compute_manifest_digest(changed) != a["manifest"]["digest"]


def test_idempotent_confirmation_concurrency_replay_and_zero_charges(manifests, env):
    view = draft(manifests)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: gate(manifests, view), range(2)))
    assert results[0] == results[1]
    assert results[0].state == "confirmed"
    assert gate(manifests, view) == results[0]
    assert_conflict(lambda: gate(manifests, view, digest="a" * 64))
    assert_conflict(lambda: gate(manifests, view, revision=2))
    assert_conflict(lambda: gate(manifests, view, key="another-key"))
    another = draft(manifests)
    assert_conflict(lambda: gate(manifests, another))
    assert_conflict(lambda: gate(manifests, another, consume=True))
    with env.control.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM wb_agent_usage_ledger").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM wb_agent_calls").fetchone()[0] == 0


@pytest.mark.parametrize("consume", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "query",
        "revision",
        "authz",
        "source_version",
        "local_version",
        "local_digest",
        "local_permission",
        "deleted",
        "blocked",
        "unlink",
        "expired",
        "cold",
        "purged",
        "revoked",
        "dependencies",
    ],
)
def test_drift_rejected_at_both_gates(manifests, env, consume, change):
    if change in {"expired", "cold", "purged"}:
        source = pins.report_source(manifests, env)
        file_id = None
    else:
        file_id, source = pins.local_source(env)
    item = pins.pin(manifests, **source)
    view = draft(manifests, [selection(item, "private_context")])
    if consume:
        gate(manifests, view)
    epoch = 1
    if change in {"digest", "query", "revision"}:
        with env.kb.transaction(OWNER) as db:
            if change == "digest":
                db.execute("UPDATE agent_material_manifests SET digest=?", ("f" * 64,))
            elif change == "revision":
                db.execute("UPDATE agent_material_manifests SET revision=2")
            else:
                db.execute(
                    "UPDATE agent_material_manifests SET body_json=json_set(body_json,'$.query','tampered')"
                )
    elif change == "authz":
        epoch = 2
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_members SET authz_version=2 WHERE user_id=?", (OWNER,))
        env.tokens[OWNER] = env.control.create_v4_session(OWNER)
        env.members[OWNER] = replace(env.members[OWNER], authz_version=2)
    elif change in {
        "source_version",
        "local_version",
        "local_digest",
        "local_permission",
        "deleted",
        "blocked",
        "dependencies",
    }:
        with env.kb.transaction(OWNER) as db:
            if change == "source_version":
                db.execute("UPDATE kb_sources SET source_version='v2'")
            elif change == "local_version":
                db.execute("UPDATE local_files SET parse_version='parse-v2'")
            elif change == "local_digest":
                db.execute("UPDATE local_files SET sha256=?", ("f" * 64,))
            elif change == "local_permission":
                db.execute("DELETE FROM local_file_bindings")
            elif change == "dependencies":
                db.execute("DELETE FROM agent_research_dependencies")
            else:
                db.execute("UPDATE kb_sources SET state=?", (change,))
    elif change == "unlink":
        assert (
            pins.call(
                manifests,
                "DELETE",
                pins.endpoint(env) + "/" + item["id"],
                headers={"If-Match": "1"},
            ).status_code
            == 204
        )
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute("SELECT state FROM agent_material_manifests").fetchone()[0] == "revoked"
            )
    elif change == "revoked":
        env.kb._record_revocation(OWNER, "local_file", file_id)
    elif change == "purged":
        purge_deleted_report(env.kb, OWNER, item["sourceKey"], now=env.clock())
    else:
        env.clock.now += 30 * 86400
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() + 3600,))
        if change == "cold":
            apply_report_cold_archive(env.kb, OWNER, item["sourceKey"], now=env.clock())
    assert_conflict(lambda: gate(manifests, view, consume=consume, epoch=epoch))
    result = read(manifests, view)
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "revoked"
    assert result.json()["manifest"] is None and not result.json()["canConfirm"]
    assert "tampered" not in result.text
    with env.kb.connection(OWNER) as db:
        body = db.execute("SELECT body_json FROM agent_material_manifests").fetchone()[0]
        assert "public research question" not in body and item["sourceKey"] not in body


@pytest.mark.parametrize("owner", [OTHER, ADMIN, VIEWER])
def test_other_accounts_including_admin_cannot_read_private_manifests(manifests, owner):
    view = draft(manifests)
    assert read(manifests, view, owner=owner).status_code == 404
    expected = 403 if owner == VIEWER else 404
    assert create(manifests, [], owner=owner).status_code == expected


def test_viewer_own_project_write_and_cross_project_evidence_session(manifests, env):
    session = env.kb.create_session(VIEWER, study_id=env.studies[VIEWER])
    assert (
        create(
            manifests, [], owner=VIEWER, session=session, projectId=env.studies[VIEWER]
        ).status_code
        == 403
    )
    project = pins.second_project(env)
    other_pin = pins.pin(manifests, project)
    assert create(manifests, [selection(other_pin)]).status_code == 404
    assert create(manifests, [], projectId=project).status_code == 404
    assert create(manifests, [], session=str(uuid4())).status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        dict(ownerId=OWNER),
        dict(days=True),
        dict(days=0),
        dict(query=" "),
        dict(mode="private_materials"),
        dict(selections=[dict(evidenceId="no", pinnedRevision="v1", expectedUse="bad")]),
    ],
)
def test_strict_inputs(manifests, patch):
    assert create(manifests, [], **patch).status_code == 422


def test_auth_sessions_csrf_epoch_member_and_deleted_context(manifests, env):
    view = draft(manifests)
    path = f"/api/agent/material-manifests/{view['id']}"
    assert manifests.client.get(path).status_code == 401
    assert read(manifests, view, params={"ownerId": OWNER}).status_code == 422
    body = dict(
        projectId=env.studies[OWNER], query="q", days=1, selections=[], mode="deep_research"
    )
    assert (
        pins.call(
            manifests,
            "POST",
            f"/api/agent/sessions/{manifests.session}/material-manifests",
            headers={"X-CSRF-Token": "forged"},
            json=body,
        ).status_code
        == 403
    )
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_members SET authz_version=2 WHERE user_id=?", (OWNER,))
    assert read(manifests, view).status_code == 401


@pytest.mark.parametrize("kind", ["member", "study", "session", "archived_session"])
def test_deleted_or_disabled_context_fail_closed(manifests, env, kind):
    view = draft(manifests)
    if kind in {"session", "archived_session"}:
        with env.kb.transaction(OWNER) as db:
            column = "deleted_at" if kind == "session" else "archived_at"
            db.execute(f"UPDATE agent_sessions SET {column}=?", (env.clock(),))
    else:
        with env.control.transaction() as db:
            if kind == "member":
                db.execute("UPDATE wb_auth_members SET status='disabled' WHERE user_id=?", (OWNER,))
            else:
                db.execute("DELETE FROM wb_research_studies WHERE id=?", (env.studies[OWNER],))
    assert read(manifests, view).status_code == (403 if kind == "member" else 404)


def test_privacy_replay_erases_snapshot_before_read(manifests, env):
    file_id, body = pins.local_source(env)
    private = pins.pin(manifests, **body)
    view = draft(
        manifests, [selection(private, "private_context")], query="private secret user query"
    )
    env.kb._record_revocation(OWNER, "local_file", file_id)
    with env.kb.connection(OWNER) as db:
        row = db.execute("SELECT * FROM agent_material_manifests").fetchone()
        assert row["state"] == "revoked"
        assert "private secret" not in row["body_json"]
        assert private["sourceKey"] not in row["body_json"]
        assert json.loads(row["body_json"])["materials"] == []
    assert read(manifests, view).json()["manifest"] is None


def test_confirmation_mutation_rolls_back_with_callers_transaction(manifests, env):
    view = draft(manifests)
    with (
        pytest.raises(RuntimeError),
        manifests.manifests.writer_transaction(
            owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
        ) as writer,
    ):
        manifests.manifests.confirm_manifest(
            view["id"],
            view["manifest"]["digest"],
            1,
            "transaction",
            writer=writer,
            owner=OWNER,
        )
        writer.db.execute(
            "UPDATE agent_sessions SET title='business rollback' WHERE session_id=?",
            (manifests.session,),
        )
        writer.control.execute(
            "UPDATE wb_research_studies SET name='control rollback' WHERE id=?",
            (env.studies[OWNER],),
        )
        raise RuntimeError("later tool creation failed")
    assert read(manifests, view).json()["state"] == "draft"
    with env.kb.connection(OWNER) as db, env.control.connection() as control:
        assert (
            db.execute(
                "SELECT title FROM agent_sessions WHERE session_id=?", (manifests.session,)
            ).fetchone()[0]
            != "business rollback"
        )
        assert (
            control.execute(
                "SELECT name FROM wb_research_studies WHERE id=?", (env.studies[OWNER],)
            ).fetchone()[0]
            != "control rollback"
        )


def test_stale_pin_duplicate_selection_and_expired_session(manifests, env):
    item = pins.pin(manifests)
    selected = selection(item)
    assert create(manifests, [selected | {"pinnedRevision": "v3"}]).status_code == 409
    assert create(manifests, [selected, selected]).status_code == 422
    view = draft(manifests, [selected])
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() - 1,))
    assert read(manifests, view).status_code == 401


@pytest.mark.parametrize("consume", [False, True])
def test_revocation_during_resolution_never_confirms_cached_snapshot(
    manifests, env, monkeypatch, consume
):
    from research_workbench.agent_skills.material_manifest import revoke_manifests

    item = pins.pin(manifests)
    view = draft(manifests, [selection(item)])
    if consume:
        gate(manifests, view)
    original = manifests.manifests.resolver.resolve

    def resolve_then_revoke(owner, project, db, control, source, revision, locator):
        projection = original(owner, project, db, control, source, revision, locator)
        revoke_manifests(db, {source})
        return projection

    monkeypatch.setattr(manifests.manifests.resolver, "resolve", resolve_then_revoke)
    assert_conflict(lambda: gate(manifests, view, consume=consume))
    result = read(manifests, view)
    assert result.status_code == 200 and result.json()["manifest"] is None
    assert result.json()["state"] == "revoked"


def test_gates_require_owner_writer_transaction_and_valid_request_key(manifests, env):
    view = draft(manifests)
    for key in ("", "contains space", "a" * 129):
        with pytest.raises(HTTPException) as caught:
            gate(manifests, view, key=key)
        assert caught.value.status_code == 422
    with env.kb.connection(OWNER) as db:
        with pytest.raises(ValueError, match="writer transaction"):
            db.execute("BEGIN")
            try:
                with manifests.manifests.writer_transaction(
                    owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
                ):
                    pytest.fail("a deferred read transaction must not yield a writer capability")
            finally:
                db.rollback()


def writer_call(service, view, writer, *, consume=False, owner=OWNER, key="writer-context"):
    args = (view["id"], view["manifest"]["digest"], view["revision"])
    if consume:
        return service.verify_manifest_before_consume(*args, writer=writer, owner=owner)
    return service.confirm_manifest(*args, key, writer=writer, owner=owner)


def test_controlled_writer_confirms_consumes_and_commits_business_writes(manifests, env):
    view = draft(manifests)
    service = manifests.manifests
    with service.writer_transaction(
        owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        assert writer.active and writer.db.in_transaction and writer.control.in_transaction
        assert service._database_matches(
            writer.db, env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
        )
        assert service._database_matches(writer.control, env.control.database_path)
        confirmed = writer_call(service, view, writer)
        assert confirmed == writer_call(service, view, writer)
        assert writer_call(service, view, writer, consume=True).state == "confirmed"
        writer.db.execute(
            "UPDATE agent_sessions SET title='business commit' WHERE session_id=?",
            (manifests.session,),
        )
        writer.control.execute(
            "UPDATE wb_research_studies SET name='control commit' WHERE id=?", (env.studies[OWNER],)
        )
    assert not writer.active
    with env.kb.connection(OWNER) as db, env.control.connection() as control:
        assert (
            db.execute(
                "SELECT title FROM agent_sessions WHERE session_id=?", (manifests.session,)
            ).fetchone()[0]
            == "business commit"
        )
        assert (
            control.execute(
                "SELECT name FROM wb_research_studies WHERE id=?", (env.studies[OWNER],)
            ).fetchone()[0]
            == "control commit"
        )
        assert db.execute("SELECT state FROM agent_material_manifests").fetchone()[0] == "confirmed"


@pytest.mark.parametrize("consume", [False, True])
def test_unissued_read_transaction_handles_and_external_control_rejected(manifests, env, consume):
    view = draft(manifests)
    service = manifests.manifests
    if consume:
        gate(manifests, view)
    with env.kb.connection(OWNER) as db, closing(sqlite3.connect(":memory:")) as external:
        db.execute("BEGIN")
        external.execute("BEGIN")
        try:
            assert db.in_transaction and external.in_transaction
            unsigned = SimpleNamespace(db=db, control=external, owner=OWNER, active=True)
            with pytest.raises(ValueError, match="service-issued"):
                writer_call(service, view, unsigned, consume=consume)
        finally:
            db.rollback()
    with service.writer_transaction(
        owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        with closing(sqlite3.connect(env.control.database_path)) as external:
            external.execute("BEGIN")
            forged = ManifestWriterContext(service, replace(writer._lease, control=external))
            for unsigned in (forged, copy.copy(writer)):
                with pytest.raises(ValueError, match="service-issued"):
                    writer_call(service, view, unsigned, consume=consume)


@pytest.mark.parametrize("consume", [False, True])
def test_closed_cross_owner_and_cross_service_contexts_rejected(manifests, env, consume):
    view = draft(manifests)
    service = manifests.manifests
    if consume:
        gate(manifests, view)
    runtime = SimpleNamespace(
        authenticate=service.authenticate,
        service=SimpleNamespace(kb_store=env.kb, control_store=env.control, ledger=service.ledger),
    )
    another = MaterialManifestStore(runtime, env.research, service.resolver, clock=env.clock)
    with service.writer_transaction(
        owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        with pytest.raises(ValueError, match="owner"):
            writer_call(service, view, writer, consume=consume, owner=OTHER)
        with pytest.raises(ValueError, match="service-issued"):
            writer_call(another, view, writer, consume=consume)
    assert not writer.active
    with pytest.raises(ValueError, match="service-issued"):
        writer_call(service, view, writer, consume=consume)
    with service.writer_transaction(
        owner=OTHER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OTHER])
    ) as other:
        with pytest.raises(HTTPException) as caught:
            writer_call(service, view, other, consume=consume, owner=OTHER)
        assert caught.value.status_code == 404


def test_factory_rejects_an_external_control_database(manifests, env, monkeypatch, tmp_path):
    service = manifests.manifests

    @contextmanager
    def external_transaction():
        with closing(sqlite3.connect(tmp_path / "external-control.sqlite3")) as external:
            external.execute("BEGIN IMMEDIATE")
            try:
                yield external
            finally:
                external.rollback()

    monkeypatch.setattr(service.control, "transaction", external_transaction)
    with pytest.raises(ValueError, match="database mismatch"):
        with service.writer_transaction(
            owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
        ):
            pytest.fail("the service must not issue a context for a different control DB")
    assert not service._MaterialManifestStore__writers


@pytest.mark.parametrize("database", ["kb", "control"])
def test_writer_database_identity_rechecked_at_each_gate(manifests, env, monkeypatch, database):
    view = draft(manifests)
    service = manifests.manifests
    with service.writer_transaction(
        owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        with monkeypatch.context() as patch:
            if database == "kb":
                patch.setattr(service.kb, "data_dir", service.kb.data_dir / "unexpected")
            else:
                patch.setattr(
                    service.control,
                    "database_path",
                    service.control.database_path.parent / "unexpected.sqlite3",
                )
            with pytest.raises(ValueError, match="transaction"):
                writer_call(service, view, writer)


@pytest.mark.parametrize("database", ["db", "control"])
def test_writer_cannot_be_committed_or_restarted_by_caller(manifests, env, database):
    view = draft(manifests)
    service = manifests.manifests
    with service.writer_transaction(
        owner=OWNER, authz_version=1, auth_session_hash=fingerprint(env.tokens[OWNER])
    ) as writer:
        connection = getattr(writer, database)
        for action in (connection.commit, connection.rollback):
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                action()
        assert connection.in_transaction and writer.active
        writer_call(service, view, writer)
        assert writer_call(service, view, writer, consume=True).state == "confirmed"


@pytest.mark.parametrize("consume", [False, True])
def test_expired_credentials_are_401_but_old_manifest_with_new_credentials_is_409(
    manifests, env, consume
):
    view = draft(manifests)
    if consume:
        gate(manifests, view)
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_members SET authz_version=2 WHERE user_id=?", (OWNER,))
    with pytest.raises(AgentRuntimeError) as caught:
        gate(manifests, view, consume=consume)
    assert caught.value.status_code == 401
    env.tokens[OWNER] = env.control.create_v4_session(OWNER)
    assert_conflict(lambda: gate(manifests, view, consume=consume, epoch=2))


def test_unlink_erases_all_manifest_content_before_any_get_and_preserves_run_cascade(
    manifests, env
):
    _, private_source = pins.local_source(env)
    private = pins.pin(manifests, **private_source)
    remaining = pins.pin(
        manifests,
        sourceKey="arxiv:2610.35869",
        locator=pins.LOCATOR | {"section": "private-location-fragment"},
    )
    view = draft(
        manifests,
        [selection(private, "private_context"), selection(remaining)],
        query="private query that must be erased immediately",
    )
    gate(manifests, view, key="unlink-binding")
    with env.kb.transaction(OWNER) as db:
        original = json.loads(
            db.execute("SELECT body_json FROM agent_material_manifests").fetchone()[0]
        )
        binding = original["_confirmation"]
        for index in range(2):
            db.execute(
                "INSERT INTO agent_skill_runs(run_id,study_id,session_id,manifest_id,skill_key,workflow_version,state,phase,heartbeat_at,revision,request_key,checkpoint_json,created_at,updated_at) VALUES(?,?,?,?,'paper_reading','v1','completed',NULL,NULL,1,?,'{}',?,?)",
                (
                    f"unlink-run-{index}",
                    env.studies[OWNER],
                    manifests.session,
                    view["id"],
                    f"unlink-run-key-{index}",
                    env.clock(),
                    env.clock(),
                ),
            )
            for item in (private, remaining):
                db.execute(
                    "INSERT INTO agent_research_dependencies VALUES(?,'run',?,1)",
                    (item["sourceKey"], f"unlink-run-{index}"),
                )
    result = pins.call(
        manifests, "DELETE", pins.endpoint(env) + "/" + private["id"], headers={"If-Match": "1"}
    )
    assert result.status_code == 204
    # No manifest GET has happened: the committed representation itself is safe.
    with env.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM agent_material_manifests WHERE manifest_id=?", (view["id"],)
        ).fetchone()
        body = json.loads(row["body_json"])
        assert row["state"] == "revoked" and body["materials"] == []
        for fragment in (
            view["manifest"]["query"],
            private["sourceKey"],
            remaining["sourceKey"],
            private["locator"]["locationId"],
            "private-location-fragment",
            '"locator"',
            '"sourceKey"',
        ):
            assert fragment not in row["body_json"]
        assert body["_confirmation"] == binding
        assert body["receipts"] == [
            dict(
                evidenceId=remaining["id"],
                status="not_sent",
                reason="evidence_unlinked",
                consumedDigest=None,
                consumerStage=None,
            )
        ]
        runs = db.execute(
            "SELECT run_id,state,revision FROM agent_skill_runs ORDER BY run_id"
        ).fetchall()
        assert [tuple(run) for run in runs] == [(f"unlink-run-{i}", "revoked", 2) for i in range(2)]
        assert [
            tuple(edge)
            for edge in db.execute(
                "SELECT source_key,target_id,target_revision FROM agent_research_dependencies "
                "WHERE target_kind='run' ORDER BY target_id"
            )
        ] == [(remaining["sourceKey"], f"unlink-run-{i}", 2) for i in range(2)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
