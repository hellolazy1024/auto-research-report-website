"""Leased, content-free outbox delivery into owner-private deterministic indexes."""

import asyncio
import json
import math
import os
import threading
from time import time

from ..agent_storage.cold_retention import (
    _cold_directory,
    _cold_operations_lock,
    _reconcile_rewrites,
    _remove_unreferenced_archives,
    apply_report_cold_archive,
    purge_deleted_report,
    replay_private_deletion_journal,
)
from ..agent_storage.control_schema import SAFE_ERROR_CODES
from ..agent_storage.user_kb_store import (
    SourceArchivedError,
    SourceDeletedError,
    VersionConflictError,
    _derived_sources,
    _linked_node_ids,
    _rebuild_fts,
    _source_ancestors,
    _valid_cutoff,
    private_user_directory,
    validate_strict_user_id,
)
from ..research.publication import _enqueue_catalog_outbox, _outbox_source_version
from ..retrieval.tree_builder import build_notes_tree, build_report_tree, build_session_tree

_OPERATIONS = {
    "report_ready": "upsert",
    "source_deleted": "delete",
    "source_expired": "expire",
    "account_deleted": "delete",
}


class AgentOutboxWorker:
    def __init__(
        self,
        control_store,
        kb_store,
        research_store,
        *,
        clock=time,
        lease_seconds=30,
        retry_backoff_seconds=5,
        max_backoff_seconds=300,
        max_report_bytes=16 * 1024 * 1024,
        max_retries=5,
    ):
        for value in (lease_seconds, retry_backoff_seconds, max_backoff_seconds, max_report_bytes):
            if type(value) is not int or value < 1:
                raise ValueError("positive worker limits required")
        self.control_store, self.kb_store, self.research_store = (
            control_store,
            kb_store,
            research_store,
        )
        self.clock, self.lease_seconds = clock, lease_seconds
        self.retry_backoff_seconds, self.max_backoff_seconds = (
            retry_backoff_seconds,
            max_backoff_seconds,
        )
        if type(max_retries) is not int or not 1 <= max_retries <= 100:
            raise ValueError("invalid outbox retry limit")
        self.max_retries = max_retries
        self._health_lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._health = dict(
            running=False,
            last_tick_at=None,
            last_success_at=None,
            last_error_code=None,
            consecutive_failures=0,
            processed_total=0,
            retried_total=0,
            quarantined_total=0,
        )
        self.max_report_bytes = max_report_bytes
        self._before_publish_hook = None
        self._private_replays = {}

    def _exists(self, owner):
        try:
            with private_user_directory(self.kb_store.data_dir, owner) as directory:
                os.stat("agent_kb.sqlite3", dir_fd=directory, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def _replay_private(self, owner, *, force=False):
        try:
            with private_user_directory(self.kb_store.data_dir, owner) as directory:
                journal = os.stat(
                    "private-deletions.jsonl", dir_fd=directory, follow_symlinks=False
                )
                database = os.stat("agent_kb.sqlite3", dir_fd=directory, follow_symlinks=False)
                identity = (
                    database.st_dev,
                    database.st_ino,
                    journal.st_dev,
                    journal.st_ino,
                    journal.st_size,
                    journal.st_mtime_ns,
                    journal.st_ctime_ns,
                )
        except FileNotFoundError:
            return
        # Replay before each ingest, including restored databases. During that
        # ingest, stat rechecks avoid replay itself invalidating its generation
        # fence; a new journal snapshot always requires another full replay.
        if force or self._private_replays.get(owner) != identity:
            replay_private_deletion_journal(self.kb_store, owner)
            self._private_replays[owner] = identity

    def _replay_control(self):
        replay = getattr(self.research_store, "replay_deletions", None)
        if callable(replay):
            replay()

    def _account_deleted(self, owner):
        with self.control_store.connection() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM wb_agent_outbox WHERE owner_user_id=? AND kind='account_deleted' LIMIT 1",
                    (owner,),
                ).fetchone()
            )

    @staticmethod
    def _blocked(db, owner, kind, identity):
        return bool(
            db.execute(
                "SELECT 1 FROM kb_tombstones WHERE permanently_blocked=1 AND ((source_type=? AND source_id=?) OR (source_type='account' AND source_id=?))",
                (kind, identity, owner),
            ).fetchone()
            or db.execute(
                "SELECT 1 FROM kb_sources WHERE source_type=? AND source_id=? AND state IN ('deleted','blocked')",
                (kind, identity),
            ).fetchone()
        )

    def _report_state(self, owner, report_id):
        with self.control_store.connection() as db:
            row = db.execute(
                "SELECT * FROM wb_research_reports WHERE report_id=?", (report_id,)
            ).fetchone()
            row = dict(row) if row else None
            facts = db.execute(
                "SELECT * FROM wb_research_tombstones WHERE kind IN ('job','report') AND object_id=?",
                (report_id,),
            ).fetchall()
            study_id = row["study_id"] if row else facts[0]["study_id"] if facts else None
            tombstone = db.execute(
                "SELECT 1 FROM wb_research_tombstones WHERE kind='study' AND object_id=? AND reason!='expired'",
                (study_id,),
            ).fetchone()
        expired = [f for f in facts if f["reason"] == "expired" and f["owner_user_id"] == owner]
        deleted = bool(
            tombstone
            or any(f["reason"] != "expired" or f["owner_user_id"] != owner for f in facts)
            or row
            and (
                row["owner_user_id"] != owner
                or row["delete_requested_at"] is not None
                and not expired
            )
        )
        if expired and not deleted:
            # An expiry-only purge removes original artifacts, not retained user
            # notes/summaries. Its durable fact survives removal of the catalog row.
            cutoff = min(f["deleted_at"] for f in expired)
            if row and _valid_cutoff(row["user_readable_until"]):
                cutoff = min(cutoff, row["user_readable_until"])
            row = {**(row or {}), "user_readable_until": cutoff, "content_state": "archived"}
        return row, deleted

    def _mark(self, event, state, error_code=None):
        if error_code not in SAFE_ERROR_CODES:
            error_code = "internal_error"
        with self.kb_store.transaction(event["owner_user_id"]) as db:
            db.execute(
                "UPDATE kb_ingest_outbox SET state=?,error_code=? WHERE event_id=?",
                (state, error_code, event["event_key"]),
            )

    def _prepare(self, event):
        with self.kb_store.transaction(event["owner_user_id"]) as db:
            old = db.execute(
                "SELECT state FROM kb_ingest_outbox WHERE event_id=?", (event["event_key"],)
            ).fetchone()
            if old and (
                old[0] == "done" or event["kind"] == "report_ready" and old[0] == "cancelled"
            ):
                return False
            db.execute(
                "INSERT INTO kb_ingest_outbox(event_id,source_id,source_version,kb_generation,operation,state,created_at) VALUES(?,?,?,?,?,'running',?) ON CONFLICT(event_id) DO UPDATE SET state='running',error_code=NULL",
                (
                    event["event_key"],
                    event["source_id"],
                    event["source_version"],
                    event["kb_generation"],
                    _OPERATIONS[event["kind"]],
                    self.clock(),
                ),
            )
            return True

    def _defer(self, event, cutoff):
        # Claim increments attempts to fence crashes. A successfully scheduled
        # expiry is not a failed execution: refund that claim atomically with
        # releasing its lease, so even max_retries=1 can wait until the cutoff.
        with self.control_store.transaction() as db:
            changed = db.execute(
                "UPDATE wb_agent_outbox SET state='pending',attempts=MAX(0,attempts-1),"
                "lease_token=NULL,lease_until=NULL,next_at=?,error_code='source_archived' "
                "WHERE event_id=? AND lease_token=? AND state='running'",
                (cutoff, event["event_id"], event["lease_token"]),
            ).rowcount
        if changed:
            self._mark(event, "pending", "source_archived")

    def _retry(self, event, error_code, *, next_at=None):
        if error_code not in SAFE_ERROR_CODES:
            error_code = "internal_error"
        if next_at is None:
            # Bound exponent before evaluating a potentially ancient retry count.
            steps = min(max(0, event["attempts"] - 1), self.max_backoff_seconds.bit_length())
            next_at = self.clock() + min(
                self.max_backoff_seconds, self.retry_backoff_seconds * 2**steps
            )
        quarantined = event["attempts"] >= self.max_retries
        terminal_state = "done" if quarantined else "pending"
        marker = "quarantined:" + error_code if quarantined else error_code
        with self.control_store.transaction() as db:
            changed = db.execute(
                "UPDATE wb_agent_outbox SET state=?,lease_token=NULL,lease_until=NULL,next_at=?,error_code=? WHERE event_id=? AND lease_token=? AND state='running'",
                (terminal_state, next_at, marker, event["event_id"], event["lease_token"]),
            ).rowcount
        if changed:
            with self._health_lock:
                self._health["quarantined_total" if quarantined else "retried_total"] += 1
            try:
                owner = validate_strict_user_id(event["owner_user_id"])
                if self._exists(owner):
                    with self.kb_store.transaction(owner) as db:
                        db.execute(
                            "UPDATE kb_ingest_outbox SET state=?,error_code=? WHERE event_id=? AND state NOT IN ('done','cancelled')",
                            (
                                "cancelled" if quarantined else "pending",
                                error_code,
                                event["event_key"],
                            ),
                        )
            except Exception:
                # The durable control retry remains authoritative if private storage is down.
                pass
        return quarantined and bool(changed)

    def _run_once(self, limit=20):
        if type(limit) is not int or limit < 1:
            raise ValueError("positive limit required")
        result = {"claimed": 0, "acked": 0, "failed": 0, "skipped": 0, "results": []}
        for _ in range(limit):
            event = self.control_store.claim_agent_outbox(lease_seconds=self.lease_seconds)
            if event is None:
                break
            result["claimed"] += 1
            item = {"eventId": event["event_id"], "kind": event["kind"]}
            if event["attempts"] > self.max_retries:
                # Crash/reclaim attempts count too; never run a poisoned payload
                # again simply because the previous worker died before retry().
                self._retry(event, "internal_error")
                result["failed"] += 1
                item.update(state="quarantined", errorCode="internal_error")
                result["results"].append(item)
                continue
            try:
                owner = validate_strict_user_id(event["owner_user_id"])
                absent_account = event["kind"] == "account_deleted" and not self._exists(owner)
                account_deleted = event["kind"] != "account_deleted" and self._account_deleted(
                    owner
                )
                if account_deleted and self._exists(owner):
                    self._prepare(event)
                    self._delete_account(owner)
                    self._mark(event, "cancelled", "source_deleted")
                skipped = absent_account or account_deleted or not self._prepare(event)
                if not skipped:
                    if event["kind"] == "report_ready":
                        self._internalize_report(event)
                    elif event["kind"] == "source_deleted":
                        self._delete_source(
                            owner, event["source_type"], event["source_id"], self.clock()
                        )
                        self._mark(event, "done")
                    elif event["kind"] == "source_expired":
                        if not self._expire(event):
                            item["state"] = "pending"
                            result["skipped"] += 1
                            result["results"].append(item)
                            continue
                    elif event["kind"] == "account_deleted":
                        self._delete_account(owner)
                        self._mark(event, "done")
                    else:
                        raise ValueError("unsupported outbox kind")
                if event["kind"] == "report_ready" and not account_deleted:
                    # A crash can leave private 'done' before the postcheck/ACK.
                    # Reclaimed deliveries must still apply current lifecycle fences.
                    self._recheck_report(event)
                acked = self.control_store.ack_agent_outbox(event["event_id"], event["lease_token"])
                result["acked"] += int(acked)
                result["skipped"] += int(skipped)
                result["failed"] += int(not acked)
                item["state"] = "done" if acked else "lease_lost"
            except Exception as exc:
                code = getattr(exc, "code", "internal_error")
                code = code if code in SAFE_ERROR_CODES and code is not None else "internal_error"
                quarantined = self._retry(event, code)
                result["failed"] += 1
                item.update(state="quarantined" if quarantined else "pending", errorCode=code)
            result["results"].append(item)
        return result

    def set_running(self, running):
        with self._health_lock:
            self._health["running"] = bool(running)

    def record_failure(self):
        with self._health_lock:
            self._health["last_tick_at"] = self.clock()
            self._health["last_error_code"] = "internal_error"
            self._health["consecutive_failures"] += 1

    def run_once(self, limit=20):
        with self._run_lock:
            with self._health_lock:
                self._health["last_tick_at"] = self.clock()
            try:
                result = self._run_once(limit)
            except Exception:
                self.record_failure()
                raise
            with self._health_lock:
                self._health["processed_total"] += result["acked"]
                if result["failed"]:
                    self._health["last_error_code"] = "delivery_failed"
                    self._health["consecutive_failures"] += 1
                else:
                    self._health["last_success_at"] = self.clock()
                    self._health["last_error_code"] = None
                    self._health["consecutive_failures"] = 0
            return result

    def health(self):
        with self._health_lock:
            snapshot = dict(self._health)
        try:
            with self.control_store.connection() as db:
                row = db.execute(
                    "SELECT COUNT(*),MIN(created_at) FROM wb_agent_outbox WHERE state IN ('pending','running')"
                ).fetchone()
                quarantined = db.execute(
                    "SELECT COUNT(*) FROM wb_agent_outbox WHERE state='done' AND error_code LIKE 'quarantined:%'"
                ).fetchone()[0]
            age = max(0.0, self.clock() - row[1]) if row[1] is not None else 0.0
            snapshot.update(
                pending_count=row[0],
                quarantined_count=quarantined,
                oldest_pending_age_seconds=age,
                lag_seconds=age,
            )
        except Exception:
            snapshot.update(
                last_error_code="storage_unavailable",
                pending_count=None,
                quarantined_count=None,
                oldest_pending_age_seconds=None,
                lag_seconds=None,
            )
        return snapshot

    def _cancel_report(self, event, *, deleted):
        owner, identity, now = event["owner_user_id"], event["source_id"], self.clock()
        if deleted:
            purge_deleted_report(self.kb_store, owner, identity, now=now)
        else:
            row, deleted_now = self._report_state(owner, identity)
            if deleted_now:
                self._cancel_report(event, deleted=True)
                return
            cutoff = row["user_readable_until"] if row else None
            self._shorten_cutoff(owner, identity, cutoff)
            apply_report_cold_archive(self.kb_store, owner, identity, now=now)
        self._mark(event, "cancelled", "source_deleted" if deleted else "source_archived")

    def _shorten_cutoff(self, owner, identity, cutoff):
        with self.kb_store.transaction(owner) as db:
            source = db.execute(
                "SELECT readable_until FROM kb_sources WHERE source_type='report' AND source_id=? AND state NOT IN ('deleted','blocked')",
                (identity,),
            ).fetchone()
            if source is None:
                return None
            cutoff = (
                min(source[0], cutoff)
                if _valid_cutoff(source[0]) and _valid_cutoff(cutoff)
                else None
            )
            if source[0] != cutoff:
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_type='report' AND source_id=?",
                    (cutoff, identity),
                )
                self.kb_store._bump(db, generation=True)
            return cutoff

    def _report_available(self, event):
        row, deleted = self._report_state(event["owner_user_id"], event["source_id"])
        if deleted or row is None:
            self._cancel_report(event, deleted=True)
            return None
        cutoff = row["user_readable_until"]
        if not _valid_cutoff(cutoff) or self.clock() >= cutoff:
            self._cancel_report(event, deleted=False)
            return None
        if row["content_state"] != "ready":
            raise ValueError("report not ready")
        return row

    def _internalize_report(self, event):
        owner, report_id = event["owner_user_id"], event["source_id"]
        self._replay_control()
        row = self._report_available(event)
        if row is None:
            return
        if _outbox_source_version(row["report_version"]) != event["source_version"]:
            raise VersionConflictError("source version changed")
        self._replay_private(owner, force=True)
        with self.kb_store.connection(owner) as db:
            generation = db.execute(
                "SELECT kb_generation FROM agent_kb_meta WHERE singleton=1"
            ).fetchone()[0]
            blocked = self._blocked(db, owner, "report", report_id)
        if blocked:
            self._mark(event, "cancelled", "source_deleted")
            return
        with self.control_store.connection() as db:
            artifact = db.execute(
                "SELECT * FROM wb_research_artifacts WHERE report_id=? AND format='json' AND state='ready'",
                (report_id,),
            ).fetchone()
            if artifact is None or not 0 < artifact["byte_length"] <= self.max_report_bytes:
                raise ValueError("report artifact unavailable")
            artifact = dict(artifact)
        with self.research_store.files.open(
            artifact["storage_key"],
            {"bytes": artifact["byte_length"], "sha256": artifact["sha256"]},
            report_id=report_id,
            fmt="json",
            verify=True,
            strict=self.research_store.config.strict_artifact_verification,
        ) as stream:
            raw = stream.read(self.max_report_bytes + 1)
        if len(raw) > self.max_report_bytes:
            raise ValueError("report artifact exceeds limit")
        data = json.loads(raw)
        tree = build_report_tree(
            data,
            report_id=report_id,
            report_version=str(row["report_version"]),
            study_id=row["study_id"],
            space_id=f"space:report:{report_id}",
            space_title=row["study_name_snapshot"],
        )
        if self._before_publish_hook is not None:
            self._before_publish_hook(event, tree)
        self._replay_control()
        current = self._report_available(event)
        if current is None:
            return
        if current["report_version"] != row["report_version"]:
            raise VersionConflictError("source version changed")
        self._replay_private(owner)
        cutoff = min(row["user_readable_until"], current["user_readable_until"])
        try:
            with self.kb_store.transaction(owner) as db:
                if self._blocked(db, owner, "report", report_id):
                    raise SourceDeletedError()
                ingest = db.execute(
                    "SELECT state FROM kb_ingest_outbox WHERE event_id=?", (event["event_key"],)
                ).fetchone()
                if ingest is None or ingest[0] == "cancelled":
                    return
                self.kb_store._generation(db, generation)
                now = self.clock()
                if now >= cutoff:
                    raise SourceArchivedError()
                old = self.kb_store._live_source(db, report_id)
                self.kb_store.upsert_kb_source(
                    owner,
                    source_key=report_id,
                    source_id=report_id,
                    source_type="report",
                    source_version=str(row["report_version"]),
                    study_id=row["study_id"],
                    title=tree.at_level(1)[0].title[:256],
                    readable_until=cutoff,
                    expected_kb_generation=generation,
                    expected_source_version=old["source_version"] if old else None,
                    now=now,
                )
                self._publish_nodes(db, tree, report_id, now=now)
                self.kb_store._bump(db)
                db.execute(
                    "UPDATE kb_ingest_outbox SET state='done',error_code=NULL WHERE event_id=?",
                    (event["event_key"],),
                )
        except SourceDeletedError:
            self._cancel_report(event, deleted=True)
            return
        except SourceArchivedError:
            self._cancel_report(event, deleted=False)
            return

    def _recheck_report(self, event):
        owner, report_id = event["owner_user_id"], event["source_id"]
        # Deletion/cutoff changes can commit between the control read and private COMMIT.
        if self._account_deleted(owner):
            self._delete_account(owner)
            self._mark(event, "cancelled", "source_deleted")
            return
        self._replay_control()
        self._replay_private(owner)
        current = self._report_available(event)
        if current is None:
            return
        cutoff = self._shorten_cutoff(owner, report_id, current["user_readable_until"])
        with self.kb_store.connection(owner) as db:
            blocked = self._blocked(db, owner, "report", report_id)
        if blocked:
            self._cancel_report(event, deleted=True)
        elif not _valid_cutoff(cutoff) or self.clock() >= cutoff:
            self._cancel_report(event, deleted=False)

    def _publish_nodes(
        self, db, tree, source_key, *, now, session_id=None, note_id=None, source_refs=()
    ):
        # Report tree source_ids name external evidence, not owner KB source keys.
        # The report itself is their lifecycle authority. Session/note refs below
        # come only from persisted private provenance, never inferred citations.
        old = [
            r[0]
            for r in db.execute(
                "SELECT node_id FROM kb_nodes WHERE source_id=? AND memory_id IS NULL AND note_id IS ? AND node_id LIKE 'kb:%' AND retention_class NOT IN ('user_summary','user_note')",
                (source_key, note_id),
            )
        ]
        if note_id is not None:
            old = [
                r[0]
                for r in db.execute(
                    "SELECT node_id FROM kb_nodes WHERE note_id=? AND kind!='notes_wire_metadata'",
                    (note_id,),
                )
            ]
        stale = set(old) - {node.node_id for node in tree.nodes}
        for identity in stale:
            # A user node may refer to an old generated parent; do not cascade it.
            db.execute(
                "UPDATE kb_nodes SET parent_id=NULL WHERE parent_id=(SELECT id FROM kb_nodes WHERE node_id=?)",
                (identity,),
            )
        self.kb_store._delete_nodes(db, stale)
        for node in sorted(tree.nodes, key=lambda n: n.level):
            self.kb_store._node(
                db,
                node.node_id,
                source_key,
                level=node.level,
                kind=node.node_kind,
                retention_class=node.retention_class,
                title=node.title,
                body=node.body,
                study_id=node.study_id,
                session_id=session_id,
                note_id=note_id,
                parent_node_id=node.parent_id,
                source_refs=source_refs,
                now=now,
            )
        return len(tree.nodes)

    def _expire(self, event):
        owner, identity = event["owner_user_id"], event["source_id"]
        if event["source_type"] == "report":
            self._replay_control()
            self._replay_private(owner, force=True)
            row, deleted = self._report_state(owner, identity)
            with self.kb_store.connection(owner) as db:
                deleted |= self._blocked(db, owner, "report", identity)
                private = db.execute(
                    "SELECT readable_until FROM kb_sources WHERE source_type='report' AND source_id=?",
                    (identity,),
                ).fetchone()
            if deleted:
                purge_deleted_report(self.kb_store, owner, identity, now=self.clock())
            else:
                cutoff = row["user_readable_until"] if row else private[0] if private else None
                cutoff = self._shorten_cutoff(owner, identity, cutoff) if private else cutoff
                if _valid_cutoff(cutoff) and self.clock() < cutoff:
                    self._defer(event, cutoff)
                    return False
                # A restored private cutoff must never extend the authoritative one.
                self._shorten_cutoff(owner, identity, cutoff)
                apply_report_cold_archive(self.kb_store, owner, identity, now=self.clock())
                _, deleted = self._report_state(owner, identity)
                if deleted:
                    purge_deleted_report(self.kb_store, owner, identity, now=self.clock())
        self._mark(event, "done")
        return True

    def _delete_source(self, owner, kind, identity, now):
        if kind == "report":
            purge_deleted_report(self.kb_store, owner, identity, now=now)
            return
        if kind not in {"session", "note", "memory"}:
            raise ValueError("unsupported source type")
        # Hold the established cold lock before removing a session's archive.
        with self.kb_store.connection(owner), _cold_operations_lock(self.kb_store, owner):
            _reconcile_rewrites(self.kb_store, owner)
            with self.kb_store.transaction(owner) as db:
                db.execute(
                    "INSERT INTO kb_tombstones VALUES(?,?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
                    (kind, identity, now),
                )
                sources = [
                    r[0]
                    for r in db.execute(
                        "SELECT source_key FROM kb_sources WHERE source_type=? AND source_id=?",
                        (kind, identity),
                    )
                ]
                for key in sources:
                    derived = _derived_sources(db, key)
                    self.kb_store._delete_nodes(db, _linked_node_ids(db, key))
                    for child in derived:
                        source = db.execute(
                            "SELECT source_type,source_id FROM kb_sources WHERE source_key=?",
                            (child,),
                        ).fetchone()
                        db.execute(
                            "INSERT INTO kb_tombstones VALUES(?,?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
                            (*source, now),
                        )
                        db.execute(
                            "UPDATE kb_sources SET state='deleted',title='',updated_at=? WHERE source_key=?",
                            (now, child),
                        )
                if kind == "memory":
                    self.kb_store._undo_memory(db, identity, now)
                elif kind == "note":
                    note = db.execute(
                        "SELECT version FROM highlight_notes WHERE note_id=?", (identity,)
                    ).fetchone()
                    self.kb_store.delete_highlight_note(
                        owner, identity, version=note[0] + 1 if note else 1, now=now
                    )
                else:
                    session = db.execute(
                        "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?",
                        (identity,),
                    ).fetchone()
                    if session and session[0]:
                        with _cold_directory(self.kb_store, owner, session[0]) as (
                            directory,
                            filename,
                        ):
                            try:
                                os.unlink(filename, dir_fd=directory)
                                os.fsync(directory)
                            except FileNotFoundError:
                                pass
                    for memory in db.execute(
                        "SELECT memory_id FROM agent_memories WHERE session_id=?", (identity,)
                    ).fetchall():
                        self.kb_store._undo_memory(db, memory[0], now)
                    self.kb_store._delete_nodes(
                        db,
                        [
                            r[0]
                            for r in db.execute(
                                "SELECT node_id FROM kb_nodes WHERE session_id=?", (identity,)
                            )
                        ],
                    )
                    db.execute("DELETE FROM agent_messages WHERE session_id=?", (identity,))
                    db.execute("DELETE FROM agent_turns WHERE session_id=?", (identity,))
                    db.execute(
                        "UPDATE agent_sessions SET title='',summary='',notepad_json='{}',deleted_at=COALESCE(deleted_at,?),cold_storage_key=NULL,cold_sha256=NULL WHERE session_id=?",
                        (now, identity),
                    )
                db.execute(
                    "UPDATE kb_ingest_outbox SET state='cancelled',error_code='source_deleted' WHERE source_id=? AND operation='upsert'",
                    (identity,),
                )
                _rebuild_fts(db)
                self.kb_store._bump(db, generation=True)

    def _delete_account(self, owner):
        now = self.clock()
        # A persistent account fence also rejects late report_ready deliveries.
        with self.kb_store.transaction(owner) as db:
            db.execute(
                "INSERT OR IGNORE INTO kb_tombstones VALUES('account',?,1,1,?)", (owner, now)
            )
            reports = [
                r[0]
                for r in db.execute("SELECT source_id FROM kb_sources WHERE source_type='report'")
            ]
            self.kb_store._bump(db, generation=True)
        for report in reports:
            purge_deleted_report(self.kb_store, owner, report, now=now)
        with self.kb_store.connection(owner), _cold_operations_lock(self.kb_store, owner):
            _reconcile_rewrites(self.kb_store, owner)
            with self.kb_store.transaction(owner) as db:
                for kind, table, column in (
                    ("session", "agent_sessions", "session_id"),
                    ("note", "highlight_notes", "note_id"),
                    ("memory", "agent_memories", "memory_id"),
                ):
                    db.execute(
                        f"INSERT OR IGNORE INTO kb_tombstones SELECT ?,{column},1,1,? FROM {table}",
                        (kind, now),
                    )
                db.execute(
                    "INSERT OR IGNORE INTO kb_tombstones SELECT source_type,source_id,1,1,? FROM kb_sources",
                    (now,),
                )
                self.kb_store._delete_nodes(
                    db, [r[0] for r in db.execute("SELECT node_id FROM kb_nodes")]
                )
                db.execute("DELETE FROM agent_source_refs")
                for table in (
                    "highlight_notes",
                    "agent_memories",
                    "agent_messages",
                    "agent_turns",
                    "agent_sessions",
                    "note_write_receipts",
                    "note_sync_cursors",
                ):
                    db.execute(f"DELETE FROM {table}")
                db.execute(
                    "UPDATE kb_sources SET state='deleted',title='',readable_until=NULL,updated_at=?",
                    (now,),
                )
                db.execute(
                    "UPDATE kb_ingest_outbox SET state='cancelled',error_code='source_deleted' WHERE operation='upsert'"
                )
                _rebuild_fts(db)
                self.kb_store._bump(db, generation=True)
            # With all pointers removed, the existing safe cleaner removes cold files.
            with self.kb_store.connection(owner) as db:
                _remove_unreferenced_archives(self.kb_store, owner, db)

    def _refresh_reports(self, owner, refs, now):
        """Apply control cutoff/deletion before constructing any session/note excerpt."""
        self._replay_control()
        self._replay_private(owner)
        with self.kb_store.connection(owner) as db:
            keys = _source_ancestors(db, refs)
            reports = [
                dict(r)
                for r in db.execute("SELECT * FROM kb_sources WHERE source_type='report'")
                if r["source_key"] in keys
            ]
        for source in reports:
            row, deleted = self._report_state(owner, source["source_id"])
            if deleted or row is None:
                purge_deleted_report(self.kb_store, owner, source["source_id"], now=now)
            else:
                cutoff = self._shorten_cutoff(
                    owner, source["source_id"], row["user_readable_until"]
                )
                if not _valid_cutoff(cutoff) or now >= cutoff:
                    apply_report_cold_archive(self.kb_store, owner, source["source_id"], now=now)

    def _post_internalize(self, owner, refs, now):
        if self._account_deleted(owner):
            self._delete_account(owner)
            return
        self._refresh_reports(owner, refs, now)

    def internalize_session(self, owner_user_id, session_id, *, now=None):
        use_clock = now is None
        owner, now = validate_strict_user_id(owner_user_id), self.clock() if now is None else now
        if self._account_deleted(owner):
            return 0
        self._replay_private(owner, force=True)
        with self.kb_store.connection(owner) as db:
            self.kb_store._session(db, session_id)
            refs = {
                r[0]
                for r in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
            }
            for row in db.execute(
                "SELECT source_refs_json FROM agent_messages WHERE session_id=?", (session_id,)
            ):
                refs.update(json.loads(row[0]))
        self._refresh_reports(owner, refs, now)
        with self.kb_store.transaction(owner) as db:
            if self._blocked(db, owner, "session", session_id):
                return 0
            now = self.clock() if use_clock else now
            session = dict(self.kb_store._session(db, session_id))
            # Messages may have arrived since the control-plane lifecycle check.
            # Carry their persisted provenance through publication and the postcheck.
            refs.update(
                r[0]
                for r in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
            )
            for message in db.execute(
                "SELECT source_refs_json FROM agent_messages WHERE session_id=?", (session_id,)
            ):
                refs.update(json.loads(message[0]))
            for ref in refs:
                try:
                    self.kb_store._source(db, ref, now, excerpt=True)
                except (SourceArchivedError, SourceDeletedError):
                    return 0
            messages = [
                {"body": r["body"], "role": r["role"]}
                for r in db.execute(
                    "SELECT * FROM agent_messages WHERE session_id=? ORDER BY created_at,message_id",
                    (session_id,),
                )
            ]
            tree = build_session_tree(
                {"session_id": session_id, "title": session["title"], "messages": messages},
                study_id=session["study_id"],
                space_id=f"space:session:{session_id}",
            )
            key = "session:" + session_id
            old = self.kb_store._live_source(db, key)
            self.kb_store.upsert_kb_source(
                owner,
                source_key=key,
                source_id=session_id,
                source_type="session",
                source_version=tree.at_level(1)[0].source_version,
                expected_source_version=old["source_version"] if old else None,
                study_id=session["study_id"],
                title=session["title"][:256],
                source_refs=refs,
                now=now,
            )
            count = self._publish_nodes(
                db, tree, key, now=now, session_id=session_id, source_refs=refs
            )
            self.kb_store._bump(db)
        self._post_internalize(owner, refs, self.clock() if use_clock else now)
        return count

    def internalize_notes(self, owner_user_id, *, study_id=None, now=None):
        use_clock = now is None
        owner, now = validate_strict_user_id(owner_user_id), self.clock() if now is None else now
        if self._account_deleted(owner):
            return 0
        self._replay_private(owner, force=True)
        with self.kb_store.connection(owner) as db:
            refs = {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT n.source_id FROM highlight_notes n JOIN kb_sources s ON s.source_key=n.source_id WHERE n.deleted_at IS NULL AND (? IS NULL OR s.study_id=?)",
                    (study_id, study_id),
                )
            }
        self._refresh_reports(owner, refs, now)
        count = 0
        with self.kb_store.transaction(owner) as db:
            now = self.clock() if use_clock else now
            notes = [
                dict(r)
                for r in db.execute(
                    "SELECT n.*,s.study_id FROM highlight_notes n JOIN kb_sources s ON s.source_key=n.source_id WHERE n.deleted_at IS NULL AND (? IS NULL OR s.study_id=?) ORDER BY n.created_at,n.note_id",
                    (study_id, study_id),
                )
            ]
            refs.update(note["source_id"] for note in notes)
            for note in notes:
                identity = note["note_id"]
                if self._blocked(db, owner, "note", identity):
                    continue
                try:
                    _, archived = self.kb_store._source(db, note["source_id"], now)
                except SourceDeletedError:
                    continue
                if archived:
                    note["highlight_text"] = ""
                # Any highlight has source provenance, even when its parent is not a report.
                note["report_id"] = note["report_id"] or note["source_id"]
                tree = build_notes_tree(
                    [note],
                    study_id=note["study_id"],
                    collection_id=identity,
                    space_id=f"space:note:{identity}",
                )
                key = "note:" + identity
                old = self.kb_store._live_source(db, key)
                self.kb_store.upsert_kb_source(
                    owner,
                    source_key=key,
                    source_id=identity,
                    source_type="note",
                    source_version=str(note["version"]),
                    study_id=note["study_id"],
                    expected_source_version=old["source_version"] if old else None,
                    source_refs=[note["source_id"]],
                    now=now,
                )
                count += self._publish_nodes(
                    db, tree, key, now=now, note_id=identity, source_refs=[note["source_id"]]
                )
            self.kb_store._bump(db)
        self._post_internalize(owner, refs, self.clock() if use_clock else now)
        return count

    def enqueue_expired_reports(self, *, limit=100):
        if type(limit) is not int or limit < 1:
            raise ValueError("positive limit required")
        now, count = self.clock(), 0
        with self.control_store.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_agent_outbox'"
            ).fetchone():
                return 0
            rows = db.execute(
                "SELECT * FROM wb_research_reports r WHERE delete_requested_at IS NULL AND user_readable_until<=? AND NOT EXISTS (SELECT 1 FROM wb_agent_outbox o WHERE o.event_key='source_expired:report:'||r.report_id) ORDER BY user_readable_until,report_id LIMIT ?",
                (now, limit),
            ).fetchall()
            for row in rows:
                before = db.total_changes
                _enqueue_catalog_outbox(
                    db,
                    row["owner_user_id"],
                    row["report_id"],
                    row["report_version"],
                    now,
                    kind="source_expired",
                    event_key=f"source_expired:report:{row['report_id']}",
                )
                count += int(db.total_changes > before)
            # Older expiry purges may have removed the catalog before v4 could
            # emit an event. The durable tombstone still identifies the source.
            tombstones = db.execute(
                """SELECT t.owner_user_id,t.object_id FROM wb_research_tombstones t
                WHERE t.kind='report' AND t.reason='expired'
                AND NOT EXISTS (
                    SELECT 1 FROM wb_research_tombstones d
                    WHERE d.owner_user_id=t.owner_user_id AND d.reason!='expired'
                    AND ((d.kind='study' AND d.object_id=t.study_id)
                         OR (d.kind IN ('job','report') AND d.object_id=t.object_id))
                )
                AND NOT EXISTS (
                    SELECT 1 FROM wb_agent_outbox o
                    WHERE o.event_key='source_expired:report:'||t.object_id
                )
                ORDER BY t.deleted_at,t.object_id LIMIT ?""",
                (limit - count,),
            ).fetchall()
            for tombstone in tombstones:
                before = db.total_changes
                _enqueue_catalog_outbox(
                    db,
                    tombstone["owner_user_id"],
                    tombstone["object_id"],
                    1,
                    now,
                    kind="source_expired",
                    event_key=f"source_expired:report:{tombstone['object_id']}",
                )
                count += int(db.total_changes > before)
        return count

    async def run_loop(self, *, interval_seconds=5.0, limit=20):
        if (
            type(interval_seconds) not in (int, float)
            or not math.isfinite(interval_seconds)
            or interval_seconds <= 0
        ):
            raise ValueError("positive finite interval required")
        if type(limit) is not int or limit < 1:
            raise ValueError("positive limit required")
        while True:
            # Cancellation waits for the bounded synchronous batch to release its handles.
            task = asyncio.create_task(asyncio.to_thread(self._tick, limit))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await task
                finally:
                    raise
            except Exception:
                # A failed database open must not kill maintenance permanently.
                pass
            await asyncio.sleep(interval_seconds)

    def _tick(self, limit):
        self.enqueue_expired_reports(limit=limit)
        return self.run_once(limit)
