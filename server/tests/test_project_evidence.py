"""Offline real-cookie, owner-private SQLite and sealed-source adversarial tests."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as harness
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from research_workbench.agent_runtime.api import build_agent_runtime_router
from research_workbench.auth.models import AuthConfig
from research_workbench.auth.security import cookie, fingerprint
from research_workbench.project_evidence.api import build_project_evidence_router
from research_workbench.public_content_source import PublicSourceResolver
from research_workbench.research_contracts import PaperIdentity

env = harness.env
no_network = harness.no_network
OWNER, OTHER, ADMIN, VIEWER = harness.OWNER, harness.OTHER, harness.ADMIN, harness.VIEWER
LOCATOR = dict(page=None, section=None, locationId=None, parseVersion=None)


@pytest.fixture
def evidence(env, tmp_path):
    # The runtime harness intentionally starts from a minimal legacy job table.
    # The project service uses the production study-retention query as well.
    with env.control.transaction() as db:
        db.execute("ALTER TABLE wb_research_jobs ADD COLUMN report_id TEXT")
    site = tmp_path / "site"
    site.mkdir()
    static = SimpleNamespace(directory=site, files={})
    app = FastAPI()

    def member(request: Request):
        token = cookie(request, "__Host-workbench_session")
        with env.control.connection() as db:
            row = db.execute(
                "SELECT user_id FROM wb_auth_sessions WHERE token_hash=?",
                (fingerprint(token or ""),),
            ).fetchone()
        return env.members[row[0]] if row else None

    runtime = build_agent_runtime_router(
        member_dependency=member,
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        clock=env.clock,
        auth_config=AuthConfig(harness.ORIGIN),
    )
    router = build_project_evidence_router(
        runtime_router=runtime,
        member_dependency=member,
        research_store=env.research,
        clock=env.clock,
        public_resolver=PublicSourceResolver(static),
    )
    app.include_router(router)
    with TestClient(app, base_url=harness.ORIGIN) as client:
        yield SimpleNamespace(client=client, store=router.service, static=static, env=env)
        client.portal.call(runtime.service.aclose)


def endpoint(env, project=None):
    return f"/api/agent/projects/{project or env.studies[OWNER]}/evidence"


def call(evidence, method, path=None, *, owner=OWNER, headers=None, **kwargs):
    return evidence.client.request(
        method,
        path or endpoint(evidence.env),
        headers=harness.headers(evidence.env, owner) | (headers or {}),
        **kwargs,
    )


def payload(**patch):
    return dict(sourceKey="arxiv:2610.35868", pinnedRevision="v2", locator=LOCATOR) | patch


def pin(evidence, project=None, **patch):
    response = call(evidence, "POST", endpoint(evidence.env, project), json=payload(**patch))
    assert response.status_code == 201, response.text
    return response.json()


def second_project(env):
    identity = str(uuid4())
    with env.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_studies VALUES(?,?,?,?,?,?,1)",
            (identity, OWNER, "Other project", "", env.clock(), env.clock()),
        )
    return identity


def test_independent_pins_idempotence_versions_and_no_source_text(evidence, env):
    one = pin(evidence)
    assert pin(evidence, limitations=["ignored on duplicate"]) == one
    two = pin(evidence, second_project(env))
    three = pin(evidence, pinnedRevision="v3")
    assert len({one["id"], two["id"], three["id"]}) == 3
    assert one["paperIdentity"]["version"] == 2
    assert three["paperIdentity"]["version"] == 3
    assert PaperIdentity.from_arxiv("2610.35868").version is None
    with env.kb.connection(OWNER) as db:
        source = db.execute("SELECT * FROM kb_sources").fetchone()
        assert source["study_id"] is None
        assert db.execute("SELECT COUNT(*) FROM kb_nodes").fetchone()[0] == 0
        assert set(
            json.loads(
                db.execute("SELECT projection_json FROM agent_project_evidence LIMIT 1").fetchone()[
                    0
                ]
            )
        ) == set(one)


@pytest.mark.parametrize(
    "key", ["2610.35868", "arXiv:2610.35868v2", "https://arxiv.org/pdf/2610.35868v2.pdf"]
)
def test_arxiv_aliases_resolve_to_one_pin_without_inferring_v1(evidence, key):
    original = pin(evidence)
    assert pin(evidence, sourceKey=key) == original
    assert call(evidence, "POST", json=payload(sourceKey="arxiv:2610.35868v1")).status_code == 409


def test_expired_session_and_another_owners_private_source(evidence, env):
    _, body = local_source(env)
    assert (
        call(
            evidence, "POST", endpoint(env, env.studies[OTHER]), owner=OTHER, json=body
        ).status_code
        == 404
    )
    with env.control.transaction() as db:
        db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() - 1,))
    assert call(evidence, "GET").status_code == 401


def test_mod_sealed_projection_preserves_pr_revision_and_withdrawal(evidence):
    snapshot, digest = "b" * 64, "c" * 64
    index = dict(snapshots=[dict(snapshotId=snapshot)])
    source = dict(
        id="github:owner/repo#12@hash",
        contentSha256=digest,
        kind="pr",
        url="https://github.com/Owner/Repo/pull/12",
        observedOn="2026-12-01",
        version=dict(baseSha="d" * 40, headSha="e" * 40),
        locator=dict(jsonPointer="/body"),
        reviewScope="仅检查元数据，尚未复现实验",
    )
    bundle = dict(
        payloadSha256=snapshot,
        payload=dict(sourceSnapshots=[source], activeSourceIds=[source["id"]]),
    )

    def publish(path, document):
        file = evidence.static.directory / path
        file.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(document).encode()
        file.write_bytes(raw)
        evidence.static.files[path] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())

    publish("group-research/index.json", index)
    publish(f"group-research/versions/{snapshot}/bundle.json", bundle)
    item = pin(
        evidence,
        sourceKey=f"mod:{snapshot}:{digest}",
        pinnedRevision=digest,
        locator=LOCATOR | {"section": "/body"},
    )
    assert item["kind"] == "topic"
    assert item["paperIdentity"] == dict(
        arxivId=None,
        version=None,
        prKey="owner/repo#12",
        baseSha="d" * 40,
        headSha="e" * 40,
        checkedAt="2026-12-01T00:00:00Z",
    )
    assert source["reviewScope"] in item["limitations"]
    index["snapshots"][0]["withdrawn"] = True
    publish("group-research/index.json", index)
    assert call(evidence, "GET").json()["items"] == []


@pytest.mark.parametrize("owner", [OTHER, ADMIN, VIEWER])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_cross_owner_always_denied(evidence, env, owner, method):
    item = pin(evidence)
    url = endpoint(env) + ("/" + item["id"] if method == "DELETE" else "")
    result = call(
        evidence,
        method,
        url,
        owner=owner,
        json=payload() if method == "POST" else None,
        headers={"If-Match": '"1"'},
    )
    assert result.status_code == (403 if owner == VIEWER and method != "GET" else 404)
    assert item["id"] not in result.text


def test_owner_project_viewer_no_cookie_csrf_and_stale_auth(evidence, env):
    assert (
        call(
            evidence, "POST", endpoint(env, env.studies[VIEWER]), owner=VIEWER, json=payload()
        ).status_code
        == 403
    )
    assert evidence.client.get(endpoint(env)).status_code == 401
    headers = harness.headers(env)
    headers.pop("X-CSRF-Token")
    assert evidence.client.post(endpoint(env), headers=headers, json=payload()).status_code == 403
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?", (OWNER,)
        )
    for method in ("GET", "POST", "DELETE"):
        result = call(
            evidence,
            method,
            endpoint(env) + ("/missing" if method == "DELETE" else ""),
            json=payload() if method == "POST" else None,
        )
        assert result.status_code == 401, result.text


def test_delete_cas_is_project_local_and_concurrent(evidence, env):
    one = pin(evidence)
    second = second_project(env)
    two = pin(evidence, second)
    url = endpoint(env) + "/" + one["id"]
    for match in (None, "2", 'W/"1"', "*", '"1', '1"', '"1", "1"'):
        assert (
            call(
                evidence, "DELETE", url, headers={} if match is None else {"If-Match": match}
            ).status_code
            == 409
        )
    assert (
        call(
            evidence, "DELETE", endpoint(env, second) + "/" + one["id"], headers={"If-Match": "1"}
        ).status_code
        == 404
    )
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: call(evidence, "DELETE", url, headers={"If-Match": '"1"'}).status_code,
                range(2),
            )
        )
    assert sorted(results) == [204, 404]
    assert call(evidence, "GET").json()["items"] == []
    assert call(evidence, "GET", endpoint(env, second)).json()["items"][0]["id"] == two["id"]
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM kb_sources").fetchone()[0] == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"ownerId": OTHER},
        {"sourceKey": "arxiv:invalid"},
        {"limitations": ["x" * 2000] * 9},
        {"revision": 9},
        {"pinnedRevision": "latest"},
        {"pinnedRevision": 2},
        {"locator": LOCATOR | {"page": True}},
        {"conditions": {"metric": False}},
        {"kind": "local_file"},
        {"readDepth": "full_text"},
        {
            "paperIdentity": dict(
                arxivId="2610.35868",
                version=3,
                prKey=None,
                baseSha=None,
                headSha=None,
                checkedAt=None,
            )
        },
    ],
)
def test_illegal_inputs(evidence, patch):
    assert call(evidence, "POST", json=payload(**patch)).status_code == 422


def test_pagination_filters_and_cursor_scope(evidence, env):
    for version in (1, 2, 3):
        pin(evidence, pinnedRevision=f"v{version}")
    page = call(evidence, "GET", params={"limit": 1}).json()
    seen = {page["items"][0]["id"]}
    while page["nextCursor"]:
        page = call(evidence, "GET", params={"limit": 1, "cursor": page["nextCursor"]}).json()
        assert page["items"][0]["id"] not in seen
        seen.add(page["items"][0]["id"])
    assert len(seen) == 3
    assert (
        len(
            call(evidence, "GET", params={"arxivId": "https://arxiv.org/abs/2610.35868"}).json()[
                "items"
            ]
        )
        == 3
    )
    assert len(call(evidence, "GET", params={"arxivId": "arXiv:2610.35868v2"}).json()["items"]) == 1
    assert call(evidence, "GET", params={"kind": "daily"}).json()["items"] == []
    cursor = call(evidence, "GET", params={"limit": 1}).json()["nextCursor"]
    for params in (
        {"cursor": cursor, "kind": "arxiv"},
        {"cursor": "!!!!"},
        {"limit": 101},
        {"ownerId": OWNER},
        {"kind": "bad"},
        {"arxivId": "bad"},
    ):
        assert call(evidence, "GET", params=params).status_code == 422
    assert (
        call(
            evidence, "GET", endpoint(env, second_project(env)), params={"cursor": cursor}
        ).status_code
        == 422
    )


def sealed_daily(evidence):
    version = "a" * 64
    entry = {
        "kind": "entry",
        "paragraphs": [
            [{"text": "source", "url": "https://arxiv.org/abs/2610.35868v2"}],
            [{"text": "PR", "url": "https://github.com/Owner/Repo/pull/123"}],
        ],
    }
    document = dict(day="2026-12-01", sha256=version, intro=[], sections=[dict(blocks=[entry])])
    path = f"word-reports/2026-12-01/{version}/report.json"
    file = evidence.static.directory / path
    file.parent.mkdir(parents=True)
    raw = json.dumps(document).encode()
    file.write_bytes(raw)
    evidence.static.files[path] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    locator = LOCATOR | {
        "section": "pub-sel:v1?ptr=%2Fsections%2F0%2Fblocks%2F0%2Fparagraphs%2F0&s=0&e=6"
    }
    return dict(
        sourceKey=f"daily:2026-12-01@{version}", pinnedRevision=version, locator=locator
    ), file


def test_sealed_daily_identity_pr_case_revalidation_and_no_copy(evidence, env):
    body, file = sealed_daily(evidence)
    item = pin(evidence, **body)
    assert item["paperIdentity"]["arxivId"] == "2610.35868"
    assert item["paperIdentity"]["version"] == 2
    assert item["paperIdentity"]["prKey"] == "owner/repo#123"
    assert len(call(evidence, "GET", params={"prKey": "OWNER/Repo#123"}).json()["items"]) == 1
    with env.kb.connection(OWNER) as db:
        assert (
            '"paragraphs":'
            not in db.execute("SELECT projection_json FROM agent_project_evidence").fetchone()[0]
        )
    file.write_text("{}")
    assert call(evidence, "GET").json()["items"] == []
    assert call(evidence, "POST", json=body).status_code == 404


@pytest.mark.parametrize("kind", ["topic", "page", "sealed-public"])
def test_topic_acl_page_and_existing_runtime_public_source(evidence, env, kind):
    if kind == "sealed-public":
        body, _ = sealed_daily(evidence)
        target = dict(dailyReportId=body["sourceKey"], anchor=body["locator"]["section"])
        raw_target = json.dumps(target, sort_keys=True, separators=(",", ":"))
        text_digest = hashlib.sha256(b"source").hexdigest()
        key = "sealed-public:" + hashlib.sha256(raw_target.encode()).hexdigest()
        env.kb.upsert_kb_source(
            OWNER,
            source_id=raw_target,
            source_key=key,
            source_type="public_daily",
            source_version=text_digest,
        )
        body.update(sourceKey=key, pinnedRevision=text_digest)
    else:
        text = "https://arxiv.org/abs/2610.35868"
        document = (
            dict(page="acl-graph", title="ACL", blocks=[dict(text=text, context="paper")])
            if kind == "page"
            else dict(version="a" * 64, abstract=text, sections=[], limitations=[])
        )
        raw = json.dumps(document).encode()
        version = hashlib.sha256(raw).hexdigest() if kind == "page" else "a" * 64
        path = (
            f"feedback-pages/documents/{version}.json"
            if kind == "page"
            else f"word-reports/topic-reports/acl-graph/{version}/report.json"
        )
        file = evidence.static.directory / path
        file.parent.mkdir(parents=True)
        file.write_bytes(raw)
        evidence.static.files[path] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        pointer = "%2Fblocks%2F0" if kind == "page" else "%2Fabstract"
        body = dict(
            sourceKey=f"{kind}:acl-graph@{version}",
            pinnedRevision=version,
            locator=LOCATOR | {"section": f"pub-sel:v1?ptr={pointer}&s=0&e={len(text)}"},
        )
    item = pin(evidence, **body)
    assert item["paperIdentity"]["arxivId"] == "2610.35868"
    assert item["paperIdentity"]["version"] == (2 if kind == "sealed-public" else None)
    assert len(call(evidence, "GET").json()["items"]) == 1


def test_source_revoke_and_deleted_project(evidence, env):
    pin(evidence)
    with env.kb.transaction(OWNER) as db:
        db.execute("UPDATE kb_sources SET state='blocked'")
    assert call(evidence, "GET").json()["items"] == []
    with env.control.transaction() as db:
        db.execute("DELETE FROM wb_research_studies WHERE id=?", (env.studies[OWNER],))
    assert call(evidence, "GET").status_code == 404


def report_source(evidence, env):
    report_id = str(uuid4())
    project = env.studies[OWNER]
    now = env.clock()
    with env.control.transaction() as db:
        db.execute(
            """INSERT INTO wb_research_reports
        (report_id,job_id,owner_user_id,study_id,job_number,study_name_snapshot,query_snapshot,days,
        generation_config_identity,report_version,finished_at,user_readable_until,visibility_days,
        policy_version,archive_state,content_state,quality_summary_json,created_at,updated_at)
        VALUES(?,?,?,?,1,'study','query',1,'config','r1',?,?,30,'v1','online','ready','{}',?,?)""",
            (report_id, report_id, OWNER, project, now, now + 30 * 86400, now, now),
        )
    key = "report:" + report_id
    env.kb.upsert_kb_source(
        OWNER,
        report_id,
        source_key=key,
        source_type="report",
        source_version="r1",
        study_id=project,
        readable_until=now + 30 * 86400,
    )
    return dict(sourceKey=key, pinnedRevision="r1", locator=LOCATOR | {"section": "Results"})


@pytest.mark.parametrize("change", ["expired", "deleting", "archived", "tombstone"])
def test_report_cold_or_revoked_never_read_during_cleanup_window(evidence, env, change):
    body = report_source(evidence, env)
    item = pin(evidence, **body)
    if change == "expired":
        env.clock.now += 30 * 86400
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() + 3600,))
    else:
        with env.control.transaction() as db:
            if change == "deleting":
                db.execute("UPDATE wb_research_reports SET delete_requested_at=?", (env.clock(),))
            elif change == "archived":
                db.execute("UPDATE wb_research_reports SET archive_state='archived'")
            else:
                db.execute(
                    "INSERT INTO wb_research_tombstones VALUES('report',?,?,?,?,?)",
                    (body["sourceKey"][7:], OWNER, env.studies[OWNER], env.clock(), "deleted"),
                )
    assert call(evidence, "GET").json()["items"] == []
    assert call(evidence, "POST", json=body).status_code == 404
    assert (
        call(
            evidence, "DELETE", endpoint(env) + "/" + item["id"], headers={"If-Match": "1"}
        ).status_code
        == 204
    )


def local_source(env):
    identity = str(uuid4())
    version, location = "parse-v1", str(uuid4())
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO local_files VALUES(?, 'a.pdf','pdf',10,?,'ready','complete',?,NULL,?,?,NULL)",
            (identity, "a" * 64, version, env.clock(), env.clock()),
        )
        db.execute("INSERT INTO local_file_versions VALUES(?,?,'{}')", (identity, version))
        db.execute("INSERT INTO local_file_pages VALUES(?,?,1,'{}')", (identity, version))
        db.execute(
            "INSERT INTO local_file_bindings VALUES(?,?,'global','',?)",
            (str(uuid4()), identity, env.clock()),
        )
        db.execute(
            "INSERT INTO local_file_locations VALUES(?,?,?,'node',1,'{}','native',0,1,0)",
            (location, identity, version),
        )
    env.kb.upsert_kb_source(
        OWNER,
        identity,
        source_key="local_file:" + identity,
        source_type="local_file",
        source_version=version,
    )
    return identity, dict(
        sourceKey="local_file:" + identity,
        pinnedRevision=version,
        locator=LOCATOR | dict(page=1, locationId=location, parseVersion=version),
    )


def test_local_versions_locations_scope_and_deleted_file(evidence, env):
    identity, body = local_source(env)
    item = pin(evidence, **body)
    two = pin(evidence, second_project(env), **body)
    assert item["id"] != two["id"]
    assert (
        call(evidence, "POST", json=body | {"locator": body["locator"] | {"page": 2}}).status_code
        == 404
    )
    assert call(evidence, "POST", json=body | {"pinnedRevision": "missing"}).status_code == 409
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM local_file_bindings WHERE file_id=?", (identity,))
    assert call(evidence, "GET").json()["items"] == []
    assert call(evidence, "POST", json=body).status_code == 404
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO local_file_bindings VALUES(?,?,'global','',?)",
            (str(uuid4()), identity, env.clock()),
        )
        db.execute("UPDATE local_files SET deleted_at=?", (env.clock(),))
    assert call(evidence, "GET").json()["items"] == []


def test_unlink_marks_review_only_project_dependencies_without_orphans(evidence, env):
    from test_research_contracts import example

    from research_workbench.research_contracts import FalsifiableJudgmentCard

    one = pin(evidence)
    second = second_project(env)
    two = pin(evidence, second)
    session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    with env.kb.transaction(OWNER) as db:
        for index, item in enumerate((one, two)):
            suffix = str(index)
            card = example("FalsifiableJudgmentCard") | dict(
                id="judgment" + suffix,
                projectId=item["projectId"],
                supportingEvidenceIds=[item["id"]],
                counterEvidenceIds=[],
                experiment=None,
                memoryId=None,
                noteId=None,
            )
            db.execute(
                "INSERT INTO agent_research_judgments VALUES(?,1,?,NULL,?,'active')",
                (card["id"], item["projectId"], json.dumps(card)),
            )
            db.execute(
                "INSERT INTO agent_mechanism_entries VALUES(?,1,?,'supports','{}')",
                (card["id"], item["id"]),
            )
            manifest = {
                "materials": [{"evidenceId": item["id"]}],
                "receipts": [{"evidenceId": item["id"]}],
            }
            db.execute(
                "INSERT INTO agent_material_manifests VALUES(?,?,?,1,'digest',1,?,'confirmed',?)",
                (
                    "manifest" + suffix,
                    item["projectId"],
                    session,
                    json.dumps(manifest),
                    env.clock(),
                ),
            )
            db.execute(
                "INSERT INTO agent_skill_runs(run_id,study_id,session_id,manifest_id,skill_key,workflow_version,state,phase,heartbeat_at,revision,request_key,checkpoint_json,created_at,updated_at) VALUES(?,?,?,?,'paper_reading','v1','completed',NULL,NULL,1,?,'{}',?,?)",
                (
                    "run" + suffix,
                    item["projectId"],
                    session,
                    "manifest" + suffix,
                    "key" + suffix,
                    env.clock(),
                    env.clock(),
                ),
            )
            db.execute(
                "INSERT INTO agent_skill_artifacts VALUES(?,?,1,'reading_note',?,'user_note',NULL,'ready')",
                (
                    "artifact" + suffix,
                    "run" + suffix,
                    json.dumps({"evidenceIds": [item["id"]], "state": "ready"}),
                ),
            )
            for kind in ("judgment", "manifest", "run", "artifact"):
                db.execute(
                    "INSERT INTO agent_research_dependencies VALUES(?,?,?,1)",
                    (item["sourceKey"], kind, kind + suffix),
                )
    result = call(evidence, "DELETE", endpoint(env) + "/" + one["id"], headers={"If-Match": "1"})
    assert result.status_code == 204, result.text
    with env.kb.connection(OWNER) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT COUNT(*) FROM agent_research_dependencies").fetchone()[0] == 5
        assert db.execute("SELECT COUNT(*) FROM agent_mechanism_entries").fetchone()[0] == 1
        card = FalsifiableJudgmentCard.model_validate_json(
            db.execute(
                "SELECT body_json FROM agent_research_judgments WHERE judgment_id='judgment0'"
            ).fetchone()[0]
        )
        assert card.lifecycle == "active" and card.needsReview
        assert card.supportingEvidenceIds == [one["id"]]
        assert (
            db.execute(
                "SELECT lifecycle FROM agent_research_judgments WHERE judgment_id='judgment1'"
            ).fetchone()[0]
            == "active"
        )
        assert (
            db.execute("SELECT state FROM agent_skill_runs WHERE run_id='run0'").fetchone()[0]
            == "revoked"
        )
        assert (
            db.execute("SELECT state FROM agent_skill_runs WHERE run_id='run1'").fetchone()[0]
            == "completed"
        )
        for table in ("agent_material_manifests", "agent_skill_artifacts"):
            assert (
                one["id"]
                not in db.execute(
                    f"SELECT body_json FROM {table} ORDER BY rowid LIMIT 1"
                ).fetchone()[0]
            )


def test_same_source_other_locator_retains_its_judgment_dependency(evidence, env):
    from test_research_contracts import example

    first = pin(evidence)
    second = pin(evidence, locator=LOCATOR | {"page": 2})
    card = example("FalsifiableJudgmentCard") | dict(
        id="judgment",
        projectId=first["projectId"],
        supportingEvidenceIds=[first["id"], second["id"]],
        counterEvidenceIds=[],
        experiment=None,
        memoryId=None,
    )
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO agent_research_judgments VALUES('judgment',1,?,NULL,?,'active')",
            (first["projectId"], json.dumps(card)),
        )
        db.execute(
            "INSERT INTO agent_research_dependencies VALUES(?,'judgment','judgment',1)",
            (first["sourceKey"],),
        )
    assert (
        call(
            evidence, "DELETE", endpoint(env) + "/" + first["id"], headers={"If-Match": "1"}
        ).status_code
        == 204
    )
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_research_dependencies").fetchone()[0] == 1
        remaining = json.loads(
            db.execute("SELECT body_json FROM agent_research_judgments").fetchone()[0]
        )
        assert remaining["supportingEvidenceIds"] == [first["id"], second["id"]]
        assert remaining["needsReview"]
