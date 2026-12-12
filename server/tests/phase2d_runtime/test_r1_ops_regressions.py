"""R1 audit probes against disposable production-schema data and deployment patches."""

import asyncio
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server/src"))

from scripts.phase2d import log_sentinel as sentinel  # noqa: E402
from test_p0_4_upgrade_rollback import (  # noqa: E402
    BODY,
    NOW,
    OWNER,
    REPORT,
    SECRET,
    add_private,
    c,
    cli,
    frame,
    insert,
    ready_rollback,
    rollback,
    sql,
)
from test_p0_4_upgrade_rollback import (  # noqa: E402
    state as shared_state,
)

state = shared_state


@pytest.mark.parametrize("reason", ["expired", "deleted", "missing"])
@pytest.mark.parametrize("authority", ["database", "journal"])
def test_retention_and_deletion_remain_distinct(state, tmp_path, reason, authority):
    cli("upgrade", state)
    add_private(state["data"])
    private = state["data"] / "private-agents" / OWNER / "agent_kb.sqlite3"
    with sql(private) as conn, conn:
        insert(
            conn,
            "kb_nodes",
            dict(
                node_id="summary",
                source_id=REPORT,
                level=0,
                kind="summary",
                retention_class="user_summary",
                title="Retained summary",
                body="Retained user summary body",
                search_text="Retained summary",
                created_at=NOW,
                updated_at=NOW,
            ),
        )
        insert(
            conn,
            "kb_nodes",
            dict(
                node_id="excerpt",
                source_id=REPORT,
                level=0,
                kind="excerpt",
                retention_class="source_excerpt",
                body="RAW-REPORT-BODY",
                search_text="RAW-REPORT-BODY",
                created_at=NOW,
                updated_at=NOW,
            ),
        )
    with sql(state["data"] / "workbench.sqlite3") as conn, conn:
        conn.execute(
            "UPDATE wb_research_jobs SET report_json=?,html=?,pdf=?",
            ('{"raw":"RAW-REPORT-BODY"}', "RAW-REPORT-BODY", b"RAW-REPORT-BODY"),
        )
    state["backup"] = tmp_path / "retention-backup"
    c.backup(state["data"], state["config"], state["revocations"], state["backup"])
    fact = dict(
        kind="report",
        objectId=REPORT,
        ownerUserId=OWNER,
        studyId="study",
        reason=reason,
        at=NOW + 1,
    )
    with sql(state["data"] / "workbench.sqlite3") as conn, conn:
        if reason == "missing":
            conn.execute("DELETE FROM wb_research_reports")
        elif authority == "database":
            insert(
                conn,
                "wb_research_tombstones",
                dict(
                    kind="report",
                    object_id=REPORT,
                    owner_user_id=OWNER,
                    study_id="study",
                    deleted_at=NOW + 1,
                    reason=reason,
                ),
            )
            # The legacy catalog sets this even for expiry. It is NOT by itself
            # evidence of permanent deletion when the expiry tombstone exists.
            conn.execute(
                "UPDATE wb_research_reports SET content_state='deleting',delete_requested_at=?",
                (NOW + 1,),
            )
    if reason != "missing" and authority == "journal":
        c.atomic(state["revocations"] / "research-deletions.jsonl", frame(fact, private=False))
    cli("rollback", state)
    with sql(state["data"] / "workbench.sqlite3") as conn:
        report = conn.execute(
            "SELECT content_state,delete_requested_at,archive_state FROM wb_research_reports"
        ).fetchone()
        if reason == "deleted":
            if authority == "journal":
                assert report is None  # Native journal replay completes the purge.
                assert conn.execute(
                    "SELECT state FROM wb_artifact_operations WHERE kind='purge'"
                ).fetchone() == ("complete",)
            else:
                # This fixture injects a historical SQL-only tombstone, without
                # a native journal event. Portable replay retains its denial.
                assert report[0] == "deleting" and report[1] is not None
            assert conn.execute(
                "SELECT reason FROM wb_research_tombstones WHERE object_id=?", (REPORT,)
            ).fetchone() == ("deleted",)
        else:
            assert report[0] == "unavailable" and report[1] is None
        if reason == "expired":
            assert report[2] == "archived"
            assert conn.execute("SELECT reason FROM wb_research_tombstones").fetchone() == (
                "expired",
            )
        if reason == "missing":
            assert conn.execute("SELECT * FROM wb_research_tombstones").fetchall() == []
        job = conn.execute("SELECT report_json,html,pdf FROM wb_research_jobs").fetchone()
        assert job == (
            None if reason == "deleted" and authority == "journal" else (None, None, None)
        )
    with sql(private) as conn:
        note = conn.execute(
            "SELECT note_markdown,highlight_text,deleted_at FROM highlight_notes"
        ).fetchone()
        summary = conn.execute("SELECT body FROM kb_nodes WHERE node_id='summary'").fetchone()
        if reason == "deleted":
            assert note[0:2] == ("", "") and note[2] is not None
            assert summary is None
        else:
            assert note[0] == BODY and note[2] is None
            assert summary == ("Retained user summary body",)
            assert conn.execute("SELECT body,state FROM agent_memories").fetchone() == (
                BODY,
                "committed",
            )
            assert (
                conn.execute(
                    "SELECT * FROM kb_tombstones WHERE source_type='report' AND permanently_blocked=1"
                ).fetchall()
                == []
            )
        if reason == "expired":
            assert note[1] == ""
            assert conn.execute(
                "SELECT state FROM kb_sources WHERE source_id=?", (REPORT,)
            ).fetchone() == ("summary_only",)
            assert (
                conn.execute(
                    "SELECT * FROM kb_nodes WHERE retention_class='source_excerpt'"
                ).fetchall()
                == []
            )
            assert (
                conn.execute("SELECT * FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'RAW'").fetchall()
                == []
            )


def crash_after_replacement(state):
    script = """
import os
from pathlib import Path
from scripts.phase2d import rollback
restore = rollback.restore_files
def crash(source, target, **kwargs):
    restore(source, target, **kwargs)
    if target == Path(os.environ['R1_DATA']):
        os._exit(71)
rollback.restore_files = crash
raise SystemExit(rollback.main())
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            "--data-dir",
            str(state["data"]),
            "--config",
            str(state["config"]),
            "--revocation-dir",
            str(state["revocations"]),
            "--backup-dir",
            str(state["backup"]),
            "--skip-service-control",
        ],
        cwd=ROOT,
        capture_output=True,
        env=dict(
            os.environ,
            PYTHONPATH=str(ROOT) + os.pathsep + str(ROOT / "server/src"),
            PYTHONDONTWRITEBYTECODE="1",
            R1_DATA=str(state["data"]),
        ),
        timeout=90,
    )
    assert result.returncode == 71, result.stdout
    assert not result.stderr
    assert (state["data"] / c.BLOCK).exists()
    assert (state["data"] / rollback.RESTORE_PENDING).exists()
    state_file = state["data"] / rollback.STATE
    journal = c.read_json(state_file)
    assert journal["phase"] == "replacing"
    assert state_file.stat().st_mode & 0o777 == 0o600
    with sql(state["data"] / "workbench.sqlite3") as conn:
        assert conn.execute(
            "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (OWNER,)
        ).fetchone() == (1,)
    return journal


@pytest.mark.parametrize("damage", [None, "delete", "corrupt", "manifest", "target", "symlink"])
def test_interrupted_rollback_retains_original_authority(state, tmp_path, damage):
    ready_rollback(state, tmp_path)
    with sql(state["data"] / "workbench.sqlite3") as conn, conn:
        conn.execute(
            "UPDATE wb_auth_local_credentials SET password_hash='ROTATED-SYNTHETIC',password_rotated_at=?",
            (NOW + 1,),
        )
        conn.execute("UPDATE wb_auth_sessions SET revoked_at=?", (NOW + 2,))
    original = crash_after_replacement(state)
    preserved = Path(original["preservation_dir"])
    assert preserved.stat().st_mode & 0o777 == 0o700
    snapshot_db = preserved / "data/workbench.sqlite3"
    before = sorted(tmp_path.glob("phase2d-preserved-*"))
    if damage == "delete":
        snapshot_db.unlink()
    elif damage == "corrupt":
        with snapshot_db.open("ab") as stream:
            stream.write(b"CORRUPTED")
    elif damage == "manifest":
        c.write_json(preserved / "manifest.json", {})
    elif damage == "target":
        replacement = tmp_path / "different-backup"
        c.copy_tree(state["backup"], replacement)
        state["backup"] = replacement
    elif damage == "symlink":
        snapshot_db.rename(preserved / "original.sqlite3")
        snapshot_db.symlink_to(preserved / "original.sqlite3")
    result = cli("rollback", state, success=damage is None)
    assert sorted(tmp_path.glob("phase2d-preserved-*")) == before
    if damage:
        assert (state["data"] / c.BLOCK).exists()
        assert (state["data"] / rollback.RESTORE_PENDING).exists()
        assert c.read_json(state["data"] / rollback.STATE) == original
        with sql(state["data"] / "workbench.sqlite3") as conn:
            assert conn.execute(
                "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (OWNER,)
            ).fetchone() == (1,)
    else:
        assert result["preservation_directory"] == str(preserved)
        assert not (state["data"] / rollback.STATE).exists()
        assert not (state["data"] / c.BLOCK).exists()
        assert not (state["data"] / rollback.RESTORE_PENDING).exists()
        rollback.validate_preservation(original)
        with sql(state["data"] / "workbench.sqlite3") as conn:
            assert conn.execute(
                "SELECT authz_version,status,role FROM wb_auth_members WHERE user_id=?", (OWNER,)
            ).fetchone() == (8, "disabled", "viewer")
            assert conn.execute("SELECT revoked_at FROM wb_notes_tokens").fetchone() == (NOW + 1,)
            assert conn.execute("SELECT revoked_at FROM wb_auth_sessions").fetchone()[0] is not None
            assert conn.execute(
                "SELECT password_hash,password_rotated_at FROM wb_auth_local_credentials"
            ).fetchone() == ("ROTATED-SYNTHETIC", NOW + 1)
            assert conn.execute(
                "SELECT actual_cost_nusd FROM wb_agent_usage_ledger"
            ).fetchone() == (80,)
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_post_backup_member_credentials_and_accounting_survive(state, tmp_path):
    ready_rollback(state, tmp_path)
    newcomer = "22222222-2222-4222-8222-222222222222"
    with c.db(state["data"] / "workbench.sqlite3", readonly=False) as conn, conn:
        parent = dict(
            conn.execute("SELECT * FROM wb_auth_members WHERE user_id=?", (OWNER,)).fetchone()
        )
        parent.update(
            user_id=newcomer,
            username="new-account",
            display_name="New Account",
            github_login="",
            created_at=NOW + 2,
            authz_version=9,
        )
        insert(conn, "wb_auth_members", parent)
        credential = dict(conn.execute("SELECT * FROM wb_auth_local_credentials").fetchone())
        credential.update(
            user_id=newcomer,
            username="new-account",
            username_norm="new-account",
            password_hash="NEW-CREDENTIAL",
            disabled_at=NOW + 3,
        )
        insert(conn, "wb_auth_local_credentials", credential)
        usage = dict(conn.execute("SELECT * FROM wb_agent_usage_ledger").fetchone())
        usage.update(turn_id="new-turn", owner_user_id=newcomer, authz_version=9)
        insert(conn, "wb_agent_usage_ledger", usage)
    result = cli("rollback", state)
    assert result["steps"][2]["details"]["replay_compatibility"] == "verified"
    with c.db(state["data"] / "workbench.sqlite3") as conn:
        assert (
            dict(
                conn.execute(
                    "SELECT * FROM wb_auth_members WHERE user_id=?", (newcomer,)
                ).fetchone()
            )
            == parent
        )
        assert (
            dict(
                conn.execute(
                    "SELECT * FROM wb_auth_local_credentials WHERE user_id=?", (newcomer,)
                ).fetchone()
            )
            == credential
        )
        assert (
            dict(
                conn.execute(
                    "SELECT * FROM wb_agent_usage_ledger WHERE turn_id='new-turn'"
                ).fetchone()
            )
            == usage
        )
        c.integrity(conn)


def test_incompatible_parent_identity_refused_before_replacement(state, tmp_path):
    ready_rollback(state, tmp_path)
    # Establish the native replay/checkpoint baseline before isolating the
    # incompatible-parent refusal; replay itself legitimately changes SQLite.
    rollback.native_replay(state["data"], state["revocations"], state["backup"])
    with sql(state["data"] / "workbench.sqlite3") as conn, conn:
        # Conflicting identity on the old backup would make INSERT OR IGNORE
        # omit a required parent. This must fail before any replacement.
        conn.execute("UPDATE wb_auth_members SET github_id=99 WHERE github_id=1")
        parent = dict(
            zip(
                [r[1] for r in conn.execute("PRAGMA table_info(wb_auth_members)")],
                conn.execute("SELECT * FROM wb_auth_members WHERE github_id=99").fetchone(),
            )
        )
        parent.update(user_id="new-github", github_id=1)
        insert(conn, "wb_auth_members", parent)
    before = c.digest(state["data"] / "workbench.sqlite3")
    result = cli("rollback", state, success=False)
    assert result["steps"][3]["status"] == "skipped"
    assert c.digest(state["data"] / "workbench.sqlite3") == before
    assert (state["data"] / rollback.RESTORE_PENDING).exists()


@pytest.fixture
def patched_production(tmp_path):
    reference = Path("/root/codex-workspaces/p2d-runtime-prod-ref.txt")
    try:
        reference_text = reference.read_text()
    except (FileNotFoundError, PermissionError):
        pytest.skip("sanitized production reference not installed or not readable")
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
    for patch in sorted((ROOT / "deploy/phase2d").glob("*.patch")):
        command = ["patch", "--batch", "--fuzz=0", "-p1", "-i", str(patch)]
        for flags in (["--dry-run"], []):
            result = subprocess.run(command + flags, cwd=tmp_path, capture_output=True, text=True)
            assert result.returncode == 0, result.stdout
            assert "fuzz" not in result.stdout and "offset" not in result.stdout
    return tmp_path


def load_module(root, name):
    spec = importlib.util.spec_from_file_location("r1_" + name, root / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_firewall_uid_allowances_precede_rejection(patched_production, monkeypatch):
    import pwd

    monkeypatch.setattr(
        pwd,
        "getpwnam",
        lambda name: SimpleNamespace(pw_uid={"workbenchapi": 992, "workbenchtunnel": 990}[name]),
    )
    module = load_module(patched_production, "run_workbench_network")
    rules = module.firewall_rules([]).split("chain output {", 1)[1].splitlines()
    rejects = {}
    for index, rule in enumerate(rules):
        uid = re.search(r"meta skuid (\d+)", rule)
        if not uid:
            continue
        uid = int(uid[1])
        if re.search(r"\b(reject|drop)\b", rule):
            rejects.setdefault(uid, index)
        if "accept" in rule:
            assert uid not in rejects, (uid, rule)
    assert set(rejects) == {990, 992}
    api = [r for r in rules if "skuid 992" in r]
    assert any("18081" in r and "accept" in r for r in api)
    assert not any("53" in r and "accept" in r for r in api)
    assert any("skuid != 992" in r and "dport 53 accept" in r for r in rules)


@pytest.mark.parametrize(
    "addresses",
    [
        ["93.184.216.34"],
        ["2606:4700::1111"],
        ["127.0.0.1"],
        ["10.1.2.3"],
        ["169.254.169.254"],
        ["93.184.216.34", "192.168.1.1"],
        ["::1"],
        [],
    ],
)
def test_gateway_validates_and_pins_dns(patched_production, addresses):
    gateway = load_module(patched_production, "workbench_egress_gateway")

    async def probe():
        loop = asyncio.get_running_loop()
        calls = []

        async def resolve(host, port, **kwargs):
            calls.append((host, port))
            return [
                (
                    socket.AF_INET6 if ":" in address else socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    (address, port),
                )
                for address in addresses
            ]

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(loop, "getaddrinfo", resolve)
            if addresses in (["93.184.216.34"], ["2606:4700::1111"]):
                expected = (
                    "93.184.216.34:443" if ":" not in addresses[0] else "[2606:4700::1111]:443"
                )
                assert await gateway.pinned_authority("opencode.ai", 443) == expected
            else:
                with pytest.raises(ValueError):
                    await gateway.pinned_authority("opencode.ai", 443)
        assert calls == [("opencode.ai", 443)]

    asyncio.run(probe())


def test_escaped_jsonl_keys_values_canaries_and_line_numbers(tmp_path):
    values = [("prompt", 'private\nprompt\t"quoted"'), ("note", "private\tjournal note")]
    lines = [
        r'{"status":"ok"}',
        "",
        r'{"nested":[{"\u0041uthorization":"Bearer\ttok\ten_secret"}]}',
        r'{"msg":"\u0073k-SYNTHETIC-123456789"}',
        json.dumps({"nested": [{"value": values[0][1]}]}).replace("private", r"\u0070rivate"),
        json.dumps({values[1][1]: ["safe"]}).replace("private", r"\u0070rivate"),
    ]
    log = tmp_path / "escaped.jsonl"
    c.atomic(log, ("\n".join(lines) + "\n").encode())
    result = sentinel.scan([log], values)
    assert not result["ok"]
    findings = result["findings"]
    assert {(f["line"], f["rule"]) for f in findings} == {
        (3, "bearer_header"),
        (4, "provider_key"),
        (5, "canary"),
        (6, "canary"),
    }
    assert len({tuple(f.values()) for f in findings}) == len(findings)
    output = json.dumps(result)
    assert all(
        secret not in output for secret in [SECRET, "tok\ten_secret", *[v for _, v in values]]
    )


def test_whole_json_duplicate_nested_keys_retain_source_lines():
    payload = '[\n {"nested":{"Authorization":"Bearer\\tone"}},\n {"nested":{"Authorization":"Bearer\\ttwo"}}\n]'
    assert {f["line"] for f in sentinel.scan_text(payload) if f["rule"] == "bearer_header"} == {
        2,
        3,
    }


@pytest.mark.parametrize(
    "target,address,expected",
    [
        ("opencode.ai:443", "93.184.216.34", 200),
        ("opencode.ai:443", "10.0.0.1", 502),
        ("93.184.216.34:443", "93.184.216.34", 403),
        ("unapproved.invalid:443", "93.184.216.34", 403),
    ],
)
def test_gateway_hostname_connect_reaches_only_pinned_upstream(
    patched_production, capsys, target, address, expected
):
    gateway = load_module(patched_production, "workbench_egress_gateway")

    class Writer:
        def __init__(self):
            self.content = bytearray()

        def write(self, data):
            self.content.extend(data)

        async def drain(self):
            pass

        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def probe():
        reader = asyncio.StreamReader()
        reader.feed_data(
            f"CONNECT {target} HTTP/1.1\r\nAuthorization: Bearer SYNTHETIC-HEADER\r\n\r\n".encode()
        )
        reader.feed_eof()
        writer, upstream = Writer(), Writer()
        opened = []
        resolved = []

        async def resolve(host, port, **kwargs):
            resolved.append((host, port))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        async def connect(*args, **kwargs):
            opened.append(args)
            response = asyncio.StreamReader()
            response.feed_data(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            response.feed_eof()
            return response, upstream

        async def relay(*args):
            pass

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
            patch.setattr(gateway.asyncio, "open_connection", connect)
            patch.setattr(gateway, "relay", relay)
            service = gateway.Gateway(
                "/unused.sock", allow=gateway.phase2d_allow(gateway.DEFAULT_ALLOW, True)
            )
            await service.handle(reader, writer)
        assert writer.content.startswith(f"HTTP/1.1 {expected} ".encode())
        if expected == 200:
            assert opened == [("127.0.0.1", 18080)]
            assert (
                upstream.content
                == b"CONNECT 93.184.216.34:443 HTTP/1.1\r\nHost: 93.184.216.34:443\r\n\r\n"
            )
        else:
            assert not opened
        if expected == 403:
            assert not resolved

    asyncio.run(probe())
    assert "SYNTHETIC-HEADER" not in capsys.readouterr().out


def test_jsonl_escaped_bearer_canary_cli_never_echoes(tmp_path):
    secret = 'tok\ten_"secret"'
    canaries = tmp_path / "canaries.json"
    c.write_json(canaries, {"synthetic-token": secret})
    log = tmp_path / "events.jsonl"
    c.atomic(
        log,
        (
            '{"status":"ok"}\n'
            + json.dumps({"msg": "Bearer " + secret}).replace("tok", r"\u0074ok")
            + "\n"
        ).encode(),
    )
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/phase2d/log_sentinel.py"),
            "--logs",
            str(log),
            "--canary-file",
            str(canaries),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    findings = json.loads(result.stdout)["findings"]
    assert len(findings) == 1 and findings[0]["line"] == 2
    assert findings[0]["rule"] == "canary"
    assert secret not in result.stdout + result.stderr
    assert json.dumps(secret) not in result.stdout + result.stderr


@pytest.mark.parametrize("refenced", [False, True])
@pytest.mark.parametrize("after_receipt", [False, True])
def test_verified_retry_preserves_post_restart_commits(
    state, tmp_path, monkeypatch, capsys, refenced, after_receipt
):
    ready_rollback(state, tmp_path)
    independent_job = "66666666-6666-4666-8666-666666666666"
    with sql(state["data"] / "workbench.sqlite3") as conn, conn:
        # The original report is permanently revoked by ready_rollback. A
        # separate live job models commits after the verified restart boundary.
        job = dict(
            zip(
                [row[1] for row in conn.execute("PRAGMA table_info(wb_research_jobs)")],
                conn.execute("SELECT * FROM wb_research_jobs").fetchone(),
            )
        )
        job.update(
            id=independent_job, report_id=None, number=2, fingerprint="independent", status="queued"
        )
        insert(conn, "wb_research_jobs", job)
    receipt_path = tmp_path / "resumed-receipt.json"
    argv = [
        "--data-dir",
        str(state["data"]),
        "--config",
        str(state["config"]),
        "--backup-dir",
        str(state["backup"]),
        "--revocation-dir",
        str(state["revocations"]),
        "--receipt",
        str(receipt_path),
    ]
    calls = []

    class Interrupted(BaseException):
        pass

    def service(args, action):
        calls.append(action)
        if action == "start":
            assert c.read_json(state["data"] / rollback.STATE)["phase"] == "verified"
            assert not (state["data"] / c.BLOCK).exists()
            assert not (state["data"] / rollback.RESTORE_PENDING).exists()
            with sql(state["data"] / "workbench.sqlite3") as conn, conn:
                assert conn.execute(
                    "SELECT status FROM wb_research_jobs WHERE id=?", (independent_job,)
                ).fetchone() == ("queued",)
                conn.execute(
                    "UPDATE wb_research_jobs SET status='complete' WHERE id=?", (independent_job,)
                )
            if not after_receipt:
                raise Interrupted()
        return {"service": action}

    unlink = Path.unlink

    def interrupt_state_removal(path, *args, **kwargs):
        if path == state["data"] / rollback.STATE:
            raise Interrupted()
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(c, "service", service)
    with monkeypatch.context() as patch:
        if after_receipt:
            patch.setattr(Path, "unlink", interrupt_state_removal)
        with pytest.raises(Interrupted):
            rollback.main(argv)
    assert calls == ["stop", "start"]
    assert receipt_path.exists() is after_receipt
    published = receipt_path.read_bytes() if after_receipt else None
    database = state["data"] / "workbench.sqlite3"
    before = (database.stat().st_ino, c.digest(database))
    config_before = state["config"].read_bytes()
    if refenced:
        rollback.fence(state["data"], "receipt_failed")

    def forbidden(*args, **kwargs):
        pytest.fail("a verified retry must never restore, checkpoint, or replay live databases")

    for name in ("restore_files", "replay", "native_replay", "prevalidate_replay", "checkpoint"):
        monkeypatch.setattr(rollback, name, forbidden)
    monkeypatch.setattr(c, "service", lambda args, action: calls.append(action) or {})
    assert rollback.main(argv) == 0
    assert calls == ["stop", "start", "start"]
    assert before == (database.stat().st_ino, c.digest(database))
    assert state["config"].read_bytes() == config_before
    with sql(database) as conn:
        assert conn.execute(
            "SELECT status FROM wb_research_jobs WHERE id=?", (independent_job,)
        ).fetchone() == ("complete",)
    assert not (state["data"] / rollback.STATE).exists()
    assert not (state["data"] / c.BLOCK).exists()
    assert not (state["data"] / rollback.RESTORE_PENDING).exists()
    assert c.read_json(receipt_path)["ok"]
    if after_receipt:
        assert receipt_path.read_bytes() == published
    receipt = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert receipt["ok"] and len(receipt["steps"]) == 9
    assert all(step["status"] == "skipped_already_completed" for step in receipt["steps"][:7])
    assert all(step["status"] == "ok" for step in receipt["steps"][7:])


@pytest.mark.parametrize("value", [{"ext": {"k1": "0123456789abcdef"}}, ["0123456789abcdef"]])
def test_escaped_container_secret_jsonl_is_reported_without_echo(value):
    document = '{"WORKBENCH_\\u004eOTES_SECRETS_JSON": ' + json.dumps(value) + "}"
    findings = sentinel.scan_text('{"status":"ok"}\n' + document)
    assert {(f["line"], f["rule"]) for f in findings} == {(2, "notes_secrets")}
    assert "0123456789abcdef" not in json.dumps(findings)


@pytest.mark.parametrize(
    "value", [{}, [], "<REDACTED>", ["[REDACTED]"], {"k": "<SET_IN_PRIVATE_SITE_JSON>"}]
)
def test_escaped_container_placeholders_are_clean(value):
    document = '{"WORKBENCH_\\u004eOTES_SECRETS_JSON": ' + json.dumps(value) + "}"
    assert sentinel.scan_text('{"status":"ok"}\n' + document) == []
