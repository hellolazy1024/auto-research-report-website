"""Nine-step offline rollback with durable latest-fact preservation and replay."""

import fcntl
import hashlib
import json
import math
import os
import tempfile
import time
from uuid import uuid4
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __package__:
    from . import _common as c
else:
    import _common as c

STATE = ".rollback-state.json"
LOCK = ".rollback.lock"
RESTORE_PENDING = "restore-pending.json"

STEPS = (
    "quiesce_writes",
    "preserve_latest_facts",
    "validate_backup_manifest",
    "restore_release_and_config",
    "restore_multidb_and_purge_sidecars",
    "replay_irreversible_facts",
    "repair_permissions",
    "verify_and_release",
    "emit_receipt",
)


def journal_records(file):
    """Validate entire framed or legacy journal before any destructive restore."""
    result = []
    with file.open("rb") as stream:
        while raw := stream.readline(1048577):
            c.require(len(raw) <= 1048576 and raw.endswith(b"\n"), "journal_truncated")
            if not raw.strip():
                continue
            value = json.loads(raw)
            c.require(isinstance(value, dict), "journal_invalid")
            if "fact" in value:
                version = (
                    "privateJournalVersion"
                    if "privateJournalVersion" in value
                    else "journalVersion"
                )
                c.require(
                    set(value) == {version, "bytes", "sha256", "fact"}
                    and type(value[version]) is int
                    and value[version] == 1,
                    "journal_frame",
                )
                payload = json.dumps(
                    value["fact"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
                c.require(
                    len(payload) == value["bytes"]
                    and hashlib.sha256(payload).hexdigest() == value["sha256"],
                    "journal_checksum",
                )
                fact = value["fact"]
            else:
                fact = value
            c.require(
                isinstance(fact, dict)
                and {"kind", "objectId", "ownerUserId", "at"} <= fact.keys(),
                "journal_fact",
            )
            c.require(
                fact["kind"]
                in {
                    "report",
                    "study",
                    "job",
                    "conversation",
                    "note",
                    "memory",
                    "session",
                    "kb_node",
                    "pat",
                    "role_epoch",
                    "member",
                },
                "journal_kind",
            )
            c.require(
                all(
                    isinstance(fact[k], str) and 0 < len(fact[k]) <= 200
                    for k in ("objectId", "ownerUserId")
                )
                and type(fact["at"]) in {int, float}
                and math.isfinite(fact["at"])
                and fact["at"] >= 0,
                "journal_fact",
            )
            result.append((raw, fact))
    return result


def journals(root):
    # Chained v4 logs are verified/merged by Track 1, never legacy-parsed or rewritten.
    return [
        p
        for p in c.tree(root)
        if p.is_file()
        and p.suffix == ".jsonl"
        and p.name not in {"revocations.jsonl", "streams.jsonl"}
    ]


def merge_journals(source, target):
    count = 0
    for file in journals(source):
        dest = target / file.relative_to(source)
        old = journal_records(dest) if dest.exists() else []
        records = journal_records(file)
        seen = {json.dumps(fact, sort_keys=True) for _, fact in old}
        raw = dest.read_bytes() if dest.exists() else b""
        for line, fact in records:
            key = json.dumps(fact, sort_keys=True)
            if key not in seen:
                raw += line
                seen.add(key)
                count += 1
        c.atomic(dest, raw)
    return count


def rows(conn, table):
    return (
        [dict(row) for row in conn.execute(f"SELECT * FROM {c.ident(table)}")]
        if table in c.tables(conn)
        else []
    )


def merge_table(conn, source, table):
    """Latest accounting snapshots replace matching identities, never REPLACE/FK-delete."""
    records = rows(source, table)
    if not records:
        return 0
    c.require(table in c.tables(conn), "rollback_schema_incompatible")
    cols = c.columns(conn, table)
    c.require(set(records[0]) <= cols, "rollback_columns_incompatible")
    primary = [
        r[1]
        for r in sorted(
            conn.execute(f"PRAGMA table_info({c.ident(table)})"), key=lambda r: r[5]
        )
        if r[5]
    ]
    c.require(primary, "replay_identity_missing")
    keys = list(records[0])
    names = ",".join(map(c.ident, keys))
    update = ",".join(
        f"{c.ident(k)}=excluded.{c.ident(k)}" for k in keys if k not in primary
    )
    sql = (
        f"INSERT INTO {c.ident(table)}({names}) VALUES({','.join('?' for _ in keys)}) ON CONFLICT({','.join(map(c.ident, primary))}) DO "
        + ("UPDATE SET " + update if update else "NOTHING")
    )
    conn.executemany(sql, [tuple(row[k] for k in keys) for row in records])
    return len(records)


WRITE_OFF_PREFIX = "agent_call_writeoff:v1:"
SITE_PREFIX = "site_budget:v1:"


def accounting_meta(conn):
    """Only these namespaces form the indivisible wallet/receipt snapshot."""
    return {
        row["key"]: row["value"]
        for row in rows(conn, "wb_runtime_meta")
        if row["key"].startswith(
            (WRITE_OFF_PREFIX, SITE_PREFIX + "call:", SITE_PREFIX + "day:")
        )
        or row["key"] in {SITE_PREFIX + "held", SITE_PREFIX + "breach"}
    }


def verify_writeoff_accounting(conn):
    raw = accounting_meta(conn)
    code = "writeoff_accounting_inconsistent"

    def amounts(value):
        c.require(
            isinstance(value, dict)
            and set(value) == {"tokens", "cost_nusd"}
            and all(type(v) is int and 0 <= v <= 10**15 for v in value.values()),
            code,
        )
        return value

    try:
        meta = {key: json.loads(value) for key, value in raw.items()}
        turns = {r["turn_id"]: r for r in rows(conn, "wb_agent_usage_ledger")}
        if not any(key.startswith(WRITE_OFF_PREFIX) for key in raw):
            c.require(
                not any(
                    key.startswith(SITE_PREFIX + "call:")
                    and receipt.get("settlement_kind") == "unverifiable_write_off"
                    for key, receipt in meta.items()
                )
                and not any(
                    turn.get("error_code") == "cancelled_usage_unverifiable"
                    for turn in turns.values()
                ),
                code,
            )
            return raw
        held = dict(tokens=0, cost_nusd=0)
        days = {}
        for key, receipt in meta.items():
            if not key.startswith(SITE_PREFIX + "call:"):
                continue
            c.require(
                receipt["track"] in {"agent", "research"}
                and receipt["state"] in {"reserved", "sent", "settled"}
                and isinstance(receipt["day"], str),
                code,
            )
            bound = amounts({k: receipt[k] for k in held})
            if receipt["state"] == "settled":
                actual = amounts(receipt["actual"])
                used = days.setdefault(receipt["day"], dict(tokens=0, cost_nusd=0))
                for field in held:
                    used[field] += actual[field]
            else:
                for field in held:
                    held[field] += bound[field]
        c.require(amounts(meta[SITE_PREFIX + "held"]) == held, code)
        c.require(type(meta.get(SITE_PREFIX + "breach", False)) is bool, code)
        for key, value in meta.items():
            if key.startswith(SITE_PREFIX + "day:"):
                day = key.removeprefix(SITE_PREFIX + "day:")
                c.require(
                    amounts(value) == days.pop(day, dict(tokens=0, cost_nusd=0)), code
                )
        c.require(
            all(value == dict(tokens=0, cost_nusd=0) for value in days.values()), code
        )
        calls = {r["call_id"]: r for r in rows(conn, "wb_agent_calls")}
        audited_turns = set()
        for key, audit in meta.items():
            if not key.startswith(WRITE_OFF_PREFIX):
                continue
            call_id = key.removeprefix(WRITE_OFF_PREFIX)
            call = calls[call_id]
            parameters = audit["parameters"]
            before = audit["site_reservation"]
            expected = dict(
                before,
                state="settled",
                settlement_kind="unverifiable_write_off",
                usage_verified=False,
                actual=dict(tokens=0, cost_nusd=0),
                write_off={k: parameters[k] for k in ("approval_ref", "reason")},
            )
            c.require(
                audit["kind"] == "unverifiable_write_off"
                and audit["usage_verified"] is False
                and audit["original_call"] == call
                and call["state"] == "sent_unknown"
                and all(
                    call[k] == 0
                    for k in (
                        "input_tokens",
                        "output_tokens",
                        "cached_tokens",
                        "cost_nusd",
                    )
                )
                and before["state"] == "sent"
                and before["track"] == "agent"
                and meta[SITE_PREFIX + "call:" + call_id] == expected
                and audit["private_turn_state"] in {"cancelled", "failed", "completed"}
                and all(
                    isinstance(parameters[k], str) and parameters[k].strip()
                    for k in ("approval_ref", "reason")
                )
                and type(parameters["min_age_seconds"]) in {int, float}
                and math.isfinite(parameters["min_age_seconds"])
                and parameters["min_age_seconds"] >= 300
                and math.isfinite(audit["at"])
                and all(
                    audit["at"] - call[k] >= parameters["min_age_seconds"]
                    for k in ("created_at", "updated_at")
                ),
                code,
            )
            prior_held = amounts(audit["site_before"]["held"])
            c.require(all(prior_held[k] >= before[k] for k in held), code)
            c.require(
                not audit["site_before"]["breach"]
                or meta.get(SITE_PREFIX + "breach") is True,
                code,
            )
            audited_turns.add(call["turn_id"])
        # A wallet write-off must also have its immutable ledger certificate.
        for key, receipt in meta.items():
            if (
                key.startswith(SITE_PREFIX + "call:")
                and receipt.get("settlement_kind") == "unverifiable_write_off"
            ):
                c.require(
                    WRITE_OFF_PREFIX + key.removeprefix(SITE_PREFIX + "call:") in meta,
                    code,
                )
        for turn_id in audited_turns:
            turn = turns[turn_id]
            turn_calls = [call for call in calls.values() if call["turn_id"] == turn_id]
            pending = any(
                call["state"] in {"prepared", "sent_unknown"}
                and WRITE_OFF_PREFIX + call["call_id"] not in meta
                for call in turn_calls
            )
            c.require(turn["state"] == ("running" if pending else "settled"), code)
            if not pending:
                completed = [
                    call for call in turn_calls if call["state"] == "completed"
                ]
                c.require(
                    turn["actual_tokens"]
                    == sum(
                        call["input_tokens"] + call["output_tokens"]
                        for call in completed
                    )
                    and turn["actual_cost_nusd"]
                    == sum(call["cost_nusd"] for call in completed)
                    and turn["error_code"] == "cancelled_usage_unverifiable",
                    code,
                )
    except (ValueError, TypeError, KeyError, AttributeError):
        raise c.Refused(code) from None
    return raw


def replay_writeoff_accounting(conn, latest):
    preserved = verify_writeoff_accounting(latest)
    previous = accounting_meta(conn)
    certificates = {
        key: value
        for key, value in previous.items()
        if key.startswith(WRITE_OFF_PREFIX)
    }
    c.require(
        all(preserved.get(key) == value for key, value in certificates.items()),
        "writeoff_receipt_regressed",
    )
    if not any(key.startswith(WRITE_OFF_PREFIX) for key in preserved):
        return 0
    # The held/day totals cover ALL wallet calls, so preserve the entire controlled
    # accounting subset, including research calls, while leaving settings alone.
    conn.executemany(
        "DELETE FROM wb_runtime_meta WHERE key=?", [(key,) for key in previous]
    )
    conn.executemany(
        "INSERT INTO wb_runtime_meta(key,value) VALUES(?,?)", preserved.items()
    )
    verify_writeoff_accounting(conn)
    return len(preserved)


def replay_auth(conn, latest):
    members = {r["user_id"]: r for r in rows(latest, "wb_auth_members")}
    # Preserve complete parent identities before credentials, quotas or charges.
    if members:
        keys = list(next(iter(members.values())))
        c.require(
            set(keys) <= c.columns(conn, "wb_auth_members"),
            "member_schema_incompatible",
        )
        conn.executemany(
            f"INSERT OR IGNORE INTO wb_auth_members({','.join(map(c.ident, keys))}) VALUES({','.join('?' for _ in keys)})",
            [tuple(row[key] for key in keys) for row in members.values()],
        )
        c.require(
            set(members) <= {r["user_id"] for r in rows(conn, "wb_auth_members")},
            "member_identity_conflict",
        )
    changed = 0
    for old in rows(conn, "wb_auth_members"):
        new = members.get(old["user_id"])
        if not new:
            conn.execute(
                "UPDATE wb_auth_members SET status='disabled' WHERE user_id=?",
                (old["user_id"],),
            )
            changed += 1
            continue
        values = {
            "status": "disabled"
            if "disabled" in {old["status"], new["status"]}
            else new["status"]
        }
        for key in ("authz_version", "role_epoch"):
            if key in new:
                c.require(key in old, "auth_epoch_schema_incompatible")
                values[key] = max(old[key], new[key])
        for key in ("role", "is_admin"):
            if key in new and key in old:
                values[key] = new[key]
        conn.execute(
            "UPDATE wb_auth_members SET "
            + ",".join(f"{c.ident(k)}=?" for k in values)
            + " WHERE user_id=?",
            (*values.values(), old["user_id"]),
        )
        changed += 1
    for table, key in (
        ("wb_auth_sessions", "token_hash"),
        ("wb_notes_tokens", "token_id"),
    ):
        new_rows = {row[key]: row for row in rows(latest, table)}
        for old in rows(conn, table):
            new = new_rows.get(old[key])
            if not new or new.get("revoked_at") is not None:
                conn.execute(
                    f"UPDATE {table} SET revoked_at=COALESCE(revoked_at,?) WHERE {key}=?",
                    ((new or {}).get("revoked_at") or time.time(), old[key]),
                )
                changed += 1
    # Never resurrect a password rotated or disabled after the backup.
    credentials = {r["user_id"]: r for r in rows(latest, "wb_auth_local_credentials")}
    for old in rows(conn, "wb_auth_local_credentials"):
        new = credentials.get(old["user_id"])
        if not new:
            conn.execute(
                "UPDATE wb_auth_local_credentials SET disabled_at=COALESCE(disabled_at,?) WHERE user_id=?",
                (time.time(), old["user_id"]),
            )
    disabled_credentials = {
        row["user_id"]: row["disabled_at"]
        for row in rows(conn, "wb_auth_local_credentials")
        if row["disabled_at"] is not None
    }
    merge_table(conn, latest, "wb_auth_local_credentials")
    for user, at in disabled_credentials.items():
        conn.execute(
            "UPDATE wb_auth_local_credentials SET disabled_at=COALESCE(disabled_at,?) WHERE user_id=?",
            (at, user),
        )
    # Pending OAuth exchanges/invitations cannot safely cross rollback.
    for table in ("wb_auth_oauth", "wb_auth_invitations", "wb_auth_notices"):
        if table in c.tables(conn):
            conn.execute(f"DELETE FROM {table}")
    return changed


def private_delete(conn, kind, object_id, at):
    target = {
        "note": ("highlight_notes", "note_id"),
        "memory": ("agent_memories", "memory_id"),
        "session": ("agent_sessions", "session_id"),
        "kb_node": ("kb_nodes", "node_id"),
    }
    table, key = target[kind]
    if kind == "kb_node":
        conn.execute("DELETE FROM kb_nodes WHERE node_id=?", (object_id,))
    else:
        values = {"deleted_at": at}
        if kind == "note":
            values.update(highlight_text="", note_markdown="")
        if kind == "memory":
            values.update(body="", source_refs_json="[]", state="retracted")
        if kind == "session":
            values.update(
                title="",
                summary="",
                notepad_json="{}",
                cold_storage_key=None,
                cold_sha256=None,
            )
            turns = [
                r[0]
                for r in conn.execute(
                    "SELECT turn_id FROM agent_turns WHERE session_id=?", (object_id,)
                )
            ]
            for turn in turns:
                conn.execute("DELETE FROM agent_turn_events WHERE turn_id=?", (turn,))
                conn.execute("DELETE FROM agent_tool_calls WHERE turn_id=?", (turn,))
            conn.execute(
                "UPDATE agent_messages SET body='',source_refs_json='[]' WHERE session_id=?",
                (object_id,),
            )
            conn.execute(
                "UPDATE agent_memories SET body='',state='retracted',deleted_at=COALESCE(deleted_at,?),source_refs_json='[]' WHERE session_id=?",
                (at, object_id),
            )
        conn.execute(
            f"UPDATE {table} SET "
            + ",".join(f"{k}=?" for k in values)
            + f" WHERE {key}=?",
            (*values.values(), object_id),
        )
        conn.execute(f"DELETE FROM kb_nodes WHERE {key}=?", (object_id,))
    conn.execute(
        "INSERT INTO kb_tombstones VALUES(?,?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
        (kind, object_id, at),
    )
    conn.execute(
        "UPDATE kb_sources SET state='deleted',title='' WHERE source_type=? AND source_id=?",
        (kind, object_id),
    )


@contextmanager
def offline_private_store(data, owner):
    """Use a pinned connection under the rollback fence, never a public pool.

    Public stores must refuse restore-pending. Offline reconciliation is followed
    by native replay and full verification before that fence can be released.
    """
    c.require((data / c.BLOCK).is_file(), "offline_fence_required")
    native = c.optional_module("research_workbench.agent_storage.revocation_log")
    if native is not None:
        with c.db(
            data / "private-agents" / owner / "agent_kb.sqlite3", readonly=False
        ) as conn:
            conn.isolation_level = None
            conn.execute("PRAGMA secure_delete=ON")
            yield native._bound_kb(data, conn)
    else:
        from research_workbench.agent_storage import UserKBStore

        store = UserKBStore(data)
        try:
            yield store
        finally:
            store.pool.close_all()


def replay_private(data, preserved, facts, expired_reports=(), unavailable_reports=()):
    from research_workbench.agent_storage import (
        apply_report_cold_archive,
        purge_deleted_report,
        sweep_expired_reports,
    )

    count = 0
    root = data / "private-agents"
    if not root.exists():
        return count
    for owner in sorted(root.iterdir()):
        if not owner.is_dir() or not (owner / "agent_kb.sqlite3").exists():
            continue
        with offline_private_store(data, owner.name) as store:
            current = preserved / "private-agents" / owner.name / "agent_kb.sqlite3"
            c.require(current.exists(), "latest_owner_snapshot_missing")
            pending = {
                (f["kind"], f["objectId"]): f["at"]
                for f in facts
                if f["ownerUserId"] == owner.name
                and f["kind"] in {"report", "note", "memory", "session", "kb_node"}
            }
            with c.db(current) as latest, store.transaction(owner.name) as conn:
                for table, key, kind in (
                    ("highlight_notes", "note_id", "note"),
                    ("agent_memories", "memory_id", "memory"),
                    ("agent_sessions", "session_id", "session"),
                    ("kb_nodes", "node_id", "kb_node"),
                ):
                    new = {r[key]: r for r in rows(latest, table)}
                    for old in rows(conn, table):
                        row = new.get(old[key])
                        if (
                            not row
                            or row.get("deleted_at") is not None
                            or row.get("state") == "retracted"
                        ):
                            pending[kind, old[key]] = (row or {}).get(
                                "deleted_at"
                            ) or time.time()
                for row in rows(latest, "kb_tombstones"):
                    if row["permanently_blocked"]:
                        c.require(
                            row["source_type"]
                            in {
                                "report",
                                "note",
                                "memory",
                                "session",
                                "kb_node",
                                "node",
                            },
                            "tombstone_kind_unknown",
                        )
                        kind = (
                            "kb_node"
                            if row["source_type"] == "node"
                            else row["source_type"]
                        )
                        pending[kind, row["source_id"]] = row["deleted_at"]
                for (kind, identity), at in pending.items():
                    if kind != "report":
                        private_delete(conn, kind, identity, at)
                        count += 1
                generation = latest.execute(
                    "SELECT kb_generation FROM agent_kb_meta"
                ).fetchone()[0]
                conn.execute(
                    "UPDATE agent_kb_meta SET kb_generation=MAX(kb_generation,?)+1,change_seq=change_seq+1",
                    (generation,),
                )
                # Cold content follows the latest snapshot, never an older compressed payload.
                latest_sessions = {
                    r["session_id"]: r for r in rows(latest, "agent_sessions")
                }
                for old in rows(conn, "agent_sessions"):
                    new = latest_sessions.get(old["session_id"])
                    if new and old["deleted_at"] is None:
                        conn.execute(
                            "UPDATE agent_sessions SET cold_storage_key=?,cold_sha256=?,archived_at=? WHERE session_id=?",
                            (
                                new["cold_storage_key"],
                                new["cold_sha256"],
                                new["archived_at"],
                                old["session_id"],
                            ),
                        )
            for archive in owner.rglob("*.jsonl.gz"):
                archive.unlink()
            latest_owner = current.parent
            for archive in latest_owner.rglob("*.jsonl.gz"):
                c.atomic(
                    owner / archive.relative_to(latest_owner), archive.read_bytes()
                )
            for fact in expired_reports:
                if fact["ownerUserId"] != owner.name:
                    continue
                identity, at = fact["objectId"], fact["at"]
                with store.transaction(owner.name) as conn:
                    conn.execute(
                        "UPDATE kb_sources SET readable_until=MIN(COALESCE(readable_until,?),?) WHERE source_type='report' AND (source_key=? OR source_id=?)",
                        (at, at, identity, identity),
                    )
                apply_report_cold_archive(
                    store, owner.name, identity, now=max(time.time(), at)
                )
            sweep_expired_reports(store, owner.name)
            # An absent catalog row is uncertain, never a permanent deletion.
            with store.transaction(owner.name) as conn:
                for fact in unavailable_reports:
                    if fact["ownerUserId"] == owner.name:
                        conn.execute(
                            "UPDATE kb_sources SET state='blocked' WHERE source_type='report' AND (source_key=? OR source_id=?) AND state NOT IN ('deleted','summary_only')",
                            (fact["objectId"], fact["objectId"]),
                        )
            for (kind, identity), at in pending.items():
                if kind == "report":
                    purge_deleted_report(
                        store, owner.name, identity, now=at, write_private_journal=False
                    )
                    count += 1
            with store.transaction(owner.name) as conn:
                # Rebuild FTS after deletion so shadow tables cannot expose removed text.
                conn.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")
    return count


def native_replay(data, revocations, backup, artifacts=None, args=None):
    operations = c.Operations(args)
    if operations.supports("verify-v4"):
        operations.run(
            "verify-v4",
            [
                "--data-dir",
                str(data),
                *c.root_arguments(revocations, artifacts),
                "--replay",
            ],
            require_ready=True,
        )
        return {"native_recovery": "ready"}
    return c.native_recovery(
        data, revocations, artifacts, replay=True, backup_dir=backup, args=args
    )


def replay(data, preserved, facts):
    facts = list(facts)
    database = data / "workbench.sqlite3"
    with c.db(preserved / "workbench.sqlite3") as latest:
        if "wb_agent_meta" in c.tables(latest):
            with c.db(database) as old:
                needs_migration = "wb_agent_meta" not in c.tables(old)
            if needs_migration:
                from research_workbench.agent_storage.control_schema import (
                    migrate_control_plane_to_v4,
                )

                migrate_control_plane_to_v4(database)
        with c.db(database, readonly=False) as conn, conn:
            for source in (conn, latest):
                for row in rows(source, "wb_research_tombstones"):
                    facts.append(
                        dict(
                            kind=row["kind"],
                            objectId=row["object_id"],
                            ownerUserId=row["owner_user_id"],
                            at=row["deleted_at"],
                            studyId=row["study_id"],
                            reason=row["reason"],
                        )
                    )
            expired_reports = {
                (f["ownerUserId"], f["objectId"]): f
                for f in facts
                if f.get("reason") == "expired" and f["kind"] in {"report", "job"}
            }
            facts = [f for f in facts if f.get("reason") != "expired"]
            for row in rows(latest, "wb_research_reports"):
                key = row["owner_user_id"], row["report_id"]
                fact = dict(
                    kind="report",
                    objectId=key[1],
                    ownerUserId=key[0],
                    at=row["delete_requested_at"] or row["user_readable_until"],
                    studyId=row["study_id"],
                )
                if (
                    row["delete_requested_at"] is not None
                    and key not in expired_reports
                ):
                    facts.append(fact)
                elif (
                    row["archive_state"] == "archived"
                    or row["user_readable_until"] <= time.time()
                ):
                    expired_reports.setdefault(key, {**fact, "reason": "expired"})
            latest_reports = {
                r["report_id"] for r in rows(latest, "wb_research_reports")
            }
            unavailable_reports = [
                dict(objectId=r["report_id"], ownerUserId=r["owner_user_id"])
                for r in rows(conn, "wb_research_reports")
                if r["report_id"] not in latest_reports
            ]
            auth_count = replay_auth(conn, latest)
            accounting = 0
            # Parent rows precede children. Latest job/usage/delivery state prevents reruns/refunds.
            for table in (
                "wb_research_studies",
                "wb_research_jobs",
                "wb_research_usage",
                "wb_research_deliveries",
                "wb_agent_meta",
                "wb_agent_usage_ledger",
                "wb_agent_calls",
            ):
                accounting += merge_table(conn, latest, table)
            accounting += replay_writeoff_accounting(conn, latest)
            for fact in facts:
                kind, identity, at = fact["kind"], fact["objectId"], fact["at"]
                if kind in {"role_epoch", "member"}:
                    if kind == "member":
                        conn.execute(
                            "UPDATE wb_auth_members SET status='disabled' WHERE user_id=?",
                            (identity,),
                        )
                    else:
                        floor = fact.get("authz_version", fact.get("role_epoch"))
                        c.require(
                            type(floor) is int and floor >= 1, "epoch_fact_invalid"
                        )
                        conn.execute(
                            "UPDATE wb_auth_members SET authz_version=MAX(authz_version,?) WHERE user_id=?",
                            (floor, identity),
                        )
                elif kind == "pat":
                    conn.execute(
                        "UPDATE wb_notes_tokens SET revoked_at=COALESCE(revoked_at,?) WHERE token_id=?",
                        (at, identity),
                    )
                elif kind in {"report", "job", "study", "conversation"}:
                    if kind in {"report", "job"}:
                        ids = [identity]
                    elif kind == "study":
                        ids = [
                            r[0]
                            for r in conn.execute(
                                "SELECT id FROM wb_research_jobs WHERE study_id=?",
                                (identity,),
                            )
                        ]
                    else:
                        ids = [
                            r[0]
                            for r in conn.execute(
                                "SELECT job_id FROM wb_research_conversation_jobs WHERE conversation_id=?",
                                (identity,),
                            )
                        ]
                    for report in ids:
                        conn.execute(
                            "UPDATE wb_research_reports SET delete_requested_at=COALESCE(delete_requested_at,?),content_state='deleting' WHERE report_id=?",
                            (at, report),
                        )
                        conn.execute(
                            "UPDATE wb_research_artifacts SET state='deleting' WHERE report_id=?",
                            (report,),
                        )
                        conn.execute(
                            "DELETE FROM wb_research_keys WHERE target_id=?", (report,)
                        )
                        conn.execute(
                            "UPDATE wb_research_jobs SET report_json=NULL,html=NULL,pdf=NULL WHERE id=?",
                            (report,),
                        )
                        facts.append(
                            {**fact, "kind": "report", "objectId": report}
                        ) if kind in {"study", "conversation", "job"} else None
                    conn.execute(
                        "INSERT INTO wb_research_tombstones(kind,object_id,owner_user_id,study_id,deleted_at,reason) VALUES(?,?,?,?,?,'deleted') "
                        "ON CONFLICT(kind,object_id) DO UPDATE SET reason='deleted',deleted_at=excluded.deleted_at",
                        (
                            kind,
                            identity,
                            fact["ownerUserId"],
                            fact.get("studyId", identity),
                            at,
                        ),
                    )
            deleted_reports = {
                (f["ownerUserId"], f["objectId"])
                for f in facts
                if f["kind"] in {"report", "job"}
            }
            expired_reports = {
                key: fact
                for key, fact in expired_reports.items()
                if key not in deleted_reports
            }
            for fact in expired_reports.values():
                identity, at = fact["objectId"], fact["at"]
                # This schema spells cold as archived/unavailable; deleting is
                # reserved for explicit permanent revocations, including journals.
                conn.execute(
                    "UPDATE wb_research_reports SET archive_state='archived',archived_at=COALESCE(archived_at,?),user_readable_until=MIN(user_readable_until,?),content_state='unavailable',delete_requested_at=NULL WHERE report_id=?",
                    (at, at, identity),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO wb_research_tombstones(kind,object_id,owner_user_id,study_id,deleted_at,reason) VALUES(?,?,?,?,?,'expired')",
                    (
                        fact["kind"],
                        identity,
                        fact["ownerUserId"],
                        fact.get("studyId", identity),
                        at,
                    ),
                )
            for fact in [*expired_reports.values(), *unavailable_reports]:
                identity = fact["objectId"]
                if (fact["ownerUserId"], identity) in deleted_reports:
                    continue
                conn.execute(
                    "UPDATE wb_research_reports SET content_state='unavailable' WHERE report_id=?",
                    (identity,),
                )
                conn.execute(
                    "UPDATE wb_research_artifacts SET state='unavailable' WHERE report_id=?",
                    (identity,),
                )
                conn.execute(
                    "UPDATE wb_research_jobs SET report_json=NULL,html=NULL,pdf=NULL WHERE id=? OR report_id=?",
                    (identity, identity),
                )
            c.integrity(conn)
    private_count = replay_private(
        data, preserved, facts, expired_reports.values(), unavailable_reports
    )
    return {
        "auth_facts_replayed": auth_count,
        "accounting_rows_replayed": accounting,
        "private_revocations_replayed": private_count,
        "journal_facts_replayed": len(facts),
    }


def restore_files(source, target, *, authority=None):
    for item in c.tree(source):
        dest = target / item.relative_to(source)
        if authority is not None and dest.is_relative_to(authority):
            continue
        if item.is_dir():
            c.private_dir(dest)
        elif item.name not in {c.BLOCK, RESTORE_PENDING, STATE, LOCK}:
            if item.suffix == ".sqlite3":
                for suffix in ("-wal", "-shm", "-journal"):
                    c.path(Path(str(dest) + suffix)).unlink(missing_ok=True)
            c.atomic(dest, item.read_bytes())


def checkpoint(data):
    for file in data.rglob("*.sqlite3"):
        with c.db(file, readonly=False) as conn:
            result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            c.require(result[0] == 0, "sqlite_still_busy")
            conn.execute("PRAGMA journal_mode=DELETE")
            c.integrity(conn)
        for suffix in ("-wal", "-shm", "-journal"):
            c.require(not Path(str(file) + suffix).exists(), "leftover_sidecar")


def verify_replay(data, preserved):
    with (
        c.db(data / "workbench.sqlite3") as conn,
        c.db(preserved / "workbench.sqlite3") as latest,
    ):
        c.integrity(conn)
        preserved_meta = verify_writeoff_accounting(latest)
        restored_meta = verify_writeoff_accounting(conn)
        if any(
            key.startswith(WRITE_OFF_PREFIX)
            for key in preserved_meta.keys() | restored_meta.keys()
        ):
            c.require(restored_meta == preserved_meta, "preserved_accounting_changed")
        old = {r["user_id"]: r for r in rows(conn, "wb_auth_members")}
        for row in rows(latest, "wb_auth_members"):
            c.require(row["user_id"] in old, "member_parent_missing")
            if row["user_id"] in old:
                restored = old[row["user_id"]]
                for key in ("authz_version", "role_epoch"):
                    if key in row:
                        c.require(restored[key] >= row[key], "epoch_regressed")
                c.require(
                    row["status"] != "disabled" or restored["status"] == "disabled",
                    "member_resurrected",
                )
        for table, key in (
            ("wb_auth_local_credentials", "user_id"),
            ("wb_research_usage", "job_id"),
            ("wb_agent_usage_ledger", "turn_id"),
            ("wb_agent_calls", "call_id"),
        ):
            restored = {r[key]: r for r in rows(conn, table)}
            for row in rows(latest, table):
                c.require(row[key] in restored, "preserved_row_missing")
                for column, value in row.items():
                    if column == "disabled_at" and value is None:
                        continue  # An older disable also remains authoritative.
                    c.require(
                        restored[row[key]][column] == value, "preserved_row_changed"
                    )
        for table, key in (
            ("wb_notes_tokens", "token_id"),
            ("wb_auth_sessions", "token_hash"),
        ):
            restored = {r[key]: r for r in rows(conn, table)}
            for row in rows(latest, table):
                c.require(
                    row.get("revoked_at") is None
                    or row[key] not in restored
                    or restored[row[key]]["revoked_at"] is not None,
                    "credential_resurrected",
                )


def verify_private_replay(data, preserved):
    for restored in (data / "private-agents").glob("*/agent_kb.sqlite3"):
        source = preserved / restored.relative_to(data)
        c.require(source.exists(), "latest_owner_snapshot_missing")
        with c.db(restored) as conn, c.db(source) as latest:
            c.integrity(conn)
            for table, key in (
                ("agent_sessions", "session_id"),
                ("agent_memories", "memory_id"),
                ("highlight_notes", "note_id"),
                ("kb_nodes", "node_id"),
            ):
                current = {r[key]: r for r in rows(latest, table)}
                for row in rows(conn, table):
                    new = current.get(row[key])
                    deleted = (
                        not new
                        or new.get("deleted_at") is not None
                        or new.get("state") == "retracted"
                    )
                    if deleted:
                        c.require(
                            table != "kb_nodes" and row.get("deleted_at") is not None,
                            "private_entity_resurrected",
                        )
                        for content in (
                            "body",
                            "title",
                            "summary",
                            "highlight_text",
                            "note_markdown",
                        ):
                            c.require(
                                not row.get(content), "private_content_resurrected"
                            )
            for row in rows(latest, "kb_tombstones"):
                if row["permanently_blocked"]:
                    match = conn.execute(
                        "SELECT permanently_blocked FROM kb_tombstones WHERE source_id=? AND source_type IN (?,?)",
                        (
                            row["source_id"],
                            row["source_type"],
                            "kb_node"
                            if row["source_type"] == "node"
                            else row["source_type"],
                        ),
                    ).fetchone()
                    c.require(match is not None and match[0] == 1, "tombstone_lost")


def fence(data, status):
    c.write_json(
        data / c.BLOCK, {"requiresEngineReconciliation": True, "status": status}
    )
    c.write_json(data / RESTORE_PENDING, {"status": status})


def preservation_manifest(preserved):
    return {
        p.relative_to(preserved).as_posix(): c.digest(p)
        for p in c.tree(preserved)
        if p.is_file() and p != preserved / "manifest.json"
    }


def validate_preservation(state):
    preserved = c.path(state["preservation_dir"], exists=True)
    c.mode(preserved, 0o700)
    c.require(
        c.digest(preserved / "manifest.json") == state["preservation_manifest_sha256"],
        "preservation_manifest_digest",
    )
    c.require(
        c.read_json(preserved / "manifest.json") == preservation_manifest(preserved),
        "preservation_snapshot_digest",
    )
    c.require(
        (preserved / "data/workbench.sqlite3").is_file(),
        "preservation_database_missing",
    )
    return preserved


def snapshot_latest(data, revocations, artifacts, roots):
    preserved = Path(tempfile.mkdtemp(prefix="phase2d-preserved-", dir=data.parent))
    c.copy_tree(data, preserved / "data")
    if revocations:
        c.copy_tree(revocations, preserved / "revocations")
    if artifacts:
        c.copy_tree(artifacts, preserved / "artifacts")
    for index, root in enumerate(roots):
        c.copy_tree(root, preserved / "external" / str(index))
    c.write_json(preserved / "manifest.json", preservation_manifest(preserved))
    # SQLite backup fsyncs its files; persist every directory entry before the
    # authoritative pointer can be published or a single live DB replaced.
    for directory in reversed(
        [preserved, *[p for p in c.tree(preserved) if p.is_dir()]]
    ):
        c.sync_dir(directory)
    c.sync_dir(preserved.parent)
    return preserved


def prevalidate_replay(source, preserved, backup):
    """Exercise the same replay and FK checks against disposable databases."""
    with tempfile.TemporaryDirectory(
        prefix="phase2d-replay-check-", dir=preserved.parent
    ) as name:
        candidate = Path(name) / "data"
        c.copy_tree(preserved / "data", candidate)
        restore_files(source, candidate)
        facts = [
            fact
            for root in (backup, preserved)
            for file in journals(root)
            for _, fact in journal_records(file)
        ]
        replay(candidate, preserved / "data", facts)
        checkpoint(candidate)
        verify_replay(candidate, preserved / "data")
        verify_private_replay(candidate, preserved / "data")


def completion_receipt(path, state):
    """Accept only this verified rollback's already-published success receipt."""
    receipt = c.read_json(path)
    identity = receipt.get("rollback_id")
    if identity is None:
        # Receipts from before the completion-boundary fix stored it in Step 2.
        identity = next(
            (
                step.get("details", {}).get("rollback_id")
                for step in receipt.get("steps", [])
                if step.get("name") == STEPS[1]
            ),
            None,
        )
    c.require(
        state.get("phase") == "verified"
        and receipt.get("operation") == "rollback"
        and receipt.get("ok") is True
        and identity == state["rollback_id"],
        "receipt_already_exists",
    )


def run(args):
    with ExitStack() as cleanup:
        return _run(args, cleanup)


def _run(args, cleanup):
    receipt = {
        "operation": "rollback",
        "ok": False,
        "dry_run": args.dry_run,
        "steps": [],
        "errors": [],
    }
    data = None
    quiesced = False
    lock_fd = None
    state = None
    operations = c.Operations(args)
    try:
        data, config, backup = (
            c.path(args.data_dir, exists=True),
            c.path(args.config, exists=True),
            c.path(args.backup_dir, exists=True),
        )
        revocations = (
            c.path(args.revocation_dir, exists=True) if args.revocation_dir else None
        )
        if revocations is None:
            binding = data / "recovery-layout.json"
            if binding.exists():
                revocations = c.path(
                    c.read_json(binding)["revocation_dir"], exists=True
                )
        artifacts = c.artifact_path(args, config)
        preservation_roots = [
            c.path(p, exists=True) for p in args.preserve_revocations_from
        ]
        c.separate_runtime_roots(
            data,
            revocations,
            artifacts,
            config,
            backup,
            args.receipt,
            *preservation_roots,
        )
        c.require(
            bool(args.previous_release) == bool(args.current_link),
            "release_pair_required",
        )
        if args.previous_release:
            previous = c.path(args.previous_release, exists=True)
            c.require(previous.is_dir(), "release_directory_required")
            c.require(
                args.current_link.is_absolute() and ".." not in args.current_link.parts,
                "release_link_invalid",
            )
            c.path(args.current_link.parent, exists=True)
            c.require(
                not os.path.lexists(args.current_link)
                or args.current_link.is_symlink(),
                "release_link_invalid",
            )
            c.separate_runtime_roots(
                data,
                revocations,
                artifacts,
                config,
                backup,
                args.receipt,
                *preservation_roots,
                previous,
                args.current_link,
            )
        c.tree(data)
        if revocations:
            c.tree(revocations)
        if artifacts:
            c.tree(artifacts)
        for root in preservation_roots:
            c.tree(root)
        operation_roots = dict(
            config=str(config),
            revocations=str(revocations) if revocations else None,
            artifacts=str(artifacts) if artifacts else None,
            external=list(map(str, preservation_roots)),
        )
        if args.dry_run:
            stage, data, config, revocations, artifacts = c.isolated(
                data, config, revocations, artifacts
            )
            receipt["staging_directory"] = str(stage)
        # Native authority operations lock the authority's parent directory.
        # For DATA/revocations that is DATA itself, so rollback serialization
        # needs its own stable inode, retained across restore and retries.
        lock_fd = os.open(
            c.path(data / LOCK), os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        cleanup.callback(os.close, lock_fd)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.geteuid() == 0:
            owner = data.stat()
            os.fchown(lock_fd, owner.st_uid, owner.st_gid)
        state_file = data / STATE
        # Once verified is durable, writers may have committed newer facts.
        # This phase is irreversible: retries can only finish publication/startup.
        quiesced = True
        if state_file.exists():
            state = c.read_json(state_file)
            c.require(
                state.get("phase")
                in {"preserved", "replacing", "replaying", "verified"},
                "rollback_state_invalid",
            )
            c.require(
                state["backup_dir"] == str(backup)
                and state["backup_manifest_sha256"]
                == c.digest(backup / "manifest.json"),
                "rollback_target_changed",
            )
            c.require(
                state["roots"] == operation_roots,
                "rollback_roots_changed",
            )
            if state["phase"] != "verified":
                preserved = validate_preservation(state)
        resumed = state is not None and state["phase"] == "verified"
        if resumed:
            receipt["rollback_id"] = state["rollback_id"]
            receipt["preservation_directory"] = state["preservation_dir"]
            receipt["steps"].extend(
                dict(
                    name=name,
                    status="skipped_already_completed",
                    elapsed_ms=0,
                    details={"resumed_post_verification": True},
                )
                for name in STEPS[:7]
            )
        else:
            with c.step(receipt, STEPS[0]) as details:
                data.chmod(0o700)
                fence(data, "rollback")
                quiesced = True
                details.update(c.service(args, "stop"))
                # Tighten validated paths before native replay opens SQLite.
                # The later repair step also covers newly restored files.
                for root in (
                    [data]
                    + ([revocations] if revocations else [])
                    + ([artifacts] if artifacts else [])
                ):
                    for item in [root, *c.tree(root)]:
                        item.chmod(0o700 if item.is_dir() else 0o600)
                config.chmod(0o600)
                if state is None:
                    details.update(
                        native_replay(data, revocations, backup, artifacts, args)
                    )
                    fence(data, "rollback")
            with c.step(receipt, STEPS[1]) as details:
                if state is None:
                    preserved = snapshot_latest(
                        data, revocations, artifacts, preservation_roots
                    )
                    # Validate framing before making this snapshot authoritative.
                    for file in journals(preserved):
                        journal_records(file)
                    state = dict(
                        rollback_id=str(uuid4()),
                        preservation_dir=str(preserved),
                        preservation_manifest_sha256=c.digest(
                            preserved / "manifest.json"
                        ),
                        backup_dir=str(backup),
                        backup_manifest_sha256=c.digest(backup / "manifest.json"),
                        phase="preserved",
                        started_at=time.time(),
                        roots=operation_roots,
                    )
                    c.write_json(state_file, state, exclusive=True)
                facts = [
                    fact
                    for file in journals(preserved)
                    for _, fact in journal_records(file)
                ]
                details.update(
                    journal_facts_preserved=len(facts),
                    database_sha256=c.digest(preserved / "data/workbench.sqlite3"),
                    rollback_id=state["rollback_id"],
                )
                receipt["rollback_id"] = state["rollback_id"]
                receipt["preservation_directory"] = str(preserved)
            with c.step(receipt, STEPS[2]) as details:
                manifest = c.validate_backup(backup)
                native_payload = c.native_backup_payload(backup, manifest)
                # Validate backup journals too, before replacing anything.
                for file in journals(backup):
                    journal_records(file)
                details.update(
                    file_count=len(manifest["files"]),
                    manifest_sha256=c.digest(backup / "manifest.json"),
                )
                restore_source = backup / "data"
                if native_payload is not None:
                    if not operations.supports("restore-v4"):
                        raise c.Refused("native_restore_unavailable", 2)
                    native, sha256 = native_payload
                    # Native output is disposable and MUST NOT change the sealed snapshot.
                    staging = Path(
                        tempfile.mkdtemp(
                            prefix="phase2d-native-restore-", dir=data.parent
                        )
                    )
                    restore_source = staging / "data"
                    # restore-v4 may inspect/replay the current image. Give it a
                    # disposable relocated copy, never the sealed preservation set.
                    current_revocations = preserved / "revocations"
                    if revocations is None:
                        current_revocations = preserved / "data/revocations"
                    elif revocations.is_relative_to(data):
                        current_revocations = (
                            preserved / "data" / revocations.relative_to(data)
                        )
                    current_artifacts = preserved / "artifacts"
                    if artifacts is None:
                        current_artifacts = preserved / "data/report-artifacts"
                    elif artifacts.is_relative_to(data):
                        current_artifacts = (
                            preserved / "data" / artifacts.relative_to(data)
                        )
                    _, current_data, _, _, _ = c.isolated(
                        preserved / "data",
                        revocations=current_revocations,
                        artifacts=current_artifacts,
                    )
                    (current_data / RESTORE_PENDING).unlink(missing_ok=True)
                    command = [
                        "--backup-dir",
                        str(native),
                        "--target-dir",
                        str(restore_source),
                        "--manifest-sha256",
                        sha256,
                        *c.root_arguments(revocations),
                        "--current-data-dir",
                        str(current_data),
                    ]
                    roots = [
                        preserved / "external" / str(i)
                        for i in range(len(preservation_roots))
                    ]
                    if revocations:
                        roots.insert(0, preserved / "revocations")
                    for root in roots:
                        command += ["--preserve-revocations-from", str(root)]
                    operations.run("restore-v4", command, require_ready=True)
                    c.tree(restore_source)
                    validate_preservation(state)
                if revocations is not None:
                    details["native_facts_merged"] = c.merge_native_authorities(
                        data,
                        revocations,
                        [
                            preserved / "revocations",
                            backup / "revocations",
                            backup / "data/revocations",
                            *[
                                preserved / "external" / str(i)
                                for i in range(len(preservation_roots))
                            ],
                        ],
                        args=args,
                    )
                prevalidate_replay(restore_source, preserved, backup)
                details["replay_compatibility"] = "verified"
            with c.step(receipt, STEPS[3]) as details:
                c.require(
                    bool(args.previous_release) == bool(args.current_link),
                    "release_pair_required",
                )
                if args.previous_release:
                    previous = c.path(args.previous_release, exists=True)
                    link = args.current_link
                    c.path(link.parent, exists=True)
                    c.require(
                        previous.is_dir() and (not link.exists() or link.is_symlink()),
                        "release_link_invalid",
                    )
                    if args.dry_run:
                        link = data.parent / "current"
                    temporary = link.with_name(link.name + ".phase2d-new")
                    c.require(not os.path.lexists(temporary), "release_temp_exists")
                    temporary.symlink_to(previous)
                    os.replace(temporary, link)
                    c.sync_dir(link.parent)
                    details["release_status"] = "restored"
                c.atomic(config, (backup / "config/site.json").read_bytes())
                details["config_sha256"] = c.digest(config)
            with c.step(receipt, STEPS[4]) as details:
                # Harden destination directories before private temporary files are
                # staged; Step 7 checks the complete final tree, including files.
                for root in (
                    [data]
                    + ([revocations] if revocations else [])
                    + ([artifacts] if artifacts else [])
                ):
                    for item in [root, *c.tree(root)]:
                        if item.is_dir():
                            item.chmod(0o700)
                state["phase"] = "replacing"
                c.write_json(state_file, state)
                fence(data, "rollback")
                restore_files(restore_source, data, authority=revocations)
                artifact_source = (
                    restore_source / "report-artifacts"
                    if native_payload is not None
                    else backup / "artifacts"
                )
                if artifacts and artifact_source.exists():
                    restore_files(artifact_source, artifacts)
                if native_payload is not None:
                    details["native_restore"] = "completed"
                if revocations and (backup / "revocations").exists():
                    # Never replace the latest journals; append the older backup facts.
                    merge_journals(backup / "revocations", revocations)
                details["restored_database_sha256"] = c.digest(
                    data / "workbench.sqlite3"
                )
            with c.step(receipt, STEPS[5]) as details:
                state["phase"] = "replaying"
                c.write_json(state_file, state)
                validate_preservation(state)
                count = merge_journals(preserved / "data", data)
                if revocations:
                    count += merge_journals(preserved / "revocations", revocations)
                    for index in range(len(preservation_roots)):
                        count += merge_journals(
                            preserved / "external" / str(index), revocations
                        )
                facts = [
                    fact
                    for file in journals(preserved)
                    for _, fact in journal_records(file)
                ]
                for root in [data] + ([revocations] if revocations else []):
                    for file in journals(root):
                        facts.extend(fact for _, fact in journal_records(file))
                details.update(replay(data, preserved / "data", facts))
                c.relocate_layout(data, revocations, artifacts)
                details.update(
                    native_replay(data, revocations, backup, artifacts, args)
                )
                details["journal_records_appended"] = count
            with c.step(receipt, STEPS[6]) as details:
                for root in (
                    [data]
                    + ([revocations] if revocations else [])
                    + ([artifacts] if artifacts else [])
                ):
                    for item in [root, *c.tree(root)]:
                        item.chmod(0o700 if item.is_dir() else 0o600)
                config.chmod(0o600)
                details.update(directory_mode="0700", file_mode="0600")
        with c.step(receipt, STEPS[7]) as details:
            if not resumed:
                if operations.supports("verify-v4"):
                    operations.run(
                        "verify-v4",
                        [
                            "--data-dir",
                            str(data),
                            *c.root_arguments(revocations, artifacts),
                            "--replay",
                        ],
                        require_ready=True,
                    )
                details.update(
                    c.native_recovery(data, revocations, artifacts, args=args)
                )
                checkpoint(data)
                verify_replay(data, preserved / "data")
                verify_private_replay(data, preserved / "data")
                details.update(
                    database_sha256=c.digest(data / "workbench.sqlite3"), integrity="ok"
                )
                # /readyz deliberately returns 503 under the generation block.
                # Local integrity/replay verification has passed; ingress must still
                # be operator-fenced while starting and probing. Re-block on failure.
                validate_preservation(state)
                state["phase"] = "verified"
                # write_json fsyncs the file and parent before enabling writers.
                c.write_json(state_file, state)
            (data / RESTORE_PENDING).unlink(missing_ok=True)
            (data / c.BLOCK).unlink(missing_ok=True)
            c.sync_dir(data)
            details.update(c.service(args, "start"))
            if args.check_http_url and not args.dry_run:
                details.update(c.probe(args.check_http_url))
        receipt["ok"] = True
    except Exception as exc:
        c.failed(receipt, exc)
        if quiesced:
            fence(data, "rollback_failed")
            try:
                c.service(args, "stop")
            except Exception:
                receipt["errors"].append("service_stop_failed")
    for name in STEPS[:8]:
        if name not in {r["name"] for r in receipt["steps"]}:
            receipt["steps"].append(
                {"name": name, "status": "skipped", "elapsed_ms": 0, "details": {}}
            )
    with c.step(receipt, STEPS[8]) as details:
        details["file_mode"] = "0600"
        details["write_once"] = True
    # Receipt publication is part of the fail-closed boundary. Preserve all nine
    # records in stdout even when a receipt destination cannot be written.
    try:
        if args.receipt:
            if args.receipt.exists():
                completion_receipt(args.receipt, state)
            else:
                c.write_json(args.receipt, receipt, exclusive=True)
    except Exception:
        receipt["ok"] = False
        receipt["steps"][-1]["status"] = "failed"
        receipt["errors"].append("receipt_publication_failed")
        if quiesced:
            fence(data, "receipt_failed")
            try:
                c.service(args, "stop")
            except Exception:
                receipt["errors"].append("service_stop_failed")
    if receipt["ok"]:
        state_file.unlink()
        c.sync_dir(data)
    return receipt


def main(argv=None):
    os.umask(0o077)
    try:
        parser = c.Parser(description=__doc__)
        for key in ("data-dir", "config", "backup-dir"):
            parser.add_argument("--" + key, required=True, type=Path)
        for key in (
            "revocation-dir",
            "artifact-root",
            "previous-release",
            "current-link",
            "release-dir",
            "receipt",
        ):
            parser.add_argument("--" + key, type=Path)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--python")
        parser.add_argument(
            "--preserve-revocations-from", action="append", default=[], type=Path
        )
        parser.add_argument("--skip-service-control", action="store_true")
        parser.add_argument("--service-cmd")
        parser.add_argument("--check-http-url")
        args = parser.parse_args(argv)
        if args.receipt:
            c.path(args.receipt)
            for root in (
                args.data_dir,
                args.config,
                args.backup_dir,
                args.revocation_dir,
                args.artifact_root,
                *args.preserve_revocations_from,
            ):
                c.separate(args.receipt, root)
            if args.receipt.exists():
                state_file = c.path(args.data_dir, exists=True) / STATE
                c.require(state_file.exists(), "receipt_already_exists")
                completion_receipt(args.receipt, c.read_json(state_file))
        return c.emit(run(args))
    except Exception as exc:
        receipt = {
            "ok": False,
            "steps": [
                {
                    "name": name,
                    "status": "failed" if i == 0 else "skipped",
                    "elapsed_ms": 0,
                    "details": {},
                }
                for i, name in enumerate(STEPS)
            ],
            "errors": [],
        }
        c.failed(receipt, exc)
        return c.emit(receipt)


if __name__ == "__main__":
    raise SystemExit(main())
