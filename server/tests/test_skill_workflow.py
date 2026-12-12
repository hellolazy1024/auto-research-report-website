"""Real-cookie/SQLite stage, fencing, replay and privacy gates; model_calls = 0."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_material_manifest as mm
import test_project_evidence as pins
from fastapi import HTTPException, Request

from research_workbench.agent_skills.artifact_store import RunIdentity
from research_workbench.agent_skills.skill_run_api import build_skill_run_router
from research_workbench.agent_skills.workflow_runner import BillingUnknownError, StageResult
from research_workbench.agent_skills.workflow_specs import WORKFLOWS, workflow
from research_workbench.auth.security import cookie, fingerprint
from research_workbench.public_content_source import PublicSourceResolver
from research_workbench.research_contracts import CreateSkillRun

env, evidence, manifests, no_network = mm.env, mm.evidence, mm.manifests, mm.no_network
OWNER, OTHER, ADMIN, VIEWER = mm.OWNER, mm.OTHER, mm.ADMIN, mm.VIEWER


class FakeExecutor:
    model_calls = 0
    billable = False

    def __init__(self, *, slow=None, empty=None, unknown=None):
        self.calls, self.inputs = [], []
        self.slow, self.empty, self.unknown = slow, empty, unknown

    async def __call__(self, stage):
        self.calls.append(stage.stage.stageKey)
        self.inputs.append(stage)
        if self.slow == stage.stage.stageKey:
            await asyncio.sleep(1)
        if self.unknown == stage.stage.stageKey:
            raise BillingUnknownError()
        return StageResult(
            stage.stage.requiredOutputKind,
            "" if self.empty == stage.stage.stageKey else "offline artifact body",
        )


@pytest.fixture
def runs(manifests, env):
    def member(request: Request):
        token = cookie(request, "__Host-workbench_session")
        with env.control.connection() as db:
            row = db.execute(
                "SELECT user_id FROM wb_auth_sessions WHERE token_hash=?",
                (fingerprint(token or ""),),
            ).fetchone()
        return env.members[row[0]] if row else None

    runtime = SimpleNamespace(
        authenticate=manifests.store.authenticate,
        service=SimpleNamespace(
            kb_store=env.kb,
            ledger=manifests.store.ledger,
            control_store=env.control,
        ),
    )
    router = build_skill_run_router(
        runtime_router=runtime,
        member_dependency=member,
        research_store=env.research,
        public_resolver=PublicSourceResolver(manifests.static),
        clock=env.clock,
        defer_execution=True,
    )
    manifests.client.app.include_router(router)
    manifests.runs, manifests.runner = router.service, router.runner
    manifests.events_endpoint = next(
        route.endpoint for route in router.routes if route.path.endswith("/events")
    )
    manifests.actor = RunIdentity(OWNER, 1, fingerprint(env.tokens[OWNER]))
    return manifests


def manifest(runs, *, items=None, **patch):
    view = mm.draft(runs, items=items, mode="local_skill", **patch)
    mm.gate(runs, view, key="confirm-" + str(uuid4()))
    return view


def create(runs, *, skill="paper_reading", view=None, key=None, **patch):
    view = view or manifest(runs)
    body = (
        dict(
            skillKey=skill,
            workflowVersion="v1",
            manifestId=view["id"],
            requestKey=key or str(uuid4()),
        )
        | patch
    )
    response = pins.call(runs, "POST", f"/api/agent/sessions/{runs.session}/skill-runs", json=body)
    assert response.status_code == 202, response.text
    return response.json(), body


def get(runs, run, **kwargs):
    return pins.call(runs, "GET", f"/api/agent/skill-runs/{run['id']}", **kwargs)


def execute(runs, run, executor=None):
    executor = executor or FakeExecutor()
    runs.runner.executor = executor
    asyncio.run(runs.runner.execute(runs.actor, run["id"]))
    assert executor.model_calls == 0
    return get(runs, run).json(), executor


def conflict(action, code):
    with pytest.raises(HTTPException) as caught:
        action()
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == code


@pytest.mark.parametrize("skill", list(WORKFLOWS))
def test_four_skills_end_to_end_http_fake_executor_zero_model_calls(runs, skill):
    fake = FakeExecutor()
    runs.runner.executor = fake
    initial, _ = create(runs, skill=skill)
    final = get(runs, initial).json()
    assert final["state"] == "completed"
    assert final["nextStage"] is None
    assert final["completedStages"] == fake.calls == [s.stageKey for s in workflow(skill, "v1")]
    assert fake.model_calls == 0
    for artifact in final["artifacts"]:
        response = pins.call(
            runs, "GET", f"/api/agent/skill-runs/{initial['id']}/artifacts/{artifact['id']}"
        )
        assert response.status_code == 200
        assert response.json()["markdown"]
        if skill == "paper_reading":
            assert "视觉未核查" in response.json()["readLimitations"]


def test_timeout_partial_resume_only_remaining_stages_and_key_replay(runs):
    run, _ = create(runs)
    fake = FakeExecutor(slow="causal_chain_reading")
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, _ = execute(runs, run, fake)
    assert partial["state"] == "partial"
    assert partial["completedStages"] == ["ingest_evidence"]
    assert (
        partial["nextStage"] == "causal_chain_reading" and partial["errorCode"] == "stage_timeout"
    )
    assert partial["artifacts"]
    fake.slow = None
    body = dict(expectedRevision=partial["revision"], requestKey="resume-once")
    path = f"/api/agent/skill-runs/{run['id']}/resume"
    assert pins.call(runs, "POST", path, json=body).status_code == 202
    final = get(runs, run).json()
    assert final["state"] == "completed"
    assert fake.calls.count("ingest_evidence") == 1
    assert fake.calls == [
        "ingest_evidence",
        "causal_chain_reading",
        "causal_chain_reading",
        "ppt_outline_synthesis",
    ]
    assert pins.call(runs, "POST", path, json=body).status_code == 202
    assert (
        pins.call(
            runs, "POST", path, json=body | {"expectedRevision": body["expectedRevision"] + 1}
        ).status_code
        == 409
    )
    assert len(fake.calls) == 4


def test_resume_queued_orphan_after_restart_starts_each_stage_once(runs):
    run, _ = create(runs)
    fake = FakeExecutor()
    runs.runner.executor = fake
    response = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{run['id']}/resume",
        json=dict(expectedRevision=run["revision"], requestKey="restart-queued"),
    )
    assert response.status_code == 202
    assert get(runs, run).json()["state"] == "completed"
    assert fake.calls == ["ingest_evidence", "causal_chain_reading", "ppt_outline_synthesis"]


@pytest.mark.parametrize("empty", ["ingest_evidence", "causal_chain_reading"])
def test_empty_output_is_failed_never_completed(runs, empty):
    run, _ = create(runs)
    result, _ = execute(runs, run, FakeExecutor(empty=empty))
    assert result["state"] == "failed" and result["errorCode"] == "stage_output_invalid"
    assert empty not in result["completedStages"]


def test_stage_key_lease_double_run_and_stale_epoch_zero_writes(runs, env):
    run, _ = create(runs)
    store, actor = runs.runs, runs.actor
    with ThreadPoolExecutor(2) as pool:

        def claim(_):
            try:
                return store.acquire_lease(actor, run["id"], seconds=2)
            except HTTPException as error:
                return error.detail["code"]

        claims = list(pool.map(claim, range(2)))
    assert sum(isinstance(x, str) for x in claims) == 1
    old = next(x for x in claims if not isinstance(x, str))
    spec = workflow("paper_reading", "v1")[0]
    attempt, _ = store.start_stage(actor, old, spec)
    assert store.record_heartbeat(actor, old, seconds=2)
    phase = get(runs, run).json()["phase"]
    assert phase == spec.stageKey
    env.clock.now += 3
    new = store.acquire_lease(actor, run["id"])
    assert new.epoch == old.epoch + 1 and new.token != old.token
    with env.kb.connection(OWNER) as db:
        before = list(db.iterdump())
    for action in (
        lambda: store.record_heartbeat(actor, old),
        lambda: store.start_stage(actor, old, spec),
        lambda: store.read_materials(actor, old, spec),
        lambda: store.finish_stage(
            actor,
            old,
            spec,
            attempt,
            StageResult("reading_note", "stale body"),
            "causal_chain_reading",
        ),
        lambda: store.stop_stage(actor, old, spec, attempt, state="failed", error_code="stale"),
    ):
        conflict(action, "stale_run_lease")
    with env.kb.connection(OWNER) as db:
        assert list(db.iterdump()) == before
    assert get(runs, run).json()["phase"] == phase


def test_heartbeat_phase_invariant_and_persist_before_replay(runs):
    run, _ = create(runs)
    store, actor = runs.runs, runs.actor
    lease = store.acquire_lease(actor, run["id"])
    store.start_stage(actor, lease, workflow("paper_reading", "v1")[0])
    assert store.record_heartbeat(actor, lease)
    events, _ = store.events(actor, run["id"])
    assert [e.type for e in events] == ["run.phase", "run.heartbeat"]
    assert get(runs, run).json()["phase"] == "ingest_evidence"
    with runs.env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_skill_run_events").fetchone()[0] == len(
            events
        )


def test_idempotent_create_normalized_parameters_and_conflicting_key(runs):
    view = manifest(runs)
    a, body = create(runs, view=view, key="same")
    b, _ = create(runs, view=view, key="same")
    assert a == b
    url = f"/api/agent/sessions/{runs.session}/skill-runs"
    assert (
        pins.call(runs, "POST", url, json=body | {"skillKey": "method_design"}).status_code == 409
    )
    with runs.env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_skill_runs").fetchone()[0] == 1


def test_cancel_revision_conflict_idempotence_and_partial_stays_readable(runs):
    run, _ = create(runs)
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, fake = execute(runs, run, FakeExecutor(slow="causal_chain_reading"))
    path = f"/api/agent/skill-runs/{run['id']}/cancel"
    assert pins.call(runs, "POST", path, json=dict(expectedRevision=1)).status_code == 409
    result = pins.call(runs, "POST", path, json=dict(expectedRevision=partial["revision"]))
    assert result.status_code == 200 and result.json()["state"] == "cancelled"
    assert (
        pins.call(runs, "POST", path, json=dict(expectedRevision=partial["revision"])).status_code
        == 200
    )
    calls = list(fake.calls)
    asyncio.run(runs.runner.execute(runs.actor, run["id"]))
    assert calls == fake.calls
    artifact = partial["artifacts"][0]["id"]
    assert pins.call(runs, "GET", f"/api/agent/skill-runs/{run['id']}/artifacts/{artifact}").json()[
        "markdown"
    ]


@pytest.mark.parametrize("crash", [False, True])
def test_unknown_pending_cost_blocks_all_automatic_resends(runs, env, crash):
    run, _ = create(runs)
    spec = workflow("paper_reading", "v1")[0]
    lease = runs.runs.acquire_lease(runs.actor, run["id"], seconds=1)
    attempt, _ = runs.runs.start_stage(runs.actor, lease, spec, billable=True)
    runs.runs.mark_sent_unknown(runs.actor, lease, spec, attempt)
    if not crash:
        runs.runs.stop_stage(
            runs.actor,
            lease,
            spec,
            attempt,
            state="partial",
            error_code="stage_timeout",
            billing_unknown=True,
        )
    env.clock.now += 2
    current = get(runs, run).json()
    response = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{run['id']}/resume",
        json=dict(expectedRevision=current["revision"], requestKey="no-resend"),
    )
    assert (
        response.status_code == 409
        and response.json()["detail"]["code"] == "billing_reconciliation_required"
    )
    fake = FakeExecutor()
    runs.runner.executor = fake
    asyncio.run(runs.runner.execute(runs.actor, run["id"]))
    assert fake.calls == []


def test_receipts_actual_authorized_location_consumed_public_metadata_excluded(runs, env):
    file_id, payload = pins.local_source(env)
    location = payload["locator"]["locationId"]
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO kb_nodes(node_id,source_id,level,kind,title,body,retention_class,created_at,updated_at) VALUES(?,?,3,'paragraph','paragraph',?,'source_excerpt',1,1)",
            ("node", "local_file:" + file_id, "private paragraph 987654"),
        )
    private, public = pins.pin(runs, **payload), pins.pin(runs)
    view = manifest(runs, items=[mm.selection(private, "private_context"), mm.selection(public)])
    run, _ = create(runs, view=view)
    final, fake = execute(runs, run)
    receipts = {r["evidenceId"]: r for r in final["receipts"]}
    assert receipts[private["id"]]["status"] == "consumed"
    assert receipts[private["id"]]["consumedDigest"]
    assert receipts[private["id"]]["consumerStage"] in fake.calls
    assert receipts[public["id"]]["status"] == "excluded"
    assert fake.inputs[0].materials[0]["locationId"] == location
    assert fake.inputs[0].materials[0]["text"] == "private paragraph 987654"
    events, _ = runs.runs.events(runs.actor, run["id"])
    assert "private paragraph" not in str([e.model_dump() for e in events])
    deep = mm.draft(runs, items=[mm.selection(private, "private_context")])
    assert deep["receipts"][0]["status"] == "not_sent"
    assert deep["receipts"][0]["reason"] == "engine_materials_unsupported"


@pytest.mark.parametrize(
    "cause", ["expiry", "source", "manifest", "session", "authz", "project", "unlink"]
)
def test_revocation_erases_artifact_checkpoint_events_with_content_free_receipt(runs, env, cause):
    payload = pins.report_source(runs, env)
    item = pins.pin(runs, **payload)
    view = manifest(runs, items=[mm.selection(item, "private_context")])
    run, _ = create(runs, view=view)
    final, _ = execute(runs, run)
    with env.kb.transaction(OWNER) as db:
        checkpoint = json.loads(
            db.execute("SELECT checkpoint_json FROM agent_skill_runs").fetchone()[0]
        )
        checkpoint["private"] = "secret-checkpoint-765"
        db.execute("UPDATE agent_skill_runs SET checkpoint_json=?", (json.dumps(checkpoint),))
        db.execute(
            "UPDATE agent_skill_run_events SET payload_json=?",
            (json.dumps({"private": "secret-event-765"}),),
        )
    if cause == "expiry":
        env.clock.now += 30 * 86400
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() + 3600,))
    elif cause == "source":
        from research_workbench.agent_storage import purge_deleted_report

        purge_deleted_report(env.kb, OWNER, payload["sourceKey"][7:], now=env.clock())
    elif cause == "manifest":
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_material_manifests SET body_json=json_set(body_json,'$.query','tampered')"
            )
    elif cause == "session":
        env.kb._record_revocation(OWNER, "session", runs.session)
    elif cause == "authz":
        env.control.bump_authz_version(OWNER)
    elif cause == "project":
        with env.control.transaction() as db:
            env.research._apply_fact(
                db,
                dict(
                    kind="study",
                    objectId=env.studies[OWNER],
                    ownerUserId=OWNER,
                    studyId=env.studies[OWNER],
                    at=env.clock(),
                    reason="deleted",
                ),
            )
    else:
        pins.call(runs, "DELETE", pins.endpoint(env) + "/" + item["id"], headers={"If-Match": "1"})
    response = get(runs, run)
    assert response.status_code == (
        401 if cause == "authz" else 404 if cause in {"session", "project"} else 200
    )
    if response.status_code == 200:
        assert response.json()["sourceRedacted"]
        artifact = pins.call(
            runs,
            "GET",
            f"/api/agent/skill-runs/{run['id']}/artifacts/{final['artifacts'][0]['id']}",
        )
        assert artifact.status_code == 200 and artifact.json()["markdown"] == ""
        assert artifact.json()["readLimitations"]
    with env.kb.connection(OWNER) as db:
        row = db.execute("SELECT state,checkpoint_json FROM agent_skill_runs").fetchone()
        assert tuple(row) == ("revoked", "{}")
        bodies = [r[0] for r in db.execute("SELECT body_json FROM agent_skill_artifacts")]
        events = db.execute("SELECT event_type,payload_json FROM agent_skill_run_events").fetchall()
        assert len(events) == 1 and events[0][0] == "source.revoked"
        assert not any(
            secret in str(bodies) + str([tuple(r) for r in events])
            for secret in ("offline artifact body", "secret-checkpoint", "secret-event")
        )


def test_sse_last_event_id_replay_expiry_snapshot_and_reconnect_auth(runs, env):
    run, _ = create(runs)
    execute(runs, run)
    url = f"/api/agent/skill-runs/{run['id']}/events"
    response = pins.call(runs, "GET", url)
    assert response.status_code == 200 and response.headers["content-type"].startswith(
        "text/event-stream"
    )
    events = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    seq = [event["seq"] for event in events]
    assert seq == sorted(set(seq))
    replay = pins.call(runs, "GET", url, headers={"Last-Event-ID": str(seq[1])})
    assert [
        json.loads(line[6:])["seq"]
        for line in replay.text.splitlines()
        if line.startswith("data: ")
    ] == seq[2:]
    env.clock.now += 901
    for cursor in (seq[0], seq[-1]):
        expired = pins.call(runs, "GET", url, headers={"Last-Event-ID": str(cursor)})
        assert "event: snapshot_required" in expired.text
        assert "sourceRedacted" not in expired.text and not get(runs, run).json()["sourceRedacted"]
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() - 1,))
    assert pins.call(runs, "GET", url, headers={"Last-Event-ID": str(seq[0])}).status_code == 401


def live_events_request(runs, run):
    return Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "server": ("workbench.sage.org.ai", 443),
            "path": f"/api/agent/skill-runs/{run['id']}/events",
            "root_path": "",
            "query_string": b"",
            "headers": [
                (key.lower().encode(), value.encode())
                for key, value in pins.harness.headers(runs.env).items()
            ],
            "app": runs.client.app,
        }
    )


def start_live_events(runs, view=None):
    run, _ = create(runs, view=view)
    lease = runs.runs.acquire_lease(runs.actor, run["id"])
    spec = workflow("paper_reading", "v1")[0]
    attempt, _ = runs.runs.start_stage(runs.actor, lease, spec)
    runs.runs.record_heartbeat(runs.actor, lease)
    runs.runs.finish_stage(
        runs.actor,
        lease,
        spec,
        attempt,
        StageResult("reading_note", "offline live SSE artifact"),
        "causal_chain_reading",
    )
    events, terminal = runs.runs.events(runs.actor, run["id"])
    assert not terminal and [event.type for event in events] == [
        "run.phase",
        "run.heartbeat",
        "artifact.updated",
    ]
    return run


def test_live_sse_authz_revocation_after_first_yield_drops_buffered_events(runs, env):
    run = start_live_events(runs)

    async def scenario():
        response = await runs.events_endpoint(
            run["id"], live_events_request(runs, run), env.members[OWNER]
        )
        iterator = response.body_iterator
        try:
            assert "event: run.phase" in await anext(iterator)
            await asyncio.to_thread(env.control.bump_authz_version, OWNER)
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(anext(iterator), 1)
        finally:
            await iterator.aclose()

    asyncio.run(scenario())
    assert pins.call(runs, "GET", f"/api/agent/skill-runs/{run['id']}/events").status_code == 401
    assert FakeExecutor.model_calls == 0


def test_live_sse_source_deletion_after_first_yield_drops_buffered_events(runs, env):
    from research_workbench.agent_storage import purge_deleted_report

    source = pins.report_source(runs, env)
    item = pins.pin(runs, **source)
    view = manifest(runs, items=[mm.selection(item, "private_context")])
    run = start_live_events(runs, view)

    async def scenario():
        response = await runs.events_endpoint(
            run["id"], live_events_request(runs, run), env.members[OWNER]
        )
        iterator = response.body_iterator
        try:
            assert "event: run.phase" in await anext(iterator)
            await asyncio.to_thread(
                purge_deleted_report, env.kb, OWNER, source["sourceKey"][7:], now=env.clock()
            )
            receipt = await asyncio.wait_for(anext(iterator), 1)
            assert "event: source.revoked" in receipt
            assert "run.heartbeat" not in receipt and "artifact.updated" not in receipt
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(anext(iterator), 1)
        finally:
            await iterator.aclose()

    asyncio.run(scenario())
    assert get(runs, run).json()["state"] == "revoked"
    assert FakeExecutor.model_calls == 0


@pytest.mark.parametrize("owner", [OTHER, ADMIN, VIEWER])
@pytest.mark.parametrize("resource", ["", "/events", "/artifacts/a"])
def test_private_run_permission_matrix_no_admin_override(runs, owner, resource):
    run, _ = create(runs)
    assert (
        pins.call(
            runs, "GET", f"/api/agent/skill-runs/{run['id']}" + resource, owner=owner
        ).status_code
        == 404
    )


def test_viewer_write_forged_owner_stale_epoch_unconfirmed_and_tampered_manifest(runs, env):
    view = manifest(runs)
    body = dict(
        skillKey="paper_reading", workflowVersion="v1", manifestId=view["id"], requestKey="write"
    )
    url = f"/api/agent/sessions/{runs.session}/skill-runs"
    assert pins.call(runs, "POST", url, owner=VIEWER, json=body).status_code == 403
    assert pins.call(runs, "POST", url, json=body | {"ownerId": OWNER}).status_code == 422
    unconfirmed = mm.draft(runs, mode="local_skill")
    assert (
        pins.call(runs, "POST", url, json=body | {"manifestId": unconfirmed["id"]}).status_code
        == 409
    )
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_material_manifests SET digest=? WHERE manifest_id=?",
            ("f" * 64, view["id"]),
        )
    assert pins.call(runs, "POST", url, json=body).status_code == 409
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_members SET authz_version=2 WHERE user_id=?", (OWNER,))
    assert pins.call(runs, "POST", url, json=body).status_code == 401


def test_async_http_paths_never_connect_or_execute_sqlite_on_event_loop(runs, monkeypatch):
    counts = dict(connect=0, execute=0)
    original = sqlite3.connect

    def loop_running():
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    class Traced(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            if loop_running():
                counts["execute"] += 1
            return super().execute(*args, **kwargs)

    def connect(*args, **kwargs):
        if loop_running():
            counts["connect"] += 1
        kwargs.setdefault("factory", Traced)
        return original(*args, **kwargs)

    view = manifest(runs)
    other_view = manifest(runs)
    resume_view = manifest(runs)
    with runs.env.kb.connection(OWNER) as db:
        db.set_trace_callback(
            lambda _: counts.__setitem__("execute", counts["execute"] + int(loop_running()))
        )
    monkeypatch.setattr(sqlite3, "connect", connect)
    run, _ = create(runs, view=view)
    final, _ = execute(runs, run)
    assert (
        pins.call(
            runs,
            "GET",
            f"/api/agent/skill-runs/{run['id']}/artifacts/{final['artifacts'][0]['id']}",
        ).status_code
        == 200
    )
    assert pins.call(runs, "GET", f"/api/agent/skill-runs/{run['id']}/events").status_code == 200
    runs.runner.executor = None
    pending, _ = create(runs, view=other_view)
    assert (
        pins.call(
            runs,
            "POST",
            f"/api/agent/skill-runs/{pending['id']}/cancel",
            json=dict(expectedRevision=pending["revision"]),
        ).status_code
        == 200
    )
    resumable, _ = create(runs, view=resume_view)
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, fake = execute(runs, resumable, FakeExecutor(slow="causal_chain_reading"))
    fake.slow = None
    assert (
        pins.call(
            runs,
            "POST",
            f"/api/agent/skill-runs/{resumable['id']}/resume",
            json=dict(expectedRevision=partial["revision"], requestKey="offloop-resume"),
        ).status_code
        == 202
    )
    assert counts == dict(connect=0, execute=0)


def test_cancel_during_stage_blocks_new_stages_and_late_results(runs):
    run, _ = create(runs)
    calls = []

    async def cancel_on_second(stage):
        calls.append(stage.stage.stageKey)
        if stage.stage.stageKey == "causal_chain_reading":
            from research_workbench.research_contracts import CancelSkillRun

            current = await asyncio.to_thread(runs.runs.get_run, runs.actor, run["id"])
            await asyncio.to_thread(
                runs.runs.cancel_run,
                runs.actor,
                run["id"],
                CancelSkillRun(expectedRevision=current.revision),
            )
        return StageResult(stage.stage.requiredOutputKind, "late output")

    runs.runner.executor = cancel_on_second
    asyncio.run(runs.runner.execute(runs.actor, run["id"]))
    current = get(runs, run).json()
    assert current["state"] == "cancelled" and current["completedStages"] == ["ingest_evidence"]
    assert calls == ["ingest_evidence", "causal_chain_reading"]
    assert len(current["artifacts"]) == 1


def test_quota_rechecked_before_explicit_resume(runs, env):
    run, _ = create(runs)
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, fake = execute(runs, run, FakeExecutor(slow="causal_chain_reading"))
    with env.control.transaction() as db:
        db.execute("UPDATE wb_agent_meta SET daily_turn_limit=0 WHERE owner_user_id=?", (OWNER,))
    response = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{run['id']}/resume",
        json=dict(expectedRevision=partial["revision"], requestKey="quota-resume"),
    )
    assert response.status_code == 409 and response.json()["detail"]["code"] == "quota_exceeded"
    assert fake.calls == ["ingest_evidence", "causal_chain_reading"]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        StageResult("review", "wrong kind"),
        StageResult("reading_note", "   "),
        StageResult("reading_note", "x" * 20_001),
        StageResult("reading_note", "valid", -1),
    ],
)
def test_invalid_structures_and_output_budgets_fail_closed(runs, bad):
    run, _ = create(runs)

    async def invalid(stage):
        return bad

    runs.runner.executor = invalid
    asyncio.run(runs.runner.execute(runs.actor, run["id"]))
    result = get(runs, run).json()
    assert (
        result["state"] == "failed"
        and result["completedStages"] == []
        and result["artifacts"] == []
    )


def test_known_cost_is_settled_even_when_output_is_empty(runs, env):
    run, _ = create(runs)

    class EmptyPaidFake:
        billable = True
        model_calls = 0

        async def __call__(self, stage):
            return StageResult(stage.stage.requiredOutputKind, "", 7)

    final, fake = execute(runs, run, EmptyPaidFake())
    assert fake.model_calls == 0
    assert final["state"] == "failed" and final["errorCode"] == "stage_output_invalid"
    with env.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT state,billing_state,cost_units FROM agent_skill_stage_attempts"
        ).fetchone()
        assert tuple(row) == ("failed", "settled", 7)


def test_rejected_resume_commits_newly_discovered_source_expiry(runs, env):
    item = pins.pin(runs, **pins.report_source(runs, env))
    view = manifest(runs, items=[mm.selection(item, "private_context")])
    run, _ = create(runs, view=view)
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, _ = execute(runs, run, FakeExecutor(slow="causal_chain_reading"))
    env.clock.now += 30 * 86400
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() + 3600,))
    response = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{run['id']}/resume",
        json=dict(expectedRevision=partial["revision"], requestKey="expired-source"),
    )
    assert response.status_code == 409
    with env.kb.connection(OWNER) as db:
        assert tuple(
            db.execute("SELECT state,checkpoint_json FROM agent_skill_runs").fetchone()
        ) == ("revoked", "{}")
        assert "offline artifact body" not in str(
            db.execute("SELECT body_json FROM agent_skill_artifacts").fetchall()
        )
        assert (
            db.execute(
                "SELECT count(*) FROM agent_skill_run_events WHERE event_type='source.revoked'"
            ).fetchone()[0]
            == 1
        )


def test_event_window_eviction_uses_snapshot_and_never_reuses_sequence(runs, env):
    from research_workbench.agent_skills.run_events import REPLAY_EVENTS, append_event
    from research_workbench.agent_skills.run_revocation import revoke_runs

    run, _ = create(runs)
    with env.kb.transaction(OWNER) as db:
        for _ in range(REPLAY_EVENTS + 1):
            append_event(db, run["id"], "run.phase", dict(phase="ingest_evidence"), env.clock())
    events, terminal = runs.runs.events(runs.actor, run["id"], after=0)
    assert terminal and [e.type for e in events] == ["snapshot_required"]
    assert not get(runs, run).json()["sourceRedacted"]
    with env.kb.transaction(OWNER) as db:
        revoke_runs(db, [run["id"]], reason="source_deleted", now=env.clock())
    events, terminal = runs.runs.events(runs.actor, run["id"], after=REPLAY_EVENTS + 1)
    assert terminal and events[0].type == "source.revoked" and events[0].seq == REPLAY_EVENTS + 2


def test_request_keys_are_opaque_and_owner_wide_across_create_and_resume(runs):
    run, _ = create(runs)
    runs.runner.timeouts = {"causal_chain_reading": 0.01}
    partial, _ = execute(runs, run, FakeExecutor(slow="causal_chain_reading"))
    runs.runner.executor = None
    key = 'opaque."\\key'
    response = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{run['id']}/resume",
        json=dict(expectedRevision=partial["revision"], requestKey=key),
    )
    assert response.status_code == 202
    view = manifest(runs)
    body = dict(
        skillKey="method_design", workflowVersion="v1", manifestId=view["id"], requestKey=key
    )
    assert (
        pins.call(
            runs, "POST", f"/api/agent/sessions/{runs.session}/skill-runs", json=body
        ).status_code
        == 409
    )


def test_unconfigured_executor_rejects_work_without_creating_stalled_runs(runs):
    # A production router defaults to refusing unconfigured execution; explicit
    # deferred dispatch is an opt-in used by these persistence tests only.
    view = manifest(runs)
    runtime = SimpleNamespace(
        authenticate=runs.store.authenticate,
        service=SimpleNamespace(
            kb_store=runs.env.kb,
            ledger=runs.store.ledger,
            control_store=runs.env.control,
        ),
    )
    router = build_skill_run_router(
        runtime_router=runtime,
        member_dependency=lambda: runs.env.members[OWNER],
        research_store=runs.env.research,
        clock=runs.env.clock,
    )
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    with TestClient(app, base_url=str(runs.client.base_url)) as client:
        response = client.post(
            f"/api/agent/sessions/{runs.session}/skill-runs",
            json=dict(
                skillKey="paper_reading",
                workflowVersion="v1",
                manifestId=view["id"],
                requestKey="unconfigured",
            ),
            headers=pins.harness.headers(runs.env),
        )
        assert (
            response.status_code == 503
            and response.json()["detail"]["code"] == "stage_executor_unavailable"
        )
    with runs.env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_skill_runs").fetchone()[0] == 0


def test_stage_configuration_timeout_headroom_and_legacy_deep_enum(runs):
    for skill in WORKFLOWS:
        for stage in workflow(skill, "v1"):
            assert stage.maxOutputChars > 0 and 0 <= stage.maxBoundedLoops <= 3
            assert stage.timeoutSeconds <= 115
    for timeout in (0, -1, 116, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            workflow("paper_reading", "v1", timeouts={"ingest_evidence": timeout})
    parsed = CreateSkillRun(
        skillKey="deep_research", workflowVersion="v1", manifestId="manifest", requestKey="key"
    )
    with pytest.raises(HTTPException) as error:
        runs.runs.create_run(runs.actor, runs.session, parsed)
    assert error.value.status_code == 422
