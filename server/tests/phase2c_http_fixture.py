"""Loopback-only create_app fixture for the Phase 2C frontend HTTP/SSE suite.

Only remote model/Engine transports are replaced. Auth, middleware, publication,
SQLite, retrieval, private stores, and SSE are the production implementations.
"""

import argparse
import asyncio
import hashlib
import json
import secrets
import socket
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

import uvicorn
from test_agent_runtime_and_sse import FakeSystemOne
from test_local_auth_and_migration import QuietDispatcher
from test_notes_memory_and_rbac_api import OfflineGitHub, _build_baseline
from test_research_skill_and_outbox import CONFIG, World, report_data

from research_workbench.app import create_app
from research_workbench.auth import AuthConfig
from research_workbench.auth.passwords import hash_password
from research_workbench.config import WorkbenchConfig
from research_workbench.research.schema import WORKSPACE_SCHEMA

TEXT = "甲📝乙🚀𠀀中文研究终点"
PASSWORD = "phase2c-local-fixture-password"


def public_fixture(root):
    """Seal shared Golden publications for real same-origin retrieval tests."""
    golden = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "docs/contracts/public-content-selection/golden.json"
        ).read_text(encoding="utf-8")
    )
    daily, topic = golden["daily"], golden["topic"]
    documents = {
        "word-reports/catalog.json": {"days": {daily["day"]: {"current": daily["sha256"]}}},
        "word-reports/topics.json": {
            "topics": [
                {"id": "sample", "title": "测试专题", "report": {"version": topic["version"]}}
            ]
        },
        f"word-reports/{daily['day']}/{daily['sha256']}/report.json": daily,
        f"word-reports/topic-reports/sample/{topic['version']}/report.json": topic,
    }
    files = {"index.html": b"<!doctype html><title>Offline HTTP fixture</title>"}
    files.update(
        {path: json.dumps(doc, ensure_ascii=False).encode() for path, doc in documents.items()}
    )
    for path, raw in files.items():
        destination = root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    receipt = dict(
        format="research-workbench-web-v1",
        mode="workbench",
        api="same-origin",
        base="/",
        sourceCommit="0" * 40,
        files={path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()},
    )
    (root / "workbench-release.json").write_text(json.dumps(receipt))
    return root


class PublicationFixture:
    rows = World.rows
    claim = World.claim
    prepare_publication = World.prepare_publication
    commit_publication = World.commit_publication
    publish = World.publish

    def __init__(self, research, clock):
        self.research, self.now = research, clock

    def snapshot(self, *args, **kwargs):
        result = World.snapshot(self, *args, **kwargs)
        result["updatedAt"] = self.now()
        return result


async def answer(*, evidence, **_):
    # Yield actual asynchronous chunks through the production event journal.
    if evidence.data.get("mode") == "sealed_keyword":
        from research_workbench.agent_runtime.answer_llm import deterministic_answer

        yield deterministic_answer(evidence, "public_daily_search")
        return
    yield {"text": "离线集成回答："}
    await asyncio.sleep(0.01)
    yield {"text": "嵌套证据已核对。", "memory_proposals": ["待验证的研究假设"]}


async def serve(root, version):
    assert sqlite3.sqlite_version_info >= (3, 42, 0)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    database = root / "workbench.sqlite3"
    _build_baseline(database, version)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE wb_runtime_meta SET value=? WHERE key='origin'", (origin,))
            if version == 3:
                db.executescript(WORKSPACE_SCHEMA)
        config = WorkbenchConfig(
            origin,
            root,
            web_dir=public_fixture(root / "public-fixture"),
            allow_loopback_http=True,
            minimum_free_bytes=0,
        )
        auth_config = AuthConfig(
            origin,
            "offline-fixture",
            secrets.token_urlsafe(32),
            bootstrap_github_id=7003,
            development_http=True,
            local_login_ip_rate_limit=200,
            local_login_account_rate_limit=100,
            local_login_username_rate_limit=100,
        )
        remote = FakeSystemOne() if version == 4 else None
        app = create_app(
            config=config,
            auth_config=auth_config,
            github=OfflineGitHub(),
            engine_client=object(),
            dispatcher_factory=QuietDispatcher,
            agent_systemone_client=remote,
            agent_answer_generator=answer,
            agent_heartbeat_seconds=0.05,
            agent_outbox_poll_interval=3600,
        )
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def seeded_lifespan(application):
            async with original_lifespan(application):
                # Explicit adapter keeps legacy mutation contracts testable.
                if version == 4:
                    app.state.agent_runtime.legacy_memory_proposals = True
                auth = app.state.workbench_auth.store
                users = {}
                password_hash = hash_password(PASSWORD)
                for name in ("owner-a", "owner-b", "viewer-v"):
                    auth.register_local(name, password_hash, name, auth_config)
                    users[name] = auth.local_credential(name)[0]
                with auth.transaction() as db:
                    db.execute(
                        "UPDATE wb_auth_members SET daily_generation_limit=50,active_job_limit=8"
                    )
                research = app.state.research_store
                research.configure_execution(CONFIG, 86400)
                clock = research.clock
                study = research.create_study(
                    users["owner-a"], "Live Phase 2C project", idempotency_key=str(uuid4())
                )[0]
                fixture = PublicationFixture(research, clock)
                reports = []
                for number in (1, 2):
                    job = research.enqueue(
                        users["owner-a"],
                        study["id"],
                        f"中文研究报告 {number}",
                        idempotency_key=str(uuid4()),
                    )[0]
                    data = report_data(
                        title=f"Live nested report {number}",
                        sections=[
                            {
                                "title": "父级证据",
                                "body": "父级正文",
                                "subsections": [{"title": "嵌套证据", "body": TEXT}],
                            }
                        ],
                    )
                    fixture.publish(job, report=data)
                    reports.append(job["id"])
                metadata = dict(
                    origin=origin,
                    version=version,
                    users=users,
                    studyId=study["id"],
                    reports=reports,
                )
                if version == 4:
                    control, kb = app.state.control_store, app.state.user_kb_store
                    for owner in users.values():
                        control.configure_agent_meta(
                            owner,
                            daily_turn_limit=200,
                            daily_token_limit=10_000_000,
                            daily_cost_nusd_limit=100_000_000_000,
                            execution_limit=5,
                            stream_limit=5,
                            burst_60s_limit=200,
                        )
                    assert app.state.agent_outbox_worker.run_once()["failed"] == 0
                    owner = users["owner-a"]
                    session = kb.create_session(
                        owner, study_id=study["id"], title="Live seeded session"
                    )
                    memory = kb.propose_memory(
                        owner, session, "live pending memory", source_ids=[reports[0]]
                    )
                    kb.confirm_memory(owner, memory)
                    viewer = users["viewer-v"]
                    viewer_study = research.create_study(
                        viewer, "Viewer owned project", idempotency_key=str(uuid4())
                    )[0]
                    viewer_session = kb.create_session(viewer, title="Viewer cleanup session")
                    pending = kb.propose_memory(viewer, viewer_session, "viewer pending memory")
                    committed = kb.propose_memory(viewer, viewer_session, "viewer undo memory")
                    deleted = kb.propose_memory(viewer, viewer_session, "viewer delete memory")
                    kb.confirm_memory(viewer, committed)
                    kb.confirm_memory(viewer, deleted)
                    with kb.transaction(viewer) as db:
                        db.execute(
                            "UPDATE agent_sessions SET memory_mode='auto_commit_with_undo',consent_version='memory-auto-commit-v1' WHERE session_id=?",
                            (viewer_session,),
                        )
                    # Seed an existing Viewer note through the real ingestion store.
                    from test_notes_memory_and_rbac_api import note_event

                    from research_workbench.agent_notes.service import NotesService
                    from research_workbench.agent_notes.validation import validate_note_event

                    service = NotesService(
                        member_dependency=None,
                        control_store=control,
                        kb_store=kb,
                        research_store=research,
                        auth_config=auth_config,
                    )
                    event = note_event(external="viewer-note", noteMarkdown="viewer authored note")
                    member = control.get_member_authz(viewer)
                    service.write_item(
                        member,
                        event["sourceApp"],
                        event["externalNoteId"],
                        str(uuid4()),
                        json.dumps(event).encode(),
                        "/api/notes/v1/items/viewer-note",
                        event=validate_note_event(event),
                    )
                    with auth.transaction() as db:
                        db.execute(
                            "UPDATE wb_auth_members SET role='viewer',authz_version=authz_version+1 WHERE user_id=?",
                            (viewer,),
                        )
                    with closing(sqlite3.connect(database)) as db:
                        count = db.execute(
                            "SELECT count(*) FROM sqlite_master WHERE type='table'"
                        ).fetchone()[0]
                    assert count == 36
                    catalog = fixture.rows(
                        "SELECT report_id,report_version FROM wb_research_reports"
                    )
                    metadata.update(
                        sessionId=session,
                        memoryId=memory,
                        tableCount=count,
                        sqliteVersion=sqlite3.sqlite_version,
                        reportVersions={row["report_id"]: row["report_version"] for row in catalog},
                        viewerStudyId=viewer_study["id"],
                        viewerSession=viewer_session,
                        viewerMemories=[pending, committed, deleted],
                    )
                (root / "ready.json").write_text(json.dumps(metadata))
                try:
                    yield
                finally:
                    if remote is not None:
                        await remote.aclose()

        app.router.lifespan_context = seeded_lifespan
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="error", access_log=False, lifespan="on")
        )
        await server.serve(sockets=[listener])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--version", type=int, choices=(3, 4), required=True)
    args = parser.parse_args()
    try:
        asyncio.run(serve(args.root, args.version))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
