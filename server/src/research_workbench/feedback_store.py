"""Persistent reader feedback. Authorization and canonical quotes come from the website."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from . import feedback_batches as batches
from . import feedback_recovery as recovery
from .public_content_source import SourceResolutionError

POSITIVE = {"clear", "well_supported"}
NEGATIVE = {"factual_error", "missing_condition", "citation_mismatch", "hard_to_follow", "other"}


class FeedbackError(ValueError):
    def __init__(self, status, code):
        self.status = status
        self.code = code
        super().__init__(code)


def validate_evaluation(rating, reason, note):
    if not isinstance(note, str) or len(note) > 4000:
        raise FeedbackError(422, "invalid_note")
    if rating == "helpful":
        valid = reason is None or reason in POSITIVE
    elif rating == "problem":
        valid = reason in NEGATIVE and (reason != "other" or bool(note.strip()))
    else:
        valid = False
    if not valid:
        raise FeedbackError(422, "invalid_reason")


SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, revision INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active','withdrawn')),
    source TEXT NOT NULL, snapshot TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_by_owner ON feedback(owner, updated, id);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT NOT NULL REFERENCES feedback(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL, rating TEXT NOT NULL, reason TEXT, note TEXT NOT NULL,
    time TEXT NOT NULL, PRIMARY KEY(id, revision)
);
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL, reviewer TEXT NOT NULL,
    result TEXT NOT NULL, internal_note TEXT NOT NULL, time TEXT NOT NULL,
    FOREIGN KEY(id,revision) REFERENCES versions(id,revision) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS creation_receipts (
    owner TEXT NOT NULL, request_key TEXT NOT NULL, digest TEXT, id TEXT NOT NULL UNIQUE,
    PRIMARY KEY(owner,request_key)
);
"""


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class FeedbackStore:
    def __init__(self, data_dir, revocation_dir=None, *, adopt_live_v1=False):
        data_dir = Path(data_dir)
        folder = recovery.private_folder(data_dir / "quality-feedback")
        self.path = folder / "feedback.sqlite3"
        # The workbench default is inside the data backup. Keep feedback's authority
        # outside that restore unit even when no separate operations volume is configured.
        revocations = Path(revocation_dir or data_dir / "revocations")
        if revocations.is_relative_to(data_dir):
            revocations = data_dir.with_name("." + data_dir.name + "-feedback-revocations")
        recovery.private_folder(revocations)
        self.journal = revocations / "feedback-revocations.sqlite3"
        initialized = data_dir / ".quality-feedback-initialized"
        if adopt_live_v1 and not initialized.is_file():
            raise ValueError("v1 migration requires an initialized live database")
        fresh = not self.path.exists() and not initialized.exists() and not self.journal.exists()
        recovery.private_database(self.path, create=fresh)
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db:
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            migrate = adopt_live_v1 and initialized.is_file() and version == 1
            if adopt_live_v1 and not migrate:
                raise ValueError("v1 migration requires an initialized live v1 database")
            if not fresh and version not in (2, 3, 4, 5, 6) and not migrate:
                raise ValueError("feedback requires verified offline v1 migration or recovery")
            recovery.private_database(self.journal, create=fresh or migrate)
            recovery.attach(db, self.journal)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            with db:
                if fresh:
                    for statement in SCHEMA.split(";"):
                        if statement.strip():
                            db.execute(statement)
                if fresh or migrate:
                    recovery.initialize(db)
                if migrate:
                    for row in db.execute("SELECT id FROM creation_receipts WHERE digest IS NULL"):
                        recovery.record(db, row["id"], "delete", None, None)
                    for row in db.execute("SELECT * FROM feedback WHERE state='withdrawn'"):
                        recovery.record(db, row["id"], "withdraw", row["revision"], row["updated"])
                recovery.verify(db, replay=True)
                if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                    for statement in batches.SCHEMA.split(";"):
                        if statement.strip():
                            db.execute(statement)
                    db.execute("PRAGMA user_version=3")
                if db.execute("PRAGMA user_version").fetchone()[0] == 3:
                    from .feedback_ai_results import install

                    install(db)
                    db.execute("PRAGMA user_version=4")
                if db.execute("PRAGMA user_version").fetchone()[0] == 4:
                    from .feedback_ai_cycle import install

                    install(db)
                    db.execute("PRAGMA user_version=5")
                if db.execute("PRAGMA user_version").fetchone()[0] == 5:
                    from .feedback_improvements import install

                    install(db)
                    db.execute("PRAGMA user_version=6")
        initialized.touch(mode=0o600, exist_ok=True)

    @contextmanager
    def transaction(self, *, write=False):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            recovery.attach(db, self.journal)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                recovery.verify(db)
                yield db

    def receipt(self, owner, key):
        with self.transaction() as db:
            row = db.execute(
                "SELECT id,digest FROM creation_receipts WHERE owner=? AND request_key=?",
                (owner, hashlib.sha256(key.encode()).hexdigest()),
            ).fetchone()
            if row is None:
                raise FeedbackError(404, "receipt_not_found")
            if row["digest"] is None:
                raise FeedbackError(410, "feedback_deleted")
            return {"id": row["id"], "revision": 1}

    @staticmethod
    def _receipt(db, owner, key, digest):
        row = db.execute(
            "SELECT * FROM creation_receipts WHERE owner=? AND request_key=?", (owner, key)
        ).fetchone()
        if row is None:
            return None
        if row["digest"] is None:
            raise FeedbackError(410, "feedback_deleted")
        if row["digest"] != digest:
            raise FeedbackError(409, "idempotency_conflict")
        return {"id": row["id"], "revision": 1}

    def create(self, owner, key, target, quote, rating, reason, note, resolver):
        validate_evaluation(rating, reason, note)
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise FeedbackError(422, "invalid_key")
        key = hashlib.sha256(key.encode()).hexdigest()
        digest = hashlib.sha256(encoded([target, quote, rating, reason, note]).encode()).hexdigest()
        with self.transaction() as db:
            prior = self._receipt(db, owner, key, digest)
            if prior:
                return prior
        snapshot = resolver.resolve(target, quote)
        with self.transaction(write=True) as db:
            prior = self._receipt(db, owner, key, digest)
            if prior:
                return prior
            now, fid = timestamp(), str(uuid4())
            db.execute(
                "INSERT INTO feedback VALUES (?,?,1,'active',?,?,?,?)",
                (fid, owner, snapshot["target"]["dailyReportId"], encoded(snapshot), now, now),
            )
            db.execute(
                "INSERT INTO versions VALUES (?,1,?,?,?,?)", (fid, rating, reason, note, now)
            )
            db.execute("INSERT INTO creation_receipts VALUES (?,?,?,?)", (owner, key, digest, fid))
            return {"id": fid, "revision": 1}

    @staticmethod
    def _entry(db, fid, owner=None):
        row = db.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone()
        if row is None or (owner is not None and row["owner"] != owner):
            raise FeedbackError(404, "not_found")
        return row

    @staticmethod
    def _check(row, revision, *, active=True):
        if row["revision"] != revision or (active and row["state"] != "active"):
            raise FeedbackError(409, "feedback_conflict")

    def change(
        self, owner, fid, revision, operation, *, rating=None, reason=None, note="", resolver=None
    ):
        if operation == "edit":
            with self.transaction() as db:
                previous = self._entry(db, fid, owner)
                self._check(previous, revision)
                snapshot = json.loads(previous["snapshot"])
            validate_evaluation(rating, reason, note)
            verified = resolver.resolve(snapshot["target"], snapshot["highlightText"])
            if verified != snapshot:
                raise FeedbackError(422, "source_changed")
        with self.transaction(write=True) as db:
            row = self._entry(db, fid, owner)
            self._check(row, revision, active=operation != "delete")
            if operation == "delete":
                recovery.record(db, fid, "delete", None, None)
                db.execute("DELETE FROM feedback WHERE id=?", (fid,))
                db.execute("UPDATE creation_receipts SET digest=NULL WHERE id=?", (fid,))
                return
            now = timestamp()
            if operation == "edit":
                self._clear_route(db, fid, revision)
                db.execute(
                    "INSERT INTO versions VALUES (?,?,?,?,?,?)",
                    (fid, revision + 1, rating, reason, note, now),
                )
                state = "active"
            elif operation == "withdraw":
                state = "withdrawn"
                recovery.record(db, fid, "withdraw", revision + 1, now)
                db.execute(
                    "INSERT INTO versions SELECT id,?,rating,reason,note,? FROM versions WHERE id=? AND revision=?",
                    (revision + 1, now, fid, revision),
                )
            else:
                raise ValueError("unknown feedback operation")
            db.execute(
                "UPDATE feedback SET revision=?,state=?,updated=? WHERE id=?",
                (revision + 1, state, now, fid),
            )
            return {"id": fid, "revision": revision + 1, "state": state}

    def assess(
        self,
        reviewer,
        fid,
        revision,
        status,
        result,
        internal_note,
        prior_decision,
        category="website",
        resolver=None,
    ):
        if not result.strip() or status not in {"needs_evidence", "accepted", "declined"}:
            raise FeedbackError(422, "invalid_assessment")
        with self.transaction(write=True) as db:
            row = self._entry(db, fid)
            self._check(row, revision)
            latest = db.execute(
                "SELECT COALESCE(MAX(rowid),0) FROM decisions WHERE id=? AND revision=?",
                (fid, revision),
            ).fetchone()[0]
            if latest != prior_decision:
                raise FeedbackError(409, "review_conflict")
            if category != "website":
                if status != "accepted" or category not in batches.CATEGORIES:
                    raise FeedbackError(422, "invalid_generation_route")
                rating = db.execute(
                    "SELECT rating FROM versions WHERE id=? AND revision=?", (fid, revision)
                ).fetchone()[0]
                if (rating == "helpful") != (category == "quality_example"):
                    raise FeedbackError(422, "invalid_generation_route")
                batches.verify(json.loads(row["snapshot"]), resolver)
            decision = db.execute(
                "INSERT INTO decisions VALUES (?,?,?,?,?,?,?)",
                (fid, revision, status, reviewer, result, internal_note, timestamp()),
            )

            self._clear_route(db, fid, revision)
            if category != "website":
                db.execute(
                    "INSERT INTO feedback_routes VALUES (?,?,?,?)",
                    (fid, revision, decision.lastrowid, category),
                )

    @staticmethod
    def _clear_route(db, fid, revision):
        removed = db.execute(
            "DELETE FROM feedback_routes WHERE id=? AND revision=?", (fid, revision)
        )
        if removed.rowcount:
            recovery.record(db, fid, "clear_route", revision, None)

    def freeze_batch(self, batch, resolver):
        with self.transaction() as db:
            if batches.exists(db, batch):
                return {"id": batch}
            rows = batches.pending(db)
        if not rows:
            raise FeedbackError(409, "no_batch_material")
        for row in rows:
            try:
                batches.verify(json.loads(row["snapshot"]), resolver)
            except SourceResolutionError as exc:
                raise batches.BatchSourceError(row["id"], exc.code) from None
        with self.transaction(write=True) as db:
            if not batches.exists(db, batch):
                if batches.pending(db) != rows:
                    raise FeedbackError(409, "feedback_conflict")
                batches.freeze(db, batch, timestamp(), rows)
        return {"id": batch}

    def freeze_cycle_batch(self, schedule, before, resolver):
        """Freeze one reviewed page; existing membership is the durable checkpoint."""
        with self.transaction() as db:
            rows = batches.pending(db, before=before)
        if not rows:
            return None
        identities = [(r["id"], r["revision"], r["decision"]) for r in rows]
        batch = str(
            uuid5(NAMESPACE_URL, "feedback-cycle:v1:" + encoded([schedule, before, identities]))
        )
        for row in rows:
            try:
                batches.verify(json.loads(row["snapshot"]), resolver)
            except SourceResolutionError as exc:
                raise batches.BatchSourceError(row["id"], exc.code) from None
        with self.transaction(write=True) as db:
            if not batches.exists(db, batch):
                if batches.pending(db, before=before) != rows:
                    raise FeedbackError(409, "feedback_conflict")
                batches.freeze(db, batch, timestamp(), rows)
        return {"id": batch}

    def read_batch(self, batch, resolver):
        with self.transaction() as db:
            data = batches.read(db, batch, resolver)
            if data is None:
                raise FeedbackError(404, "not_found")
            return data

    def list_batches(self, limit=25, offset=0):
        with self.transaction() as db:
            total = db.execute("SELECT COUNT(*) FROM feedback_batches").fetchone()[0]
            rows = db.execute(
                "SELECT id,created,original_count AS originalCount FROM feedback_batches ORDER BY created DESC,id LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return {"total": total, "items": [dict(row) for row in rows]}

    def is_current(self, fid, revision):
        with self.transaction() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM feedback WHERE id=? AND revision=? AND state='active'",
                    (fid, revision),
                ).fetchone()
            )

    def detail(self, fid, *, owner=None, reviewer=False):
        if owner is None and not reviewer:
            raise ValueError("missing feedback read scope")
        with self.transaction() as db:
            row = self._entry(db, fid, owner)
            if reviewer and row["state"] != "active":
                raise FeedbackError(404, "not_found")
            ver = db.execute(
                "SELECT rating,reason,note FROM versions WHERE id=? AND revision=?",
                (fid, row["revision"]),
            ).fetchone()
            decision = db.execute(
                "SELECT rowid AS decisionVersion,* FROM decisions WHERE id=? AND revision=? ORDER BY rowid DESC LIMIT 1",
                (fid, row["revision"]),
            ).fetchone()
            item = {k: row[k] for k in ("id", "revision", "state", "created", "updated")}
            item.update(
                dict(ver),
                snapshot=json.loads(row["snapshot"]),
                assessment=decision["status"] if decision else "pending",
                result=decision["result"] if decision else None,
                historicalCorrection=None,
                generationChange=None,
            )
            if reviewer:
                route = db.execute(
                    "SELECT category FROM feedback_routes WHERE id=? AND revision=?",
                    (fid, row["revision"]),
                ).fetchone()
                item.update(
                    category=route["category"] if route else "website",
                    owner=row["owner"],
                    internalNote=decision["internal_note"] if decision else None,
                    decisionVersion=decision["decisionVersion"] if decision else 0,
                )
            return item

    def browse(
        self,
        *,
        owner=None,
        reviewer=False,
        state=None,
        filters=None,
        limit=25,
        offset=0,
        stats=False,
        include_groups=False,
    ):
        if owner is None and not reviewer:
            raise ValueError("missing feedback read scope")
        clauses, args = [], []
        if reviewer:
            clauses.append("f.state='active'")
        if owner is not None:
            clauses.append("f.owner=?")
            args.append(owner)
            if state is not None:
                clauses.append("f.state=?")
                args.append(state)
        columns = {
            "source": "f.source",
            "rating": "v.rating",
            "reason": "v.reason",
            "status": "COALESCE(d.status,'pending')",
        }
        for key, value in (filters or {}).items():
            if value is not None:
                if key in {"since", "until"}:
                    clauses.append("f.created>=?" if key == "since" else "f.created<?")
                    args.append(value)
                    continue
                if key not in columns:
                    raise ValueError("unknown feedback filter")
                clauses.append(columns[key] + "=?")
                args.append(value)
        base = """ FROM feedback f JOIN versions v ON v.id=f.id AND v.revision=f.revision
                   LEFT JOIN decisions d ON d.rowid=(SELECT MAX(d2.rowid) FROM decisions d2
                   WHERE d2.id=f.id AND d2.revision=f.revision) WHERE """ + " AND ".join(clauses)
        with self.transaction() as db:
            if owner is not None:
                counts = {"active": 0, "withdrawn": 0}
                counts.update(
                    db.execute("SELECT f.state, COUNT(*)" + base + " GROUP BY f.state", args)
                )
                result = {"total": sum(counts.values()), "countsByState": counts}
            else:
                result = {"total": db.execute("SELECT COUNT(*)" + base, args).fetchone()[0]}
            if stats or include_groups:
                groups = {
                    key: [
                        dict(row)
                        for row in db.execute(
                            "SELECT "
                            + column
                            + " AS value, COUNT(*) AS count"
                            + base
                            + " GROUP BY "
                            + column
                            + " ORDER BY count DESC,value",
                            args,
                        )
                    ]
                    for key, column in columns.items()
                }
                result["groups"] = groups
                if stats:
                    return result
            rows = db.execute(
                """SELECT f.id,f.revision,f.state,f.source,f.updated,v.rating,v.reason,
                   COALESCE(d.status,'pending') AS assessment"""
                + base
                + " ORDER BY f.updated DESC,f.id LIMIT ? OFFSET ?",
                [*args, limit, offset],
            )
            return {**result, "items": [dict(row) for row in rows]}
