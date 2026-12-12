"""Reviewer-selected material, stored as references to exact reviews and revisions."""

import json

from .public_content_source import SourceResolutionError

SCHEMA = """
CREATE TABLE feedback_routes (
    id TEXT NOT NULL, revision INTEGER NOT NULL, decision INTEGER NOT NULL, category TEXT NOT NULL,
    PRIMARY KEY(id, revision), FOREIGN KEY(id, revision) REFERENCES versions ON DELETE CASCADE
);
CREATE TABLE feedback_batches (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, original_count INTEGER NOT NULL
);
CREATE TABLE feedback_batch_members (
    batch TEXT NOT NULL REFERENCES feedback_batches, id TEXT NOT NULL, revision INTEGER NOT NULL,
    decision INTEGER NOT NULL, PRIMARY KEY(id,revision,decision),
    FOREIGN KEY(id, revision) REFERENCES versions ON DELETE CASCADE
);
CREATE INDEX feedback_batch_lookup ON feedback_batch_members(batch);
"""
CATEGORIES = {"content_error", "expression", "generation_pattern", "quality_example"}
CURRENT = """ FROM feedback_routes r
    JOIN feedback f ON f.id=r.id AND f.revision=r.revision AND f.state='active'
    JOIN versions v ON v.id=r.id AND v.revision=r.revision """
COLUMNS = "r.id,r.revision,r.decision,r.category,f.snapshot,v.rating,v.reason"


class BatchSourceError(SourceResolutionError):
    def __init__(self, fid, code):
        super().__init__(code)
        self.fid = fid


def exists(db, batch):
    return db.execute("SELECT 1 FROM feedback_batches WHERE id=?", (batch,)).fetchone() is not None


def pending(db, *, before=None):
    return db.execute(
        "SELECT "
        + COLUMNS
        + CURRENT
        + (" JOIN decisions d ON d.rowid=r.decision AND d.time<? " if before else "")
        + """ WHERE NOT EXISTS (
            SELECT 1 FROM feedback_batch_members m
            WHERE m.id=r.id AND m.revision=r.revision AND m.decision=r.decision)
            ORDER BY r.decision,r.id LIMIT 50""",
        (before,) if before else (),
    ).fetchall()


def freeze(db, batch, now, rows):
    db.execute("INSERT INTO feedback_batches VALUES (?,?,?)", (batch, now, len(rows)))
    db.executemany(
        "INSERT INTO feedback_batch_members VALUES (?,?,?,?)",
        [(batch, r["id"], r["revision"], r["decision"]) for r in rows],
    )


def verify(snapshot, resolver):
    current = resolver.resolve(snapshot["target"], snapshot["highlightText"], for_generation=True)
    if current != snapshot:
        raise SourceResolutionError("source_changed")


def read(db, batch, resolver):
    header = db.execute("SELECT * FROM feedback_batches WHERE id=?", (batch,)).fetchone()
    if not header:
        return None
    groups = {}
    count = 0
    for row in db.execute(
        "SELECT "
        + COLUMNS
        + CURRENT
        + """ JOIN feedback_batch_members m
        ON m.id=r.id AND m.revision=r.revision AND m.decision=r.decision
        WHERE m.batch=? ORDER BY r.id""",
        (batch,),
    ):
        snapshot = json.loads(row["snapshot"])
        try:
            verify(snapshot, resolver)
        except SourceResolutionError:
            continue
        target = snapshot["target"]
        key = (
            target["dailyReportId"],
            target["anchor"],
            row["category"],
            row["rating"],
            row["reason"],
        )
        group = groups.setdefault(
            key,
            {
                "target": target,
                "category": row["category"],
                "rating": row["rating"],
                "reason": row["reason"],
                "items": [],
            },
        )
        group["items"].append(
            {"id": row["id"], "revision": row["revision"], "decisionVersion": row["decision"]}
        )
        count += 1
    return {
        "id": batch,
        "created": header["created"],
        "originalCount": header["original_count"],
        "validCount": count,
        "groups": list(groups.values()),
    }
