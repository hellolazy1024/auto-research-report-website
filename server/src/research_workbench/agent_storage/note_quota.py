"""Exact active-note quota, maintained in the existing owner-local metadata.

Install/backfill once in the caller's writer transaction. Triggers cover every
write path (including erasure, imports and rollback); reads never scan notes.
"""

QUOTA_KEY = "@notes-v1:quota:active-v1"


def active_note_count(db):
    row = db.execute(
        "SELECT cursor FROM note_sync_cursors WHERE source_app=?", (QUOTA_KEY,)
    ).fetchone()
    if row is None:
        raise ValueError("Active note quota tracking is not installed")
    return int(row[0])


def install_note_quota(db):
    if db.execute("SELECT 1 FROM note_sync_cursors WHERE source_app=?", (QUOTA_KEY,)).fetchone():
        return
    db.execute(
        "INSERT INTO note_sync_cursors(source_app,cursor,updated_at) "
        "SELECT ?,CAST(count(*) AS TEXT),0 FROM highlight_notes WHERE deleted_at IS NULL",
        (QUOTA_KEY,),
    )
    for name, event, condition, delta in (
        ("insert", "INSERT", "NEW.deleted_at IS NULL", "1"),
        ("delete", "DELETE", "OLD.deleted_at IS NULL", "-1"),
        (
            "update",
            "UPDATE OF deleted_at",
            "(NEW.deleted_at IS NULL) != (OLD.deleted_at IS NULL)",
            "(NEW.deleted_at IS NULL) - (OLD.deleted_at IS NULL)",
        ),
    ):
        db.execute(
            f"CREATE TRIGGER notes_quota_{name} AFTER {event} ON highlight_notes "
            f"WHEN {condition} BEGIN UPDATE note_sync_cursors "
            f"SET cursor=CAST(cursor AS INTEGER)+({delta}) "
            f"WHERE source_app='{QUOTA_KEY}'; END"
        )
