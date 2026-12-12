"""Live scope checks shared by HTTP readers, trees, FTS and historical provenance."""


def verify_selected_versions(db, control, state):
    """Recheck scope, deletion and revision at every disclosure boundary."""
    from ..agent_runtime.sse import fail

    for chip in state.references:
        if chip.get("kind") != "local_file":
            continue
        identity = chip["fileId"]
        row = db.execute("SELECT * FROM local_files WHERE file_id=?", (identity,)).fetchone()
        if row is None:
            if db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_type='local_file' AND source_id=?",
                (identity,),
            ).fetchone():
                raise fail("source_deleted")
            raise fail("not_found")
        if row["deleted_at"] is not None:
            raise fail("source_deleted")
        if not allowed(db, identity, state.session_id, control=control, owner=state.owner_user_id):
            raise fail("file_scope_unavailable")
        expected = getattr(state, "selected_file_revisions", {}).get(identity)
        if (
            expected
            and tuple(row[key] for key in ("parse_version", "sha256", "updated_at")) != expected
        ):
            raise fail("version_conflict")
        version = chip.get("parseVersion")
        if (
            version is not None
            and not db.execute(
                "SELECT 1 FROM local_file_versions WHERE file_id=? AND parse_version=?",
                (identity, version),
            ).fetchone()
        ):
            raise fail("version_conflict")


def allowed(db, file_id, session_id=None, *, study_id=None, control=None, owner=None):
    file = db.execute(
        "SELECT state FROM local_files WHERE file_id=? AND deleted_at IS NULL", (file_id,)
    ).fetchone()
    if file is None:
        return False
    if session_id is not None:
        session = db.execute(
            "SELECT study_id FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL",
            (session_id,),
        ).fetchone()
        if session is None:
            return False
        study_id = session[0]
    if study_id and control is not None:
        if not control.execute(
            "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?", (study_id, owner)
        ).fetchone():
            # Historical study schemas use the same identity but no soft-delete field.
            return False
    return bool(
        db.execute(
            """SELECT 1 FROM local_file_bindings WHERE file_id=? AND
        (scope='global' OR (scope='session' AND target_id=?) OR (scope='study' AND target_id=?))""",
            (file_id, session_id or "", study_id or ""),
        ).fetchone()
    )


def citation_fields(db, node_id):
    row = db.execute(
        "SELECT * FROM local_file_locations_read WHERE node_id=?", (node_id,)
    ).fetchone()
    if row is None:
        return {}
    import json

    return dict(
        fileId=row["file_id"],
        parseVersion=row["parse_version"],
        locationId=row["location_id"],
        location=json.loads(row["location_json"]),
        representation=row["representation"],
        aiReviewed=bool(row["ai_reviewed"]),
    )
