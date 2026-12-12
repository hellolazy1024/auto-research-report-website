"""Offline accounting recovery against the unchanged production v4 SQLite schema."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
import test_agent_runtime_and_sse as harness

from research_workbench.agent_runtime import AgentLedgerManager, AgentRuntimeError
from research_workbench.agent_runtime import reconcile_cli as cli
from research_workbench.agent_storage import ControlPlaneStore
from research_workbench.agent_storage import control_schema as schema
from research_workbench.agent_storage.control_schema import (
    AGENT_CALL_WRITE_OFF_PREFIX,
    UNVERIFIABLE_WRITE_OFF_ERROR,
    verify_control_plane_v4,
)
from research_workbench.research.schema import CATALOG_SCHEMA, DELIVERY_SCHEMA, SCHEMA
from research_workbench.site_budget import SiteBudget, SiteBudgetError

no_network = harness.no_network
PARAMETERS = dict(approval_ref="owner-event-81", reason="Provider has no per-request usage lookup")


@pytest.fixture
def env(tmp_path, monkeypatch):
    def full_baseline(path):
        # Rollback replays the whole workbench, including current report columns.
        with closing(sqlite3.connect(path)) as db:
            db.executescript(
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
            db.execute("INSERT INTO wb_auth_schema VALUES(3)")
            db.execute("INSERT INTO wb_research_meta VALUES(3)")
            db.commit()

    monkeypatch.setattr(harness, "baseline", full_baseline)
    yield from harness.env.__wrapped__(tmp_path)


@pytest.fixture
def stale(env):
    env.control.site_budget = SiteBudget(env.control, clock=env.clock)
    turn = harness.reserve(env, reserved_tokens=201798, reserved_cost_nusd=258064000)
    for index, (tokens, cost) in enumerate(((4000, 100000), (4000, 100000), (3827, 203830)), 1):
        call = env.ledger.prepare_call(
            turn["turn_id"], index, site_tokens=5000, site_cost_nusd=1000000
        )
        env.ledger.mark_call_sent_unknown(call["call_id"])
        env.ledger.complete_call(
            call["call_id"], input_tokens=tokens - 10, output_tokens=10, cost_nusd=cost
        )
    call = env.ledger.prepare_call(turn["turn_id"], 4, site_tokens=10822, site_cost_nusd=250000000)
    env.ledger.mark_call_sent_unknown(call["call_id"])
    with env.kb.transaction(harness.OWNER) as db:
        db.execute("UPDATE agent_turns SET state='cancelled' WHERE turn_id=?", (turn["turn_id"],))
    env.clock.now += 901
    env.call_id, env.turn_id = call["call_id"], turn["turn_id"]
    return env


def write_off(stale, **overrides):
    return stale.ledger.write_off_unverifiable_cancelled_call(
        stale.call_id, **(PARAMETERS | overrides)
    )


def snapshot(stale):
    with stale.control.connection() as db:
        control = list(db.iterdump())
    with stale.kb.connection(harness.OWNER) as db:
        private = list(db.iterdump())
    return control, private


def audit(stale):
    with stale.control.connection() as db:
        return json.loads(
            db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key=?",
                (AGENT_CALL_WRITE_OFF_PREFIX + stale.call_id,),
            ).fetchone()[0]
        )


def assert_closed(stale, result):
    assert result["call_state"] == "written_off" and result["usage_verified"] is False
    assert result["turn_state"] == "settled" and result["agentRunning"] == 0
    assert (result["actual_tokens"], result["actual_cost_nusd"]) == (11827, 403830)
    assert result["error_code"] == UNVERIFIABLE_WRITE_OFF_ERROR
    assert result["site_before"] == dict(held=dict(tokens=10822, cost_nusd=250000000), breach=False)
    assert result["site_after"] == dict(held=dict(tokens=0, cost_nusd=0), breach=False)
    assert stale.control.site_budget.summary()["used"] == dict(tokens=11827, cost_nusd=403830)
    receipt = audit(stale)
    assert receipt["kind"] == "unverifiable_write_off" and receipt["usage_verified"] is False
    assert receipt["parameters"] == PARAMETERS | dict(min_age_seconds=900)
    assert receipt["original_call"]["state"] == "sent_unknown"
    assert receipt["site_reservation"]["cost_nusd"] == 250000000
    assert receipt["turn_reservation"]["reserved_cost_nusd"] == 258064000
    # The constrained raw call remains honestly unknown, with no invented split.
    assert stale.ledger.get_call(stale.call_id) == receipt["original_call"]
    with stale.control.connection() as db:
        row = stale.control.site_budget._read(db, "call:" + stale.call_id)
        assert row["state"] == "settled" and row["usage_verified"] is False
        assert row["settlement_kind"] == "unverifiable_write_off"
        assert row["tokens"] == 10822 and row["actual"] == dict(tokens=0, cost_nusd=0)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    verify_control_plane_v4(stale.control.database_path)


def test_full_incident_inspect_apply_replay_and_real_usage_retained(stale, capsys):
    before = snapshot(stale)
    assert cli.main(["--database", str(stale.control.database_path)]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert len(inspected["candidates"]) == 1 and inspected["agentRunning"] == 1
    assert inspected["candidates"][0]["call_state"] == "sent_unknown"
    assert snapshot(stale) == before
    args = [
        "--database",
        str(stale.control.database_path),
        "--apply",
        "--confirm-upgraded-writers",
        "--data-dir",
        str(stale.kb.data_dir),
        "--call-id",
        stale.call_id,
        "--approval-ref",
        PARAMETERS["approval_ref"],
        "--reason",
        PARAMETERS["reason"],
    ]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert_closed(stale, result)
    closed = snapshot(stale)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert snapshot(stale) == closed
    assert cli.inspect_candidates(stale.control.database_path)["candidates"] == []
    # Other existing settlement callers retain the administrative error marker.
    assert (
        stale.ledger.settle_turn_if_reconciled(stale.turn_id, error_code="cancelled")["error_code"]
        == UNVERIFIABLE_WRITE_OFF_ERROR
    )


@pytest.mark.parametrize("state", ["running", "prepared"])
def test_active_private_turn_hard_refusal_without_writes(stale, state):
    with stale.kb.transaction(harness.OWNER) as db:
        db.execute("UPDATE agent_turns SET state=? WHERE turn_id=?", (state, stale.turn_id))
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


@pytest.mark.parametrize("column", ["input_tokens", "output_tokens", "cached_tokens", "cost_nusd"])
def test_each_nonzero_unknown_usage_field_refused(stale, column):
    with stale.control.transaction() as db:
        db.execute(f"UPDATE wb_agent_calls SET {column}=1 WHERE call_id=?", (stale.call_id,))
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


@pytest.mark.parametrize("problem", ["research", "missing", "fake"])
def test_invalid_wallet_binding_or_reservation_refused(stale, problem):
    if problem == "fake":
        stale.control.site_budget = object()
    else:
        with stale.control.transaction() as db:
            wallet = stale.control.site_budget
            if problem == "missing":
                db.execute(
                    "DELETE FROM wb_runtime_meta WHERE key=?",
                    ("site_budget:v1:call:" + stale.call_id,),
                )
            else:
                row = wallet._read(db, "call:" + stale.call_id)
                row["track"] = "research"
                wallet._write(db, "call:" + stale.call_id, row)
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_exact_minimum_age_boundary_allowed(stale):
    with stale.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_calls SET created_at=?,updated_at=? WHERE call_id=?",
            (stale.clock() - 300, stale.clock() - 300, stale.call_id),
        )
    result = write_off(stale, min_age_seconds=300)
    assert result["turn_state"] == "settled"
    assert result["site_after"]["held"] == dict(tokens=0, cost_nusd=0)
    assert audit(stale)["parameters"]["min_age_seconds"] == 300


def private_path(stale):
    return stale.kb.data_dir / "private-agents" / harness.OWNER / "agent_kb.sqlite3"


def raw_dump(path):
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


def test_private_owner_metadata_mismatch_refused_without_writes(stale):
    with stale.kb.transaction(harness.OWNER) as db:
        db.execute("UPDATE agent_kb_meta SET owner_user_id=?", (harness.OTHER,))
    before = raw_dump(stale.control.database_path), raw_dump(private_path(stale))
    with pytest.raises(ValueError):
        write_off(stale)
    assert (raw_dump(stale.control.database_path), raw_dump(private_path(stale))) == before


def test_missing_private_file_refused_without_creation(stale):
    stale.kb.pool.close_all()
    private_path(stale).unlink()
    before = raw_dump(stale.control.database_path)
    with pytest.raises((ValueError, OSError)):
        write_off(stale)
    assert raw_dump(stale.control.database_path) == before
    assert not private_path(stale).exists()


def test_private_readonly_gate_never_uses_pool_or_mutating_connection(stale, monkeypatch):
    before = raw_dump(private_path(stale))

    def forbidden(*args, **kwargs):
        pytest.fail("write-off opened a mutating private connection")

    monkeypatch.setattr(stale.kb, "connection", forbidden)
    monkeypatch.setattr(stale.kb.pool, "acquire", forbidden)
    write_off(stale)
    assert raw_dump(private_path(stale)) == before


def test_written_off_call_rejects_direct_reconcile_and_raw_record(stale):
    write_off(stale)
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        stale.ledger.reconcile_call_usage(
            stale.call_id, input_tokens=0, output_tokens=0, cost_nusd=0
        )
    call = stale.ledger.get_call(stale.call_id)
    with pytest.raises(ValueError):
        stale.control.record_agent_call(
            **{key: value for key, value in call.items() if key not in {"created_at", "updated_at"}}
        )
    assert snapshot(stale) == before


@pytest.mark.parametrize("target", ["audit", "wallet"])
def test_tampered_receipt_or_wallet_refuses_idempotent_replay(stale, target):
    write_off(stale)
    with stale.control.transaction() as db:
        if target == "audit":
            receipt = audit(stale)
            receipt["usage_verified"] = True
            db.execute(
                "UPDATE wb_runtime_meta SET value=? WHERE key=?",
                (json.dumps(receipt), AGENT_CALL_WRITE_OFF_PREFIX + stale.call_id),
            )
        else:
            wallet = stale.control.site_budget
            receipt = wallet._read(db, "call:" + stale.call_id)
            receipt["actual"]["tokens"] = 1
            wallet._write(db, "call:" + stale.call_id, receipt)
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_new_turn_and_site_reservation_admitted_after_writeoff(stale):
    write_off(stale)
    turn = harness.reserve(stale, reserved_tokens=20, reserved_cost_nusd=200)
    call = stale.ledger.prepare_call(turn["turn_id"], 1, site_tokens=20, site_cost_nusd=200)
    assert turn["state"] == "reserved"
    with stale.control.connection() as db:
        wallet = stale.control.site_budget
        assert wallet._read(db, "held") == dict(tokens=20, cost_nusd=200)
        assert wallet._read(db, "call:" + call["call_id"])["state"] == "reserved"
    assert stale.ledger.turn(stale.turn_id)["state"] == "settled"


@pytest.mark.parametrize(
    "args",
    [
        ["--call-idd", "ARGV_SECRET_81"],
        ["--min-age-seconds", "ARGV_SECRET_81"],
        ["--call-id", "ARGV_SECRET_81"],
        ["--apply", "--call-id", "ARGV_SECRET_81"],
        ["--apply", "ARGV_SECRET_81"],
    ],
)
def test_cli_parse_errors_redact_both_streams(args, capsys):
    # Also covers the missing required --database argument.
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == dict(ok=False, error_code="invalid_arguments")
    assert captured.err == ""
    assert "ARGV_SECRET_81" not in captured.out
    assert "ARGV_SECRET_81" not in captured.err


@pytest.mark.parametrize(
    "args",
    [
        ["--call-idd", "ARGV_SECRET_81"],
        ["--min-age-seconds", "ARGV_SECRET_81"],
        ["--apply", "--call-id", "ARGV_SECRET_81"],
    ],
)
def test_cli_parse_errors_with_database_are_redacted(stale, args, capsys):
    before = snapshot(stale)
    with pytest.raises(SystemExit) as error:
        cli.main(["--database", str(stale.control.database_path), *args])
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == dict(ok=False, error_code="invalid_arguments")
    assert captured.err == ""
    assert "ARGV_SECRET_81" not in captured.out + captured.err
    assert snapshot(stale) == before


def test_cli_requires_writer_isolation_confirmation(stale, capsys):
    before = snapshot(stale)
    with pytest.raises(SystemExit) as error:
        cli.main(
            [
                "--database",
                str(stale.control.database_path),
                "--apply",
                "--data-dir",
                str(stale.kb.data_dir),
                "--call-id",
                stale.call_id,
                "--approval-ref",
                PARAMETERS["approval_ref"],
                "--reason",
                PARAMETERS["reason"],
            ]
        )
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error_code"] == "invalid_arguments"
    assert captured.err == ""
    assert snapshot(stale) == before


def test_cli_help_is_safe(capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["--help"])
    assert error.value.code == 0
    captured = capsys.readouterr()
    assert "--confirm-upgraded-writers" in captured.out and captured.err == ""


def test_cli_apply_runtime_failure_redacts_both_streams(stale, capsys, monkeypatch):
    sentinel = "APPLY_SECRET_81"
    before = snapshot(stale)

    def fail(*args, **kwargs):
        raise ValueError(sentinel)

    monkeypatch.setattr(cli, "_ReconciliationStore", fail)
    assert (
        cli.main(
            [
                "--database",
                str(stale.control.database_path),
                "--apply",
                "--confirm-upgraded-writers",
                "--data-dir",
                str(stale.kb.data_dir),
                "--call-id",
                sentinel,
                "--approval-ref",
                sentinel,
                "--reason",
                sentinel,
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert json.loads(captured.out) == dict(error="reconciliation_refused")
    assert captured.err == ""
    assert sentinel not in captured.out + captured.err
    assert snapshot(stale) == before


@pytest.fixture
def rollback_tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from scripts.phase2d import rollback

    return rollback


def copy_accounting_snapshot(stale, destination):
    sources = [
        stale.control.database_path,
        *stale.kb.data_dir.glob("private-agents/*/agent_kb.sqlite3"),
    ]
    for source in sources:
        target = destination / source.relative_to(stale.kb.data_dir)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
        target.chmod(0o600)


def test_rollback_replays_complete_writeoff_accounting_without_settings_drift(
    stale, tmp_path, rollback_tools
):
    rollback = rollback_tools
    before, preserved = tmp_path / "backup-a", tmp_path / "snapshot-b"
    with stale.control.transaction() as db:
        db.execute("INSERT INTO wb_runtime_meta VALUES('test:setting','backup')")
    copy_accounting_snapshot(stale, before)
    result = write_off(stale)
    with stale.control.transaction() as db:
        db.execute("UPDATE wb_runtime_meta SET value='latest' WHERE key='test:setting'")
    copy_accounting_snapshot(stale, preserved)
    rollback.c.write_json(before / rollback.c.BLOCK, {"status": "pending"})
    rollback.replay(before, preserved, [])
    rollback.verify_replay(before, preserved)
    with (
        rollback.c.db(before / "workbench.sqlite3") as db,
        rollback.c.db(preserved / "workbench.sqlite3") as latest,
    ):
        assert rollback.accounting_meta(db) == rollback.accounting_meta(latest)
        assert (
            db.execute("SELECT value FROM wb_runtime_meta WHERE key='test:setting'").fetchone()[0]
            == "backup"
        )
    (before / rollback.c.BLOCK).unlink()
    store = cli._ReconciliationStore(before / "workbench.sqlite3", clock=stale.clock)
    store.site_budget = SiteBudget(store, clock=stale.clock)
    ledger = AgentLedgerManager(store, stale.kb, clock=stale.clock)
    recovered = raw_dump(store.database_path)
    assert ledger.write_off_unverifiable_cancelled_call(stale.call_id, **PARAMETERS) == result
    assert raw_dump(store.database_path) == recovered
    assert store.site_budget.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


@pytest.mark.parametrize("target", ["audit", "missing_audit", "wallet", "held", "day", "turn"])
def test_rollback_rejects_tampered_accounting_atomically(stale, tmp_path, rollback_tools, target):
    rollback = rollback_tools
    before, preserved = tmp_path / "backup-a", tmp_path / "snapshot-b"
    copy_accounting_snapshot(stale, before)
    write_off(stale)
    copy_accounting_snapshot(stale, preserved)
    with rollback.c.db(preserved / "workbench.sqlite3", readonly=False) as db, db:
        wallet = stale.control.site_budget
        if target == "audit":
            db.execute(
                "UPDATE wb_runtime_meta SET value='{}' WHERE key=?",
                (AGENT_CALL_WRITE_OFF_PREFIX + stale.call_id,),
            )
        elif target == "missing_audit":
            db.execute(
                "DELETE FROM wb_runtime_meta WHERE key=?",
                (AGENT_CALL_WRITE_OFF_PREFIX + stale.call_id,),
            )
        elif target == "wallet":
            receipt = wallet._read(db, "call:" + stale.call_id)
            receipt["settlement_kind"] = "provider_receipt"
            wallet._write(db, "call:" + stale.call_id, receipt)
        elif target == "held":
            wallet._write(db, "held", dict(tokens=1, cost_nusd=0))
        elif target == "day":
            day = wallet._read(db, "call:" + stale.call_id)["day"]
            wallet._write(db, "day:" + day, dict(tokens=0, cost_nusd=0))
        else:
            db.execute(
                "UPDATE wb_agent_usage_ledger SET actual_tokens=1 WHERE turn_id=?", (stale.turn_id,)
            )
    unchanged = raw_dump(before / "workbench.sqlite3")
    with pytest.raises(rollback.c.Refused, match="writeoff_accounting_inconsistent"):
        rollback.replay(before, preserved, [])
    assert raw_dump(before / "workbench.sqlite3") == unchanged


def test_rollback_verification_rejects_restored_wallet_drift(stale, tmp_path, rollback_tools):
    rollback = rollback_tools
    restored, preserved = tmp_path / "restored", tmp_path / "preserved"
    write_off(stale)
    copy_accounting_snapshot(stale, restored)
    copy_accounting_snapshot(stale, preserved)
    with rollback.c.db(restored / "workbench.sqlite3", readonly=False) as db, db:
        stale.control.site_budget._write(db, "held", dict(tokens=1, cost_nusd=0))
    with pytest.raises(rollback.c.Refused, match="writeoff_accounting_inconsistent"):
        rollback.verify_replay(restored, preserved)


@pytest.mark.parametrize("state", ["failed", "completed"])
def test_other_private_terminal_states_are_allowed(stale, state):
    with stale.kb.transaction(harness.OWNER) as db:
        db.execute("UPDATE agent_turns SET state=? WHERE turn_id=?", (state, stale.turn_id))
    assert_closed(stale, write_off(stale))


@pytest.mark.parametrize("lease_seconds", [1, 1000])
def test_active_stream_lease_hard_refusal(stale, lease_seconds):
    with stale.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_agent_stream_leases VALUES(?,?,?,?,?,?,?)",
            (
                stale.turn_id,
                harness.OWNER,
                "session-hash",
                "connection",
                1,
                1,
                stale.clock() + lease_seconds,
            ),
        )
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_expired_lease_is_allowed(stale):
    with stale.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_agent_stream_leases VALUES(?,?,?,?,?,?,?)",
            (stale.turn_id, harness.OWNER, "hash", "connection", 1, 1, stale.clock()),
        )
    assert_closed(stale, write_off(stale))


@pytest.mark.parametrize(
    "params",
    [
        dict(approval_ref=""),
        dict(approval_ref="  "),
        dict(approval_ref=None),
        dict(reason=""),
        dict(reason="  "),
        dict(reason=None),
        dict(min_age_seconds=299),
        dict(min_age_seconds=True),
        dict(min_age_seconds=float("nan")),
        dict(min_age_seconds=float("inf")),
        dict(min_age_seconds=902),
    ],
)
def test_missing_approval_reason_and_invalid_or_unreached_age_refused(stale, params):
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale, **params)
    assert snapshot(stale) == before


@pytest.mark.parametrize("column", ["created_at", "updated_at"])
def test_recent_call_or_recent_transition_refused(stale, column):
    with stale.control.transaction() as db:
        db.execute(
            f"UPDATE wb_agent_calls SET {column}=? WHERE call_id=?",
            (stale.clock() - 299, stale.call_id),
        )
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale, min_age_seconds=300)
    assert snapshot(stale) == before


@pytest.mark.parametrize("state", ["completed", "prepared", "not_started"])
def test_wrong_call_state_refused(stale, state):
    with stale.control.transaction() as db:
        db.execute("UPDATE wb_agent_calls SET state=? WHERE call_id=?", (state, stale.call_id))
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


@pytest.mark.parametrize("state", ["reserved", "settled", "released"])
def test_wrong_ledger_state_refused(stale, state):
    with stale.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_usage_ledger SET state=? WHERE turn_id=?", (state, stale.turn_id)
        )
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_unbound_wallet_refused(stale):
    del stale.control.site_budget
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_missing_private_turn_refused(stale):
    stale.kb.create_session(harness.OTHER, study_id=stale.studies[harness.OTHER])
    with stale.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_usage_ledger SET owner_user_id=? WHERE turn_id=?",
            (harness.OTHER, stale.turn_id),
        )
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


@pytest.mark.parametrize("state", ["reserved", "settled"])
def test_site_reservation_must_be_outstanding_sent_agent(stale, state):
    with stale.control.transaction() as db:
        wallet = stale.control.site_budget
        row = wallet._read(db, "call:" + stale.call_id)
        row["state"] = state
        wallet._write(db, "call:" + stale.call_id, row)
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_inconsistent_held_balance_refused_without_partial_audit(stale):
    with stale.control.transaction() as db:
        stale.control.site_budget._write(db, "held", dict(tokens=1, cost_nusd=1))
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_wallet_bound_to_other_database_refused(stale):
    stale.control.site_budget.store = type(
        "OtherStore", (), {"database_path": Path("/different.sqlite3")}
    )()
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


@pytest.mark.parametrize(
    "params", [dict(approval_ref="another"), dict(reason="another"), dict(min_age_seconds=300)]
)
def test_conflicting_replay_refused(stale, params):
    write_off(stale)
    before = snapshot(stale)
    with pytest.raises(AgentRuntimeError):
        write_off(stale, **params)
    assert snapshot(stale) == before


def test_concurrent_same_receipt_releases_once(stale):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: write_off(stale), range(4)))
    for result in results:
        assert_closed(stale, result)


def test_cannot_convert_writeoff_to_real_provider_receipt_or_unsent(stale):
    write_off(stale)
    before = snapshot(stale)
    for method in (
        lambda: stale.ledger.complete_call(
            stale.call_id, input_tokens=0, output_tokens=0, cost_nusd=0
        ),
        lambda: stale.ledger.mark_call_provably_unsent(stale.call_id),
        lambda: stale.ledger.mark_call_sent_unknown(stale.call_id),
    ):
        with pytest.raises(AgentRuntimeError):
            method()
    with pytest.raises(SiteBudgetError):
        stale.control.site_budget.settle(stale.call_id, tokens=0, cost_nusd=0, track="agent")
    assert snapshot(stale) == before


def test_settlement_failure_rolls_back_audit_and_held_release(stale, monkeypatch):
    before = snapshot(stale)

    def fail(*args, **kw):
        raise RuntimeError("injected settlement failure")

    monkeypatch.setattr(stale.control, "settle_agent_turn", fail)
    with pytest.raises(RuntimeError):
        write_off(stale)
    assert snapshot(stale) == before


def test_other_unknown_call_stays_pending(stale, monkeypatch):
    other = stale.ledger.prepare_call(stale.turn_id, 5, site_tokens=10, site_cost_nusd=100)
    stale.ledger.mark_call_sent_unknown(other["call_id"])
    stale.clock.now += 901

    def forbid_bootstrap(*args, **kwargs):
        pytest.fail("maintenance must use the existing private database read-only")

    with monkeypatch.context() as patch:
        patch.setattr(stale.kb, "connection", forbid_bootstrap)
        result = write_off(stale)
    assert result["turn_state"] == "running" and result["agentRunning"] == 1
    assert result["site_after"]["held"] == dict(tokens=10, cost_nusd=100)
    with stale.control.connection() as db:
        marker = db.execute(
            "SELECT value FROM wb_runtime_meta WHERE key=?",
            ("agent_execution_finished:" + stale.turn_id,),
        ).fetchone()
        assert marker[0] == "true"
    stale.ledger.reconcile_call_usage(
        other["call_id"], input_tokens=1, output_tokens=2, cost_nusd=10
    )
    turn = stale.ledger.turn(stale.turn_id)
    assert turn["state"] == "settled" and turn["actual_tokens"] == 11830
    assert turn["error_code"] == UNVERIFIABLE_WRITE_OFF_ERROR


def test_existing_breach_not_cleared(stale):
    with stale.control.transaction() as db:
        stale.control.site_budget._write(db, "breach", True)
    result = write_off(stale)
    assert result["site_before"]["breach"] and result["site_after"]["breach"]


def test_old_production_schema_and_settings_unchanged_without_startup_migrations(
    stale, monkeypatch
):
    with stale.control.transaction() as db:
        db.execute(
            "UPDATE wb_runtime_meta SET key='test:legacy_memory_defaults' WHERE key='memory_defaults:v2'"
        )
        schema = db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()

    def forbidden(*args, **kw):
        pytest.fail("maintenance invoked unrelated startup migration")

    monkeypatch.setattr(ControlPlaneStore, "migrate_memory_defaults", forbidden)
    store = cli._ReconciliationStore(stale.control.database_path, clock=stale.clock)
    store.site_budget = SiteBudget(store, clock=stale.clock)
    ledger = AgentLedgerManager(store, stale.kb, clock=stale.clock)
    ledger.write_off_unverifiable_cancelled_call(stale.call_id, **PARAMETERS)
    with stale.control.connection() as db:
        assert db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
        assert (
            db.execute("SELECT 1 FROM wb_runtime_meta WHERE key='memory_defaults:v2'").fetchone()
            is None
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE wb_agent_calls SET state='written_off' WHERE call_id=?", (stale.call_id,)
            )
    verify_control_plane_v4(stale.control.database_path)


def test_inspect_enforces_readonly_and_redacts(stale, monkeypatch):
    real_open = cli._open_control

    @contextmanager
    def checked(path, *, readonly=False):
        assert readonly
        with real_open(path, readonly=readonly) as db:
            assert db.execute("PRAGMA query_only").fetchone()[0] == 0
            yield db
            assert db.execute("PRAGMA query_only").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                db.execute("UPDATE wb_runtime_meta SET value=value")

    monkeypatch.setattr(cli, "_open_control", checked)
    encoded = json.dumps(cli.inspect_candidates(stale.control.database_path, clock=stale.clock))
    for private in (
        stale.call_id,
        stale.turn_id,
        harness.OWNER,
        PARAMETERS["reason"],
        "Original question",
    ):
        assert private not in encoded


@pytest.mark.parametrize(
    "args", [["--apply"], ["--call-id", "private"], ["--min-age-seconds", "299"]]
)
def test_cli_rejects_incomplete_apply_or_write_parameters_without_apply(stale, args):
    before = snapshot(stale)
    with pytest.raises(SystemExit) as error:
        cli.main(["--database", str(stale.control.database_path), *args])
    assert error.value.code == 2
    assert snapshot(stale) == before
