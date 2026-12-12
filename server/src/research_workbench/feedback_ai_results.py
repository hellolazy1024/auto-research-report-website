"""Revocable, reviewer-scoped receipts inside the existing quality database."""

import hashlib
import json

from .feedback_store import FeedbackError, encoded, timestamp


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS feedback_ai_results (
        identity TEXT PRIMARY KEY, actor TEXT NOT NULL, fingerprint TEXT NOT NULL,
        result TEXT NOT NULL, created TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS feedback_ai_result_refs (
        identity TEXT NOT NULL REFERENCES feedback_ai_results ON DELETE CASCADE,
        id TEXT NOT NULL, revision INTEGER NOT NULL, decision INTEGER NOT NULL,
        PRIMARY KEY(identity,id),
        FOREIGN KEY(id,revision) REFERENCES versions(id,revision) ON DELETE CASCADE)""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS feedback_ai_refs_by_source ON feedback_ai_result_refs(id)"
    )
    # Delete the whole batch result if one of its sources becomes stale, including
    # during durable revocation replay. No orphan text may survive a source delete.
    for table, event in (
        ("feedback", "DELETE"),
        ("feedback", "UPDATE"),
        ("decisions", "INSERT"),
        ("feedback_routes", "DELETE"),
    ):
        source = "NEW" if event == "INSERT" else "OLD"
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS ai_results_{table}_{event}
            BEFORE {event} ON {table} BEGIN
            DELETE FROM feedback_ai_results WHERE identity IN
              (SELECT identity FROM feedback_ai_result_refs WHERE id={source}.id);
            END""")


def identity(actor, request_key):
    return "feedback-ai:" + hashlib.sha256(encoded([actor, request_key]).encode()).hexdigest()


def read(store, actor, request_key):
    with store.transaction() as db:
        row = db.execute(
            "SELECT * FROM feedback_ai_results WHERE identity=? AND actor=?",
            (identity(actor, request_key), actor),
        ).fetchone()
        if row is None:
            return None
        refs = [
            tuple(r)
            for r in db.execute(
                "SELECT id,revision,decision FROM feedback_ai_result_refs WHERE identity=? ORDER BY id",
                (row["identity"],),
            )
        ]
        return {
            "result": json.loads(row["result"]),
            "fingerprint": row["fingerprint"],
            "refs": refs,
        }


def save(store, actor, request_key, refs, fingerprint, result):
    with store.transaction(write=True) as db:
        for fid, revision, decision in refs:
            current = db.execute(
                """SELECT f.revision,
                COALESCE((SELECT MAX(rowid) FROM decisions d WHERE d.id=f.id AND d.revision=f.revision),0)
                FROM feedback f WHERE f.id=? AND f.state='active'""",
                (fid,),
            ).fetchone()
            if current is None or tuple(current) != (revision, decision):
                raise FeedbackError(409, "feedback_conflict")
        key = identity(actor, request_key)
        db.execute(
            "INSERT INTO feedback_ai_results VALUES(?,?,?,?,?)",
            (key, actor, fingerprint, encoded(result), timestamp()),
        )
        db.executemany(
            "INSERT INTO feedback_ai_result_refs VALUES(?,?,?,?)", [(key, *ref) for ref in refs]
        )
