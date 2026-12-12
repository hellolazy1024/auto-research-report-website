"""Isolated production-schema cutover drills; never access production paths."""

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server/src"))

from scripts.phase2d import _common as c  # noqa: E402
from scripts.phase2d import rollback, upgrade, verify_candidate  # noqa: E402

from research_workbench.agent_storage import UserKBStore  # noqa: E402
from research_workbench.agent_storage import control_schema as schema  # noqa: E402
from research_workbench.research.schema import CATALOG_SCHEMA, DELIVERY_SCHEMA, SCHEMA  # noqa: E402

OWNER = "11111111-1111-4111-8111-111111111111"
REPORT = "44444444-4444-4444-8444-444444444444"
SECRET = "SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR"
BODY = "SYNTHETIC-PRIVATE-NOTE-MUST-NOT-APPEAR"
NOW = 1800000000.0


def sql(path):
    return closing(sqlite3.connect(path))


def insert(conn, table, values):
    conn.execute(
        f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' for _ in values)})",
        tuple(values.values()),
    )


@pytest.fixture
def state(tmp_path):
    os.chmod(tmp_path, 0o700)
    data, revocations, config = (
        tmp_path / "data",
        tmp_path / "revocations",
        tmp_path / "config/site.json",
    )
    data.mkdir(mode=0o700)
    revocations.mkdir(mode=0o700)
    db = data / "workbench.sqlite3"
    with sql(db) as conn:
        conn.executescript(
            schema._AUTH_BASE_DDL
            + schema._AUTH_MEMBERS.replace("wb_auth_members_v4_upgrade", "wb_auth_members")
            + ";"
            + schema._AUTH_CREDENTIALS
            + ";"
            + schema._AUTH_INDEX_DDL
            + SCHEMA
            + DELIVERY_SCHEMA
            + CATALOG_SCHEMA
        )
        conn.execute("INSERT INTO wb_auth_schema VALUES(3)")
        conn.execute("INSERT INTO wb_research_meta VALUES(3)")
        conn.execute("INSERT INTO wb_runtime_meta VALUES('origin','https://synthetic.invalid')")
        for i in range(4):
            user = OWNER if i == 0 else f"00000000-0000-4000-8000-{i:012d}"
            insert(
                conn,
                "wb_auth_members",
                dict(
                    user_id=user,
                    auth_provider="local" if i == 0 else "github",
                    github_id=None if i == 0 else i,
                    github_login="" if i == 0 else f"admin{i}",
                    username=f"admin{i}",
                    display_name=f"admin{i}",
                    is_admin=1,
                    status="active",
                    daily_generation_limit=10,
                    active_job_limit=1,
                    created_at=NOW,
                ),
            )
        insert(
            conn,
            "wb_auth_local_credentials",
            dict(
                user_id=OWNER,
                username="admin0",
                username_norm="admin0",
                password_hash=SECRET,
                created_at=NOW,
                updated_at=NOW,
                password_rotated_at=NOW,
            ),
        )
        insert(
            conn,
            "wb_auth_sessions",
            dict(
                token_hash="a" * 64,
                user_id=OWNER,
                created_at=NOW,
                last_seen_at=NOW,
                expires_at=NOW + 86400,
            ),
        )
        for i in range(32):
            conn.execute(
                "INSERT INTO wb_auth_audit VALUES(?,?,'login',?,?,'success')",
                (str(i), OWNER, OWNER, NOW),
            )
        insert(
            conn,
            "wb_research_studies",
            dict(
                id="study",
                owner_user_id=OWNER,
                name="synthetic",
                description="",
                created_at=NOW,
                updated_at=NOW,
            ),
        )
        insert(
            conn,
            "wb_research_jobs",
            dict(
                id=REPORT,
                study_id="study",
                owner_user_id=OWNER,
                number=1,
                query=BODY,
                days=7,
                fingerprint="f",
                model_json="{}",
                status="complete",
                created_at=NOW,
                updated_at=NOW,
                report_id=REPORT,
            ),
        )
        insert(
            conn,
            "wb_research_reports",
            dict(
                report_id=REPORT,
                job_id=REPORT,
                owner_user_id=OWNER,
                study_id="study",
                job_number=1,
                study_name_snapshot="study",
                query_snapshot=BODY,
                days=7,
                generation_config_identity="test",
                report_version="1",
                finished_at=NOW,
                user_readable_until=NOW + 86400,
                visibility_days=30,
                policy_version="report-online-30d-v1",
                archive_state="online",
                content_state="ready",
                quality_summary_json="{}",
                created_at=NOW,
                updated_at=NOW,
            ),
        )
        conn.commit()
        assert len(c.tables(conn)) == 20
    db.chmod(0o600)
    c.write_json(
        config,
        {
            "WORKBENCH_WEB_DIR": str(tmp_path / "web"),
            "WORKBENCH_ENGINE_TOKEN": SECRET,
            "WORKBENCH_DATA_DIR": str(data),
            "WORKBENCH_REVOCATION_DIR": str(revocations),
        },
    )
    c.atomic(revocations / "research-deletions.jsonl", b"")
    return dict(data=data, config=config, revocations=revocations, backup=tmp_path / "backup")


def cli(name, state, *extra, success=True, backup=True, exit_code=None):
    argv = [
        sys.executable,
        str(ROOT / "scripts/phase2d" / (name + ".py")),
        "--data-dir",
        str(state["data"]),
        "--config",
        str(state["config"]),
        "--revocation-dir",
        str(state["revocations"]),
    ]
    if name != "verify_candidate":
        argv += ["--backup-dir", str(state["backup"]), "--skip-service-control"]
    prefixes = [os.environ.get("PYTHONPATH", ""), str(ROOT / "server/src")]
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(p for p in prefixes if p),
        PYTHONDONTWRITEBYTECODE="1",
    )
    result = subprocess.run(
        [*argv, *map(str, extra)], env=env, capture_output=True, text=True, timeout=90
    )
    assert SECRET not in result.stdout + result.stderr
    assert BODY not in result.stdout + result.stderr
    assert not result.stderr, result.stderr
    receipt = json.loads(result.stdout)
    assert result.returncode == (exit_code if exit_code is not None else 0 if success else 1), (
        receipt
    )
    assert receipt["ok"] is success
    return receipt


def snapshot(*roots):
    return {
        str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), stat.S_IMODE(p.stat().st_mode))
        for root in roots
        for p in ([root] if root.is_file() else root.rglob("*"))
        if p.is_file()
    }


def test_upgrade_dry_run_preserves_source_and_36_table_contract(state, tmp_path):
    before = snapshot(state["data"], state["revocations"], state["config"])
    receipt_file = tmp_path / "upgrade.json"
    receipt = cli("upgrade", state, "--dry-run", "--receipt", receipt_file)
    assert snapshot(state["data"], state["revocations"], state["config"]) == before
    assert not state["backup"].exists()
    stage = Path(receipt["staging_directory"])
    verified = verify_candidate.verify(
        stage / "data",
        stage / "config/site.json",
        expected={"members": 4, "admins": 4, "local_creds": 1, "audit_rows": 32},
    )
    assert verified["ok"], verified
    assert verified["summary"]["table_count"] == 36
    with sql(stage / "data/workbench.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] == 4
        for row in conn.execute("SELECT " + ",".join(c.QUOTAS) + " FROM wb_agent_meta"):
            assert row == (100, 1_000_000, 5_000_000_000, 1, 2, 30)
        assert (
            conn.execute(
                "SELECT count(*) FROM wb_auth_sessions WHERE authz_version=0 AND revoked_at IS NOT NULL"
            ).fetchone()[0]
            == 1
        )
    assert json.loads(receipt_file.read_text()) == receipt
    assert receipt_file.stat().st_mode & 0o777 == 0o600
    assert not (stage / "data" / c.BLOCK).exists()
    c.validate_backup(stage / "backup")


def test_live_upgrade_verification_custom_quotas_and_tampering(state, tmp_path):
    cli("upgrade", state)
    assert cli("verify_candidate", state)["summary"]["admins"] == 4
    with sql(state["data"] / "workbench.sqlite3") as conn:
        conn.execute("UPDATE wb_agent_meta SET daily_turn_limit=7 WHERE owner_user_id=?", (OWNER,))
        conn.commit()
    state["backup"] = tmp_path / "second-backup"
    cli("upgrade", state)
    with sql(state["data"] / "workbench.sqlite3") as conn:
        assert (
            conn.execute(
                "SELECT daily_turn_limit FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,)
            ).fetchone()[0]
            == 7
        )
        conn.execute("CREATE TABLE unexpected(x)")
    cli("verify_candidate", state, success=False, exit_code=4)


@pytest.mark.parametrize("target", ["config", "data", "db"])
def test_wrong_modes_fail_closed(state, target):
    cli("upgrade", state)
    path = state["data"] / "workbench.sqlite3" if target == "db" else state[target]
    path.chmod(0o755 if path.is_dir() else 0o644)
    cli("verify_candidate", state, success=False, exit_code=1 if target == "config" else 3)


@pytest.mark.parametrize("trap", ["symlink", "hardlink", "pending", "bad_config"])
def test_preflight_rejects_traps_without_mutation(state, tmp_path, trap):
    if trap == "symlink":
        (state["data"] / "trap").symlink_to(tmp_path / "outside")
    elif trap == "hardlink":
        os.link(state["config"], state["data"] / "linked.json")
    elif trap == "pending":
        c.write_json(state["data"] / c.BLOCK, {"status": "pending"})
    else:
        state["config"].write_text("bad json " + SECRET)
    before = snapshot(state["data"] / "workbench.sqlite3")
    cli("upgrade", state, success=False)
    assert snapshot(state["data"] / "workbench.sqlite3") == before
    assert not state["backup"].exists()


def add_private(data):
    store = UserKBStore(data)
    try:
        with store.transaction(OWNER) as conn:
            insert(
                conn,
                "agent_sessions",
                dict(session_id="session", title=BODY, created_at=NOW, last_active_at=NOW),
            )
            insert(
                conn,
                "agent_memories",
                dict(
                    memory_id="memory",
                    session_id="session",
                    body=BODY,
                    state="committed",
                    created_at=NOW,
                    updated_at=NOW,
                ),
            )
            insert(
                conn,
                "kb_sources",
                dict(
                    source_key=REPORT,
                    source_id=REPORT,
                    source_type="report",
                    title=BODY,
                    state="ready",
                    readable_until=NOW + 86400,
                    created_at=NOW,
                    updated_at=NOW,
                ),
            )
            insert(
                conn,
                "highlight_notes",
                dict(
                    note_id="note",
                    source_app="test",
                    external_note_id="external",
                    source_id=REPORT,
                    report_id=REPORT,
                    highlight_text=BODY,
                    note_markdown=BODY,
                    version=1,
                    content_digest="a" * 64,
                    created_at=NOW,
                    updated_at=NOW,
                ),
            )
            insert(
                conn,
                "kb_nodes",
                dict(
                    node_id="node",
                    source_id=REPORT,
                    level=0,
                    kind="note",
                    retention_class="user_note",
                    body=BODY,
                    search_text=BODY,
                    note_id="note",
                    created_at=NOW,
                    updated_at=NOW,
                ),
            )
    finally:
        store.pool.close_all()


def frame(fact, *, private=True):
    payload = json.dumps(fact, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return (
        json.dumps(
            {
                "privateJournalVersion" if private else "journalVersion": 1,
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "fact": fact,
            }
        )
        + "\n"
    ).encode()


def ready_rollback(state, tmp_path):
    cli("upgrade", state)
    add_private(state["data"])
    db = state["data"] / "workbench.sqlite3"
    with sql(db) as conn:
        insert(
            conn,
            "wb_notes_tokens",
            dict(
                token_id="pat",
                prefix="synthetic",
                secret_hash=SECRET,
                owner_user_id=OWNER,
                scopes="notes:read",
                authz_version=1,
                created_at=NOW,
                expires_at=NOW + 86400,
            ),
        )
        conn.commit()
    state["backup"] = tmp_path / "v4-backup"
    c.backup(state["data"], state["config"], state["revocations"], state["backup"])
    with sql(db) as conn:
        conn.execute(
            "UPDATE wb_auth_members SET authz_version=7,role='viewer',is_admin=0,status='disabled' WHERE user_id=?",
            (OWNER,),
        )
        conn.execute("UPDATE wb_notes_tokens SET revoked_at=?", (NOW + 1,))
        insert(
            conn,
            "wb_agent_usage_ledger",
            dict(
                turn_id="charged",
                owner_user_id=OWNER,
                session_id="session",
                idempotency_digest="i",
                request_digest="r",
                authz_version=7,
                utc_day="2027-01-01",
                state="settled",
                started=1,
                reserved_tokens=100,
                reserved_cost_nusd=100,
                actual_tokens=80,
                actual_cost_nusd=80,
                price_version="test",
                created_at=NOW,
            ),
        )
        conn.commit()
    private = state["data"] / "private-agents" / OWNER
    with sql(private / "agent_kb.sqlite3") as conn:
        conn.execute(
            "UPDATE highlight_notes SET deleted_at=?,note_markdown='',highlight_text=''", (NOW + 1,)
        )
        conn.execute("UPDATE agent_memories SET deleted_at=?,body='',state='retracted'", (NOW + 1,))
        conn.execute("UPDATE agent_sessions SET deleted_at=?,title=''", (NOW + 1,))
        conn.execute("DELETE FROM kb_nodes")
        conn.commit()
    c.atomic(
        private / "private-deletions.jsonl",
        frame(dict(ownerUserId=OWNER, kind="report", objectId=REPORT, at=NOW + 1)),
    )
    # Simulate a crashed last writer: matching latest main+WAL+SHM left on disk.
    with sql(db) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("UPDATE wb_auth_members SET authz_version=8 WHERE user_id=?", (OWNER,))
        conn.commit()
        files = {suffix: Path(str(db) + suffix).read_bytes() for suffix in ("", "-wal", "-shm")}
    for suffix, raw in files.items():
        c.atomic(Path(str(db) + suffix), raw)
    return state


@pytest.mark.parametrize("dry", [True, False])
def test_nine_step_rollback_replays_latest_facts_and_purges_wal(state, tmp_path, dry):
    ready_rollback(state, tmp_path)
    before = snapshot(state["data"], state["config"], state["revocations"])
    receipt_file = tmp_path / "rollback.json"
    receipt = cli("rollback", state, *(["--dry-run"] if dry else []), "--receipt", receipt_file)
    assert len(receipt["steps"]) == 9
    assert all(step["status"] == "ok" for step in receipt["steps"])
    data = Path(receipt["staging_directory"]) / "data" if dry else state["data"]
    if dry:
        assert snapshot(state["data"], state["config"], state["revocations"]) == before
    with sql(data / "workbench.sqlite3") as conn:
        assert conn.execute(
            "SELECT authz_version,status,role FROM wb_auth_members WHERE user_id=?", (OWNER,)
        ).fetchone() == (8, "disabled", "viewer")
        assert conn.execute("SELECT revoked_at FROM wb_notes_tokens").fetchone()[0]
        assert (
            conn.execute("SELECT actual_cost_nusd FROM wb_agent_usage_ledger").fetchone()[0] == 80
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with sql(data / "private-agents" / OWNER / "agent_kb.sqlite3") as conn:
        assert conn.execute(
            "SELECT note_markdown,highlight_text,deleted_at FROM highlight_notes"
        ).fetchone() == ("", "", NOW + 1)
        assert conn.execute("SELECT body,state FROM agent_memories").fetchone() == ("", "retracted")
        assert conn.execute("SELECT deleted_at FROM agent_sessions").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='report'"
            ).fetchone()[0]
            == 1
        )
    assert not list(data.rglob("*-wal")) and not list(data.rglob("*-shm"))
    assert not (data / c.BLOCK).exists()
    for file in c.tree(data):
        assert stat.S_IMODE(file.stat().st_mode) == (0o700 if file.is_dir() else 0o600)
    assert json.loads(receipt_file.read_text()) == receipt
    # Immutable receipt refusal cannot overwrite the successful evidence.
    digest = c.digest(receipt_file)
    cli("rollback", state, "--receipt", receipt_file, success=False)
    assert c.digest(receipt_file) == digest


@pytest.mark.parametrize("fault", ["hash", "missing", "traversal", "journal"])
def test_rollback_fails_closed_before_restore(state, tmp_path, fault):
    ready_rollback(state, tmp_path)
    if fault == "hash":
        with (state["backup"] / "data/workbench.sqlite3").open("ab") as stream:
            stream.write(b"tamper")
    elif fault == "missing":
        (state["backup"] / "data/workbench.sqlite3").unlink()
    elif fault == "traversal":
        manifest = c.read_json(state["backup"] / "manifest.json")
        manifest["files"][0]["path"] = "../escape"
        c.write_json(state["backup"] / "manifest.json", manifest)
    else:
        file = state["data"] / "private-agents" / OWNER / "private-deletions.jsonl"
        file.write_bytes(file.read_bytes()[:-1])
    receipt = cli("rollback", state, success=False, exit_code=5 if fault == "journal" else 1)
    assert len(receipt["steps"]) == 9
    assert (state["data"] / c.BLOCK).exists()
    assert receipt["steps"][3]["status"] == "skipped"


def test_backup_sidecars_excluded_and_manifest_complete(state):
    cli("upgrade", state)
    manifest = c.validate_backup(state["backup"])
    assert all(not row["path"].endswith(("-wal", "-shm")) for row in manifest["files"])
    assert {row["path"] for row in manifest["files"]} >= {
        "data/workbench.sqlite3",
        "config/site.json",
        "revocations/research-deletions.jsonl",
    }


def test_deployment_bundle_has_valid_config_and_applicable_unified_patches(tmp_path):
    from research_workbench.runner import CONFIG_KEYS

    bundle = ROOT / "deploy/phase2d"
    settings = json.loads((bundle / "site.v4.example.json").read_text())
    frozen_notes_keys = {
        "WORKBENCH_NOTES_SECRETS_FILE",
        "WORKBENCH_NOTES_SECRETS_JSON",
        "WORKBENCH_NOTES_PULL_ENABLED",
        "WORKBENCH_NOTES_PULL_PROVIDERS_JSON",
        "WORKBENCH_NOTES_PULL_INTERVAL_SECONDS",
    }
    assert set(settings) <= CONFIG_KEYS | frozen_notes_keys
    assert {key for key in settings if key.startswith("WORKBENCH_NOTES_")} == frozen_notes_keys
    assert len(settings) >= 16
    assert settings["WORKBENCH_ANSWER_LLM_BASE_URL"] == "https://opencode.ai/inference/go/openai/v1"
    assert settings["WORKBENCH_ANSWER_LLM_MODEL"] == "deepseek-v4.1-flash"
    assert (
        settings["WORKBENCH_SYSTEMONE_ENDPOINT"]
        == "https://opencode.ai/inference/go/systemone/v1/systemone"
    )
    assert settings["WORKBENCH_SYSTEMONE_MODEL"] == "jev-1.14"
    assert settings["OPENCODE_GO_API_KEY"] == "<SET_IN_PRIVATE_SITE_JSON>"
    assert settings["WORKBENCH_NOTES_PULL_ENABLED"] == "0"
    assert settings["WORKBENCH_NOTES_PULL_PROVIDERS_JSON"] == "[]"
    assert (
        settings["WORKBENCH_ANSWER_LLM_PROXY"]
        == settings["WORKBENCH_SYSTEMONE_PROXY"]
        == "http://127.0.0.1:18081"
    )
    assert "WORKBENCH_ANSWER_LLM_API_KEY" not in settings
    assert "WORKBENCH_SYSTEMONE_API_KEY" not in settings
    assert (bundle / "RUNBOOK.md").is_file()
    reference = Path("/root/codex-workspaces/p2d-runtime-prod-ref.txt")
    try:
        reference_text = reference.read_text()
    except (FileNotFoundError, PermissionError):
        pytest.skip("sanitized production reference not installed or not readable")
    import re

    for chunk in reference_text.split("=== FILE (REDACTED): ")[1:]:
        name = chunk.split(" (", 1)[0].removeprefix("/root/workbench/")
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "".join(
                re.sub(r"^\s*\d+: ?", "", line) + "\n"
                for line in chunk.splitlines()[1:]
                if re.match(r"^\s*\d+:", line)
            )
        )
    for patch in bundle.glob("*.patch"):
        assert patch.read_text().startswith("--- a/")
        result = subprocess.run(
            ["patch", "--dry-run", "--fuzz=0", "-p1", "-i", str(patch)],
            cwd=tmp_path,
            capture_output=True,
        )
        assert result.returncode == 0, result.stdout
    gateway_patch = bundle / "egress-and-supervisord.patch"
    subprocess.run(
        ["patch", "--fuzz=0", "-p1", "-i", str(gateway_patch)],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    spec = importlib.util.spec_from_file_location(
        "phase2d_test_gateway", tmp_path / "scripts/workbench_egress_gateway.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.phase2d_allow(module.DEFAULT_ALLOW) == "api.github.com:443,github.com:443"
    for answer, decision in ((True, False), (False, True), (True, True)):
        assert set(module.phase2d_allow(module.DEFAULT_ALLOW, answer, decision).split(",")) == {
            "github.com:443",
            "api.github.com:443",
            "opencode.ai:443",
        }
    for authority in (
        "arbitrary.invalid:443",
        "*.opencode.ai:443",
        "opencode.ai:80",
        "127.0.0.1:443",
    ):
        with pytest.raises(ValueError):
            module.phase2d_allow(module.DEFAULT_ALLOW + "," + authority)


def test_failed_candidate_keeps_generation_block_and_writes_safe_receipt(state, tmp_path):
    with sql(state["data"] / "workbench.sqlite3") as conn:
        conn.execute("CREATE TABLE unexpected(x)")
    receipt_file = tmp_path / "failed.json"
    receipt = cli("upgrade", state, "--receipt", receipt_file, success=False, exit_code=4)
    assert (state["data"] / c.BLOCK).exists()
    assert json.loads(receipt_file.read_text()) == receipt
    assert receipt["steps"][-1]["status"] == "failed"


def test_service_stopped_exit_code_and_dry_run_suppression(tmp_path):
    from argparse import Namespace

    script = tmp_path / "supervisor.py"
    script.write_text(
        "import sys\nprint('workbenchapi STOPPED')\nsys.exit(3 if sys.argv[1] == 'status' else 0)\n"
    )
    args = Namespace(
        dry_run=False, skip_service_control=False, service_cmd=f"{sys.executable} {script}"
    )
    assert c.service(args, "stop")["service_control"] == "stop"
    args.dry_run = True
    args.service_cmd = "/does/not/exist"
    assert c.service(args, "stop")["service_control"] == "offline"


def test_config_parent_execute_acl_mode_preserved(tmp_path):
    folder = tmp_path / "config"
    folder.mkdir(mode=0o710)
    folder.chmod(0o710)
    c.write_json(folder / "site.json", {"key": "synthetic"})
    assert folder.stat().st_mode & 0o777 == 0o710
    assert (folder / "site.json").stat().st_mode & 0o777 == 0o600


def test_native_replay_hook_called_and_output_never_forwarded(tmp_path, monkeypatch, capsys):
    package = tmp_path / "package/research_workbench"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "archive_backup.py").write_text("")
    (package / "operations.py").write_text(
        "def replay_revocations(data_dir, revocation_dir=None, execute=False):\n"
        "    assert execute and revocation_dir is None\n"
        "    (data_dir / 'called').write_text('ok')\n"
        "    print('SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR')\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    rollback.native_replay(tmp_path, None, tmp_path / "backup")
    assert (tmp_path / "called").read_text() == "ok"
    assert not capsys.readouterr().out


def test_rollback_cold_archive_report_cascade_never_resurrects_content(state, tmp_path):
    import gzip

    from research_workbench.agent_storage import archive_inactive_sessions, purge_deleted_report

    cli("upgrade", state)
    add_private(state["data"])
    session = "55555555-5555-4555-8555-555555555555"
    with sql(state["data"] / "private-agents" / OWNER / "agent_kb.sqlite3") as conn:
        conn.execute("UPDATE agent_sessions SET session_id=?", (session,))
        conn.execute("UPDATE agent_memories SET session_id=?", (session,))
        conn.commit()
    store = UserKBStore(state["data"])
    try:
        with store.transaction(OWNER) as conn:
            conn.execute("UPDATE kb_sources SET readable_until=?", (NOW + 365 * 86400,))
            insert(
                conn,
                "agent_messages",
                dict(
                    message_id="message",
                    session_id=session,
                    role="user",
                    body=BODY,
                    source_refs_json=json.dumps([REPORT]),
                    created_at=NOW,
                ),
            )
            conn.execute("INSERT INTO agent_source_refs VALUES(?,'session',?)", (REPORT, session))
        archive_inactive_sessions(store, OWNER, now=NOW + 181 * 86400)
    finally:
        store.pool.close_all()
    archives = list(state["data"].rglob("*.jsonl.gz"))
    assert archives and any(BODY in gzip.decompress(p.read_bytes()).decode() for p in archives)
    state["backup"] = tmp_path / "cold-backup"
    c.backup(state["data"], state["config"], state["revocations"], state["backup"])
    store = UserKBStore(state["data"])
    try:
        purge_deleted_report(store, OWNER, REPORT, now=NOW + 182 * 86400)
    finally:
        store.pool.close_all()
    # Deliberately loose metadata is repaired during a live isolated recovery.
    (state["data"] / "private-agents" / OWNER).chmod(0o755)
    (state["data"] / "private-agents" / OWNER / "agent_kb.sqlite3").chmod(0o644)
    receipt = cli("rollback", state)
    assert receipt["steps"][6]["status"] == "ok"
    for archive in state["data"].rglob("*.jsonl.gz"):
        assert BODY not in gzip.decompress(archive.read_bytes()).decode()
    with sql(state["data"] / "workbench.sqlite3") as conn:
        assert conn.execute("SELECT * FROM wb_research_reports").fetchall() == []
        assert conn.execute(
            "SELECT reason FROM wb_research_tombstones WHERE object_id=?", (REPORT,)
        ).fetchone() == ("deleted",)
        assert conn.execute(
            "SELECT state FROM wb_artifact_operations WHERE kind='purge'"
        ).fetchone() == ("complete",)
    with sql(state["data"] / "private-agents" / OWNER / "agent_kb.sqlite3") as conn:
        assert conn.execute(
            "SELECT note_markdown,highlight_text FROM highlight_notes"
        ).fetchone() == ("", "")
        assert conn.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
    assert (state["data"] / "private-agents" / OWNER).stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.geteuid() != 0, reason="root ownership preservation drill")
def test_root_operator_preserves_service_owned_files_and_new_private_dirs(tmp_path):
    data = tmp_path / "service-data"
    data.mkdir(mode=0o700)
    os.chown(data, 12345, 12345)
    config = data / "site.json"
    c.write_json(config, {"key": "synthetic"})
    assert (config.stat().st_uid, config.stat().st_gid) == (12345, 12345)
    c.write_json(config, {"key": "updated-synthetic"})
    assert config.stat().st_uid == 12345
    private = c.private_dir(data / "private-agents")
    assert private.stat().st_uid == 12345
    assert config.stat().st_mode & 0o777 == 0o600


@pytest.fixture
def native_cli(tmp_path, monkeypatch):
    """Installed operations stub with only frozen flags and the real JSON envelope."""
    package = tmp_path / "candidate/server/src/research_workbench"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "__path__.append(" + repr(str(ROOT / "server/src/research_workbench")) + ")\n"
    )
    (package / "operations.py").write_text("""
import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from scripts.phase2d import _common as c

import research_workbench
legacy_path = Path(research_workbench.__path__[-1]) / "operations.py"
spec = importlib.util.spec_from_file_location("research_workbench._synthetic_legacy_operations", legacy_path)
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)
for name in ("explicit_path", "file_sha256", "private_directory", "read_only_database", "schema_role", "consistent_backup"):
    globals()[name] = getattr(legacy, name)

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="operation", required=True)
    for name in ("migrate-v4", "backup-v4", "restore-v4", "verify-v4"):
        command = commands.add_parser(name)
        if name == "restore-v4":
            for flag in ("backup-dir", "target-dir", "manifest-sha256"):
                command.add_argument("--" + flag, required=True)
            command.add_argument("--preserve-revocations-from", action="append", default=[])
            command.add_argument("--current-data-dir")
        else:
            command.add_argument("--data-dir", required=True)
            command.add_argument("--artifact-root")
        command.add_argument("--revocation-dir", required=name == "restore-v4")
        if name == "migrate-v4":
            command.add_argument("--seed-default-quotas", action="store_true")
            command.add_argument("--quota-defaults")
        if name == "backup-v4":
            command.add_argument("--output-dir", required=True)
            command.add_argument("--source-commit", required=True)
        if name == "verify-v4":
            command.add_argument("--replay", action="store_true")
        modes = command.add_mutually_exclusive_group()
        modes.add_argument("--execute", action="store_true")
        modes.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    with open(os.environ["P2D_TEST_NATIVE_LOG"], "a") as stream:
        stream.write(json.dumps(sys.argv[1:]) + "\\n")
    status = int(os.environ.get("P2D_TEST_NATIVE_EXIT", "0")) if os.environ.get("P2D_TEST_FAIL_OPERATION", args.operation) == args.operation else 0
    envelope = dict(schema_version=1, operation=args.operation, ok=status == 0, dry_run=not args.execute, changed=False, code="ok" if status == 0 else "SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR", recovery_ready=status == 0, result={})
    if status == 0:
        envelope["result"]["candidate_ready"] = True
        if args.execute and args.operation == "migrate-v4":
            from research_workbench.migration import migrate_v4
            envelope.update(migrate_v4(Path(args.data_dir), revocation_dir=args.revocation_dir, artifact_root=args.artifact_root, seed_default_quotas=args.seed_default_quotas, dry_run=False))
            c.private_dir(Path(args.data_dir) / "private-agents")
        elif args.execute and args.operation == "backup-v4":
            output = Path(args.output_dir)
            c.copy_tree(Path(args.data_dir), output)
            (output / c.BLOCK).unlink(missing_ok=True)
            c.write_json(output / "manifest.json", dict(schema_version=1, format="workbench-backup-v4", files=[]))
            digest = c.digest(output / "manifest.json")
            c.atomic(output / "manifest.sha256", (digest + "\\n").encode())
            envelope["result"].update(manifest=str(output / "manifest.json"), manifest_sha256=digest)
        elif args.execute and args.operation == "restore-v4":
            source, target = Path(args.backup_dir), Path(args.target_dir)
            assert not target.exists()
            assert args.manifest_sha256 == c.digest(source / "manifest.json")
            assert Path(args.current_data_dir).is_dir()
            assert all(Path(root).is_dir() for root in args.preserve_revocations_from)
            c.copy_tree(source, target)
            (target / "manifest.json").unlink()
            (target / "manifest.sha256").unlink()
        elif args.execute and args.operation == "verify-v4" and args.data_dir != "/unused":
            from research_workbench.agent_storage.recovery import verify_v4
            envelope.update(verify_v4(Path(args.data_dir), revocation_dir=args.revocation_dir, artifact_root=args.artifact_root, replay=args.replay, dry_run=False))
    fault = os.environ.get("P2D_TEST_NATIVE_FAULT")
    if fault == "missing":
        envelope.pop("result")
    elif fault == "schema":
        envelope["schema_version"] = 2
    elif fault == "operation":
        envelope["operation"] = "other"
    elif fault == "boolean":
        envelope["ok"] = "true"
    elif fault == "changed":
        envelope["changed"] = True
    elif fault == "mode":
        envelope["dry_run"] = not envelope["dry_run"]
    elif fault == "pending":
        envelope["recovery_ready"] = False
        envelope["result"]["candidate_ready"] = False
    elif fault == "source_pending":
        envelope["recovery_ready"] = False
    elif fault == "result":
        envelope["result"] = []
    elif fault == "nonfinite":
        envelope["result"]["bad"] = float("nan")
    print(json.dumps(envelope))
    if fault == "multiline":
        print("SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR")
    return status

if __name__ == "__main__":
    raise SystemExit(main())
""")
    calls = tmp_path / "native-calls.jsonl"
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(package.parent), str(ROOT / "server/src")])
    )
    monkeypatch.setenv("P2D_TEST_NATIVE_LOG", str(calls))
    return package.parents[2], calls


def enroll_native_fixture(state, artifacts=None):
    from research_workbench.migration import migrate_v4

    migrate_v4(
        state["data"],
        revocation_dir=state["revocations"],
        artifact_root=artifacts,
        seed_default_quotas=True,
        dry_run=False,
    )
    c.private_dir(state["data"] / "private-agents")


def test_native_upgrade_and_rollback_use_exact_frozen_commands(state, tmp_path, native_cli):
    release, calls = native_cli
    artifacts = c.private_dir(tmp_path / "artifacts")
    c.atomic(artifacts / "synthetic.txt", b"synthetic artifact")
    enroll_native_fixture(state, artifacts)
    receipt = cli(
        "upgrade",
        state,
        "--release-dir",
        release,
        "--source-commit",
        "a" * 40,
        "--artifact-root",
        artifacts,
    )
    assert receipt["ok"]
    manifest = c.validate_backup(state["backup"])
    native, digest = c.native_backup_payload(state["backup"], manifest)
    recorded = [json.loads(line) for line in calls.read_text().splitlines()]
    roots = ["--revocation-dir", str(state["revocations"]), "--artifact-root", str(artifacts)]
    assert [
        "backup-v4",
        "--data-dir",
        str(state["data"]),
        "--output-dir",
        str(native),
        *roots,
        "--source-commit",
        "a" * 40,
        "--execute",
    ] in recorded
    assert [
        "migrate-v4",
        "--data-dir",
        str(state["data"]),
        *roots,
        "--seed-default-quotas",
        "--execute",
    ] in recorded
    assert [
        "verify-v4",
        "--data-dir",
        str(state["data"]),
        *roots,
        "--replay",
        "--execute",
    ] in recorded
    extra = c.private_dir(tmp_path / "extra-authority")
    restored = cli(
        "rollback",
        state,
        "--release-dir",
        release,
        "--artifact-root",
        artifacts,
        "--preserve-revocations-from",
        extra,
    )
    preserved = Path(restored["preservation_directory"])
    recorded = [json.loads(line) for line in calls.read_text().splitlines()]
    command = next(row for row in recorded if row[0] == "restore-v4")
    target = Path(command[command.index("--target-dir") + 1])
    current = Path(command[command.index("--current-data-dir") + 1])
    assert current.is_dir() and not current.is_relative_to(preserved)
    assert target.is_dir() and not target.is_relative_to(preserved)
    assert [
        "restore-v4",
        "--backup-dir",
        str(native),
        "--target-dir",
        str(target),
        "--manifest-sha256",
        digest,
        "--revocation-dir",
        str(state["revocations"]),
        "--current-data-dir",
        str(current),
        "--preserve-revocations-from",
        str(preserved / "revocations"),
        "--preserve-revocations-from",
        str(preserved / "external/0"),
        "--execute",
    ] in recorded
    assert restored["steps"][4]["details"]["native_restore"] == "completed"


def test_native_commands_execute_only_on_clone_during_dry_run(state, native_cli):
    release, calls = native_cli
    enroll_native_fixture(state)
    before = snapshot(state["data"], state["revocations"], state["config"])
    receipt = cli(
        "upgrade", state, "--release-dir", release, "--source-commit", "a" * 40, "--dry-run"
    )
    stage = Path(receipt["staging_directory"])
    assert snapshot(state["data"], state["revocations"], state["config"]) == before
    assert not state["backup"].exists()
    for command in map(json.loads, calls.read_text().splitlines()):
        assert command[-1] == "--execute"
        assert Path(command[command.index("--data-dir") + 1]).is_relative_to(stage)


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("nested", ["revocations", "artifacts", "both"])
def test_upgrade_and_rollback_support_nested_runtime_roots(state, tmp_path, dry, nested):
    if nested in {"revocations", "both"}:
        destination = state["data"] / "revocations"
        state["revocations"].rename(destination)
        state["revocations"] = destination
    artifacts = c.private_dir(
        state["data"] / "report-artifacts"
        if nested in {"artifacts", "both"}
        else tmp_path / "artifacts"
    )
    settings = c.read_json(state["config"])
    settings.update(
        WORKBENCH_REVOCATION_DIR=str(state["revocations"]),
        WORKBENCH_ARTIFACT_ROOT=str(artifacts),
    )
    c.write_json(state["config"], settings)
    enroll_native_fixture(state, artifacts)
    add_private(state["data"])
    before = snapshot(state["data"], state["config"], state["revocations"], artifacts)
    upgraded = cli(
        "upgrade",
        state,
        "--artifact-root",
        artifacts,
        "--receipt",
        tmp_path / "nested-upgrade.json",
        *(["--dry-run"] if dry else []),
    )
    working = dict(state)
    working_artifacts = artifacts
    if dry:
        assert snapshot(state["data"], state["config"], state["revocations"], artifacts) == before
        assert not state["backup"].exists()
        stage = Path(upgraded["staging_directory"])
        working.update(
            data=stage / "data", config=stage / "config/site.json", backup=stage / "backup"
        )
        working["revocations"] = stage / (
            "data/revocations" if nested in {"revocations", "both"} else "revocations"
        )
        working_artifacts = stage / (
            "data/report-artifacts" if nested in {"artifacts", "both"} else "artifacts"
        )
    binding = c.read_json(working["data"] / "recovery-layout.json")
    assert binding["revocation_dir"] == str(working["revocations"])
    assert binding["artifact_root"] == str(working_artifacts)
    assert (
        c.native_backup_payload(working["backup"], c.validate_backup(working["backup"])) is not None
    )
    store = UserKBStore(working["data"], revocation_dir=working["revocations"])
    try:
        store.undo_memory(OWNER, "memory")
    finally:
        store.pool.close_all()
    authority_before = snapshot(working["revocations"])
    rollback_before = snapshot(
        working["data"], working["config"], working["revocations"], working_artifacts
    )
    restored = cli(
        "rollback",
        working,
        "--artifact-root",
        working_artifacts,
        "--receipt",
        tmp_path / "nested-rollback.json",
        *(["--dry-run"] if dry else []),
    )
    target = working["data"]
    if dry:
        assert (
            snapshot(working["data"], working["config"], working["revocations"], working_artifacts)
            == rollback_before
        )
        assert snapshot(state["data"], state["config"], state["revocations"], artifacts) == before
        target = Path(restored["staging_directory"]) / "data"
    else:
        # Native restore may append retained legacy journals, never replace facts.
        assert authority_before.items() <= snapshot(working["revocations"]).items()
    binding = c.read_json(target / "recovery-layout.json")
    assert Path(binding["revocation_dir"]).is_relative_to(target) == (
        nested in {"revocations", "both"}
    )
    assert Path(binding["artifact_root"]).is_relative_to(target) == (
        nested in {"artifacts", "both"}
    )
    if dry:
        assert Path(binding["revocation_dir"]).is_relative_to(target.parent)
        assert Path(binding["artifact_root"]).is_relative_to(target.parent)
    with sql(target / "private-agents" / OWNER / "agent_kb.sqlite3") as conn:
        assert conn.execute("SELECT body,state FROM agent_memories").fetchone() == ("", "retracted")
    assert restored["steps"][4]["details"]["native_restore"] == "completed"
    assert all(step["status"] == "ok" for step in restored["steps"])
    assert not (target / c.BLOCK).exists()


@pytest.mark.parametrize("dry", [False, True])
def test_v3_upgrade_clones_nested_authority_and_artifacts(state, tmp_path, dry):
    nested_authority = state["data"] / "revocations"
    state["revocations"].rename(nested_authority)
    state["revocations"] = nested_authority
    artifacts = c.private_dir(state["data"] / "report-artifacts")
    settings = c.read_json(state["config"])
    settings["WORKBENCH_REVOCATION_DIR"] = str(nested_authority)
    settings["WORKBENCH_ARTIFACT_ROOT"] = str(artifacts)
    c.write_json(state["config"], settings)
    before = snapshot(state["data"], state["config"])
    receipt = cli(
        "upgrade",
        state,
        "--artifact-root",
        artifacts,
        "--receipt",
        tmp_path / "nested-v3-upgrade.json",
        *(["--dry-run"] if dry else []),
    )
    target = Path(receipt["staging_directory"]) / "data" if dry else state["data"]
    if dry:
        assert snapshot(state["data"], state["config"]) == before
        assert not state["backup"].exists()
    binding = c.read_json(target / "recovery-layout.json")
    assert binding["revocation_dir"] == str(target / "revocations")
    assert binding["artifact_root"] == str(target / "report-artifacts")
    assert c.inventory(target / "workbench.sqlite3")["schema_version"] == 4
    assert all(step["status"] == "ok" for step in receipt["steps"])


def test_rollback_lock_serializes_operations_and_survives_restore(state, tmp_path):
    cli("upgrade", state)
    lock = state["data"] / rollback.LOCK
    c.atomic(lock, b"")
    state["backup"] = tmp_path / "backup-with-rollback-lock"
    c.backup(state["data"], state["config"], state["revocations"], state["backup"])
    inode = lock.stat().st_ino
    with lock.open("rb") as guard:
        rollback.fcntl.flock(guard.fileno(), rollback.fcntl.LOCK_EX | rollback.fcntl.LOCK_NB)
        before = snapshot(state["data"], state["config"], state["revocations"])
        cli("rollback", state, success=False)
        assert snapshot(state["data"], state["config"], state["revocations"]) == before
        assert not (state["data"] / c.BLOCK).exists()
    cli("rollback", state)
    assert lock.stat().st_ino == inode


@pytest.mark.parametrize("operation", ["upgrade", "rollback"])
@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(
    "trap",
    [
        "root_is_data",
        "root_contains_data",
        "same_roots",
        "nested_roots",
        "config_in_data",
        "backup_in_data",
        "receipt_in_data",
        "receipt_in_authority",
        "symlink",
        "traversal",
    ],
)
def test_nested_root_exceptions_retain_path_and_overlap_guards(
    state, tmp_path, operation, dry, trap
):
    if operation == "rollback":
        cli("upgrade", state)
    artifacts = c.private_dir(state["data"] / "report-artifacts")
    extra = ["--artifact-root", artifacts]
    expected_error = "overlapping_targets"
    if trap == "root_is_data":
        state["revocations"] = state["data"]
    elif trap == "root_contains_data":
        state["revocations"] = state["data"].parent
    elif trap == "same_roots":
        extra = ["--artifact-root", state["revocations"]]
    elif trap == "nested_roots":
        extra = ["--artifact-root", c.private_dir(state["revocations"] / "artifacts")]
    elif trap == "config_in_data":
        destination = state["data"] / "site.json"
        c.atomic(destination, state["config"].read_bytes())
        state["config"] = destination
    elif trap == "backup_in_data":
        state["backup"] = c.private_dir(state["data"] / "unsafe-backup")
    elif trap.startswith("receipt_in_"):
        root = state["data"] if trap == "receipt_in_data" else state["revocations"]
        extra += ["--receipt", root / "unsafe-receipt.json"]
    elif trap == "symlink":
        destination = tmp_path / "linked-authority"
        destination.symlink_to(state["revocations"], target_is_directory=True)
        state["revocations"] = destination
        expected_error = "symlink_rejected"
    else:
        state["revocations"] = state["data"] / ".." / "revocations"
        expected_error = "path_invalid"
    before = snapshot(state["data"], state["config"], tmp_path / "revocations")
    receipt = cli(operation, state, *extra, *(["--dry-run"] if dry else []), success=False)
    assert expected_error in receipt["errors"]
    assert snapshot(state["data"], state["config"], tmp_path / "revocations") == before
    assert not (state["data"] / c.BLOCK).exists()


@pytest.mark.parametrize("status", range(2, 9))
def test_native_envelope_errors_preserve_all_frozen_exit_codes(
    native_cli, monkeypatch, capsys, status
):
    monkeypatch.setenv("P2D_TEST_NATIVE_EXIT", str(status))
    with pytest.raises(c.Refused) as error:
        c.Operations().run("verify-v4", ["--data-dir", "/unused"], dry_run=True)
    assert error.value.exit_code == status
    receipt = {"ok": False, "errors": []}
    c.failed(receipt, error.value)
    assert c.emit(receipt) == status
    assert SECRET not in capsys.readouterr().out


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "schema",
        "operation",
        "boolean",
        "changed",
        "mode",
        "result",
        "nonfinite",
        "multiline",
    ],
)
def test_native_envelope_invalid_success_is_refused(native_cli, monkeypatch, capsys, fault):
    monkeypatch.setenv("P2D_TEST_NATIVE_FAULT", fault)
    with pytest.raises(c.Refused) as error:
        c.Operations().run("verify-v4", ["--data-dir", "/unused"], dry_run=True)
    assert error.value.exit_code == 8
    assert SECRET not in str(error.value) + capsys.readouterr().out


def test_native_dry_run_uses_candidate_readiness(native_cli, monkeypatch):
    monkeypatch.setenv("P2D_TEST_NATIVE_FAULT", "source_pending")
    result = c.Operations().run(
        "verify-v4", ["--data-dir", "/unused", "--replay"], dry_run=True, require_ready=True
    )
    assert result["dry_run"] and not result["changed"] and not result["recovery_ready"]
    assert result["result"]["candidate_ready"]
    monkeypatch.setenv("P2D_TEST_NATIVE_FAULT", "pending")
    with pytest.raises(c.Refused) as error:
        c.Operations().run("verify-v4", ["--data-dir", "/unused"], dry_run=True, require_ready=True)
    assert error.value.exit_code == 7


@pytest.mark.parametrize(
    "operation,status", [("migrate-v4", 6), ("verify-v4", 7), ("restore-v4", 5)]
)
def test_native_failures_propagate_and_leave_generation_block(
    state, native_cli, monkeypatch, operation, status
):
    release, _ = native_cli
    if operation == "restore-v4":
        enroll_native_fixture(state)
        cli("upgrade", state, "--release-dir", release, "--source-commit", "a" * 40)
    monkeypatch.setenv("P2D_TEST_FAIL_OPERATION", operation)
    monkeypatch.setenv("P2D_TEST_NATIVE_EXIT", str(status))
    receipt = cli(
        "rollback" if operation == "restore-v4" else "upgrade",
        state,
        "--release-dir",
        release,
        success=False,
        exit_code=status,
    )
    assert receipt["exit_code"] == status
    assert (state["data"] / c.BLOCK).exists()
    if operation == "migrate-v4":
        assert c.inventory(state["data"] / "workbench.sqlite3")["table_count"] == 20


def test_native_manifest_digest_accepts_receipt_or_sidecar_and_rejects_conflicts(tmp_path):
    c.write_json(tmp_path / "manifest.json", {"schema_version": 1, "format": "workbench-backup-v4"})
    expected = c.digest(tmp_path / "manifest.json")
    assert c.manifest_digest(tmp_path) == expected
    assert c.manifest_digest(tmp_path, {"result": {"manifest_sha256": expected}}) == expected
    c.atomic(tmp_path / "manifest.sha256", (expected + "  manifest.json\n").encode())
    assert c.manifest_digest(tmp_path) == expected
    with pytest.raises(c.Refused) as error:
        c.manifest_digest(tmp_path, {"result": {"manifest_sha256": "f" * 64}})
    assert error.value.exit_code == 5
    c.atomic(tmp_path / "manifest.sha256", b"e" * 64)
    with pytest.raises(c.Refused):
        c.manifest_digest(tmp_path)


def test_verification_checks_exact_new_defaults_but_preserves_custom_rows(state):
    cli("upgrade", state)
    assert c.QUOTAS == dict(
        daily_turn_limit=100,
        daily_token_limit=1_000_000,
        daily_cost_nusd_limit=5_000_000_000,
        execution_limit=1,
        stream_limit=2,
        burst_60s_limit=30,
    )
    assert verify_candidate.verify(state["data"], expected_default_quota_owners=[OWNER])["ok"]
    with sql(state["data"] / "workbench.sqlite3") as conn:
        conn.execute("UPDATE wb_agent_meta SET burst_60s_limit=60 WHERE owner_user_id=?", (OWNER,))
        conn.commit()
    assert verify_candidate.verify(state["data"])["ok"]
    result = verify_candidate.verify(state["data"], expected_default_quota_owners=[OWNER])
    assert not result["ok"] and "quota_defaults_mismatch" in result["errors"]


@pytest.mark.parametrize("fault", [None, "pending", "integrity"])
def test_frozen_revocation_log_hooks_and_recovery_readiness(tmp_path, monkeypatch, capsys, fault):
    package = tmp_path / "hooks/research_workbench/agent_storage"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "revocation_log.py").write_text("""
import os
class RevocationIntegrityError(ValueError):
    pass
def replay_revocations(data_dir, *, revocation_dir=None, artifact_root=None, batch_size=100):
    assert revocation_dir == data_dir / 'authority'
    assert artifact_root == data_dir / 'artifacts'
    assert batch_size == 100
    print('SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR')
    if os.environ.get('P2D_TEST_HOOK_FAULT') == 'integrity':
        raise RevocationIntegrityError('SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR')
    (data_dir / 'replayed').write_text('yes')
    return dict(ready=True, pending=0)
def recovery_ready(data_dir, *, owner_user_id=None, revocation_dir=None, artifact_root=None):
    assert (data_dir / 'replayed').exists()
    print('SYNTHETIC-ENGINE-SECRET-MUST-NOT-APPEAR')
    return dict(ready=os.environ.get('P2D_TEST_HOOK_FAULT') != 'pending', pending=0)
""")
    monkeypatch.setenv("PYTHONPATH", str(package.parents[1]))
    if fault:
        monkeypatch.setenv("P2D_TEST_HOOK_FAULT", fault)
        with pytest.raises(c.Refused) as error:
            c.native_recovery(
                tmp_path,
                tmp_path / "authority",
                tmp_path / "artifacts",
                backup_dir=tmp_path / "backup",
                replay=True,
            )
        assert error.value.exit_code == (5 if fault == "integrity" else 7)
    else:
        assert (
            c.native_recovery(
                tmp_path,
                tmp_path / "authority",
                tmp_path / "artifacts",
                backup_dir=tmp_path / "backup",
                replay=True,
            )["native_recovery"]
            == "ready"
        )
    assert SECRET not in capsys.readouterr().out


@pytest.mark.parametrize("dry", [False, True])
def test_real_native_v4_backup_restore_replays_latest_memory_erasure(state, tmp_path, dry):
    cli("upgrade", state)
    assert c.native_backup_payload(state["backup"], c.validate_backup(state["backup"])) is None
    add_private(state["data"])
    state["backup"] = tmp_path / "native-backup"
    cli("upgrade", state)
    assert c.native_backup_payload(state["backup"], c.validate_backup(state["backup"])) is not None
    store = UserKBStore(state["data"], revocation_dir=state["revocations"])
    try:
        store.undo_memory(OWNER, "memory")
        with store.connection(OWNER) as db:
            assert (
                db.execute("SELECT body,state FROM agent_memories").fetchone()["state"]
                == "retracted"
            )
    finally:
        store.pool.close_all()
    before = snapshot(state["data"], state["config"], state["revocations"])
    result = cli("rollback", state, *(["--dry-run"] if dry else []))
    target = Path(result["staging_directory"]) / "data" if dry else state["data"]
    if dry:
        assert snapshot(state["data"], state["config"], state["revocations"]) == before
    with sql(target / "private-agents" / OWNER / "agent_kb.sqlite3") as db:
        assert db.execute("SELECT body,state FROM agent_memories").fetchone() == ("", "retracted")
        assert (
            db.execute("SELECT count(*) FROM kb_nodes WHERE memory_id='memory'").fetchone()[0] == 0
        )
    assert result["steps"][4]["details"]["native_restore"] == "completed"
    assert not (target / c.BLOCK).exists() and not (target / "restore-pending.json").exists()


def test_portable_rollback_merges_external_native_memory_revocation(state, tmp_path):
    from research_workbench.agent_storage.revocation_log import record_revocation

    cli("upgrade", state)
    add_private(state["data"])
    state["backup"] = tmp_path / "portable-backup"
    c.backup(state["data"], state["config"], state["revocations"], state["backup"])
    extra = tmp_path / "extra-authority"
    c.copy_tree(state["revocations"], extra)
    other = c.private_dir(tmp_path / "extra-data")
    record_revocation(
        other, kind="memory", owner_user_id=OWNER, target_id="memory", revocation_dir=extra
    )
    cli("rollback", state, "--preserve-revocations-from", extra)
    with sql(state["data"] / "private-agents" / OWNER / "agent_kb.sqlite3") as db:
        assert db.execute("SELECT body,state FROM agent_memories").fetchone() == ("", "retracted")


def test_runtime_ownership_nonroot_is_a_clean_noop(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("non-root ownership repair touched the filesystem")

    for name in ("chown", "fchown", "open"):
        monkeypatch.setattr(os, name, forbidden, raising=False)
    c.inherit_runtime_ownership([(Path("unused"), 1, 2, (3, 4))])


@pytest.fixture
def root_runtime():
    if sys.platform != "linux" or os.geteuid() != 0:
        pytest.skip("Linux root ownership drill required")


def ownership_target(root):
    info = root.stat(follow_symlinks=False)
    return root, info.st_uid, info.st_gid, (info.st_dev, info.st_ino)


def assert_runtime_owner(root, uid, gid, *, exclude=()):
    for item in (root, *root.rglob("*")):
        if any(item == other or other in item.parents for other in exclude):
            continue
        info = item.stat(follow_symlinks=False)
        assert (info.st_uid, info.st_gid) == (uid, gid), item
        assert stat.S_IMODE(info.st_mode) == (0o700 if item.is_dir() else 0o600), item


@pytest.mark.parametrize("nested", [False, True])
def test_runtime_ownership_distinct_and_nested_roots(tmp_path, root_runtime, nested):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    revocations = (data if nested else tmp_path) / "revocations"
    artifacts = (revocations if nested else tmp_path) / "artifacts"
    rules = []
    for index, root in enumerate((data, revocations, artifacts)):
        root.mkdir(mode=0o700, exist_ok=True)
        os.chown(root, 61001 + index, 62001 + index)
        rules.append(ownership_target(root))
        child = root / "new-directory"
        child.mkdir(mode=0o755)
        (child / "new-stream.jsonl").write_bytes(b"stream\n")
        (root / "new.lock").write_bytes(b"")
    # Apply descendants first: a later parent repair must preserve their rules.
    c.inherit_runtime_ownership(list(reversed(rules)))
    for index, (root, uid, gid, _) in enumerate(rules):
        assert_runtime_owner(root, uid, gid, exclude=[r[0] for r in rules[index + 1 :]])


@pytest.mark.parametrize(
    "attack",
    [
        "root_symlink",
        "ancestor_symlink",
        "root_identity",
        "leaf_symlink",
        "leaf_hardlink",
        "leaf_fifo",
        "stat_open_symlink",
    ],
)
def test_runtime_ownership_rejects_substitution_without_touching_sentinel(
    tmp_path, root_runtime, monkeypatch, attack
):
    parent = tmp_path / "parent"
    root = parent / "data"
    root.mkdir(parents=True, mode=0o700)
    sentinel = tmp_path / "outside" / "sentinel"
    sentinel.parent.mkdir(mode=0o700)
    sentinel.write_bytes(b"external sentinel")
    sentinel.chmod(0o640)
    before = (
        sentinel.read_bytes(),
        sentinel.stat().st_uid,
        sentinel.stat().st_gid,
        sentinel.stat().st_mode,
    )
    target = ownership_target(root)
    leaf = root / "payload"
    if attack == "root_symlink":
        root.rename(parent / "held")
        root.symlink_to(sentinel.parent, target_is_directory=True)
    elif attack == "ancestor_symlink":
        parent.rename(tmp_path / "held-parent")
        parent.symlink_to(sentinel.parent, target_is_directory=True)
    elif attack == "root_identity":
        root.rename(parent / "held")
        root.mkdir(mode=0o700)
    elif attack == "leaf_symlink":
        leaf.symlink_to(sentinel)
    elif attack == "leaf_hardlink":
        os.link(sentinel, leaf)
    elif attack == "leaf_fifo":
        os.mkfifo(leaf, mode=0o600)
    else:
        leaf.write_bytes(b"private")
        original = os.open

        def race(name, flags, *args, **kwargs):
            if name == "payload":
                leaf.unlink()
                leaf.symlink_to(sentinel)
            return original(name, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", race)
    with pytest.raises((c.Refused, OSError)):
        c.inherit_runtime_ownership([target])
    assert (
        sentinel.read_bytes(),
        sentinel.stat().st_uid,
        sentinel.stat().st_gid,
        sentinel.stat().st_mode,
    ) == before


def runtime_upgrade_args(state, *, dry_run=False):
    return SimpleNamespace(
        data_dir=state["data"],
        config=state["config"],
        revocation_dir=state["revocations"],
        artifact_root=None,
        backup_dir=state["backup"],
        receipt=None,
        dry_run=dry_run,
        skip_service_control=True,
        service_cmd=None,
        release_dir=None,
        python=None,
        source_commit="a" * 40,
    )


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("bound_layout", [False, True])
def test_root_native_upgrade_repairs_runtime_ownership_after_final_replay(
    state, tmp_path, root_runtime, monkeypatch, dry, bound_layout
):
    artifacts = c.private_dir(tmp_path / "artifacts")
    if bound_layout:
        enroll_native_fixture(state, artifacts)
    else:
        settings = c.read_json(state["config"])
        settings["WORKBENCH_ARTIFACT_ROOT"] = str(artifacts)
        c.write_json(state["config"], settings)
    # Force a retained legacy journal, in addition to native recovery files.
    c.atomic(state["revocations"] / "research-deletions.jsonl", b"")
    for index, root in enumerate((state["data"], state["revocations"], artifacts)):
        for item in (root, *root.rglob("*")):
            os.chown(item, 61001 + index, 62001 + index)
    config_parent = state["config"].parent
    config_parent.chmod(0o710)
    acl = {name: os.getxattr(config_parent, name) for name in os.listxattr(config_parent)}

    def config_snapshot():
        return [
            (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode)
            for info in (config_parent.stat(), state["config"].stat())
        ], state["config"].read_bytes()

    config_before = config_snapshot()
    original_roots = (state["data"], state["revocations"], artifacts)
    before = {
        str(p): (
            p.stat().st_uid,
            p.stat().st_gid,
            p.stat().st_mode,
            p.read_bytes() if p.is_file() else None,
        )
        for root in original_roots
        for p in (root, *root.rglob("*"))
    }
    original_command, original_repair = c.target_command, c.inherit_runtime_ownership
    repaired, order = [], []

    def final_replay(args, command):
        result = original_command(args, command)
        if command and str(command[0]).endswith("verify_candidate.py"):
            order.append("verify")
            selected_data = Path(command[command.index("--data-dir") + 1])
            layout = c.read_json(selected_data / "recovery-layout.json")
            # Model files first created by the verifier's final --replay.
            for root in dict.fromkeys(
                (
                    selected_data,
                    Path(layout["revocation_dir"]),
                    Path(layout["artifact_root"]),
                    selected_data / "revocations",
                    selected_data / "report-artifacts",
                )
            ):
                root.mkdir(mode=0o700, exist_ok=True)
                late = root / "late-replay"
                late.mkdir(mode=0o700)
                (late / "stream.jsonl").write_bytes(b"")
                (late / "cursor.lock").write_bytes(b"")
        return result

    def repair(roots):
        order.append("repair")
        repaired.extend(roots)
        original_repair(roots)

    def service(args, action):
        order.append(action)
        return {"service_control": "offline"}

    monkeypatch.setattr(c, "target_command", final_replay)
    monkeypatch.setattr(c, "inherit_runtime_ownership", repair)
    monkeypatch.setattr(c, "service", service)
    args = runtime_upgrade_args(state, dry_run=dry)
    if bound_layout:
        args.revocation_dir = None  # Resolve both external roots from the binding.
    receipt = upgrade.run(args)
    assert receipt["ok"], receipt
    assert order == ["stop", "verify", "repair", "start"]
    for root, uid, gid, _ in repaired:
        assert_runtime_owner(
            root,
            uid,
            gid,
            exclude=[
                other[0] for other in repaired if other[0] != root and root in other[0].parents
            ],
        )
    selected_data = Path(receipt["staging_directory"]) / "data" if dry else state["data"]
    assert list(selected_data.glob("retained-*.deletions.jsonl"))
    assert (selected_data / "recovery-layout.json").exists()
    assert not (selected_data / c.BLOCK).exists()
    assert config_before == config_snapshot()
    assert acl == {name: os.getxattr(config_parent, name) for name in os.listxattr(config_parent)}
    if dry:
        assert before == {
            str(p): (
                p.stat().st_uid,
                p.stat().st_gid,
                p.stat().st_mode,
                p.read_bytes() if p.is_file() else None,
            )
            for root in original_roots
            for p in (root, *root.rglob("*"))
        }


@pytest.mark.parametrize("failure_mode", ["fchown", "file_fsync"])
def test_upgrade_ownership_repair_failure_keeps_block_and_refuses_start(
    state, monkeypatch, failure_mode
):
    service_calls = []
    synced_files = []
    original = c.inherit_runtime_ownership
    original_fsync = os.fsync

    def failed_chown(*args):
        raise PermissionError("injected runtime ownership failure")

    def tracked_or_failed_fsync(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            synced_files.append(fd)
            if failure_mode == "file_fsync":
                raise OSError("injected regular file fsync failure")
        return original_fsync(fd)

    def repair(roots):
        with monkeypatch.context() as patch:
            patch.setattr(os, "geteuid", lambda: 0)
            if failure_mode == "fchown":
                patch.setattr(os, "fchown", failed_chown)
            else:
                patch.setattr(os, "fchown", lambda *args: None)
                patch.setattr(os, "fsync", tracked_or_failed_fsync)
            original(roots)

    monkeypatch.setattr(c, "inherit_runtime_ownership", repair)
    monkeypatch.setattr(c, "service", lambda args, action: service_calls.append(action) or {})
    receipt = upgrade.run(runtime_upgrade_args(state))
    assert not receipt["ok"]
    assert receipt["steps"][-1]["status"] == "failed"
    assert (state["data"] / c.BLOCK).exists()
    assert service_calls == ["stop"]
    if failure_mode == "file_fsync":
        assert synced_files
