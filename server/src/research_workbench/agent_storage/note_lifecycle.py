"""Content-free catalog revisions for incremental private Notes reconciliation.

Keep the frozen table set: opaque runtime metadata stores one revision per
report/study and an owner watermark. Triggers include backdated writes, deletes
and expiry-to-deletion tombstone upgrades, independent of wall-clock ordering.
"""

PREFIX = "@notes-v1:lifecycle:"
MIGRATION = PREFIX + "installed-v1"
CHANGES = PREFIX + "change:"


def owner_revision(db, owner):
    row = db.execute(
        "SELECT value FROM wb_runtime_meta WHERE key=?", (PREFIX + "owner:" + owner,)
    ).fetchone()
    return int(row[0]) if row else 0


def changes_since(db, owner, revision, through):
    return db.execute(
        "SELECT json_extract(value,'$.kind'),json_extract(value,'$.id') FROM wb_runtime_meta "
        "WHERE key GLOB '@notes-v1:lifecycle:change:*' AND json_extract(value,'$.owner')=? "
        "AND json_extract(value,'$.revision')>? AND json_extract(value,'$.revision')<=?",
        (owner, revision, through),
    ).fetchall()


def install_catalog_tracking(db):
    """Install once, with a single legacy seed inside the same writer snapshot."""
    if db.execute("SELECT 1 FROM wb_runtime_meta WHERE key=?", (MIGRATION,)).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("SELECT 1 FROM wb_runtime_meta WHERE key=?", (MIGRATION,)).fetchone():
            db.commit()
            return
        db.execute(
            "CREATE INDEX IF NOT EXISTS wb_notes_lifecycle_changes ON wb_runtime_meta("
            "json_extract(value,'$.owner'),json_extract(value,'$.revision')) "
            "WHERE key GLOB '@notes-v1:lifecycle:change:*'"
        )
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        seeds = []
        for table, kind, identity, condition, update_columns in [
            (
                "wb_research_reports",
                "'report'",
                "report_id",
                "1",
                "owner_user_id,study_id,archive_state,user_readable_until,content_state,delete_requested_at",
            ),
            (
                "wb_research_tombstones",
                "CASE WHEN {row}.kind='study' THEN 'study' ELSE 'report' END",
                "object_id",
                "{row}.kind IN ('job','report','study')",
                "owner_user_id,study_id,deleted_at,reason",
            ),
        ]:
            if table not in tables:
                continue
            seeds.append(
                f"SELECT owner_user_id AS owner,{kind.format(row=table)} AS kind,"
                f"{identity} AS id FROM {table} WHERE {condition.format(row=table)}"
            )
            for action in ("INSERT", "UPDATE", "DELETE"):
                row = "OLD" if action == "DELETE" else "NEW"
                event = "UPDATE OF " + update_columns if action == "UPDATE" else action
                owner = row + ".owner_user_id"
                object_id = row + "." + identity
                object_kind = kind.format(row=row)
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS wb_notes_lifecycle_{table}_{action} AFTER {event} ON {table} "
                    f"WHEN {condition.format(row=row)} BEGIN "
                    f"UPDATE wb_runtime_meta SET value=CAST(value AS INTEGER)+1 WHERE key='{PREFIX}revision'; "
                    f"INSERT INTO wb_runtime_meta VALUES('{PREFIX}owner:' || {owner},"
                    f"(SELECT value FROM wb_runtime_meta WHERE key='{PREFIX}revision')) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value; "
                    f"INSERT INTO wb_runtime_meta VALUES('{CHANGES}' || {owner} || ':' || {object_kind} || ':' || {object_id},"
                    f"json_object('owner',{owner},'kind',{object_kind},'id',{object_id},'revision',"
                    f"(SELECT CAST(value AS INTEGER) FROM wb_runtime_meta WHERE key='{PREFIX}revision'))) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value; END"
                )
        db.execute("INSERT INTO wb_runtime_meta VALUES(?, '1')", (PREFIX + "revision",))
        if seeds:
            legacy = " UNION ".join(seeds)
            db.execute(
                f"INSERT INTO wb_runtime_meta SELECT '{CHANGES}' || owner || ':' || kind || ':' || id,"
                f"json_object('owner',owner,'kind',kind,'id',id,'revision',1) FROM ({legacy})"
            )
            db.execute(
                f"INSERT INTO wb_runtime_meta SELECT DISTINCT '{PREFIX}owner:' || owner,'1' FROM ({legacy})"
            )
        db.execute("INSERT INTO wb_runtime_meta VALUES(?, 'true')", (MIGRATION,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
