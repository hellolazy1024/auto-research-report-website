"""Final audit: real SQLite, HTTP, signer, authorization and physical-erasure contracts.

Everything runs in pytest-owned directories against an in-process ASGI app. The
only external process is the checked-in Node reference signer; no service starts.
Credentials are generated per fixture and never included in assertion diagnostics.
"""

import asyncio
import gzip
import hashlib
import inspect
import json
import os
import runpy
import secrets
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from itertools import combinations, count
from pathlib import Path
from threading import Barrier, Event
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from research_workbench import security as boundary_module
from research_workbench.agent_notes import NotesError, NotesService, build_agent_notes_router
from research_workbench.agent_notes.validation import validate_note_event
from research_workbench.agent_skills.outbox_worker import AgentOutboxWorker
from research_workbench.agent_storage import (
    ALL_RBAC_ROLES,
    EXPECTED_WEBSITE_V4_TABLES,
    ControlPlaneStore,
    SourceDeletedError,
    UserKBStore,
    migrate_control_plane_to_v4,
)
from research_workbench.agent_storage.cold_retention import (
    apply_report_cold_archive,
    archive_inactive_sessions,
    load_cold_session,
)
from research_workbench.archive_contract import (
    ARCHIVE_SCHEMA_VERSION,
    EXPECTED_WEBSITE_TABLES,
    WORKSPACE_TABLES,
    ArchiveMigrationRequired,
    require_archive_schema,
)
from research_workbench.auth import AuthConfig, AuthError, AuthService, AuthStore, CurrentMember
from research_workbench.auth.local_admin import manage_local_admin
from research_workbench.auth.models import GitHubIdentity
from research_workbench.auth.security import AuthSecurityMiddleware, csrf_token, fingerprint
from research_workbench.auth.service import require_agent_member, require_member, require_role
from research_workbench.config import WorkbenchConfig
from research_workbench.research.schema import CATALOG_SCHEMA, DELIVERY_SCHEMA, SCHEMA
from research_workbench.security import RequestBoundary, error_response

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
SIGNERS = ROOT / "docs/contracts/notes-integration"
ORIGIN = "https://notes-memory.example.test"
NOW = 1_800_000_000
OWNER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
ADMIN = "33333333-3333-4333-8333-333333333333"
REPORT = "44444444-4444-4444-8444-444444444444"
PROJECT = "55555555-5555-4555-8555-555555555555"
SOURCE_APP = "notes-reader"
INTEGRATION = "test-notes-integration"
BATCH_PATH = "/api/integrations/notes/v1/events:batch"
ITEMS_PATH = "/api/notes/v1/items"
TOKENS_PATH = "/api/notes/v1/tokens"
MEMORIES_PATH = "/api/agent/memories"
COOKIE = "__Host-workbench_session"
ROLES = ("viewer", "researcher", "maintainer", "admin")
IDENTITIES = {
    OWNER: GitHubIdentity(7001, "alice"),
    OTHER: GitHubIdentity(7002, "bob"),
    ADMIN: GitHubIdentity(7003, "administrator"),
}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def note_event(external="note-one", version=1, **changes):
    return {
        "externalNoteId": external,
        "sourceApp": SOURCE_APP,
        "version": version,
        "operation": "upsert",
        "visibility": "private",
        "target": {"dailyReportId": "daily-2026-12-01", "anchor": "paper-one"},
        "highlightText": "Private highlighted research 📝",
        "noteMarkdown": "Private owner annotation",
        "tags": ["research"],
        "color": "yellow",
        "createdAt": "2026-12-01T09:00:00Z",
        "updatedAt": "2026-12-01T10:00:00Z",
        **changes,
    }


def delete_event(external="note-one", version=2):
    return {
        key: value
        for key, value in note_event(
            external,
            version,
            operation="delete",
            deletedAt="2026-12-01T11:00:00Z",
        ).items()
        if key not in {"target", "highlightText", "noteMarkdown", "tags", "color"}
    }


def batch_payload(events=None, identity=None):
    return {
        "schemaVersion": 1,
        "identity": identity or {"kind": "workbench_user_id", "value": OWNER},
        "events": [note_event()] if events is None else events,
    }


def item_path(external="note-one"):
    return f"{ITEMS_PATH}/{external}?sourceApp={SOURCE_APP}"


def assert_error(response, status, code, *, notes=True):
    # Do not include response content in status assertions: token creation may
    # legitimately return a one-time credential on an unexpected success.
    assert response.status_code == status
    value = response.json()
    if notes:
        assert set(value) == {"error"}
        error = value["error"]
        assert set(error) == {"code", "message", "requestId"}
        assert str(UUID(error["requestId"])) == error["requestId"]
        assert UUID(error["requestId"]).version == 4
        assert isinstance(error["message"], str) and error["message"]
    else:
        error = value["detail"]
    assert error["code"] == code
    assert response.headers["cache-control"] == "no-store"


def _build_baseline(path, version):
    """Frozen real auth v1/v2 DDL plus the production archive v3 schema."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript((FIXTURES / "auth/legacy-auth-v1.sql").read_text())
        db.execute("DROP TABLE migration_unrelated_private_sentinel")
        for table in (
            "wb_auth_invitations",
            "wb_auth_sessions",
            "wb_auth_oauth",
            "wb_auth_notices",
            "wb_auth_audit",
            "wb_auth_members",
        ):
            db.execute(f"DELETE FROM {table}")
        db.commit()
        db.executescript(SCHEMA + DELIVERY_SCHEMA + CATALOG_SCHEMA)
        db.execute("INSERT INTO wb_research_meta VALUES(3)")
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("INSERT INTO wb_runtime_meta VALUES('origin',?)", (ORIGIN,))
        db.commit()
        if version >= 2:
            db.executescript((FIXTURES / "auth/pr103-auth-v2.sql").read_text())
    path.chmod(0o600)
    if version >= 3:
        AuthStore(path).initialize()
    if version == 4:
        migrate_control_plane_to_v4(path)


@pytest.fixture(scope="session")
def database_templates(tmp_path_factory):
    directory = tmp_path_factory.mktemp("notes-memory-templates")
    templates = {}
    for version in (1, 2, 3, 4):
        path = directory / f"v{version}" / "workbench.sqlite3"
        _build_baseline(path, version)
        templates[version] = path
    return templates


@pytest.fixture
def database_factory(tmp_path, database_templates):
    sequence = count()

    def make(version=4):
        directory = tmp_path / f"database-{next(sequence)}"
        directory.mkdir(mode=0o700)
        path = directory / "workbench.sqlite3"
        shutil.copyfile(database_templates[version], path)
        path.chmod(0o600)
        return path

    return make


def _seed_members(path, version):
    with closing(sqlite3.connect(path)) as db:
        for owner, identity in IDENTITIES.items():
            role = "admin" if owner == ADMIN else "researcher"
            db.execute(
                "INSERT INTO wb_auth_members(user_id,github_id,github_login,username,display_name,"
                "is_admin,status,daily_generation_limit,active_job_limit,created_at"
                + (",role,authz_version" if version == 4 else "")
                + ") VALUES(?,?,?,?,?,?,'active',100,5,?"
                + (",?,1" if version == 4 else "")
                + ")",
                (
                    owner,
                    identity.github_id,
                    identity.github_login,
                    identity.github_login,
                    identity.github_login,
                    int(role == "admin"),
                    NOW,
                    *((role,) if version == 4 else ()),
                ),
            )
        db.commit()


class OfflineGitHub:
    """Only the remote identity exchange is replaced; OAuth/session HTTP is real."""

    def authorization_url(self, state, challenge):
        return f"https://github.example.invalid/authorize?state={state}"

    async def identity_from_code(self, code, verifier):
        return IDENTITIES[code]


async def asgi_request(
    app, method, path, *, headers=(), body=b"", chunks=None, raw_path=None, receive_delay=0
):
    """Preserve duplicate headers, chunk framing and unnormalized traversal paths."""
    parsed = urlsplit(path)
    parts = list(chunks) if chunks is not None else [body]
    parts = parts or [b""]
    pending = iter(enumerate(parts))
    messages = []
    complete = asyncio.Event()
    reads = 0

    async def receive():
        nonlocal reads
        if receive_delay:
            await asyncio.sleep(receive_delay)
        try:
            index, chunk = next(pending)
        except StopIteration:
            await complete.wait()
            return {"type": "http.disconnect"}
        reads += 1
        return {"type": "http.request", "body": chunk, "more_body": index < len(parts) - 1}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            complete.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "scheme": "https",
        "method": method,
        "path": unquote(parsed.path),
        "raw_path": raw_path if raw_path is not None else parsed.path.encode("ascii"),
        "query_string": parsed.query.encode("ascii"),
        "root_path": "",
        "headers": [
            (b"host", urlsplit(ORIGIN).netloc.encode("ascii")),
            *((name.lower().encode("ascii"), value.encode("latin-1")) for name, value in headers),
        ],
        "client": ("127.0.0.1", 12345),
        "server": (urlsplit(ORIGIN).hostname, 443),
    }
    await app(scope, receive, send)
    starts = [m for m in messages if m["type"] == "http.response.start"]
    assert len(starts) == 1
    return httpx.Response(
        starts[0]["status"],
        headers=starts[0]["headers"],
        content=b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body"),
        extensions={"request_chunks_read": reads},
    )


class APIHarness:
    def __init__(self, path, signer, version):
        self.path = path
        self.clock = lambda: NOW
        self.signer = signer
        self.sequence = count(1)
        self.sessions = {}
        self.keys = {"v1": secrets.token_urlsafe(32), "v2": secrets.token_urlsafe(32)}
        self.config = AuthConfig(
            ORIGIN, "test-client", secrets.token_urlsafe(32), bootstrap_github_id=7003
        )
        self.store = AuthStore(path, clock=self.clock)
        self.control = ControlPlaneStore(path, clock=self.clock) if version == 4 else None
        self.kb = UserKBStore(path.parent, clock=self.clock)
        self.auth = AuthService(self.config, self.store, OfflineGitHub())
        self.app = FastAPI()
        self.auth.install(self.app)
        if version == 4:
            self.mount_notes()

        @self.app.post("/api/boundary-body")
        async def echo_body(request: Request, member=Depends(require_member)):
            return {"bytes": len(await request.body())}

        @self.app.get("/api/probe/agent")
        def agent_member(member=Depends(require_agent_member)):
            return member.public()

        def role_probe(dependency):
            def endpoint(member=Depends(dependency)):
                return member.public()

            return endpoint

        for role in ROLES:
            self.app.add_api_route(
                "/api/probe/role/" + role, role_probe(require_role(role)), methods=["GET"]
            )
        self.app.add_api_route(
            "/api/probe/writer",
            role_probe(require_role("researcher", "maintainer", "admin")),
            methods=["GET"],
        )

        @self.app.post("/api/agent/sessions/{session_id}/turns")
        async def turn(request: Request, member=Depends(require_agent_member)):
            return {"bytes": len(await request.body())}

        @self.app.get("/api/agent/turns/{turn_id}/events")
        async def events(member=Depends(require_agent_member)):
            async def stream():
                yield b"event: started\ndata: {}\n\n"
                await asyncio.sleep(0.02)
                yield b"event: completed\ndata: {}\n\n"

            return StreamingResponse(stream(), media_type="text/event-stream")

        self.app.add_middleware(
            RequestBoundary, config=WorkbenchConfig(ORIGIN, path.parent, minimum_free_bytes=0)
        )
        self.client = TestClient(self.app, base_url=ORIGIN, follow_redirects=False)
        if version == 4:
            self.control.register_external_integration(INTEGRATION, SOURCE_APP, "v1")
            self.control.bind_integration_user(
                INTEGRATION, OWNER, "stable-external-owner", verified_at=NOW
            )

    def resolve_secret(self, integration, key_id):
        if integration != INTEGRATION:
            raise KeyError(integration)
        return self.keys[key_id]

    def mount_notes(self):
        router = build_agent_notes_router(
            member_dependency=require_agent_member,
            control_store=self.control,
            kb_store=self.kb,
            auth_config=self.config,
            integration_secret_resolver=self.resolve_secret,
            clock=self.clock,
        )
        self.notes_service = router.service
        self.app.include_router(router)

    def login(self, owner=OWNER):
        self.client.cookies.clear()
        begin = self.client.get("/auth/github/login")
        assert begin.status_code == 302
        state = parse_qs(urlsplit(begin.headers["location"]).query)["state"][0]
        callback = self.client.get("/auth/github/callback", params={"state": state, "code": owner})
        assert callback.status_code == 303
        token = self.client.cookies.get(COOKIE)
        assert token is not None
        self.client.cookies.clear()
        self.sessions[owner] = token
        session = self.client.get("/api/session", headers={"Cookie": f"{COOKIE}={token}"})
        assert session.status_code == 200
        return token

    def headers(self, owner=OWNER, *, pat=None, csrf=True, origin=ORIGIN, token=None):
        headers = {}
        if pat is not None:
            headers["Authorization"] = "Bearer " + pat
        else:
            token = token or self.sessions.get(owner) or self.login(owner)
            headers["Cookie"] = f"{COOKIE}={token}"
            if csrf:
                headers["X-CSRF-Token"] = csrf_token(token)
        if origin is not None:
            headers["Origin"] = origin
        return headers

    def request(self, method, path, *, owner=OWNER, pat=None, headers=None, **kwargs):
        combined = self.headers(owner, pat=pat)
        combined.update(headers or {})
        return self.client.request(method, path, headers=combined, **kwargs)

    def raw(self, method, path, **kwargs):
        return asyncio.run(asgi_request(self.app, method, path, **kwargs))

    def signed_headers(
        self,
        raw,
        *,
        key_id="v1",
        nonce=None,
        key=None,
        timestamp=NOW,
        runtime="python",
        modern=True,
        method="POST",
        path=BATCH_PATH,
    ):
        number = next(self.sequence)
        nonce = nonce or f"test-notes-nonce-{number:032d}"
        key = key or f"test-idempotency-{number}"
        fields = {
            "integration_id": INTEGRATION,
            "timestamp": str(timestamp),
            "nonce": nonce,
            "method": method,
            "path_and_query": path,
            "idempotency_key": key,
            "raw_body": raw,
        }
        reference = self.signer["sign_headers"](self.keys[key_id], **fields)
        if runtime == "node":
            completed = subprocess.run(
                [
                    "node",
                    str(SIGNERS / "hmac_signer.mjs"),
                    "sign",
                    "--integration-id",
                    INTEGRATION,
                    "--timestamp",
                    str(timestamp),
                    "--nonce",
                    nonce,
                    "--method",
                    method,
                    "--path-and-query",
                    path,
                    "--idempotency-key",
                    key,
                ],
                input=raw,
                capture_output=True,
                env={**os.environ, "NOTES_HMAC_SECRET": self.keys[key_id]},
                check=True,
                timeout=10,
            )
            signed = json.loads(completed.stdout)
            assert signed == reference
        else:
            signed = reference
        if not modern:
            return {name: value for name, value in signed.items() if "_" not in name}
        return {
            "X-WB-Integration-Id": signed["X-Integration-Id"],
            "X-WB-Key-Id": key_id,
            "X-WB-Timestamp": signed["X-Timestamp"],
            "X-WB-Nonce": signed["X-Nonce"],
            "X-WB-Content-SHA256": signed["body_sha256"],
            "X-WB-Signature": signed["X-Signature-256"],
            "Idempotency-Key": key,
            "Content-Type": "application/json",
        }

    def batch(self, events=None, *, identity=None, raw=None, **signing):
        raw = json_bytes(batch_payload(events, identity)) if raw is None else raw
        return self.client.post(
            BATCH_PATH, content=raw, headers=self.signed_headers(raw, **signing)
        )

    def put(self, event=None, *, owner=OWNER, pat=None, key=None):
        event = note_event() if event is None else event
        return self.request(
            "PUT",
            item_path(event["externalNoteId"]),
            owner=owner,
            pat=pat,
            json=event,
            headers={"Idempotency-Key": key or f"direct-{next(self.sequence)}"},
        )

    def delete(self, external="note-one", version=2, *, owner=OWNER, pat=None):
        return self.request(
            "DELETE",
            item_path(external),
            owner=owner,
            pat=pat,
            headers={
                "Idempotency-Key": f"delete-{next(self.sequence)}",
                "X-Note-Version": str(version),
            },
        )

    def issue_pat(self, owner=OWNER, scopes=("notes:read", "notes:write")):
        response = self.request("POST", TOKENS_PATH, owner=owner, json={"scopes": list(scopes)})
        assert response.status_code == 201
        return response.json()

    def role(self, role, owner=OWNER):
        return self.store.update_member(ADMIN, owner, {"role": role})

    def report(self, *, deleted=False, cutoff=NOW + 30 * 86400):
        with self.control.transaction() as db:
            db.execute(
                "INSERT INTO wb_research_studies(id,owner_user_id,name,description,created_at,updated_at) "
                "VALUES(?,?,'Private project','Private project description',?,?)",
                (PROJECT, OWNER, NOW, NOW),
            )
            db.execute(
                "INSERT INTO wb_research_reports(report_id,job_id,owner_user_id,study_id,job_number,"
                "study_name_snapshot,query_snapshot,days,generation_config_identity,report_version,"
                "finished_at,user_readable_until,visibility_days,policy_version,archive_state,"
                "content_state,delete_requested_at,quality_summary_json,created_at,updated_at) "
                "VALUES(?,?,?,?,1,'Private report title','Private query sentinel',30,'config','1',"
                "?,?,30,'report-online-30d-v1','online',?,?,'{}',?,?)",
                (
                    REPORT,
                    REPORT,
                    OWNER,
                    PROJECT,
                    NOW - 30 * 86400,
                    cutoff,
                    "deleting" if deleted else "ready",
                    NOW if deleted else None,
                    NOW,
                    NOW,
                ),
            )
        return {
            "reportId": REPORT,
            "sectionId": "/sections/0",
            "anchor": "/sections/0/paragraphs/0",
        }


@pytest.fixture(scope="session")
def python_signer():
    return runpy.run_path(str(SIGNERS / "hmac_signer.py"))


@pytest.fixture
def api_factory(database_factory, python_signer):
    with ExitStack() as stack:

        def make(version=4):
            path = database_factory(version)
            _seed_members(path, version)
            api = APIHarness(path, python_signer, version)
            stack.callback(api.kb.pool.close_all)
            stack.enter_context(api.client)
            return api

        yield make


@pytest.fixture
def api(api_factory):
    return api_factory()


def test_read_only_policy_applies_to_existing_notes_credentials(api):
    api.login()
    pat = api.issue_pat()["token"]
    assert api.put(pat=pat).status_code == 200
    assert api.batch([note_event(external="from-integration")]).status_code == 200

    policy = replace(api.config, read_only_user_ids=frozenset({OWNER}))
    api.auth.config = policy
    api.notes_service.auth_config = policy

    assert_error(api.put(note_event(external="new-direct"), pat=pat), 403, "read_only_account")
    assert_error(api.delete(pat=pat), 403, "read_only_account")
    assert_error(api.batch([note_event(external="new-integrated")]), 403, "read_only_account")
    assert_error(
        api.batch([delete_event(external="from-integration", version=2)]), 403, "read_only_account"
    )
    assert api.request("GET", item_path(), pat=pat).status_code == 200
    assert api.request("GET", item_path("from-integration"), pat=pat).status_code == 200
    assert api.request("GET", item_path("new-direct"), pat=pat).status_code == 404
    assert api.request("GET", item_path("new-integrated"), pat=pat).status_code == 404


@pytest.mark.parametrize("version,table_count", [(1, 19), (2, 20), (3, 20), (4, 32), (4, 36)])
def test_startup_accepts_exact_real_schema_without_writes(database_factory, version, table_count):
    database = database_factory(version)
    if version == 4 and table_count == 32:
        with closing(sqlite3.connect(database)) as db, db:
            for table in WORKSPACE_TABLES:
                db.execute(f"DROP TABLE {table}")
    with closing(sqlite3.connect(database)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert len(tables) == table_count
        assert tables == (
            EXPECTED_WEBSITE_V4_TABLES - (WORKSPACE_TABLES if table_count == 32 else set())
            if version == 4
            else EXPECTED_WEBSITE_TABLES
            - WORKSPACE_TABLES
            - ({"wb_auth_local_credentials"} if version == 1 else set())
        )
        assert db.execute("SELECT version FROM wb_auth_schema").fetchone() == (min(version, 3),)
        if version == 4:
            assert db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
            ).fetchone() == ("4",)
    before = database.read_bytes()
    assert ARCHIVE_SCHEMA_VERSION == 3
    assert require_archive_schema(database, website=True) == 3
    assert database.read_bytes() == before


@pytest.mark.parametrize(
    "tamper",
    [
        "CREATE TABLE wb_extra_rogue(id TEXT)",
        "DROP TABLE wb_agent_stream_attempts",
        "DROP INDEX wb_agent_usage_day",
        "ALTER TABLE wb_agent_meta DROP COLUMN updated_at",
    ],
    ids=["rogue-table", "missing-table", "missing-index", "missing-column"],
)
def test_startup_rejects_v4_structural_tampering(database_factory, tamper):
    # The v4 control schema defines no triggers; its required indexes and columns
    # are tested here. The separate private KB's FTS triggers are exercised below.
    database = database_factory()
    with closing(sqlite3.connect(database)) as db:
        db.execute(tamper)
        db.commit()
    before = database.read_bytes()
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(database, website=True)
    assert database.read_bytes() == before


@pytest.mark.parametrize("marker", ["999", "5", ""])
def test_startup_rejects_unknown_workbench_marker(database_factory, marker):
    database = database_factory()
    with closing(sqlite3.connect(database)) as db:
        db.execute(
            "UPDATE wb_runtime_meta SET value=? WHERE key='workbench_schema_version'", (marker,)
        )
        db.commit()
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(database, website=True)


@pytest.mark.parametrize("archive_version", [1, 2, 4])
def test_v4_marker_never_overrides_archive_v3_gate(database_factory, archive_version):
    database = database_factory()
    with closing(sqlite3.connect(database)) as db:
        db.execute("UPDATE wb_research_meta SET version=?", (archive_version,))
        db.commit()
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(database, website=True)


@pytest.mark.parametrize("version", [3, 4])
def test_local_admin_provision_rotate_disable_and_last_admin(database_factory, version):
    database = database_factory(version)
    directory = database.parent
    output = directory / "password-output"
    receipt = manage_local_admin(directory, "FirstAdmin", password_out=output)
    owner = receipt["userId"]
    assert output.stat().st_mode & 0o777 == 0o600
    store = AuthStore(database, clock=lambda: NOW)
    member = store.require_active_member(owner)
    assert member.is_admin and member.role == "admin" and member.authz_version == 1
    token = store.create_session_for_user(owner, 3600)
    manage_local_admin(directory, "FirstAdmin", action="rotate-password", password_out=output)
    assert store.require_active_member(owner).authz_version == (2 if version == 4 else 1)
    with store.connection() as db:
        assert db.execute(
            "SELECT revoked_at IS NOT NULL,revoke_reason FROM wb_auth_sessions WHERE token_hash=?",
            (fingerprint(token),),
        ).fetchone() == (1, "password_rotated")
    manage_local_admin(directory, "SecondAdmin", password_out=directory / "second-output")
    token = store.create_session_for_user(owner, 3600)
    manage_local_admin(directory, "FirstAdmin", action="disable")
    with store.connection() as db:
        columns = "status,role,authz_version" if version == 4 else "status,is_admin"
        assert db.execute(
            f"SELECT {columns} FROM wb_auth_members WHERE user_id=?", (owner,)
        ).fetchone() == (("disabled", "admin", 3) if version == 4 else ("disabled", 1))
        assert db.execute(
            "SELECT revoked_at IS NOT NULL,revoke_reason FROM wb_auth_sessions WHERE token_hash=?",
            (fingerprint(token),),
        ).fetchone() == (1, "disabled")
    with pytest.raises(ValueError, match="last active administrator"):
        manage_local_admin(directory, "SecondAdmin", action="disable")
    assert require_archive_schema(database, website=True) == 3


@pytest.mark.parametrize("version", [3, 4])
def test_local_admin_rejects_unknown_tables_before_any_mutation(database_factory, version):
    database = database_factory(version)
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE wb_extra_rogue(id TEXT)")
        db.commit()
    before = database.read_bytes()
    output = database.parent / "must-not-exist"
    with pytest.raises(ValueError):
        manage_local_admin(database.parent, "BlockedAdmin", password_out=output)
    assert not output.exists()
    assert database.read_bytes() == before


def test_current_member_defaults_and_backward_compatible_public_projection():
    legacy = CurrentMember(OWNER, 7001, "alice", False, "active", 5, 1)
    assert legacy.role == "researcher" and legacy.authz_version == 1
    expected = {
        "user_id": OWNER,
        "github_id": 7001,
        "github_login": "alice",
        "is_admin": False,
        "status": "active",
        "daily_generation_limit": 5,
        "active_job_limit": 1,
        "auth_provider": "github",
        "auth_kind": "github",
        "username": "alice",
        "display_name": "alice",
    }
    assert legacy.public() == expected
    assert replace(legacy, is_admin=True).role == "admin"
    assert replace(legacy, _authz_fields=True).public() == {
        **expected,
        "role": "researcher",
        "authz_version": 1,
    }
    assert ALL_RBAC_ROLES == {"anonymous", *ROLES}


def test_migrated_epoch_zero_session_is_stale_in_store_and_http(api_factory):
    api = api_factory(version=3)
    token = api.login()
    migrate_control_plane_to_v4(api.path)
    api.control = ControlPlaneStore(api.path, clock=api.clock)
    api.mount_notes()
    with api.store.connection() as db:
        assert (
            db.execute(
                "SELECT authz_version FROM wb_auth_sessions WHERE token_hash=?",
                (fingerprint(token),),
            ).fetchone()[0]
            == 0
        )
    with pytest.raises(AuthError) as caught:
        api.store.authenticate(token, 86400)
    assert caught.value.status_code == 401 and caught.value.detail["code"] == "authz_stale"
    for path in ("/api/session", "/api/probe/agent", ITEMS_PATH, MEMORIES_PATH):
        assert_error(
            api.request("GET", path),
            401,
            "authz_stale",
            notes=path in {ITEMS_PATH, MEMORIES_PATH},
        )


def test_role_status_transitions_invalidate_every_prior_cookie_csrf_and_pat(api):
    credentials = []
    observed_pat_results = []
    for changes, expected_epoch in (
        ({"role": "maintainer"}, 2),
        ({"role": "viewer"}, 3),
        ({"status": "disabled"}, 4),
        ({"status": "active"}, 5),
    ):
        before = api.control.get_member_authz(OWNER)
        if before["status"] == "active":
            token = api.login()
            issued = api.issue_pat(scopes=("notes:read",))
            credentials.append((token, issued["token"]))
        member = api.store.update_member(ADMIN, OWNER, changes)
        assert member.authz_version == expected_epoch
        assert api.control.get_member_authz(OWNER)["authz_version"] == expected_epoch
        for token, pat in credentials:
            with pytest.raises(AuthError) as caught:
                api.store.authenticate(token, 86400)
            assert caught.value.status_code == 401
            assert caught.value.detail["code"] == "authz_stale"
            # Staleness precedes downstream CSRF, including an invalid CSRF.
            assert_error(
                api.client.post(
                    "/api/boundary-body",
                    headers={**api.headers(token=token), "X-CSRF-Token": "0" * 64},
                ),
                401,
                "authz_stale",
                notes=False,
            )
            response = api.request("GET", ITEMS_PATH, pat=pat)
            observed_pat_results.append(
                (expected_epoch, response.status_code, response.json()["error"]["code"])
            )
        if member.status == "active":
            fresh = api.login()
            current, _ = api.store.authenticate(fresh, 86400)
            assert current.authz_version == expected_epoch
    # Run through re-enable before reporting a disabled-account precedence bug.
    assert observed_pat_results == [
        (epoch, 401, "authz_stale")
        for epoch, count_ in ((2, 1), (3, 2), (4, 3), (5, 3))
        for _ in range(count_)
    ]


def test_concurrent_distinct_role_changes_never_lose_an_epoch_increment(api):
    expected_epoch = 1
    with ThreadPoolExecutor(max_workers=3) as workers:
        for _ in range(5):
            # Every concurrent assignment is distinct from the starting role and
            # from the other assignments; no no-op can mask a lost increment.
            assert api.role("admin").authz_version == expected_epoch + 1
            expected_epoch += 1
            barrier = Barrier(3)

            def change(role):
                barrier.wait(timeout=10)
                return api.store.update_member(ADMIN, OWNER, {"role": role}).authz_version

            futures = [workers.submit(change, role) for role in ROLES[:3]]
            observed = sorted(future.result(timeout=20) for future in futures)
            assert observed == list(range(expected_epoch + 1, expected_epoch + 4))
            expected_epoch += 3
            assert api.control.get_member_authz(OWNER)["authz_version"] == expected_epoch


def test_noop_membership_and_quota_edits_preserve_current_session_epoch(api):
    token = api.login()
    pat = api.issue_pat(scopes=("notes:read",))["token"]
    for changes in (
        {"role": "researcher", "is_admin": False},
        {"status": "active"},
        {"daily_generation_limit": 17, "active_job_limit": 3},
    ):
        assert api.store.update_member(ADMIN, OWNER, changes).authz_version == 1
        assert api.store.authenticate(token, 86400)[0].authz_version == 1
        assert api.request("GET", ITEMS_PATH, pat=pat).status_code == 200


@pytest.mark.parametrize("changes", [{"role": "viewer"}, {"status": "disabled"}])
def test_last_active_admin_cannot_be_demoted_or_disabled(api, changes):
    before = api.control.get_member_authz(ADMIN)
    with pytest.raises(AuthError) as caught:
        api.store.update_member(ADMIN, ADMIN, changes)
    assert caught.value.status_code == 409 and caught.value.detail["code"] == "last_admin"
    assert api.control.get_member_authz(ADMIN) == before


@pytest.mark.parametrize("changes", [{"role": "viewer"}, {"status": "disabled"}])
def test_concurrent_two_admin_self_changes_keep_one_active_admin(api, changes):
    api.role("admin", OTHER)
    barrier = Barrier(2)

    def demote(owner):
        barrier.wait(timeout=10)
        try:
            return api.store.update_member(owner, owner, changes)
        except AuthError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(demote, owner) for owner in (ADMIN, OTHER)]
        results = [future.result(timeout=20) for future in futures]
    assert sum(isinstance(result, CurrentMember) for result in results) == 1
    errors = [result for result in results if isinstance(result, AuthError)]
    assert len(errors) == 1 and errors[0].status_code == 409
    assert errors[0].detail["code"] == "last_admin"
    with api.store.connection() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM wb_auth_members WHERE role='admin' AND is_admin=1 AND status='active'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize(
    "changes", [{"role": "viewer", "is_admin": True}, {"role": "admin", "is_admin": False}]
)
def test_contradictory_role_and_admin_rejected_atomically_by_store_and_http(api, changes):
    before = api.control.get_member_authz(OWNER)
    with pytest.raises(AuthError) as caught:
        api.store.update_member(ADMIN, OWNER, changes)
    assert caught.value.status_code == 422
    assert_error(
        api.request("PATCH", f"/api/admin/members/{OWNER}", owner=ADMIN, json=changes),
        422,
        "invalid_input",
        notes=False,
    )
    # Public compatibility is snake_case; an isAdmin field is also forbidden.
    camel = {"role": changes["role"], "isAdmin": changes["is_admin"]}
    assert_error(
        api.request("PATCH", f"/api/admin/members/{OWNER}", owner=ADMIN, json=camel),
        422,
        "input_invalid",
        notes=False,
    )
    assert api.control.get_member_authz(OWNER) == before


@pytest.mark.parametrize("role", ROLES)
def test_agent_member_and_exact_role_dependencies_across_all_admitted_roles(api, role):
    api.role(role)
    api.login()
    assert api.request("GET", "/api/probe/agent").status_code == 200
    for allowed in ROLES:
        response = api.request("GET", "/api/probe/role/" + allowed)
        if role == allowed:
            assert response.status_code == 200 and response.json()["role"] == role
        else:
            assert_error(response, 403, "forbidden", notes=False)
    response = api.request("GET", "/api/probe/writer")
    assert response.status_code == (403 if role == "viewer" else 200)


@pytest.mark.parametrize("state", ["disabled", "stale", "anonymous"])
def test_agent_and_role_dependencies_fail_closed_for_noncurrent_members(api, state):
    token = api.login()
    if state != "anonymous":
        with api.store.transaction() as db:
            db.execute(
                "UPDATE wb_auth_members SET "
                + ("status='disabled'" if state == "disabled" else "authz_version=authz_version+1")
                + " WHERE user_id=?",
                (OWNER,),
            )
    for path in ("/api/probe/agent", *("/api/probe/role/" + role for role in ROLES)):
        response = api.client.get(
            path, headers={} if state == "anonymous" else api.headers(token=token)
        )
        status, code = {
            "disabled": (403, "member_disabled"),
            "stale": (401, "authz_stale"),
            "anonymous": (401, "authentication_required"),
        }[state]
        assert_error(response, status, code, notes=False)


@pytest.mark.parametrize("roles", [(), ("anonymous",), ("viewer", "bogus")])
def test_require_role_configuration_rejects_invalid_roles(roles):
    with pytest.raises(ValueError):
        require_role(*roles)


def test_admin_metrics_are_aggregate_only_without_private_content_leaks(api):
    target = api.report()
    event = note_event(target=target, noteMarkdown="Private metrics note sentinel")
    assert api.put(event).status_code == 200
    session = api.kb.create_session(OWNER, title="Private session sentinel")
    memory = api.kb.propose_memory(OWNER, session, "Private metrics memory sentinel")
    api.kb.confirm_memory(OWNER, memory)
    api.control.configure_agent_meta(
        OWNER,
        daily_turn_limit=10,
        daily_token_limit=1000,
        daily_cost_nusd_limit=10000,
        execution_limit=2,
        stream_limit=2,
        burst_60s_limit=10,
    )
    for index in range(2):
        turn = api.control.reserve_agent_turn(
            OWNER,
            session,
            idempotency_digest=hashlib.sha256(f"metrics-{index}".encode()).hexdigest(),
            request_digest=hashlib.sha256(b"Private query sentinel").hexdigest(),
            authz_version=1,
            reserved_tokens=100,
            reserved_cost_nusd=100,
            price_version="test-v1",
        )
        if index == 0:
            api.control.settle_agent_turn(turn["turn_id"], actual_tokens=7, actual_cost_nusd=17)
    response = api.request("GET", "/api/admin/agent/metrics", owner=ADMIN)
    assert response.status_code == 200
    assert response.json() == {
        "turn_count": 2,
        "actual_tokens": 7,
        "actual_cost_nusd": 17,
        "active_executions": 1,
        "error_count": 0,
        "active_streams": 0,
    }
    assert all(type(value) is int for value in response.json().values())
    for private in (OWNER, REPORT, PROJECT, session, memory, "Private", event["noteMarkdown"]):
        assert private not in response.text


@pytest.mark.parametrize("role", ["viewer", "researcher", "maintainer"])
def test_metrics_reject_nonadmins(api, role):
    api.role(role)
    api.login()
    assert_error(api.request("GET", "/api/admin/agent/metrics"), 403, "admin_required", notes=False)


def test_metrics_on_v3_are_safely_unconfigured(api_factory):
    api = api_factory(version=3)
    response = api.request("GET", "/api/admin/agent/metrics", owner=ADMIN)
    assert response.status_code == 200 and response.json() == {"unconfigured": True}


@pytest.mark.parametrize("streamed", [False, True], ids=["content-length", "chunked"])
def test_default_route_has_exact_16_kib_limit(api, streamed):
    headers = api.headers()
    maximum = 16 * 1024
    for size in (maximum, maximum + 1):
        framing = (
            {"chunks": [b"x" * maximum, b"x"]}
            if streamed and size > maximum
            else {"body": b"x" * size}
        )
        wire_headers = list(headers.items())
        if not streamed:
            wire_headers.append(("Content-Length", str(size)))
        response = api.raw("POST", "/api/boundary-body", headers=wire_headers, **framing)
        if size == maximum:
            assert response.status_code == 200 and response.json() == {"bytes": maximum}
        else:
            assert_error(response, 413, "request_too_large", notes=False)


def test_local_auth_accepts_4_kib_and_rejects_next_byte_before_validation(api):
    raw = json_bytes({"username": "local-limit-user", "password": secrets.token_urlsafe(24)})
    response = api.client.post(
        "/auth/local/register",
        content=raw + b" " * (4096 - len(raw)),
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert response.status_code == 201
    api.client.cookies.clear()
    for path in ("/auth/local/register", "/auth/local/login"):
        for framing in ({"body": b"x" * 4097}, {"chunks": [b"x" * 4096, b"x"]}):
            response = api.raw("POST", path, headers=[("Origin", ORIGIN)], **framing)
            assert_error(response, 413, "input_too_large", notes=False)


def test_notes_batch_accepts_full_1_mib_and_seven_digit_length_without_origin(api):
    raw = json_bytes(batch_payload())
    raw += b" " * (1024 * 1024 - len(raw))
    headers = api.signed_headers(raw)
    headers["Content-Length"] = str(len(raw))
    assert len(headers["Content-Length"]) == 7
    assert "Origin" not in headers and "Cookie" not in headers
    response = api.raw("POST", BATCH_PATH, headers=list(headers.items()), body=raw)
    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "applied"
    assert api.request("GET", item_path()).status_code == 200


@pytest.mark.parametrize("streamed", [False, True], ids=["content-length", "chunked"])
def test_notes_batch_size_first_beats_bad_auth_duplicate_headers_and_origin(api, streamed):
    maximum = 1024 * 1024
    headers = [
        ("Origin", "https://wrong-origin.example"),
        ("X-WB-Signature", "invalid"),
        ("X-WB-Signature", "also-invalid"),
    ]
    if streamed:
        framing = {"chunks": [b"x" * maximum, b"x"]}
    else:
        headers.append(("Content-Length", str(maximum + 1)))
        framing = {"body": b""}  # Must reject before reading even a single byte.
    response = api.raw("POST", BATCH_PATH, headers=headers, **framing)
    assert_error(response, 413, "payload_too_large")
    assert response.extensions["request_chunks_read"] == (2 if streamed else 0)
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0


def test_valid_signed_batch_rejects_wrong_origin_without_consuming_nonce(api):
    raw = json_bytes(batch_payload())
    headers = api.signed_headers(raw)
    response = api.client.post(
        BATCH_PATH,
        content=raw,
        headers={**headers, "Origin": "https://wrong-origin.example"},
    )
    assert_error(response, 403, "origin_rejected")
    assert api.client.post(BATCH_PATH, content=raw, headers=headers).status_code == 200


def test_direct_notes_accept_full_128_kib_body_with_bearer_and_without_origin(api):
    pat = api.issue_pat()["token"]
    raw = json_bytes(note_event())
    raw += b" " * (128 * 1024 - len(raw))
    response = api.client.put(
        item_path(),
        content=raw,
        headers={
            "Authorization": "Bearer " + pat,
            "Content-Type": "application/json",
            "Idempotency-Key": "full-item-size",
        },
    )
    assert response.status_code == 200 and response.json()["status"] == "applied"


@pytest.mark.parametrize("streamed", [False, True], ids=["content-length", "chunked"])
def test_direct_notes_over_128_kib_uses_notes_size_error_before_auth(api, streamed):
    maximum = 128 * 1024
    headers = [
        ("Origin", "https://wrong.example"),
        ("Authorization", "Bearer invalid"),
        ("Cookie", "unrelated=present"),
    ]
    if streamed:
        framing = {"chunks": [b"x" * maximum, b"x"]}
    else:
        headers.append(("Content-Length", str(maximum + 1)))
        framing = {"body": b""}
    response = api.raw("PUT", item_path(), headers=headers, **framing)
    assert_error(response, 413, "payload_too_large")


@pytest.mark.parametrize("credential", ["none", "cookie", "bearer-and-cookie"])
def test_missing_notes_origin_only_allows_bearer_without_any_cookie(api, credential):
    pat = api.issue_pat()["token"]
    headers = {"Content-Type": "application/json", "Idempotency-Key": "origin-test"}
    if credential == "cookie":
        headers.update(api.headers(origin=None))
    elif credential == "bearer-and-cookie":
        # Even an unrelated Cookie removes the RequestBoundary origin exception.
        headers.update(Authorization="Bearer " + pat, Cookie="unrelated=present")
    response = api.client.put(item_path(), json=note_event(), headers=headers)
    assert_error(
        response,
        400 if credential == "bearer-and-cookie" else 403,
        "invalid_request" if credential == "bearer-and-cookie" else "origin_rejected",
    )


@pytest.mark.parametrize("credential", ["session", "bearer"])
def test_credentials_do_not_override_wrong_notes_origin(api, credential):
    pat = api.issue_pat()["token"]
    headers = {"Authorization": "Bearer " + pat} if credential == "bearer" else api.headers()
    response = api.client.put(
        item_path(),
        json=note_event(),
        headers={
            **headers,
            "Origin": "https://wrong.example",
            "Idempotency-Key": "wrong-origin-pat",
        },
    )
    assert_error(response, 403, "origin_rejected")


@pytest.mark.parametrize("streamed", [False, True], ids=["content-length", "chunked"])
def test_agent_turn_128_kib_ceiling_and_exact_origin(api, streamed):
    path = f"/api/agent/sessions/{uuid4()}/turns"
    headers = list(api.headers().items())
    maximum = 128 * 1024
    accepted = api.raw("POST", path, headers=headers, body=b"x" * maximum)
    assert accepted.status_code == 200 and accepted.json() == {"bytes": maximum}
    framing = {"chunks": [b"x" * maximum, b"x"]} if streamed else {"body": b""}
    if not streamed:
        headers.append(("Content-Length", str(maximum + 1)))
    assert_error(
        api.raw("POST", path, headers=headers, **framing), 413, "request_too_large", notes=False
    )
    for origin in (None, "https://wrong.example"):
        assert_error(
            api.client.post(path, content=b"x", headers=api.headers(origin=origin)),
            403,
            "origin_rejected",
            notes=False,
        )


def test_sse_passes_through_with_no_transform_and_outlives_body_timeout(api, monkeypatch):
    monkeypatch.setattr(boundary_module, "MAX_BODY_SECONDS", 0.001)
    response = api.request("GET", f"/api/agent/turns/{uuid4()}/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.content == b"event: started\ndata: {}\n\nevent: completed\ndata: {}\n\n"


@pytest.mark.parametrize("host", ["spoof.example", "notes-memory.example.test.evil", "localhost"])
def test_host_spoofing_remains_blocked(api, host):
    response = api.client.get("/api/session", headers={"Host": host})
    assert_error(response, 400, "invalid_host", notes=False)


def test_duplicate_host_is_rejected(api):
    response = api.raw("GET", "/api/session", headers=[("Host", urlsplit(ORIGIN).netloc)])
    assert_error(response, 400, "invalid_host", notes=False)


@pytest.mark.parametrize(
    "path",
    [
        "/api/../session",
        "/api/notes/v1/items/../secret",
        "/api/notes/v1/items/a%2fb",
        "/api/notes/v1/items/a%2Fb",
        "/api/notes/v1/items/a%5cb",
        "/api/notes/v1/items/a%00b",
    ],
)
def test_path_traversal_and_encoded_separators_are_not_normalized_away(api, path):
    response = api.raw("GET", path, headers=list(api.headers().items()))
    assert_error(response, 404, "not_found", notes=path.startswith("/api/notes/v1/"))


@pytest.mark.parametrize("runtime", ["python", "node"])
@pytest.mark.parametrize("key_id", ["v1", "v2"])
def test_real_reference_signers_and_key_rotation_persist_exact_unicode_bytes(api, runtime, key_id):
    event = note_event(noteMarkdown="研究笔记 📝\nExact UTF-8 payload")
    raw = json_bytes(batch_payload([event])) + b"\n"
    response = api.batch(raw=raw, runtime=runtime, key_id=key_id)
    assert response.status_code == 200
    outcome = response.json()["results"][0]
    assert outcome["status"] == "applied" and outcome["indexState"] == "pending"
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE external_note_id='note-one'"
        ).fetchone()
        assert row["highlight_text"] == event["highlightText"]
        assert row["note_markdown"] == event["noteMarkdown"]
        assert row["visibility"] == "private" and row["version"] == 1
        assert row["note_id"] == outcome["noteId"]
    with api.control.connection() as db:
        receipt = db.execute("SELECT * FROM wb_integration_receipts").fetchone()
        assert receipt["state"] == "applied"
        assert json.loads(receipt["result_codes_json"]) == ["applied"]
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 1


def test_legacy_reference_header_names_are_still_accepted(api):
    assert api.batch(modern=False).status_code == 200


def test_key_rotation_preserves_idempotency_for_same_raw_body(api):
    raw = json_bytes(batch_payload())
    first = api.batch(raw=raw, key="rotate-and-retry", key_id="v1")
    assert first.status_code == 200
    rotated = api.batch(raw=raw, key="rotate-and-retry", key_id="v2", runtime="node")
    assert rotated.status_code == 200
    assert rotated.json() == first.json()
    assert api.batch([note_event(version=2)], key_id="v2").status_code == 200
    assert api.request("GET", item_path()).json()["version"] == 2


@pytest.mark.parametrize(
    "header",
    [
        "X-WB-Integration-Id",
        "X-WB-Key-Id",
        "X-WB-Timestamp",
        "X-WB-Nonce",
        "X-WB-Content-SHA256",
        "X-WB-Signature",
        "Idempotency-Key",
        "Content-Type",
        "Authorization",
        "Cookie",
        "X-CSRF-Token",
        "Origin",
        "X-Integration-Id",
        "X-Timestamp",
        "X-Nonce",
        "X-Signature-256",
        "X-Note-Version",
    ],
)
def test_duplicate_security_headers_rejected_in_notes_envelope(api, header):
    raw = json_bytes(batch_payload())
    legacy = header in {"X-Integration-Id", "X-Timestamp", "X-Nonce", "X-Signature-256"}
    headers = api.signed_headers(raw, modern=not legacy)
    value = headers.get(header, ORIGIN if header == "Origin" else "test")
    if header not in headers:
        headers[header] = value
    response = api.raw(
        "POST", BATCH_PATH, body=raw, headers=[*headers.items(), (header.swapcase(), value)]
    )
    assert_error(response, 400, "invalid_request")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0


@pytest.mark.parametrize("offset", [-301, 301])
def test_clock_skew_is_rejected_before_consuming_nonce(api, offset):
    response = api.batch(timestamp=NOW + offset)
    assert_error(response, 401, "timestamp_out_of_window")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0


@pytest.mark.parametrize(
    "header,value",
    [
        ("X-WB-Timestamp", "1800000000.0"),
        ("X-WB-Timestamp", "1e0"),
        ("X-WB-Content-SHA256", "0" * 64),
        ("X-WB-Signature", "sha256=" + "0" * 64),
        ("X-WB-Integration-Id", "unregistered-integration"),
        ("X-WB-Key-Id", "unknown-key"),
    ],
    ids=[
        "float-timestamp",
        "exponent-timestamp",
        "wrong-digest",
        "bad-signature",
        "unknown-integration",
        "unknown-key",
    ],
)
def test_invalid_hmac_does_not_consume_nonce_and_valid_retry_succeeds(api, header, value):
    raw = json_bytes(batch_payload())
    headers = api.signed_headers(raw)
    response = api.client.post(BATCH_PATH, content=raw, headers={**headers, header: value})
    assert_error(response, 401, "invalid_signature")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0
    assert api.client.post(BATCH_PATH, content=raw, headers=headers).status_code == 200


def test_atomic_nonce_replay_protection_under_concurrent_http_requests(api):
    raw = json_bytes(batch_payload())
    headers = list(api.signed_headers(raw).items())

    async def race():
        return await asyncio.gather(
            *(
                asgi_request(api.app, "POST", BATCH_PATH, body=raw, headers=headers)
                for _ in range(6)
            )
        )

    responses = asyncio.run(race())
    assert sorted(response.status_code for response in responses) == [200, 409, 409, 409, 409, 409]
    for response in responses:
        if response.status_code == 409:
            assert_error(response, 409, "replay_detected")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 1
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM highlight_notes").fetchone()[0] == 1


def test_batch_idempotency_returns_cached_response_and_conflicts_on_different_body(api):
    key = "durable-receipt-test"
    raw = json_bytes(batch_payload())
    first = api.batch(raw=raw, key=key)
    assert first.status_code == 200
    replay = api.batch(raw=raw, key=key)
    assert replay.status_code == 200 and replay.json() == first.json()
    changed = json_bytes(batch_payload([note_event(version=2, noteMarkdown="Different body")]))
    assert_error(api.batch(raw=changed, key=key), 409, "idempotency_conflict")
    with api.control.connection() as db:
        row = db.execute("SELECT * FROM wb_integration_receipts").fetchone()
        assert row["idempotency_digest"] == hashlib.sha256(key.encode()).hexdigest()
        assert row["body_digest"] != hashlib.sha256(raw).hexdigest()
        assert row["state"] == "applied"
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 1
        assert all(note_event()["noteMarkdown"] not in str(value) for value in row)
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT version FROM highlight_notes").fetchone()[0] == 1


@pytest.mark.parametrize(
    "raw",
    [
        b'{"schemaVersion":1,"schemaVersion":1}',
        b'{"identity":{"kind":"github_id","kind":"github_id","value":7001}}',
        b'{"events":[{"target":{"selectors":[{"start":0,"start":1}]}}]}',
        b'{"schemaVersion":1,"schema\\u0056ersion":1}',
        b'{"schemaVersion":NaN}',
        b'{"schemaVersion":Infinity}',
        b'{"schemaVersion":1,}',
        b'{"schemaVersion":1}\xff',
        b'\xef\xbb\xbf{"schemaVersion":1}',
    ],
    ids=[
        "duplicate-top",
        "duplicate-identity",
        "duplicate-deep",
        "escaped-duplicate",
        "nan",
        "infinity",
        "trailing-comma",
        "invalid-utf8",
        "bom",
    ],
)
def test_strict_rfc8259_parser_rejects_duplicate_keys_and_invalid_json_before_storage(api, raw):
    assert_error(api.batch(raw=raw), 400, "invalid_request")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 0


@pytest.mark.parametrize("token", [b"1.0", b"1e0", b"true", b"-0", b"9007199254740992"])
@pytest.mark.parametrize("field", [b"schemaVersion", b"version"])
def test_integer_fields_reject_float_exponent_boolean_negative_zero_and_unsafe_tokens(
    api, field, token
):
    raw = json_bytes(batch_payload()).replace(
        b'"' + field + b'":1', b'"' + field + b'":' + token, 1
    )
    assert_error(api.batch(raw=raw), 422, "validation_failed")


def web_target(url="https://paper.example.test/article", *, start=0, end=10):
    return {
        "url": url,
        "title": "Paper",
        "selectors": [{"type": "TextPositionSelector", "start": start, "end": end}],
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"visibility": "public"},
        {"createdAt": "2026-12-02T00:00:00Z"},
        {"target": web_target(start=10, end=10)},
        {"target": web_target(start=11, end=10)},
        {"target": web_target(start=True)},
        {"target": web_target(start=1.0)},
        {"externalNoteId": "."},
        {"externalNoteId": ".."},
        {"externalNoteId": "part/note"},
        {"externalNoteId": "part\\note"},
        {"highlightText": "", "noteMarkdown": ""},
        {"highlightText": " \n", "noteMarkdown": "\ufeff\t"},
        {"target": web_target("file:///etc/passwd")},
        {"target": web_target("javascript:alert(1)")},
        {"target": web_target("https://u:p@paper.example.test/article")},
        {"version": 0},
    ],
    ids=[
        "nonprivate",
        "reversed-time",
        "equal-selector",
        "reversed-selector",
        "boolean-selector",
        "float-selector",
        "dot",
        "dotdot",
        "slash",
        "backslash",
        "empty-content",
        "whitespace-content",
        "file-url",
        "javascript-url",
        "credentials-url",
        "zero-version",
    ],
)
def test_batch_schema_validation_never_silently_rewrites_invalid_events(api, changes):
    assert_error(api.batch([note_event(**changes)]), 422, "validation_failed")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 0
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM highlight_notes").fetchone()[0] == 0


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_valid_web_selectors_and_urls_are_accepted(api, scheme):
    event = note_event(target=web_target(f"{scheme}://paper.example.test/article"))
    assert api.batch([event]).status_code == 200


def test_batch_count_ceiling_and_per_item_utf8_byte_ceiling(api):
    too_many = [note_event(f"note-{index}") for index in range(101)]
    assert_error(api.batch(too_many), 422, "validation_failed")
    # Fits the 50,000-character field bound, exceeds 128 KiB in UTF-8 bytes,
    # and remains well below the overall 1 MiB batch ceiling.
    oversized = note_event(noteMarkdown="研" * 44000)
    assert 128 * 1024 < len(json_bytes(oversized)) < 1024 * 1024
    assert_error(api.batch([oversized]), 413, "payload_too_large")


def test_batch_accepts_exactly_100_distinct_valid_events(api):
    events = [note_event(f"note-{index:03d}") for index in range(100)]
    response = api.batch(events)
    assert response.status_code == 200
    results = response.json()["results"]
    assert len(results) == 100 and {result["status"] for result in results} == {"applied"}
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM highlight_notes WHERE deleted_at IS NULL").fetchone()[
                0
            ]
            == 100
        )


@pytest.mark.parametrize(
    "identity",
    [
        {"kind": "workbench_user_id", "value": OWNER},
        {"kind": "github_id", "value": 7001},
        {
            "kind": "external_binding",
            "provider": SOURCE_APP,
            "external_user_id": "stable-external-owner",
        },
    ],
    ids=["uuid", "numeric-github-id", "explicit-external-binding"],
)
def test_only_stable_explicitly_bound_identity_forms_import_notes(api, identity):
    response = api.batch(identity=identity)
    assert response.status_code == 200 and response.json()["results"][0]["status"] == "applied"
    assert api.request("GET", item_path()).status_code == 200
    assert_error(api.request("GET", item_path(), owner=OTHER), 404, "not_found")


@pytest.mark.parametrize(
    "identity",
    [
        {"kind": "workbench_user_id", "value": OTHER},
        {"kind": "github_id", "value": 7002},
        {"kind": "external_binding", "provider": SOURCE_APP, "external_user_id": "alice"},
        {
            "kind": "external_binding",
            "provider": SOURCE_APP,
            "external_user_id": "alice@example.invalid",
        },
        {
            "kind": "external_binding",
            "provider": "other-provider",
            "external_user_id": "stable-external-owner",
        },
    ],
    ids=[
        "unbound-uuid",
        "unbound-github-id",
        "username-or-github-login-is-not-a-binding",
        "email-is-not-a-binding",
        "wrong-provider",
    ],
)
def test_unbound_identity_never_guesses_from_mutable_names_or_email(api, identity):
    assert_error(api.batch(identity=identity), 400, "identity_unbound")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["username", "email", "github_login"])
def test_mutable_identity_kinds_are_not_accepted_as_stable_identity(api, kind):
    identity = {"kind": kind, "value": "alice@example.invalid" if kind == "email" else "alice"}
    assert_error(api.batch(identity=identity), 422, "validation_failed")


@pytest.mark.parametrize("value", ["7001", True, 7001.0])
def test_github_identity_requires_a_numeric_integer_token(api, value):
    assert_error(
        api.batch(identity={"kind": "github_id", "value": value}), 422, "validation_failed"
    )


def test_disabled_binding_never_inherits_identity_from_an_existing_member(api):
    api.control.bind_integration_user(
        INTEGRATION, OWNER, "stable-external-owner", verified_at=NOW, enabled=False
    )
    assert_error(api.batch(), 400, "identity_unbound")


def test_disabled_integration_cannot_authenticate_or_consume_a_nonce(api):
    api.control.register_external_integration(INTEGRATION, SOURCE_APP, "v1", enabled=False)
    assert_error(api.batch(), 401, "invalid_signature")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0


def test_per_item_create_update_duplicate_stale_conflict_delete_and_permanent_barrier(api):
    first = note_event()
    second = note_event(version=2, noteMarkdown="Updated private annotation")
    conflicting = {**second, "noteMarkdown": "Conflicting same-version annotation"}
    steps = [
        (first, "applied"),
        (second, "applied"),
        (second, "duplicate"),
        (first, "ignored_stale"),
        (conflicting, "version_conflict"),
        (delete_event(version=3), "deleted"),
        (note_event(version=4), "source_deleted"),
        (delete_event(version=5), "deleted"),
        (note_event(version=6), "source_deleted"),
    ]
    note_id = None
    for event, expected in steps:
        response = api.batch([event])
        assert response.status_code == 200
        result = response.json()["results"][0]
        assert result["status"] == expected
        note_id = note_id or result["noteId"]
        assert result["noteId"] == note_id
        if expected in {"source_deleted", "version_conflict"}:
            assert result["errorCode"] == expected
        with api.kb.connection(OWNER) as db:
            stored = db.execute(
                "SELECT * FROM highlight_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            if expected == "applied":
                # Wire status is applied; these row checks distinguish created
                # from updated and verify that duplicates/stale cannot overwrite.
                assert stored["version"] == event["version"]
                assert stored["note_markdown"] == event["noteMarkdown"]
            if event["version"] >= 3:
                assert stored["deleted_at"] is not None
                assert stored["highlight_text"] == stored["note_markdown"] == ""
    assert_error(api.request("GET", item_path()), 404, "not_found")
    assert api.kb.verify_fts_integrity(OWNER)


@pytest.mark.parametrize("lifecycle", ["deleted", "expired", "cutoff-now"])
def test_report_lifecycle_returns_batch_item_error_and_direct_http_410(api, lifecycle):
    target = api.report(
        deleted=lifecycle == "deleted",
        cutoff=NOW - 1 if lifecycle == "expired" else NOW if lifecycle == "cutoff-now" else NOW + 1,
    )
    event = note_event(target=target)
    code = "source_deleted" if lifecycle == "deleted" else "report_archived"
    batch = api.batch([event])
    assert batch.status_code == 200
    result = batch.json()["results"][0]
    assert result["status"] == result["errorCode"] == code
    assert_error(api.put(note_event("direct-report-note", target=target)), 410, code)
    if lifecycle != "deleted":
        own_words = note_event("own-words-only", target=target, highlightText="")
        assert api.put(own_words).status_code == 200


def test_deleted_report_barrier_survives_retarget_and_secondary_delete(api):
    target = api.report(deleted=True)
    assert_error(api.put(note_event(target=target)), 410, "source_deleted")
    assert api.delete(version=2).status_code == 200
    # Retarget to a daily report, then delete again: neither can clear the latch.
    assert_error(api.put(note_event(version=3)), 410, "source_deleted")
    assert api.delete(version=4).status_code == 200
    assert_error(api.put(note_event(version=5)), 410, "source_deleted")


def test_browser_session_notes_crud_and_csrf_protection(api):
    event = note_event()
    created = api.put(event)
    assert created.status_code == 200 and created.json()["status"] == "applied"
    fetched = api.request("GET", item_path())
    assert fetched.status_code == 200
    assert fetched.json()["noteMarkdown"] == event["noteMarkdown"]
    listed = api.request("GET", ITEMS_PATH)
    assert listed.status_code == 200
    assert [item["externalNoteId"] for item in listed.json()["items"]] == ["note-one"]
    updated = api.put(note_event(version=2, noteMarkdown="Revised private note"))
    assert updated.status_code == 200 and updated.json()["currentVersion"] == 2
    assert api.request("GET", item_path()).json()["noteMarkdown"] == "Revised private note"
    for method in ("PUT", "DELETE"):
        kwargs = {"json": note_event(version=3)} if method == "PUT" else {}
        response = api.client.request(
            method,
            item_path(),
            headers={
                **api.headers(csrf=False),
                "Idempotency-Key": "missing-csrf",
                "X-Note-Version": "3",
            },
            **kwargs,
        )
        assert_error(response, 403, "csrf_invalid")
    assert api.delete(version=3).json()["status"] == "deleted"
    assert_error(api.request("GET", item_path()), 404, "not_found")
    assert api.request("GET", ITEMS_PATH).json()["items"] == []
    tombstones = api.request("GET", ITEMS_PATH + "?includeTombstones=true").json()["items"]
    assert len(tombstones) == 1 and tombstones[0]["operation"] == "delete"
    assert "noteMarkdown" not in tombstones[0] and "highlightText" not in tombstones[0]


@pytest.mark.parametrize("scope", ["notes:read", "notes:write"])
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_pat_scopes_are_independent(api, scope, method):
    assert api.put().status_code == 200
    pat = api.issue_pat(scopes=(scope,))["token"]
    if method == "GET":
        response = api.request("GET", item_path(), pat=pat)
    elif method == "PUT":
        response = api.put(note_event(version=2), pat=pat)
    else:
        response = api.delete(pat=pat)
    required = "notes:read" if method == "GET" else "notes:write"
    if scope != required:
        assert_error(response, 403, "scope_denied")
    else:
        assert response.status_code == 200


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_cookie_and_bearer_cannot_be_mixed_on_notes_requests(api, method):
    assert api.put().status_code == 200
    pat = api.issue_pat()["token"]
    headers = {
        **api.headers(),
        "Authorization": "Bearer " + pat,
        "Idempotency-Key": "mixed-auth",
        "X-Note-Version": "2",
    }
    response = api.client.request(
        method,
        item_path(),
        headers=headers,
        **({"json": note_event(version=2)} if method == "PUT" else {}),
    )
    assert_error(response, 400, "invalid_request")


@pytest.mark.parametrize("transition", ["upgrade", "downgrade", "disable", "reenable"])
def test_pat_immediately_stale_after_each_authorization_transition(api, transition):
    if transition == "downgrade":
        api.role("maintainer")
    api.login()
    issued = api.issue_pat()
    before = api.control.get_member_authz(OWNER)["authz_version"]
    if transition in {"upgrade", "downgrade"}:
        api.role("maintainer" if transition == "upgrade" else "viewer")
    else:
        api.store.update_member(ADMIN, OWNER, {"status": "disabled"})
        if transition == "reenable":
            api.store.update_member(ADMIN, OWNER, {"status": "active"})
    assert api.control.get_member_authz(OWNER)["authz_version"] == before + (
        2 if transition == "reenable" else 1
    )
    assert_error(api.request("GET", ITEMS_PATH, pat=issued["token"]), 401, "authz_stale")
    service = NotesService(
        member_dependency=require_agent_member,
        control_store=api.control,
        kb_store=api.kb,
        clock=api.clock,
    )
    with pytest.raises(NotesError) as caught:
        service._pat(issued["token"], "GET")
    assert caught.value.status_code == 401 and caught.value.code == "authz_stale"


def test_viewer_can_read_and_delete_own_existing_notes_but_cannot_upsert_or_mint_write_pat(api):
    for external in ("session-note", "pat-note"):
        assert api.put(note_event(external)).status_code == 200
    api.role("viewer")
    api.login()
    pat = api.issue_pat(scopes=("notes:read",))["token"]
    for auth in ({}, {"pat": pat}):
        response = api.request("GET", item_path("session-note"), **auth)
        assert response.status_code == 200
        assert response.json()["noteMarkdown"] == note_event()["noteMarkdown"]
    assert_error(api.put(note_event("session-note", 2)), 403, "forbidden")
    assert_error(api.put(note_event("new-viewer-note")), 403, "forbidden")
    assert_error(
        api.request("POST", TOKENS_PATH, json={"scopes": ["notes:write"]}), 403, "forbidden"
    )
    assert api.delete("session-note").status_code == 200
    # Ownership deletion rights do not expand a read-only credential's scope.
    assert_error(api.delete("pat-note", pat=pat), 403, "scope_denied")
    assert api.delete("pat-note").status_code == 200
    assert_error(api.request("GET", item_path("session-note")), 404, "not_found")
    assert_error(api.delete("never-existed"), 404, "not_found")


def test_viewer_role_check_cannot_be_bypassed_by_matching_epoch_write_pat(api):
    assert api.put().status_code == 200
    issued = api.issue_pat()
    member = api.role("viewer")
    api.login()
    # Exercise the role guard independently of epoch invalidation. This models
    # an imported/restored write-scoped credential at the current epoch; the
    # normal issuer correctly refuses to create one for a viewer.
    with api.control.transaction() as db:
        db.execute(
            "UPDATE wb_notes_tokens SET authz_version=? WHERE token_id=?",
            (member.authz_version, issued["tokenId"]),
        )
    pat = issued["token"]
    assert api.request("GET", item_path(), pat=pat).status_code == 200
    assert_error(api.put(note_event(version=2), pat=pat), 403, "forbidden")
    assert api.delete(pat=pat).status_code == 200


def test_self_service_token_plaintext_once_metadata_only_and_owner_revoke(api):
    issued = api.issue_pat()
    token, token_id = issued["token"], issued["tokenId"]
    assert token.startswith("wb_pat_")
    assert set(issued) == {
        "token",
        "tokenId",
        "prefix",
        "scopes",
        "createdAt",
        "expiresAt",
        "revokedAt",
    }
    with api.control.connection() as db:
        encoded = db.execute(
            "SELECT secret_hash FROM wb_notes_tokens WHERE token_id=?", (token_id,)
        ).fetchone()[0]
        assert token not in encoded
    listed = api.request("GET", TOKENS_PATH)
    assert listed.status_code == 200
    assert listed.json() == {
        "tokens": [{key: value for key, value in issued.items() if key != "token"}]
    }
    assert token not in listed.text and encoded not in listed.text
    assert "secret_hash" not in listed.text and '"token"' not in listed.text
    assert api.request("GET", ITEMS_PATH, pat=token).status_code == 200
    for outsider in (OTHER, ADMIN):
        assert_error(
            api.request("DELETE", f"{TOKENS_PATH}/{token_id}", owner=outsider), 404, "not_found"
        )
        assert api.request("GET", TOKENS_PATH, owner=outsider).json()["tokens"] == []
    revoked = api.request("DELETE", f"{TOKENS_PATH}/{token_id}")
    assert revoked.status_code == 204
    assert_error(api.request("GET", ITEMS_PATH, pat=token), 401, "unauthenticated")
    metadata = api.request("GET", TOKENS_PATH).json()["tokens"][0]
    assert metadata["revokedAt"] is not None


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_pat_itself_cannot_manage_tokens(api, method):
    issued = api.issue_pat()
    path = f"{TOKENS_PATH}/{issued['tokenId']}" if method == "DELETE" else TOKENS_PATH
    response = api.request(
        method,
        path,
        pat=issued["token"],
        **({"json": {"scopes": ["notes:read"]}} if method == "POST" else {}),
    )
    assert_error(response, 403, "forbidden")


@pytest.mark.parametrize("outsider", [OTHER, ADMIN], ids=["other-user", "admin"])
def test_private_notes_are_invisible_to_other_user_and_admin(api, outsider):
    assert api.put().status_code == 200
    assert_error(api.request("GET", item_path(), owner=outsider), 404, "not_found")
    listed = api.request("GET", ITEMS_PATH, owner=outsider)
    assert listed.status_code == 200 and listed.json()["items"] == []
    assert note_event()["noteMarkdown"] not in listed.text
    assert note_event()["highlightText"] not in listed.text
    pat = api.issue_pat(owner=outsider)["token"]
    assert_error(api.request("GET", item_path(), pat=pat), 404, "not_found")
    own = api.request("GET", item_path())
    assert own.status_code == 200 and own.json()["version"] == 1
    assert own.json()["noteMarkdown"] == note_event()["noteMarkdown"]


def test_memory_proposal_confirm_list_undo_delete_and_reject_lifecycle(api):
    session = api.kb.create_session(OWNER)
    first = api.kb.propose_memory(OWNER, session, "First private memory")
    listed = api.request("GET", MEMORIES_PATH)
    assert listed.status_code == 200
    proposed = listed.json()["items"]
    assert len(proposed) == 1 and proposed[0]["memoryId"] == first
    assert proposed[0]["state"] == proposed[0]["status"] == "proposed"
    confirmed = api.request("POST", f"{MEMORIES_PATH}/{first}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["state"] == "committed" and confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["body"] == "First private memory"
    assert confirmed.json()["version"] == 1
    assert (
        api.request("GET", MEMORIES_PATH + "?status=confirmed").json()["items"][0]["memoryId"]
        == first
    )
    undone = api.request("POST", f"{MEMORIES_PATH}/{first}/undo")
    assert undone.status_code == 200 and undone.json()["state"] == "retracted"
    assert undone.json()["body"] == "" and undone.json()["sourceRefs"] == []
    assert undone.json()["version"] == 2 and undone.json()["deletedAt"] is not None
    assert api.request("GET", MEMORIES_PATH).json()["items"] == []
    assert (
        api.request("GET", MEMORIES_PATH + "?status=retracted").json()["items"][0]["memoryId"]
        == first
    )
    assert_error(api.request("POST", f"{MEMORIES_PATH}/{first}/confirm"), 409, "state_conflict")
    assert api.request("DELETE", f"{MEMORIES_PATH}/{first}").json()["version"] == 2
    pending = api.kb.propose_memory(OWNER, session, "Reject this pending proposal")
    rejected = api.request("POST", f"{MEMORIES_PATH}/{pending}/reject")
    assert rejected.status_code == 200 and rejected.json()["state"] == "retracted"
    assert rejected.json()["body"] == ""
    assert_error(api.request("POST", f"{MEMORIES_PATH}/{pending}/reject"), 409, "state_conflict")
    from research_workbench.agent_storage.revocation_log import revocation_selector

    with api.kb.connection(OWNER) as db:
        denied = {
            row[0]
            for row in db.execute(
                "SELECT source_id FROM kb_tombstones WHERE source_type='memory' AND permanently_blocked=1"
            )
        }
        # Raw identities and their opaque journal selectors both deny replay.
        assert denied == {
            first,
            pending,
            "memory:" + first,
            "memory:" + pending,
            revocation_selector("memory", first),
            revocation_selector("memory", pending),
        }


def test_memory_mode_requires_explicit_versioned_consent_and_can_be_revoked(api):
    session = api.kb.create_session(OWNER)
    path = f"/api/agent/sessions/{session}/memory-mode"
    with api.kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT memory_mode,consent_version FROM agent_sessions WHERE session_id=?",
                (session,),
            ).fetchone()
        ) == ("confirm_first", None)
    for body in (
        {"memory_mode": "auto_commit_with_undo"},
        {"memory_mode": "auto_commit_with_undo", "consent_version": " "},
    ):
        assert_error(api.request("PATCH", path, json=body), 422, "validation_failed")
    with pytest.raises(ValueError, match="explicit auto-commit consent"):
        api.kb.auto_commit_memory(OWNER, session, "Requires explicit consent")
    consent = "memory-consent-test-v1"
    enabled = api.request(
        "PATCH", path, json={"memory_mode": "auto_commit_with_undo", "consent_version": consent}
    )
    assert enabled.status_code == 200
    assert enabled.json() == {
        "sessionId": session,
        "memoryMode": "auto_commit_with_undo",
        "consentVersion": consent,
    }
    with api.kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT memory_mode,consent_version FROM agent_sessions WHERE session_id=?",
                (session,),
            ).fetchone()
        ) == ("auto_commit_with_undo", consent)
    memory = api.kb.auto_commit_memory(OWNER, session, "Consented automatic private memory")
    listed = api.request("GET", MEMORIES_PATH).json()["items"]
    assert listed[0]["memoryId"] == memory and listed[0]["consentVersion"] == consent
    disabled = api.request("PATCH", path, json={"memoryMode": "confirm_first"})
    assert disabled.status_code == 200
    assert (
        disabled.json()["memoryMode"] == "confirm_first"
        and disabled.json()["consentVersion"] is None
    )
    with api.kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT memory_mode,consent_version FROM agent_sessions WHERE session_id=?",
                (session,),
            ).fetchone()
        ) == ("confirm_first", None)
    with pytest.raises(ValueError, match="explicit auto-commit consent"):
        api.kb.auto_commit_memory(OWNER, session, "Consent has been revoked")


def _assert_memory_erased(api, memory, token):
    assert api.kb.verify_fts_integrity(OWNER) is True
    with api.kb.connection(OWNER) as db:
        tomb = db.execute(
            "SELECT version,permanently_blocked FROM kb_tombstones WHERE source_type='memory' AND source_id=?",
            (memory,),
        ).fetchone()
        assert tuple(tomb) == (2, 1)
        assert (
            db.execute(
                "SELECT body,state,source_refs_json FROM agent_memories WHERE memory_id=?",
                (memory,),
            ).fetchone()["body"]
            == ""
        )
        assert (
            db.execute("SELECT count(*) FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()[0]
            == 0
        )
        blobs = [bytes(row[0]) for row in db.execute("SELECT block FROM kb_nodes_fts_data")]
        assert not any(token in blob for blob in blobs)
        checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert checkpoint[0] == 0
    database = api.path.parent / "private-agents" / OWNER / "agent_kb.sqlite3"
    assert database.read_bytes().find(token) == -1
    wal = Path(str(database) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


@pytest.mark.parametrize("action", ["undo", "delete"])
def test_memory_fts_physical_erasure_and_nonresurrection_on_sqlite_342(api, action):
    session = api.kb.create_session(OWNER)
    # One lowercase ASCII term is also present verbatim in FTS5 segment data.
    token = ("erasetoken" + uuid4().hex).encode("ascii")
    body = token.decode("ascii")
    memory = api.kb.propose_memory(OWNER, session, body)
    assert api.request("POST", f"{MEMORIES_PATH}/{memory}/confirm").status_code == 200
    assert api.kb.search_kb_nodes(OWNER, body)
    with api.kb.connection(OWNER) as db:
        blobs = [bytes(row[0]) for row in db.execute("SELECT block FROM kb_nodes_fts_data")]
        assert any(token in blob for blob in blobs)
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    database = api.path.parent / "private-agents" / OWNER / "agent_kb.sqlite3"
    assert database.read_bytes().find(token) >= 0
    response = api.request(
        "POST" if action == "undo" else "DELETE",
        f"{MEMORIES_PATH}/{memory}/undo" if action == "undo" else f"{MEMORIES_PATH}/{memory}",
    )
    assert response.status_code == 200 and response.json()["state"] == "retracted"
    _assert_memory_erased(api, memory, token)
    assert api.kb.search_kb_nodes(OWNER, body) == []
    assert_error(api.request("POST", f"{MEMORIES_PATH}/{memory}/confirm"), 409, "state_conflict")
    with pytest.raises(ValueError, match="proposed memory required"):
        api.kb.confirm_memory(OWNER, memory)
    with pytest.raises(sqlite3.IntegrityError):
        api.kb.propose_memory(OWNER, session, body, memory_id=memory)
    with pytest.raises(SourceDeletedError):
        api.kb.upsert_kb_source(
            OWNER, memory, source_key="late-ingestion", source_type="memory", source_version=99
        )
    with pytest.raises(SourceDeletedError):
        api.kb.upsert_kb_node(
            OWNER, "memory:" + memory, source_key="memory:" + memory, source_version=2, body=body
        )
    mode = api.request(
        "PATCH",
        f"/api/agent/sessions/{session}/memory-mode",
        json={"memoryMode": "auto_commit_with_undo", "consentVersion": "test-consent-v1"},
    )
    assert mode.status_code == 200
    with pytest.raises(sqlite3.IntegrityError):
        api.kb.auto_commit_memory(OWNER, session, body, memory_id=memory)
    _assert_memory_erased(api, memory, token)


def test_viewer_can_list_undo_delete_memories_but_cannot_confirm_or_enable_auto_commit(api):
    session = api.kb.create_session(OWNER)
    undo_memory = api.kb.propose_memory(OWNER, session, "Existing memory to undo")
    delete_memory = api.kb.propose_memory(OWNER, session, "Existing memory to delete")
    pending = api.kb.propose_memory(OWNER, session, "Pending viewer proposal")
    for memory in (undo_memory, delete_memory):
        api.kb.confirm_memory(OWNER, memory)
    api.role("viewer")
    api.login()
    assert api.request("GET", MEMORIES_PATH).status_code == 200
    assert len(api.request("GET", MEMORIES_PATH).json()["items"]) == 3
    assert_error(api.request("POST", f"{MEMORIES_PATH}/{pending}/confirm"), 403, "forbidden")
    path = f"/api/agent/sessions/{session}/memory-mode"
    assert_error(
        api.request(
            "PATCH",
            path,
            json={"memoryMode": "auto_commit_with_undo", "consentVersion": "test-consent-v1"},
        ),
        403,
        "forbidden",
    )
    assert api.request("PATCH", path, json={"memory_mode": "confirm_first"}).status_code == 200
    assert api.request("POST", f"{MEMORIES_PATH}/{undo_memory}/undo").status_code == 200
    assert api.request("DELETE", f"{MEMORIES_PATH}/{delete_memory}").status_code == 200
    assert api.request("POST", f"{MEMORIES_PATH}/{pending}/reject").status_code == 200
    assert api.kb.verify_fts_integrity(OWNER)


@pytest.mark.parametrize("outsider", [OTHER, ADMIN], ids=["other-user", "admin"])
@pytest.mark.parametrize(
    "action", ["confirm", "reject", "undo", "delete", "confirm-first", "auto-commit"]
)
def test_other_user_and_admin_get_404_on_every_memory_mutation_and_session_mode(
    api, outsider, action
):
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "Owner-only memory sentinel")
    if action in {"confirm-first", "auto-commit"}:
        response = api.request(
            "PATCH",
            f"/api/agent/sessions/{session}/memory-mode",
            owner=outsider,
            json={"memoryMode": "confirm_first"}
            if action == "confirm-first"
            else {"memoryMode": "auto_commit_with_undo", "consentVersion": "test-consent-v1"},
        )
    else:
        response = api.request(
            "DELETE" if action == "delete" else "POST",
            f"{MEMORIES_PATH}/{memory}" + ("" if action == "delete" else "/" + action),
            owner=outsider,
        )
    assert_error(response, 404, "not_found")
    listed = api.request("GET", MEMORIES_PATH, owner=outsider)
    assert listed.status_code == 200 and listed.json()["items"] == []
    assert "Owner-only memory sentinel" not in listed.text
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT body,state FROM agent_memories WHERE memory_id=?", (memory,)
            ).fetchone()["state"]
            == "proposed"
        )
        assert (
            db.execute(
                "SELECT memory_mode FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            == "confirm_first"
        )


@pytest.mark.parametrize(
    "method,path_kind", [("POST", "confirm"), ("DELETE", "delete"), ("PATCH", "mode")]
)
def test_memory_unsafe_routes_require_session_csrf(api, method, path_kind):
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "CSRF protected memory")
    path = (
        f"/api/agent/sessions/{session}/memory-mode"
        if path_kind == "mode"
        else f"{MEMORIES_PATH}/{memory}" + ("/confirm" if path_kind == "confirm" else "")
    )
    response = api.client.request(
        method,
        path,
        headers=api.headers(csrf=False),
        **({"json": {"memory_mode": "confirm_first"}} if method == "PATCH" else {}),
    )
    assert_error(response, 403, "csrf_invalid")


@pytest.mark.parametrize("scope", ["notes:read", "notes:write"])
def test_list_requires_read_scope_independently_of_write(api, scope):
    pat = api.issue_pat(scopes=(scope,))["token"]
    response = api.request("GET", ITEMS_PATH, pat=pat)
    if scope == "notes:read":
        assert response.status_code == 200
    else:
        assert_error(response, 403, "scope_denied")


@pytest.mark.parametrize("owner_state", ["active", "stale", "disabled", "epoch_zero"])
@pytest.mark.parametrize("credential", ["valid", "wrong_secret", "unknown", "revoked", "expired"])
def test_pat_secret_and_validity_precede_owner_state(api, monkeypatch, owner_state, credential):
    from research_workbench.agent_notes import service as service_module

    issued = api.issue_pat(scopes=("notes:read",))
    token = issued["token"]
    if owner_state == "stale":
        api.role("maintainer")
    elif owner_state == "disabled":
        api.store.update_member(ADMIN, OWNER, {"status": "disabled"})
    elif owner_state == "epoch_zero":
        with api.control.transaction() as db:
            db.execute(
                "UPDATE wb_notes_tokens SET authz_version=0 WHERE token_id=?", (issued["tokenId"],)
            )
    if credential == "wrong_secret":
        token = token[:20] + secrets.token_urlsafe(32)
    elif credential == "unknown":
        token = "wb_pat_" + secrets.token_hex(6) + "_" + secrets.token_urlsafe(32)
    elif credential == "revoked":
        api.control.revoke_notes_pat(OWNER, issued["tokenId"])
    elif credential == "expired":
        with api.control.transaction() as db:
            db.execute(
                "UPDATE wb_notes_tokens SET expires_at=? WHERE token_id=?", (NOW, issued["tokenId"])
            )
    calls = []
    original = service_module._verify_pat_secret

    def verify(secret, encoded):
        calls.append(True)
        return original(secret, encoded)

    monkeypatch.setattr(service_module, "_verify_pat_secret", verify)
    response = api.request("GET", ITEMS_PATH, pat=token)
    assert calls == [True]
    if credential != "valid":
        assert_error(response, 401, "unauthenticated")
    elif owner_state != "active":
        assert_error(response, 401, "authz_stale")
    else:
        assert response.status_code == 200


def test_rotated_receipt_replays_after_store_and_router_restart(api):
    raw = json_bytes(batch_payload())
    first = api.batch(raw=raw, key="durable-rotation", key_id="v1")
    assert first.status_code == 200
    del api.keys["v1"]
    restarted = FastAPI()
    kb = UserKBStore(api.path.parent, clock=api.clock)
    try:
        restarted.include_router(
            build_agent_notes_router(
                member_dependency=require_agent_member,
                control_store=ControlPlaneStore(api.path, clock=api.clock),
                kb_store=kb,
                auth_config=api.config,
                integration_secret_resolver=api.resolve_secret,
                clock=api.clock,
            )
        )
        with TestClient(restarted, base_url=ORIGIN) as client:
            headers = api.signed_headers(raw, key="durable-rotation", key_id="v2")
            response = client.post(BATCH_PATH, content=raw, headers=headers)
            assert response.status_code == 200
            assert response.content == first.content
            assert_error(
                client.post(BATCH_PATH, content=raw, headers=headers), 409, "replay_detected"
            )
            changed = raw + b" "
            assert_error(
                client.post(
                    BATCH_PATH,
                    content=changed,
                    headers=api.signed_headers(changed, key="durable-rotation", key_id="v2"),
                ),
                409,
                "idempotency_conflict",
            )
    finally:
        kb.pool.close_all()


@pytest.mark.parametrize(
    "path",
    [
        BATCH_PATH,
        ITEMS_PATH,
        TOKENS_PATH,
        "/api/notes/v1/unknown",
        "/api/integrations/notes/v1/unknown",
        "/notes/export",
    ],
)
@pytest.mark.parametrize("rejection", ["host", "origin", "length", "duplicate_origin"])
def test_every_notes_boundary_rejection_uses_contract_envelope(api, path, rejection):
    headers = []
    if rejection == "host":
        headers = [("Host", "foreign.example")]
        status, code = 400, "invalid_host"
    elif rejection == "origin":
        headers = [("Origin", "https://foreign.example")]
        status, code = 403, "origin_rejected"
    elif rejection == "length":
        headers = [("Content-Length", "invalid")]
        status, code = 400, "invalid_request"
    else:
        headers = [("Origin", ORIGIN), ("Origin", ORIGIN)]
        status, code = 400, "invalid_request"
    response = api.raw("GET", path, headers=headers)
    assert_error(response, status, code)
    assert {part.strip().lower() for part in response.headers["vary"].split(",")} == {
        "cookie",
        "authorization",
    }
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    assert "default-src 'self'" in response.headers["content-security-policy"]


@pytest.mark.parametrize("streamed", [False, True])
def test_size_first_over_duplicate_lengths_and_security_headers(api, streamed):
    maximum = 1024 * 1024
    headers = [
        ("Content-Length", "1"),
        ("Content-Length", "2"),
        ("Origin", ORIGIN),
        ("Origin", ORIGIN),
    ]
    if streamed:
        framing = {"chunks": [b"x" * maximum, b"x"]}
    else:
        headers[1] = ("Content-Length", "9" * 5000)
        framing = {"body": b""}
    response = api.raw("POST", BATCH_PATH, headers=headers, **framing)
    assert_error(response, 413, "payload_too_large")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM wb_integration_receipts").fetchone()[0] == 0


def test_notes_boundary_unexpected_exception_is_safe(api):
    async def failing(scope, receive, send):
        raise RuntimeError("private diagnostic must not escape")

    boundary = RequestBoundary(
        failing, config=WorkbenchConfig(ORIGIN, api.path.parent, minimum_free_bytes=0)
    )
    response = asyncio.run(asgi_request(boundary, "GET", TOKENS_PATH))
    assert_error(response, 503, "storage_unavailable")
    assert "private diagnostic" not in response.text


def test_viewer_foreign_memory_and_session_remain_not_found(api):
    session = api.kb.create_session(OWNER, title="owner session")
    memory = api.kb.propose_memory(OWNER, session, "private memory")
    api.role("viewer", owner=OTHER)
    api.login(OTHER)
    assert_error(
        api.request("POST", f"{MEMORIES_PATH}/{memory}/confirm", owner=OTHER), 404, "not_found"
    )
    assert_error(
        api.request(
            "PATCH",
            f"/api/agent/sessions/{session}/memory-mode",
            owner=OTHER,
            json={"memoryMode": "auto_commit_with_undo", "consentVersion": "v1"},
        ),
        404,
        "not_found",
    )


def test_stale_cookie_cannot_reconnect_to_agent_stream(api):
    token = api.login()
    api.role("viewer")
    response = api.client.get(
        f"/api/agent/turns/{uuid4()}/events", headers=api.headers(token=token)
    )
    assert_error(response, 401, "authz_stale", notes=False)


def test_notes_boundary_timeout_uses_contract_envelope(api, monkeypatch):
    monkeypatch.setattr(boundary_module, "MAX_BODY_SECONDS", 0.001)
    response = api.raw("GET", TOKENS_PATH, receive_delay=0.02)
    assert_error(response, 408, "invalid_request")


def test_router_factory_has_exact_composable_signature():
    from time import time

    from fastapi import APIRouter

    signature = inspect.signature(build_agent_notes_router)
    parameters = signature.parameters
    assert list(parameters) == [
        "member_dependency",
        "control_store",
        "kb_store",
        "research_store",
        "auth_config",
        "integration_secret_resolver",
        "clock",
    ]
    assert all(
        parameter.kind == inspect.Parameter.KEYWORD_ONLY for parameter in parameters.values()
    )
    assert all(
        parameters[name].default is inspect.Parameter.empty
        for name in ("member_dependency", "control_store", "kb_store")
    )
    assert all(
        parameters[name].default is None
        for name in ("research_store", "auth_config", "integration_secret_resolver")
    )
    assert parameters["clock"].default is time
    assert signature.return_annotation is APIRouter


def test_connection_closes_when_sqlite_setup_fails(api, monkeypatch):
    from research_workbench.auth import store as store_module

    closed = []

    class BrokenConnection:
        def execute(self, statement):
            raise sqlite3.OperationalError("setup failed")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(store_module.sqlite3, "connect", lambda *args, **kwargs: BrokenConnection())
    with pytest.raises(sqlite3.OperationalError):
        with api.store.connection():
            pytest.fail("setup failure must not yield a connection")
    assert closed == [True]


def test_concurrent_admin_demotion_and_disable_leave_one_active_admin(api):
    api.role("admin", OTHER)
    barrier = Barrier(2)

    def change(owner, changes):
        barrier.wait(timeout=10)
        try:
            return api.store.update_member(owner, owner, changes)
        except AuthError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(change, ADMIN, {"role": "viewer"}),
            workers.submit(change, OTHER, {"status": "disabled"}),
        ]
        results = [future.result(timeout=20) for future in futures]
    assert sum(isinstance(result, CurrentMember) for result in results) == 1
    errors = [result for result in results if isinstance(result, AuthError)]
    assert len(errors) == 1 and errors[0].detail["code"] == "last_admin"
    with api.store.connection() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM wb_auth_members WHERE role='admin' AND status='active'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("version", [3, 4])
def test_bootstrap_marker_survives_demote_and_90_day_audit_prune(database_factory, version):
    path = database_factory(version)
    store = AuthStore(path, clock=lambda: NOW)
    config = AuthConfig(ORIGIN, "test", secrets.token_urlsafe(32), bootstrap_github_id=101)
    store.bootstrap_admin(config)
    local = manage_local_admin(path.parent, "keeper", password_out=path.parent / "password")
    with store.connection() as db:
        owner = db.execute("SELECT user_id FROM wb_auth_members WHERE github_id=101").fetchone()[0]
    if version == 4:
        store.update_member(local["userId"], owner, {"role": "researcher"})
    else:
        with store.transaction() as db:
            db.execute("UPDATE wb_auth_members SET is_admin=0 WHERE user_id=?", (owner,))
    before = store.require_active_member(owner)
    with store.transaction() as db:
        db.execute("DELETE FROM wb_auth_audit WHERE action='administrator.bootstrap'")
    with pytest.raises(ValueError, match="conflicts"):
        store.bootstrap_admin(config)
    assert store.require_active_member(owner) == before
    if version == 4:
        with store.connection() as db:
            assert db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key='bootstrap_github_id'"
            ).fetchone() == ("101",)


@pytest.mark.parametrize("legacy", ["admin", "demoted", "audit-only"])
def test_bootstrap_permanent_marker_backfills_legacy_state(database_factory, legacy):
    path = database_factory()
    store = AuthStore(path)
    config = AuthConfig(ORIGIN, "test", secrets.token_urlsafe(32), bootstrap_github_id=101)
    store.bootstrap_admin(config)
    with store.transaction() as db:
        db.execute("DELETE FROM wb_runtime_meta WHERE key='bootstrap_github_id'")
        if legacy == "demoted":
            db.execute("UPDATE wb_auth_members SET is_admin=0,role='researcher',authz_version=2")
            db.execute("DELETE FROM wb_auth_audit")
        elif legacy == "audit-only":
            db.execute("DELETE FROM wb_auth_members")
    if legacy == "admin":
        store.bootstrap_admin(config)
    else:
        with pytest.raises(ValueError):
            store.bootstrap_admin(config)
    with store.connection() as db:
        assert db.execute(
            "SELECT value FROM wb_runtime_meta WHERE key='bootstrap_github_id'"
        ).fetchone() == ("101",)
        assert db.execute("SELECT count(*) FROM wb_auth_members WHERE is_admin=1").fetchone()[
            0
        ] == int(legacy == "admin")


def _workspace_tables(path, tables=WORKSPACE_TABLES, versions=(1,)):
    with closing(sqlite3.connect(path)) as db:
        for table in sorted(tables):
            db.execute(
                f"CREATE TABLE {table}(version INTEGER)"
                if table == "wb_workspace_meta"
                else f"CREATE TABLE {table}(id TEXT)"
            )
        if "wb_workspace_meta" in tables:
            db.executemany("INSERT INTO wb_workspace_meta VALUES(?)", [(v,) for v in versions])
        db.commit()


@pytest.mark.parametrize("version", [1, 3, 4])
@pytest.mark.parametrize("workspace", [False, True])
def test_archive_gate_exact_legacy_and_workspace_sets(database_factory, version, workspace):
    path = database_factory(version)
    if version == 4 and not workspace:
        with closing(sqlite3.connect(path)) as db, db:
            for table in WORKSPACE_TABLES:
                db.execute(f"DROP TABLE {table}")
    elif workspace and version != 4:
        _workspace_tables(path)
    with closing(sqlite3.connect(path)) as db:
        expected = {1: 19, 3: 20, 4: 32}[version] + (4 if workspace else 0)
        assert (
            db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            == expected
        )
    before = path.read_bytes()
    assert require_archive_schema(path, website=True) == 3
    assert path.read_bytes() == before
    if workspace:
        receipt = manage_local_admin(
            path.parent, "workspace-admin", password_out=path.parent / "password"
        )
        assert receipt["isAdmin"]


@pytest.mark.parametrize("version", [3, 4])
@pytest.mark.parametrize(
    "subset", [part for size in (1, 2, 3) for part in combinations(sorted(WORKSPACE_TABLES), size)]
)
def test_archive_and_local_admin_reject_every_partial_workspace(database_factory, version, subset):
    path = database_factory(version)
    if version == 4:
        with closing(sqlite3.connect(path)) as db, db:
            for table in WORKSPACE_TABLES:
                db.execute(f"DROP TABLE {table}")
    _workspace_tables(path, subset)
    before = path.read_bytes()
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(path, website=True)
    with pytest.raises(ValueError):
        manage_local_admin(path.parent, "rejected", password_out=path.parent / "password")
    assert path.read_bytes() == before


@pytest.mark.parametrize("version", [3, 4])
@pytest.mark.parametrize("versions", [(), (0,), (2,), (1, 1), (1, 2)])
def test_archive_and_local_admin_reject_invalid_workspace_version(
    database_factory, version, versions
):
    path = database_factory(version)
    if version == 4:
        with closing(sqlite3.connect(path)) as db, db:
            for table in WORKSPACE_TABLES:
                db.execute(f"DROP TABLE {table}")
    _workspace_tables(path, versions=versions)
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(path, website=True)
    with pytest.raises(ValueError):
        manage_local_admin(path.parent, "rejected", password_out=path.parent / "password")


@pytest.mark.parametrize(
    "tamper",
    [
        "CREATE TABLE wb_unknown(id TEXT)",
        "DROP INDEX wb_agent_usage_day",
        "ALTER TABLE wb_agent_meta DROP COLUMN updated_at",
        "UPDATE wb_auth_schema SET version=2",
        "PRAGMA ignore_check_constraints=ON; UPDATE wb_auth_members SET authz_version=0",
        "UPDATE wb_auth_members SET role='viewer' WHERE is_admin=1",
        "INSERT INTO wb_auth_sessions(token_hash,user_id,created_at,last_seen_at,expires_at,authz_version) VALUES('hash','missing',1,1,2,1)",
    ],
)
def test_workspace_v4_runs_full_structure_and_data_verification(database_factory, tamper):
    path = database_factory()
    _seed_members(path, 4)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(tamper)
        db.commit()
    with pytest.raises(ArchiveMigrationRequired):
        require_archive_schema(path, website=True)


@pytest.mark.parametrize("action", ["undo", "delete"])
@pytest.mark.parametrize("hops", [1, 2])
def test_memory_erases_full_derived_provenance_and_fts_bytes(api, action, hops):
    session = api.kb.create_session(OWNER)
    residue = "derivederaseresidue"
    memory = api.kb.propose_memory(OWNER, session, residue)
    assert api.request("POST", f"{MEMORIES_PATH}/{memory}/confirm").status_code == 200
    source = "memory:" + memory
    derived = []
    for hop in range(hops):
        key = f"derived-key-{hop}"
        identity = f"derived-identity-{hop}"
        api.kb.upsert_kb_source(
            OWNER, identity, source_key=key, source_type="derived", source_refs=[source]
        )
        api.kb.upsert_kb_node(
            OWNER, f"derived-node-{hop}", source_key=key, source_version=1, body=residue
        )
        derived.append((key, identity))
        source = key
    api.kb.upsert_kb_source(OWNER, "unrelated", source_type="derived")
    api.kb.upsert_kb_node(
        OWNER,
        "direct-reference",
        source_key="unrelated",
        source_version=1,
        source_refs=[source],
        body=residue,
    )
    child = api.kb.propose_memory(OWNER, session, residue, source_ids=[source])
    assert api.request("POST", f"{MEMORIES_PATH}/{child}/confirm").status_code == 200
    with api.kb.connection(OWNER) as db:
        assert any(
            residue.encode() in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    response = api.request(
        "POST" if action == "undo" else "DELETE",
        f"{MEMORIES_PATH}/{memory}" + ("/undo" if action == "undo" else ""),
    )
    assert response.status_code == 200
    _assert_memory_erased(api, memory, residue.encode())
    assert api.kb.verify_fts_integrity(OWNER)
    with api.kb.connection(OWNER) as db:
        assert not any(residue in row[0] for row in db.execute("SELECT body FROM kb_nodes"))
        assert db.execute(
            "SELECT body,state FROM agent_memories WHERE memory_id=?", (child,)
        ).fetchone()[:] == ("", "retracted")
        for key, identity in derived:
            assert (
                db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone() is None
            )
            assert (
                db.execute(
                    "SELECT 1 FROM agent_source_refs WHERE source_id=? OR target_id=?", (key, key)
                ).fetchone()
                is None
            )
            assert (
                db.execute(
                    "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='derived' AND source_id=?",
                    (identity,),
                ).fetchone()[0]
                == 1
            )
    for key, identity in derived:
        for retry_key in (key, "recreated-" + key):
            with pytest.raises(SourceDeletedError):
                api.kb.upsert_kb_source(
                    OWNER, identity, source_key=retry_key, source_type="derived", source_version=99
                )
    assert_error(api.request("POST", f"{MEMORIES_PATH}/{memory}/confirm"), 409, "state_conflict")


def test_admin_epoch_changed_after_authentication_before_write_is_rejected(api, monkeypatch):
    headers = api.headers(ADMIN)
    arrived, resume = Event(), Event()
    original = api.store.update_member

    def paused(*args, **kwargs):
        arrived.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(api.store, "update_member", paused)
    before = api.store.require_active_member(OWNER)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            api.client.patch,
            f"/api/admin/members/{OWNER}",
            json={"role": "viewer"},
            headers=headers,
        )
        try:
            assert arrived.wait(10)
            api.control.bump_authz_version(ADMIN)
        finally:
            resume.set()
        response = pending.result(timeout=10)
    assert_error(response, 401, "authz_stale", notes=False)
    assert api.store.require_active_member(OWNER) == before


@pytest.mark.parametrize("operation", ["invitation", "admit", "update_member"])
def test_all_admin_writes_recheck_actor_epoch_inside_transaction(api, operation):
    token = api.store.invitation(ADMIN, GitHubIdentity(9001, "candidate"), 300)
    api.control.bump_authz_version(ADMIN)
    with api.store.connection() as db:
        before = list(db.iterdump())
    args = {
        "invitation": (ADMIN, GitHubIdentity(9002, "another"), 300),
        "admit": (ADMIN, token, api.config),
        "update_member": (ADMIN, OWNER, {"role": "viewer"}),
    }[operation]
    with pytest.raises(AuthError) as error:
        getattr(api.store, operation)(*args, actor_authz_version=1)
    assert error.value.status_code == 401 and error.value.detail["code"] == "authz_stale"
    with api.store.connection() as db:
        assert list(db.iterdump()) == before


@pytest.mark.parametrize("configured", [False, True])
def test_receipt_mac_is_private_and_persistent_across_rotation_restart(api, configured):
    config = api.config if configured else None

    def application(kb):
        app = FastAPI()
        app.include_router(
            build_agent_notes_router(
                member_dependency=require_agent_member,
                control_store=api.control,
                kb_store=kb,
                auth_config=config,
                integration_secret_resolver=api.resolve_secret,
                clock=api.clock,
            )
        )
        return app

    raw = json_bytes(batch_payload())
    idem = "mac-restart"
    with TestClient(application(api.kb), base_url=ORIGIN) as client:
        first = client.post(BATCH_PATH, content=raw, headers=api.signed_headers(raw, key=idem))
        assert first.status_code == 200
        with api.control.connection() as db:
            stored = db.execute("SELECT body_digest FROM wb_integration_receipts").fetchone()[0]
        assert (
            stored
            != hashlib.sha256(
                json_bytes(["POST", BATCH_PATH, INTEGRATION]) + b"\n" + raw
            ).hexdigest()
        )
        del api.keys["v1"]
        rotated = client.post(
            BATCH_PATH, content=raw, headers=api.signed_headers(raw, key=idem, key_id="v2")
        )
        assert rotated.status_code == 200 and rotated.content == first.content
    key_file = api.kb.data_dir / ".notes-receipt-mac.key"
    assert key_file.stat().st_mode & 0o777 == 0o600
    assert key_file.stat().st_size == 32
    kb = UserKBStore(api.path.parent, clock=api.clock)
    try:
        with TestClient(application(kb), base_url=ORIGIN) as client:
            replay = client.post(
                BATCH_PATH, content=raw, headers=api.signed_headers(raw, key=idem, key_id="v2")
            )
            assert replay.status_code == 200 and replay.content == first.content
            changed = raw + b" "
            assert_error(
                client.post(
                    BATCH_PATH,
                    content=changed,
                    headers=api.signed_headers(changed, key=idem, key_id="v2"),
                ),
                409,
                "idempotency_conflict",
            )
    finally:
        kb.pool.close_all()


def test_percent_note_identity_round_trips_all_item_methods(api):
    assert api.batch([note_event("percent%note")]).status_code == 200
    pat = api.issue_pat()["token"]
    path = item_path("percent%25note")
    assert api.request("GET", path, pat=pat).status_code == 200
    assert (
        api.request(
            "PUT",
            path,
            pat=pat,
            json=note_event("percent%note", 2),
            headers={"Idempotency-Key": "percent-update"},
        ).status_code
        == 200
    )
    assert (
        api.request(
            "DELETE",
            path,
            pat=pat,
            headers={"Idempotency-Key": "percent-delete", "X-Note-Version": "3"},
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "path",
    [
        ITEMS_PATH + "/bad%2fsegment",
        ITEMS_PATH + "/bad%5csegment",
        ITEMS_PATH + "/bad%00segment",
        ITEMS_PATH + "/..",
        ITEMS_PATH + "/.",
        ITEMS_PATH + "/%2e%2e",
        ITEMS_PATH + "/bad%xy",
        ITEMS_PATH + "/bad%",
        ITEMS_PATH + "/bad%0a",
        "/api/probe/%25",
        "/assets/%25",
        "/api/notes/v1/%25",
    ],
)
def test_percent_exception_keeps_other_boundary_rejections(api, path):
    response = api.raw("GET", path)
    assert_error(response, 404, "not_found", notes=path.startswith("/api/notes/"))


@pytest.mark.parametrize(
    "path",
    ["/api/notes//v1/items", "/api/notes/v1/../items", "/api/integrations/notes//v1/events:batch"],
)
def test_noncanonical_notes_envelope_with_both_production_middlewares(api, path):
    app = _production_notes_app(api)
    response = asyncio.run(asgi_request(app, "GET", path))
    assert_error(response, 404, "not_found")


def _production_notes_app(api, *, boundary=True):
    app = FastAPI()

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        return error_response(
            error.status_code,
            "not_found" if error.status_code == 404 else "request_rejected",
            "Request rejected",
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return error_response(422, "invalid_input", "Invalid input")

    app.include_router(
        build_agent_notes_router(
            member_dependency=require_agent_member,
            control_store=api.control,
            kb_store=api.kb,
            auth_config=api.config,
            integration_secret_resolver=api.resolve_secret,
            clock=api.clock,
        )
    )
    if boundary:
        app.add_middleware(AuthSecurityMiddleware, config=api.config)
        app.add_middleware(
            RequestBoundary, config=WorkbenchConfig(ORIGIN, api.path.parent, minimum_free_bytes=0)
        )
    return app


@pytest.mark.parametrize("path", [ITEMS_PATH, "/notes/export"])
def test_uppercase_notes_host_rejected_before_auth_middleware(api, path):
    with TestClient(_production_notes_app(api), base_url=ORIGIN) as client:
        assert_error(
            client.get(path, headers={"Host": urlsplit(ORIGIN).netloc.upper()}),
            400,
            "invalid_host",
        )


def test_oauth_secret_rotation_preserves_batch_receipt(api):
    raw = json_bytes(batch_payload())
    key = "oauth-secret-rotation"
    first = api.batch(raw=raw, key=key)
    assert first.status_code == 200
    with api.control.connection() as db:
        digest = db.execute("SELECT body_digest FROM wb_integration_receipts").fetchone()[0]
    assert digest != hashlib.sha256(raw).hexdigest()
    assert (
        digest
        != hashlib.sha256(json_bytes(["POST", BATCH_PATH, INTEGRATION]) + b"\n" + raw).hexdigest()
    )
    api.config = replace(api.config, github_client_secret=secrets.token_urlsafe(32))
    with TestClient(_production_notes_app(api), base_url=ORIGIN) as client:
        replay = client.post(BATCH_PATH, content=raw, headers=api.signed_headers(raw, key=key))
        assert replay.status_code == 200 and replay.content == first.content
        changed = raw + b" "
        assert_error(
            client.post(BATCH_PATH, content=changed, headers=api.signed_headers(changed, key=key)),
            409,
            "idempotency_conflict",
        )
    with api.control.connection() as db:
        assert db.execute("SELECT body_digest FROM wb_integration_receipts").fetchone()[0] == digest


@pytest.mark.parametrize("boundary", [False, True], ids=["standalone", "production"])
@pytest.mark.parametrize("export", [False, True], ids=["batch", "export"])
@pytest.mark.parametrize("authorization", ["Bearer unrelated", ""], ids=["bearer", "empty"])
def test_signed_notes_reject_mixed_credentials_without_consuming_nonce(
    api, boundary, export, authorization
):
    method, path, raw = (
        ("GET", f"/notes/export?owner_user_id={OWNER}", b"")
        if export
        else ("POST", BATCH_PATH, json_bytes(batch_payload()))
    )
    headers = api.signed_headers(raw, method=method, path=path)
    with TestClient(_production_notes_app(api, boundary=boundary), base_url=ORIGIN) as client:
        assert_error(
            client.request(
                method,
                path,
                content=raw,
                headers={**headers, "Authorization": authorization, "Cookie": "unrelated=present"},
            ),
            400,
            "invalid_request",
        )
        with api.control.connection() as db:
            assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0
        assert client.request(method, path, content=raw, headers=headers).status_code == 200
        with api.control.connection() as db:
            assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 1


@pytest.mark.parametrize("boundary", [False, True], ids=["standalone", "production"])
@pytest.mark.parametrize("export", [False, True], ids=["batch", "export"])
@pytest.mark.parametrize("streamed", [False, True], ids=["content-length", "chunked"])
def test_signed_notes_size_first_beats_mixed_credentials(api, boundary, export, streamed):
    maximum = 1024 * 1024
    method, path = (
        ("GET", f"/notes/export?owner_user_id={OWNER}") if export else ("POST", BATCH_PATH)
    )
    headers = [("Authorization", "Bearer unrelated"), ("Cookie", "unrelated=present")]
    if streamed:
        framing = {"chunks": [b"x" * maximum, b"x"]}
    else:
        headers.append(("Content-Length", str(maximum + 1)))
        framing = {"body": b""}
    response = asyncio.run(
        asgi_request(
            _production_notes_app(api, boundary=boundary), method, path, headers=headers, **framing
        )
    )
    assert_error(response, 413, "payload_too_large")
    with api.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_integration_nonces").fetchone()[0] == 0


@pytest.mark.parametrize("boundary", [False, True])
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_any_cookie_header_rejects_pat_even_with_unrelated_cookie(api, boundary, method):
    pat = api.issue_pat()["token"]
    headers = {
        "Authorization": "Bearer " + pat,
        "Cookie": "unrelated=present",
        "Origin": ORIGIN,
        "Idempotency-Key": "mixed-credentials",
        "X-Note-Version": "2",
    }
    if boundary:
        app = api.app
    else:
        app = FastAPI()
        app.include_router(
            build_agent_notes_router(
                member_dependency=require_agent_member,
                control_store=api.control,
                kb_store=api.kb,
                auth_config=api.config,
            )
        )
    with TestClient(app, base_url=ORIGIN) as client:
        assert_error(
            client.request(
                method,
                item_path(),
                headers=headers,
                **({"json": note_event()} if method == "PUT" else {}),
            ),
            400,
            "invalid_request",
        )


@pytest.mark.parametrize("markdown", ["My retained annotation", "", "   "])
@pytest.mark.parametrize("sweep", [False, True])
def test_cold_archive_advances_export_cursor_once_with_valid_events(api, markdown, sweep):
    cutoff = NOW + 30 * 86400
    target = api.report(cutoff=cutoff)
    assert api.batch([note_event(target=target, noteMarkdown=markdown)]).status_code == 200
    clock = [cutoff - 1]
    service = NotesService(
        member_dependency=require_agent_member,
        control_store=api.control,
        kb_store=api.kb,
        auth_config=api.config,
        clock=lambda: clock[0],
    )
    member = api.control.get_member_authz(OWNER)

    def export(cursor=None):
        result = service.list_items(
            member, source=SOURCE_APP, tombstones=True, cursor=cursor, integration=INTEGRATION
        )
        for event in result["events"]:
            assert validate_note_event(event) == event
        return result

    first = export()
    assert len(first["events"]) == 1
    clock[0] = cutoff
    if sweep:
        assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    incremental = export(first["nextCursor"])
    assert incremental["nextCursor"] != first["nextCursor"]
    assert len(incremental["events"]) == 1
    event = incremental["events"][0]
    assert event["version"] == 2
    if markdown.strip():
        assert (
            event["operation"] == "upsert"
            and event["highlightText"] == ""
            and event["noteMarkdown"] == markdown
        )
        assert service.get_item(member, SOURCE_APP, "note-one")["version"] == 2
    else:
        assert event["operation"] == "delete"
        with pytest.raises(NotesError) as error:
            service.get_item(member, SOURCE_APP, "note-one")
        assert error.value.status_code == 404
        with api.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='note'"
                ).fetchone()[0]
                == 1
            )
    assert export()["events"] == incremental["events"]
    with api.kb.connection(OWNER) as db:
        before = db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0]
    assert export(incremental["nextCursor"])["events"] == []
    assert export()["events"] == incremental["events"]
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0] == before


@pytest.mark.parametrize("already_archived", [False, True], ids=["expires", "already-archived"])
def test_archived_markdown_updates_keep_committed_version(api, already_archived):
    cutoff = NOW if already_archived else NOW + 30 * 86400
    target = api.report(cutoff=cutoff)
    token = api.request(
        "POST", TOKENS_PATH, json={"scopes": ["notes:read", "notes:write"], "expiresInDays": 60}
    )
    assert token.status_code == 201
    headers = {"Authorization": "Bearer " + token.json()["token"]}
    clock = [NOW]
    api.clock = lambda: clock[0]
    api.kb.clock = api.clock
    with TestClient(_production_notes_app(api), base_url=ORIGIN) as client:

        def put(version, highlight=""):
            response = client.put(
                item_path(),
                json=note_event(
                    version=version,
                    target=target,
                    highlightText=highlight,
                    noteMarkdown=f"Retained user annotation v{version}",
                ),
                headers={**headers, "Idempotency-Key": f"archived-markdown-{version}"},
            )
            assert response.status_code == 200
            assert response.json()["currentVersion"] == version

        def get_version(version):
            response = client.get(item_path(), headers=headers)
            assert response.status_code == 200
            assert response.json()["version"] == version
            assert response.json()["highlightText"] == ""

        def export(cursor=None):
            path = f"/notes/export?owner_user_id={OWNER}"
            if cursor:
                path += "&since_cursor=" + cursor
            response = client.get(
                path,
                headers=api.signed_headers(b"", method="GET", path=path, timestamp=clock[0]),
            )
            assert response.status_code == 200
            return response.json()

        put(1, "" if already_archived else "Report excerpt to redact")
        clock[0] = cutoff
        reconciled_version = 1 if already_archived else 2
        get_version(reconciled_version)
        first = export()
        assert [event["version"] for event in first["events"]] == [reconciled_version]
        updated_version = reconciled_version + 1
        put(updated_version)
        get_version(updated_version)
        incremental = export(first["nextCursor"])
        assert [event["version"] for event in incremental["events"]] == [updated_version]
        assert (
            incremental["events"][0]["noteMarkdown"]
            == f"Retained user annotation v{updated_version}"
        )
        assert export(incremental["nextCursor"])["events"] == []
        put(updated_version + 1)
        get_version(updated_version + 1)


POSITION_ANCHOR = "wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=5"
CONTEXT_SENTINEL = "qzlegacyreportcontextprivatebytes"
LEGACY_ANCHOR = POSITION_ANCHOR + "".join(
    f"&{field}={quote(CONTEXT_SENTINEL + ' 原文📝')}"
    for field in ("pre", "suf", "prefix", "suffix", "exact", "text", "context", "quote")
)


@pytest.mark.parametrize("transport", ["put", "batch"])
def test_report_anchor_ingestion_discards_all_nonpositional_fields(api, transport):
    target = {**api.report(), "anchor": LEGACY_ANCHOR}
    event = note_event(target=target)
    response = api.put(event) if transport == "put" else api.batch([event])
    assert response.status_code == 200
    stored = api.request("GET", item_path()).json()
    assert stored["target"] == {**target, "anchor": POSITION_ANCHOR}
    assert stored["highlightText"] == event["highlightText"]
    assert stored["noteMarkdown"] == event["noteMarkdown"]
    with api.kb.connection(OWNER) as db:
        wire = db.execute("SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'").fetchone()
        assert json.loads(wire[0])["target"]["anchor"] == POSITION_ANCHOR
        assert CONTEXT_SENTINEL not in wire[0]


@pytest.mark.parametrize(
    "anchor",
    [
        POSITION_ANCHOR + "&s=2&pre=" + CONTEXT_SENTINEL,
        "wb-sel:v1?ptr=%ZZ&s=1&e=5&pre=" + CONTEXT_SENTINEL,
        "wb-sel:v2?ptr=%2Fsections%2F0&s=1&e=5&pre=" + CONTEXT_SENTINEL,
        '{"blockId":"one","pre":"' + CONTEXT_SENTINEL + '"}',
        "paragraph-one?pre=" + CONTEXT_SENTINEL,
    ],
)
def test_unknown_or_ambiguous_report_anchor_fails_closed_to_its_section(api, anchor):
    target = {**api.report(), "sectionId": "/sections/0", "anchor": anchor}
    assert api.put(note_event(target=target)).status_code == 200
    assert api.request("GET", item_path()).json()["target"]["anchor"] == "/sections/0"


@pytest.mark.parametrize(
    "target",
    [
        {"dailyReportId": "daily-2026-12-01", "anchor": "legacy?pre=external&suf=context"},
        {
            "url": "https://example.test/paper",
            "title": "External paper",
            "selectors": [
                {
                    "type": "TextQuoteSelector",
                    "exact": "quote",
                    "prefix": "before",
                    "suffix": "after",
                },
                {"type": "TextPositionSelector", "start": 1, "end": 6},
            ],
        },
    ],
)
def test_nonreport_targets_keep_their_own_anchor_and_quote_contract(api, target):
    event = note_event(target=target)
    assert validate_note_event(event)["target"] == target
    assert api.put(event).status_code == 200
    assert api.request("GET", item_path()).json()["target"] == target


def _inject_legacy_note_context(api):
    # Model a pre-hardening database, including a previously indexed wire node.
    with api.kb.transaction(OWNER) as db:
        row = db.execute(
            "SELECT node_id,body FROM kb_nodes WHERE kind='notes_wire_metadata'"
        ).fetchone()
        wire = json.loads(row["body"])
        wire["target"]["anchor"] = LEGACY_ANCHOR
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (json_bytes(wire).decode(), CONTEXT_SENTINEL, row["node_id"]),
        )


def _assert_retained_note_has_no_report_context(api, authored):
    with api.kb.connection(OWNER) as db:
        note = db.execute("SELECT * FROM highlight_notes").fetchone()
        assert note["highlight_text"] == "" and note["source_archived"] == 1
        assert note["note_markdown"] == authored and note["deleted_at"] is None
        wire = db.execute(
            "SELECT body,search_text FROM kb_nodes WHERE kind='notes_wire_metadata'"
        ).fetchone()
        assert json.loads(wire["body"])["target"]["anchor"] == POSITION_ANCHOR
        assert wire["search_text"] == ""
        nodes = [dict(row) for row in db.execute("SELECT * FROM kb_nodes")]
        assert any(
            row["body"] == authored and row["retention_class"] == "user_note" for row in nodes
        )
        assert CONTEXT_SENTINEL not in json.dumps(nodes)
        assert not db.execute(
            "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH ?", (CONTEXT_SENTINEL,)
        ).fetchall()
        for row in db.execute("SELECT block FROM kb_nodes_fts_data"):
            assert CONTEXT_SENTINEL.encode() not in bytes(row[0])


@pytest.mark.parametrize("sweep", [False, True], ids=["read-repair", "retention-sweep"])
@pytest.mark.parametrize("previously_synced", [False, True], ids=["legacy", "already-synced"])
def test_thirty_day_archive_scrubs_legacy_context_in_storage_and_all_api_views(
    api, sweep, previously_synced
):
    cutoff = NOW + 30 * 86400
    target = {**api.report(cutoff=cutoff), "anchor": POSITION_ANCHOR}
    authored = "My retained user-authored note"
    event = note_event(target=target, highlightText=CONTEXT_SENTINEL, noteMarkdown=authored)
    assert api.batch([event]).status_code == 200
    token = api.request("POST", TOKENS_PATH, json={"scopes": ["notes:read"], "expiresInDays": 60})
    assert token.status_code == 201
    headers = {"Authorization": "Bearer " + token.json()["token"]}
    api.clock = lambda: cutoff
    api.kb.clock = api.clock
    service = NotesService(
        member_dependency=require_agent_member,
        control_store=api.control,
        kb_store=api.kb,
        clock=api.clock,
    )
    with TestClient(_production_notes_app(api), base_url=ORIGIN) as client:
        if previously_synced:
            assert client.get(item_path(), headers=headers).status_code == 200
        _inject_legacy_note_context(api)
        # Exercise the read-view defense independently of reconciliation/sweeping.
        with api.kb.connection(OWNER) as db:
            record = service._record(db, SOURCE_APP, "note-one")
            view = service._view(db, OWNER, record)
            assert view["highlightText"] == ""
            assert view["target"]["anchor"] == POSITION_ANCHOR
        if sweep:
            assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
            _assert_retained_note_has_no_report_context(api, authored)
        single = client.get(item_path(), headers=headers)
        assert single.status_code == 200
        listed = client.get(ITEMS_PATH, headers=headers)
        assert listed.status_code == 200
        path = f"/notes/export?owner_user_id={OWNER}"
        exported = client.get(
            path, headers=api.signed_headers(b"", method="GET", path=path, timestamp=cutoff)
        )
        assert exported.status_code == 200
        for view in (single.json(), listed.json()["items"][0], exported.json()["events"][0]):
            assert view["highlightText"] == "" and view["noteMarkdown"] == authored
            assert view["target"] == target
            assert CONTEXT_SENTINEL not in json.dumps(view)
        _assert_retained_note_has_no_report_context(api, authored)


def test_thirty_day_archive_rewrites_legacy_anchor_copies_in_cold_sessions(api):
    cutoff = NOW + 30 * 86400
    target = {**api.report(cutoff=cutoff), "anchor": POSITION_ANCHOR}
    authored = "Keep my authored note"
    assert (
        api.batch(
            [note_event(target=target, highlightText=CONTEXT_SENTINEL, noteMarkdown=authored)]
        ).status_code
        == 200
    )
    _inject_legacy_note_context(api)
    session = api.kb.create_session(OWNER, source_ids=[REPORT])
    api.kb.append_message(
        OWNER,
        session,
        json.dumps({"target": {**target, "anchor": LEGACY_ANCHOR}}),
        source_ids=[REPORT],
    )
    assert archive_inactive_sessions(api.kb, OWNER, now=NOW + 1, inactive_seconds=0) == 1
    with api.kb.connection(OWNER) as db:
        key = db.execute(
            "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (session,)
        ).fetchone()[0]
    path = api.kb.data_dir / "private-agents" / OWNER / key
    with gzip.open(path, "rt") as stream:
        assert CONTEXT_SENTINEL in stream.read()
    # Loading an old archive redacts before the physical rewrite runs.
    assert CONTEXT_SENTINEL not in json.dumps(load_cold_session(api.kb, OWNER, session, now=cutoff))
    assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    with gzip.open(path, "rt") as stream:
        assert CONTEXT_SENTINEL not in stream.read()
    _assert_retained_note_has_no_report_context(api, authored)


@pytest.mark.parametrize("catalog_present", [False, True], ids=["purged-catalog", "catalog"])
@pytest.mark.parametrize("kind", ["job", "report"])
def test_expiry_only_tombstones_agree_with_outbox_and_keep_authored_notes(
    api, catalog_present, kind
):
    cutoff = NOW + 30 * 86400
    target = api.report(cutoff=cutoff)
    assert api.batch([note_event(target=target)]).status_code == 200
    with api.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_tombstones(kind,object_id,owner_user_id,study_id,deleted_at,reason) VALUES(?,?,?,?,?,'expired')",
            (kind, REPORT, OWNER, PROJECT, cutoff),
        )
        db.execute(
            "UPDATE wb_research_reports SET delete_requested_at=?,content_state='deleting'",
            (cutoff,),
        )
        if not catalog_present:
            db.execute("DELETE FROM wb_research_reports WHERE report_id=?", (REPORT,))
    service = NotesService(
        member_dependency=require_agent_member,
        control_store=api.control,
        kb_store=api.kb,
        clock=lambda: cutoff,
    )
    worker = AgentOutboxWorker(api.control, api.kb, None, clock=lambda: cutoff)
    worker_row, worker_deleted = worker._report_state(OWNER, REPORT)
    with api.kb.connection(OWNER) as db:
        state = service.report_state(OWNER, REPORT, db)
    assert not worker_deleted and state["deleted"] is False and state["archived"] is True
    assert worker_row["user_readable_until"] == state["user_readable_until"] == cutoff
    member = api.control.get_member_authz(OWNER)
    archived = service.get_item(member, SOURCE_APP, "note-one")
    assert (
        archived["highlightText"] == "" and archived["noteMarkdown"] == note_event()["noteMarkdown"]
    )
    updated = note_event(
        version=3, target=target, highlightText="", noteMarkdown="Edited after expiry purge"
    )
    result = service.write_item(
        member,
        SOURCE_APP,
        "note-one",
        "after-expiry",
        json_bytes(updated),
        item_path(),
        event=updated,
    )
    assert result["status"] == "applied"
    assert (
        service.get_item(member, SOURCE_APP, "note-one")["noteMarkdown"] == updated["noteMarkdown"]
    )
    # An explicit deletion fact remains stronger than historical expiry.
    with api.control.transaction() as db:
        db.execute(
            "UPDATE wb_research_tombstones SET reason='deleted' WHERE object_id=?", (REPORT,)
        )
    assert worker._report_state(OWNER, REPORT)[1]
    with api.kb.connection(OWNER) as db:
        assert service.report_state(OWNER, REPORT, db)["deleted"] is True
