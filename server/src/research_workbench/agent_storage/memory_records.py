"""Versioned private memory policy, erasure, and durable suppression facts."""

import hashlib
import hmac
import json
import os

POLICY = "memory-silent-v2"
SUPPRESSION_SECONDS = 30 * 86400
MAX_REPORT_MEMORY_CHARS = 1200
DDL = """
CREATE TABLE IF NOT EXISTS agent_memory_schema(singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL CHECK(version=2),proposals_migrated INTEGER NOT NULL DEFAULT 0 CHECK(proposals_migrated IN (0,1)));
INSERT OR IGNORE INTO agent_memory_schema(singleton,version) VALUES(1,2);
CREATE TABLE IF NOT EXISTS agent_memory_meta(
 memory_id TEXT PRIMARY KEY REFERENCES agent_memories(memory_id),
 kind TEXT NOT NULL CHECK(kind IN ('preference','environment','terminology','explicit_fact','research_finding','legacy')),
 scope TEXT NOT NULL CHECK(scope IN ('global','study')),study_id TEXT,
 slot_key TEXT NOT NULL,condition_key TEXT NOT NULL,lineage_key TEXT NOT NULL,
 source_turn_id TEXT NOT NULL,source_message_id TEXT NOT NULL,turn_order INTEGER NOT NULL,
 write_policy TEXT NOT NULL,policy_version TEXT NOT NULL,
 evidence_manifest_json TEXT NOT NULL,evidence_status TEXT NOT NULL CHECK(evidence_status IN ('source_supported','manual','conflicted','not_applicable')),
 conflict_group TEXT,supersedes_id TEXT,update_origin TEXT NOT NULL CHECK(update_origin IN ('auto','manual')),
 manual_lock INTEGER NOT NULL DEFAULT 0 CHECK(manual_lock IN (0,1)),
 CHECK((scope='study' AND study_id IS NOT NULL) OR (scope='global' AND study_id IS NULL))
);
CREATE INDEX IF NOT EXISTS agent_memory_slot ON agent_memory_meta(scope,study_id,slot_key,condition_key,lineage_key);
CREATE TABLE IF NOT EXISTS agent_memory_runs(
 turn_id TEXT PRIMARY KEY,policy_version TEXT NOT NULL,status TEXT NOT NULL,
 call_id TEXT,accepted_count INTEGER NOT NULL DEFAULT 0 CHECK(accepted_count BETWEEN 0 AND 2),
 started_at REAL NOT NULL,deadline_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_memory_suppressions(
 slot_hmac TEXT NOT NULL,scope_hmac TEXT NOT NULL,condition_hmac TEXT NOT NULL,
 expires_at REAL NOT NULL,policy_version TEXT NOT NULL,
 PRIMARY KEY(slot_hmac,scope_hmac,condition_hmac)
);
CREATE TRIGGER IF NOT EXISTS agent_memory_erase_meta AFTER UPDATE OF state ON agent_memories WHEN NEW.state='retracted'
BEGIN DELETE FROM agent_memory_meta WHERE memory_id=NEW.memory_id; END;
"""


def install_schema(db):
    import sqlite3

    if "write_policy" not in {r[1] for r in db.execute("PRAGMA table_info(agent_memories)")}:
        db.execute(
            "ALTER TABLE agent_memories ADD COLUMN write_policy TEXT NOT NULL DEFAULT 'legacy' CHECK(write_policy IN ('legacy','silent_auto_v2'))"
        )
    statement = ""
    for line in DDL.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""


def suppression_keys(store, owner, slot, scope, condition, *, revocation_dir=None):
    from . import revocation_log as log

    layout = log.resolve_recovery_layout(
        store.data_dir, revocation_dir=revocation_dir or store.revocation_dir
    )
    root = layout["revocation_dir"]
    if layout["deployment_id"] is None:
        log.initialize_revocation_root(root)
    with log._authority_lock(root) as directory:
        try:
            fd = log._file(directory, "memory-hmac-v2.key", os.O_RDONLY)
        except FileNotFoundError:
            with store.connection(owner) as db:
                if db.execute("SELECT 1 FROM agent_memory_suppressions LIMIT 1").fetchone():
                    raise ValueError("memory_key_missing") from None
            fd = log._file(directory, "memory-hmac-v2.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                log._write_all(fd, os.urandom(32))
                os.fsync(fd)
                log._fsync_dir(directory)
            finally:
                os.close(fd)
            fd = log._file(directory, "memory-hmac-v2.key", os.O_RDONLY)
        try:
            key = os.read(fd, 33)
        finally:
            os.close(fd)
    if len(key) != 32:
        raise ValueError("memory_key_invalid")

    def mac(domain, value):
        return hmac.new(
            key,
            json.dumps([POLICY, owner, domain, value], separators=(",", ":")).encode(),
            hashlib.sha256,
        ).hexdigest()

    return (
        "memory_suppression:" + mac("slot", [slot, scope, condition]),
        "memory_scope:" + mac("scope", scope),
        "memory_condition:" + mac("condition", condition),
    )


def replay_suppression(db, event, now):
    install_schema(db)
    scope = next(x for x in event["identity_aliases"] if x.startswith("memory_scope:"))
    condition = next(x for x in event["identity_aliases"] if x.startswith("memory_condition:"))
    db.execute("DELETE FROM agent_memory_suppressions WHERE expires_at<=?", (now,))
    if event["min_version"] > now:
        db.execute(
            "INSERT INTO agent_memory_suppressions VALUES(?,?,?,?,?) ON CONFLICT(slot_hmac,scope_hmac,condition_hmac) DO UPDATE SET expires_at=max(expires_at,excluded.expires_at)",
            (event["target_id"], scope, condition, event["min_version"], POLICY),
        )


def suppress_memory(store, db, owner, memory_id, now, *, recorder=None, revocation_dir=None):
    memory = db.execute(
        "SELECT state,deleted_at FROM agent_memories WHERE memory_id=?", (memory_id,)
    ).fetchone()
    if memory is None or memory["state"] == "retracted" or memory["deleted_at"] is not None:
        return  # A retry must neither broaden nor extend the original denial.
    meta = db.execute("SELECT * FROM agent_memory_meta WHERE memory_id=?", (memory_id,)).fetchone()
    scope = (meta["scope"], meta["study_id"]) if meta else ("global", None)
    db.execute("DELETE FROM agent_memory_suppressions WHERE expires_at<=?", (now,))
    if db.execute("SELECT count(*) FROM agent_memory_suppressions").fetchone()[0] >= 9998:
        meta, scope = None, ("global", None)
    keys = suppression_keys(
        store,
        owner,
        meta["slot_key"] if meta else "*",
        scope,
        meta["condition_key"] if meta else "*",
        revocation_dir=revocation_dir,
    )
    from .revocation_log import record_revocation

    # Durable append precedes database erasure; restoring an older DB replays both.
    event = dict(
        kind="memory_suppression",
        owner_user_id=owner,
        target_id=keys[0],
        identity_aliases=keys[1:],
        min_version=int(now + SUPPRESSION_SECONDS),
        now_ns=int(now * 1_000_000_000),
    )
    if recorder is None:
        record_revocation(
            store.data_dir, revocation_dir=revocation_dir or store.revocation_dir, **event
        )
    else:
        recorder(**event)
    replay_suppression(
        db,
        dict(
            target_id=keys[0], identity_aliases=keys[1:], min_version=int(now + SUPPRESSION_SECONDS)
        ),
        now,
    )


def suppressed(store, db, owner, candidate, now):
    db.execute("DELETE FROM agent_memory_suppressions WHERE expires_at<=?", (now,))
    # Never evict a live rejection to make room for another write.
    if db.execute("SELECT count(*) FROM agent_memory_suppressions").fetchone()[0] >= 10000:
        return True
    for slot, scope, condition in (
        (candidate.slot, (candidate.scope, candidate.study_id), candidate.condition),
        ("*", ("global", None), "*"),
    ):
        keys = suppression_keys(store, owner, slot, scope, condition)
        if db.execute(
            "SELECT 1 FROM agent_memory_suppressions WHERE slot_hmac=? AND scope_hmac=? AND condition_hmac=? AND expires_at>?",
            (*keys, now),
        ).fetchone():
            return True
    return False


def migrate_proposals(store, owner, *, now):
    with store.transaction(owner) as db:
        if db.execute("SELECT proposals_migrated FROM agent_memory_schema").fetchone()[0]:
            return
        for row in db.execute(
            "SELECT memory_id FROM agent_memories WHERE state='proposed'"
        ).fetchall():
            erase_memory(store, db, owner, row[0], now=now)
        db.execute("UPDATE agent_memory_schema SET proposals_migrated=1")


def meta_readable(db, memory_id, study_id=None, *, management=False):
    row = db.execute("SELECT * FROM agent_memory_meta WHERE memory_id=?", (memory_id,)).fetchone()
    if row is None:
        memory = db.execute(
            "SELECT write_policy FROM agent_memories WHERE memory_id=?", (memory_id,)
        ).fetchone()
        return memory is not None and memory[0] == "legacy"
    if not management and (
        row["evidence_status"] == "conflicted"
        or row["scope"] == "study"
        and row["study_id"] != study_id
    ):
        return False
    if row["kind"] == "research_finding" and row["evidence_status"] == "source_supported":
        manifest = json.loads(row["evidence_manifest_json"])
        from ..agent_runtime.memory_policy import claim_context_manifest

        if manifest.get("support_schema") != 2 or claim_context_manifest(
            db, manifest["sources"]
        ) != manifest.get("context"):
            return False
        node = db.execute(
            "SELECT body FROM kb_nodes WHERE node_id=?", (manifest["node_id"],)
        ).fetchone()
        if node is None or hashlib.sha256(node[0].encode()).hexdigest() != manifest["node_hash"]:
            return False
        for expected in manifest["sources"]:
            source = db.execute(
                "SELECT * FROM kb_sources WHERE source_key=?", (expected["source_key"],)
            ).fetchone()
            if source is None or any(source[k] != v for k, v in expected.items()):
                return False
    return True


def _quarantine_conflict(service, state, db, heads, refs, group, now):
    """Reject a known single-sided result even when its counterpart cannot fit."""
    changed = False
    for head in heads:
        if head["evidence_status"] == "conflicted" and head["conflict_group"] == group:
            continue
        db.execute(
            "UPDATE agent_memory_meta SET evidence_status='conflicted',conflict_group=? WHERE memory_id=?",
            (group, head["memory_id"]),
        )
        db.execute(
            "UPDATE agent_memories SET version=version+1,updated_at=? WHERE memory_id=?",
            (now, head["memory_id"]),
        )
        service.journal.append(
            state.owner_user_id,
            state.turn_id,
            "memory.updated",
            dict(memoryId=head["memory_id"], version=head["version"] + 1, operation="updated"),
            source_ids=refs,
            _memory_completion=True,
        )
        changed = True
    return changed


def commit_auto_candidates(service, state, validated_batch):
    """Internal typed commit inside the caller's completed-turn transaction."""
    from ..agent_runtime.memory_policy import Candidate, safe_text
    from .history_refs import history_ref

    if (
        not isinstance(validated_batch, tuple)
        or len(validated_batch) > 2
        or any(type(c) is not Candidate for c in validated_batch)
    ):
        raise ValueError("validated_memory_batch_required")
    owner, store, now = state.owner_user_id, service.kb_store, service.clock()
    count, superseded = 0, []
    with store.transaction(owner) as db:
        turn_order = db.execute(
            "SELECT rowid FROM agent_turns WHERE turn_id=? AND state='completed'", (state.turn_id,)
        ).fetchone()
        if turn_order is None:
            raise ValueError("completed_turn_required")
        for candidate in validated_batch:
            if not safe_text(candidate.body) or suppressed(store, db, owner, candidate, now):
                continue
            refs = set(candidate.refs)
            over_capacity = False
            if candidate.kind == "research_finding":
                manifest = json.loads(candidate.manifest_json)
                from ..agent_runtime.memory_policy import claim_context_manifest

                if manifest.get("support_schema") != 2 or claim_context_manifest(
                    db, manifest["sources"]
                ) != manifest.get("context"):
                    continue
                node = db.execute(
                    "SELECT body FROM kb_nodes WHERE node_id=?", (manifest["node_id"],)
                ).fetchone()
                message = db.execute(
                    "SELECT * FROM agent_messages WHERE message_id=?",
                    (manifest["answer_message_id"],),
                ).fetchone()
                if (
                    node is None
                    or message is None
                    or hashlib.sha256(node[0].encode()).hexdigest() != manifest["node_hash"]
                    or hashlib.sha256(message["body"].encode()).hexdigest()
                    != manifest["answer_hash"]
                ):
                    continue
                valid = True
                for expected in manifest["sources"]:
                    source = db.execute(
                        "SELECT * FROM kb_sources WHERE source_key=?", (expected["source_key"],)
                    ).fetchone()
                    if (
                        source is None
                        or any(source[k] != v for k, v in expected.items())
                        or source["readable_until"] <= now
                    ):
                        valid = False
                    total = db.execute(
                        "SELECT COALESCE(sum(length(m.body)),0) FROM agent_memories m JOIN agent_memory_meta x USING(memory_id) WHERE m.state='committed' AND x.kind='research_finding' AND EXISTS (SELECT 1 FROM agent_source_refs r JOIN kb_sources s ON s.source_key=r.source_id WHERE r.target_type='memory' AND r.target_id=m.memory_id AND s.source_type='report' AND s.source_id=?)",
                        (expected["source_id"],),
                    ).fetchone()[0]
                    if total + len(candidate.body) > MAX_REPORT_MEMORY_CHARS:
                        over_capacity = True
                if not valid:
                    continue
                refs.add(history_ref(db, message))
            refs, _ = service.verify_sources(state, refs, db=db)
            if candidate.scope == "global" and any(
                db.execute(
                    "SELECT 1 FROM kb_sources WHERE source_key=? AND (source_type IN ('report','note','notes') OR study_id IS NOT NULL)",
                    (ref,),
                ).fetchone()
                or ref.startswith(("note:", "memory:"))
                for ref in refs
            ):
                continue
            heads = db.execute(
                "SELECT m.*,x.* FROM agent_memories m JOIN agent_memory_meta x USING(memory_id) WHERE m.state='committed' AND x.scope=? AND x.study_id IS ? AND x.slot_key=? AND x.condition_key=?",
                (candidate.scope, candidate.study_id, candidate.slot, candidate.condition),
            ).fetchall()
            conflict = (
                "conflict:"
                + hashlib.sha256(
                    json.dumps([candidate.study_id, candidate.slot, candidate.condition]).encode()
                ).hexdigest()
                if candidate.kind == "research_finding"
                and any(
                    h["lineage_key"] != candidate.lineage and h["body"] != candidate.body
                    for h in heads
                )
                else None
            )
            if over_capacity or any(
                h["manual_lock"] or h["turn_order"] > turn_order[0] or h["body"] == candidate.body
                for h in heads
            ):
                if conflict and _quarantine_conflict(
                    service, state, db, heads, refs, conflict, now
                ):
                    count += 1
                continue
            previous = next((h for h in heads if h["lineage_key"] == candidate.lineage), None)
            if previous and not candidate.replace:
                if candidate.kind != "research_finding":
                    continue
                old_versions = [
                    s["source_version"]
                    for s in json.loads(previous["evidence_manifest_json"])["sources"]
                ]
                new_versions = [
                    s["source_version"] for s in json.loads(candidate.manifest_json)["sources"]
                ]
                if (
                    not all(str(v).isdigit() for v in old_versions + new_versions)
                    or len(old_versions) != len(new_versions)
                    or not all(int(a) > int(b) for a, b in zip(new_versions, old_versions))
                ):
                    continue
            if previous and (
                "memory:" + previous["memory_id"] in refs or previous["memory_id"] in refs
            ):
                continue
            # Durable deletion cannot be rolled back. Never revoke evidence used
            # by this successful answer, including transitive history sources.
            if previous and "memory:" + previous["memory_id"] in state.source_ids:
                continue
            service.journal.materialize_history_sources(owner, db, refs)
            if previous:
                superseded.append(previous["memory_id"])
            identity = store.propose_memory(
                owner, state.session_id, candidate.body, source_ids=refs, now=now
            )
            service.journal.persist_refs(
                owner, db, refs, "memory", identity, session_id=state.session_id
            )
            row = db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (identity,)
            ).fetchone()
            store._commit_memory(db, row, now, None)
            db.execute(
                "UPDATE agent_memories SET write_policy='silent_auto_v2' WHERE memory_id=?",
                (identity,),
            )
            if conflict:
                _quarantine_conflict(service, state, db, heads, refs, conflict, now)
            db.execute(
                "INSERT INTO agent_memory_meta VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    candidate.kind,
                    candidate.scope,
                    candidate.study_id,
                    candidate.slot,
                    candidate.condition,
                    candidate.lineage,
                    state.turn_id,
                    f"{state.turn_id}:assistant"
                    if candidate.kind == "research_finding"
                    else f"{state.turn_id}:user",
                    turn_order[0],
                    "silent_auto_v2",
                    POLICY,
                    candidate.manifest_json,
                    "conflicted"
                    if conflict
                    else "source_supported"
                    if candidate.kind == "research_finding"
                    else "not_applicable",
                    conflict,
                    previous["memory_id"] if previous else None,
                    "auto",
                    0,
                ),
            )
            if previous:
                db.execute(
                    "UPDATE agent_memories SET version=? WHERE memory_id=?",
                    (previous["version"] + 1, identity),
                )
            version = previous["version"] + 1 if previous else 1
            service.journal.append(
                owner,
                state.turn_id,
                "memory.updated",
                dict(memoryId=identity, version=version, operation="created"),
                source_ids=refs,
                _memory_completion=True,
            )
            count += 1
        db.execute(
            "UPDATE agent_memory_runs SET status='completed',accepted_count=? WHERE turn_id=?",
            (count, state.turn_id),
        )
    return tuple(superseded)


def replace_manual(store, db, owner, row, meta, text, now, *, erase):
    """New identity, same authority, manual lock; old derivations are revoked."""
    sources = json.loads(row["source_refs_json"])
    values = dict(meta)
    identity = store.propose_memory(owner, row["session_id"], text, source_ids=sources, now=now)
    db.execute(
        "UPDATE agent_memories SET version=? WHERE memory_id=?", (row["version"] + 1, identity)
    )
    current = db.execute("SELECT * FROM agent_memories WHERE memory_id=?", (identity,)).fetchone()
    store._commit_memory(db, current, now, None)
    db.execute(
        "UPDATE agent_memories SET write_policy='silent_auto_v2' WHERE memory_id=?", (identity,)
    )
    values.update(
        memory_id=identity,
        supersedes_id=row["memory_id"],
        update_origin="manual",
        manual_lock=1,
        evidence_status="manual",
        evidence_manifest_json="{}",
        conflict_group=None,
    )
    db.execute(
        "INSERT INTO agent_memory_meta("
        + ",".join(values)
        + ") VALUES("
        + ",".join("?" for _ in values)
        + ")",
        tuple(values.values()),
    )
    erase()
    return identity


def erase_memory(store, db, owner, memory_id, *, now, record=None, note_changed=None):
    if record is None:

        def record(*, kind, owner_user_id, target_id):
            store._record_revocation(owner_user_id, kind, target_id)

    # Resolve the entire provenance closure before removing any edge. Both
    # source keys and external source identities may name the same source.
    identities = {memory_id, "memory:" + memory_id}
    memories = {memory_id}
    sources = db.execute("SELECT * FROM kb_sources").fetchall()
    refs = db.execute("SELECT * FROM agent_source_refs").fetchall()
    while True:
        previous = (len(identities), len(memories))
        for source in sources:
            if source["source_key"] in identities or source["source_id"] in identities:
                identities.update((source["source_key"], source["source_id"]))
        for ref in refs:
            if ref["source_id"] not in identities:
                continue
            if ref["target_type"] == "source":
                identities.add(ref["target_id"])
            elif ref["target_type"] == "memory":
                memories.add(ref["target_id"])
                identities.update((ref["target_id"], "memory:" + ref["target_id"]))
        if previous == (len(identities), len(memories)):
            break
    nodes = {
        row["node_id"]
        for row in db.execute("SELECT node_id,source_id,memory_id FROM kb_nodes")
        if row["source_id"] in identities or row["memory_id"] in memories
    }
    nodes.update(
        ref["target_id"]
        for ref in refs
        if ref["source_id"] in identities and ref["target_type"] == "node"
    )
    for identity in sorted(memories):
        record(kind="memory", owner_user_id=owner, target_id=identity)
    for node_id in sorted(nodes):
        record(kind="kb_node", owner_user_id=owner, target_id=node_id)
    for identity in sorted(memories):
        store._undo_memory(db, identity, now)
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app=?", ("@memory-v1:meta:" + identity,)
        )
    store._delete_nodes(db, nodes)
    # Notes can also reference derived sources; preserve their wire tombstone
    # before removing the row holding its foreign key to the erased source.
    for note in db.execute("SELECT * FROM highlight_notes").fetchall():
        if note["source_id"] in identities:
            store.delete_highlight_note(
                owner,
                note["note_id"],
                version=min(note["version"] + 1, (2**53 - 1)),
                now=now,
                retention_delete=True,
            )
            if note_changed is not None:
                note_changed(db, note["source_app"], note["external_note_id"])
            else:
                from .revocation_log import _scrub_note

                _scrub_note(store, db, note["note_id"], now, min(note["version"] + 1, 2**53 - 1))
            db.execute("DELETE FROM highlight_notes WHERE note_id=?", (note["note_id"],))
    for source in sources:
        if source["source_key"] not in identities:
            continue
        tombstone_ids = {source["source_id"]}
        if source["source_type"] != "memory":
            tombstone_ids.add(source["source_key"])
        for identity in tombstone_ids:
            db.execute(
                "INSERT INTO kb_tombstones VALUES(?,?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
                (source["source_type"], identity, now),
            )
    for identity in identities:
        db.execute(
            "DELETE FROM agent_source_refs WHERE source_id=? OR (target_type='source' AND target_id=?)",
            (identity, identity),
        )
    for identity in identities:
        db.execute("DELETE FROM kb_sources WHERE source_key=?", (identity,))
        db.execute(
            "UPDATE kb_ingest_outbox SET state='cancelled',error_code='source_deleted' WHERE source_id=? AND state IN ('pending','running')",
            (identity,),
        )
    store._bump(db, generation=True)
    db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")
