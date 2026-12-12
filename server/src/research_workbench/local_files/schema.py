"""Versioned local-file storage, installed atomically with the owner schema.

The owner schema stays at v1; this additive subsystem has its own v2 marker.
Legacy DDL is also used to verify old backups without migrating the backup.
"""

import json

STORAGE_VERSION = 2
PAGE_FIELDS = ("pageWidth", "pageHeight", "rotation")

LEGACY_DDL = (
    """CREATE TABLE IF NOT EXISTS local_files (
      file_id TEXT PRIMARY KEY,filename TEXT NOT NULL,format TEXT NOT NULL,
      byte_length INTEGER NOT NULL,sha256 TEXT NOT NULL,state TEXT NOT NULL,
      phase TEXT NOT NULL,parse_version TEXT,error_json TEXT,coverage_json TEXT NOT NULL DEFAULT '{}',
      created_at REAL NOT NULL,updated_at REAL NOT NULL,deleted_at REAL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS local_file_content_hash ON local_files(format,sha256) WHERE deleted_at IS NULL""",
    """CREATE TABLE IF NOT EXISTS local_file_versions (
      file_id TEXT NOT NULL REFERENCES local_files(file_id),parse_version TEXT NOT NULL,
      coverage_json TEXT NOT NULL,PRIMARY KEY(file_id,parse_version))""",
    """CREATE TABLE IF NOT EXISTS local_file_bindings (
      binding_id TEXT PRIMARY KEY,file_id TEXT NOT NULL REFERENCES local_files(file_id),
      scope TEXT NOT NULL CHECK(scope IN ('session','study','global')),target_id TEXT NOT NULL,
      created_at REAL NOT NULL,UNIQUE(file_id,scope,target_id))""",
    """CREATE TABLE IF NOT EXISTS local_file_uploads (
      upload_id TEXT PRIMARY KEY,request_key TEXT NOT NULL UNIQUE,descriptor TEXT NOT NULL,
      state TEXT NOT NULL,reserved_bytes INTEGER NOT NULL,reserved_files INTEGER NOT NULL,
      limits_json TEXT NOT NULL,file_id TEXT,sha256 TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS local_file_jobs (
      job_id TEXT PRIMARY KEY,file_id TEXT NOT NULL REFERENCES local_files(file_id),
      parse_version TEXT NOT NULL,state TEXT NOT NULL,attempt INTEGER NOT NULL DEFAULT 0,
      lease_until REAL NOT NULL DEFAULT 0,claim_token TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS local_file_job_queue ON local_file_jobs(state,lease_until,created_at)""",
    """CREATE TABLE IF NOT EXISTS local_file_locations (
      location_id TEXT PRIMARY KEY,file_id TEXT NOT NULL REFERENCES local_files(file_id),
      parse_version TEXT NOT NULL,node_id TEXT NOT NULL UNIQUE,ordinal INTEGER NOT NULL,
      location_json TEXT NOT NULL,representation TEXT NOT NULL,ai_reviewed INTEGER NOT NULL,
      text TEXT NOT NULL,title TEXT NOT NULL,UNIQUE(file_id,parse_version,ordinal))""",
    """CREATE INDEX IF NOT EXISTS local_file_locations_version ON local_file_locations(file_id,parse_version,ordinal)""",
    """CREATE INDEX IF NOT EXISTS local_file_scope ON local_file_bindings(scope,target_id,file_id)""",
)

_FILES = """CREATE TABLE IF NOT EXISTS local_files (
      file_id TEXT PRIMARY KEY,filename TEXT NOT NULL,format TEXT NOT NULL,
      byte_length INTEGER NOT NULL,sha256 TEXT NOT NULL,state TEXT NOT NULL,
      phase TEXT NOT NULL,parse_version TEXT,error_json TEXT,
      created_at REAL NOT NULL,updated_at REAL NOT NULL,deleted_at REAL)"""
_LOCATIONS = """CREATE TABLE IF NOT EXISTS local_file_locations (
      location_id TEXT PRIMARY KEY,file_id TEXT NOT NULL REFERENCES local_files(file_id),
      parse_version TEXT NOT NULL,node_id TEXT NOT NULL UNIQUE,ordinal INTEGER NOT NULL,
      location_json TEXT NOT NULL,representation TEXT NOT NULL,ai_reviewed INTEGER NOT NULL,
      page_number INTEGER,page_fields INTEGER NOT NULL DEFAULT 0,
      UNIQUE(file_id,parse_version,ordinal))"""
DDL = tuple(
    _FILES
    if sql.startswith("CREATE TABLE IF NOT EXISTS local_files (")
    else _LOCATIONS
    if sql.startswith("CREATE TABLE IF NOT EXISTS local_file_locations (")
    else sql
    for sql in LEGACY_DDL
) + (
    """CREATE TABLE IF NOT EXISTS local_file_pages (
      file_id TEXT NOT NULL REFERENCES local_files(file_id),parse_version TEXT NOT NULL,
      page_number INTEGER NOT NULL,metadata_json TEXT NOT NULL,
      PRIMARY KEY(file_id,parse_version,page_number))""",
    """CREATE TABLE IF NOT EXISTS local_file_storage_schema (
      singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL CHECK(version=2))""",
)


def pack_location(location, pages):
    """Share page metadata; preserve absent/null fields and exceptional overrides.

    IDs are computed from the original location before this representation change.
    pages belongs to one immutable file version, never to the current file pointer.
    """
    location = dict(location)
    page = location.get("page")
    if type(page) is not int or page < 1:
        return location, None, 0
    shared = pages.setdefault(page, {})
    mask = 0
    for bit, key in enumerate(PAGE_FIELDS):
        if key not in location:
            continue
        value = location[key]
        shared.setdefault(key, value)
        # JSON type is significant (e.g. 595 vs 595.0). Conflicting old geometry
        # remains a per-location override rather than being silently replaced.
        if type(shared[key]) is type(value) and shared[key] == value:
            del location[key]
            mask |= 1 << bit
    return location, page, mask


def write_pages(db, file_id, version, pages):
    db.executemany(
        "INSERT INTO local_file_pages VALUES(?,?,?,?)",
        [
            (file_id, version, page, json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            for page, value in pages.items()
        ],
    )


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def schema_current(db):
    names = {
        r[0]
        for r in db.execute(
            "SELECT name FROM sqlite_master WHERE name IN "
            "('local_file_storage_schema','local_files_read','local_file_locations_read')"
        )
    }
    if len(names) != 3:
        return False
    row = db.execute("SELECT version FROM local_file_storage_schema WHERE singleton=1").fetchone()
    return row is not None and row[0] == STORAGE_VERSION


def _migrate_legacy(db):
    if "coverage_json" in _columns(db, "local_files"):
        for file_id, version, coverage, deleted in db.execute(
            "SELECT file_id,parse_version,coverage_json,deleted_at FROM local_files"
        ):
            if version is None:
                if deleted is None and json.loads(coverage):
                    raise ValueError("local file migration: coverage without published version")
                continue
            saved = db.execute(
                "SELECT coverage_json FROM local_file_versions WHERE file_id=? AND parse_version=?",
                (file_id, version),
            ).fetchone()
            if saved is not None and json.loads(saved[0]) != json.loads(coverage):
                raise ValueError("local file migration: current/version coverage mismatch")
            if saved is None and deleted is None:
                db.execute(
                    "INSERT INTO local_file_versions VALUES(?,?,?)", (file_id, version, coverage)
                )
        db.execute("ALTER TABLE local_files DROP COLUMN coverage_json")
    if "text" not in _columns(db, "local_file_locations"):
        return
    mismatch = db.execute(
        "SELECT 1 FROM local_file_locations l LEFT JOIN kb_nodes n ON n.node_id=l.node_id "
        "WHERE n.node_id IS NULL OR l.text IS NOT n.body OR l.title IS NOT n.title LIMIT 1"
    ).fetchone()
    if mismatch:
        raise ValueError("local file migration: location text/title does not match kb_nodes")
    db.execute("ALTER TABLE local_file_locations ADD COLUMN page_number INTEGER")
    db.execute("ALTER TABLE local_file_locations ADD COLUMN page_fields INTEGER NOT NULL DEFAULT 0")
    previous, pages = None, {}
    for location_id, file_id, version, raw in db.execute(
        "SELECT location_id,file_id,parse_version,location_json FROM local_file_locations "
        "ORDER BY file_id,parse_version,ordinal"
    ):
        key = (file_id, version)
        if key != previous:
            if previous is not None:
                write_pages(db, *previous, pages)
            previous, pages = key, {}
        location, page, mask = pack_location(json.loads(raw), pages)
        db.execute(
            "UPDATE local_file_locations SET location_json=?,page_number=?,page_fields=? WHERE location_id=?",
            (
                json.dumps(location, ensure_ascii=False, separators=(",", ":")),
                page,
                mask,
                location_id,
            ),
        )
    if previous is not None:
        write_pages(db, *previous, pages)
    db.execute("ALTER TABLE local_file_locations DROP COLUMN text")
    db.execute("ALTER TABLE local_file_locations DROP COLUMN title")


def _install_read_views(db):
    db.execute("""CREATE VIEW IF NOT EXISTS local_files_read AS
        SELECT f.*,COALESCE(v.coverage_json,'{}') AS coverage_json
        FROM local_files f LEFT JOIN local_file_versions v
        ON v.file_id=f.file_id AND v.parse_version=f.parse_version""")
    location = "l.location_json"
    for bit, key in enumerate(PAGE_FIELDS):
        location = (
            f"CASE WHEN l.page_fields & {1 << bit} THEN json_set({location},'$.{key}',"
            f"json(p.metadata_json -> '$.{key}')) ELSE {location} END"
        )
    db.execute(f"""CREATE VIEW IF NOT EXISTS local_file_locations_read AS
        SELECT l.location_id,l.file_id,l.parse_version,l.node_id,l.ordinal,
        {location} AS location_json,l.representation,l.ai_reviewed,n.body AS text,n.title AS title
        FROM local_file_locations l LEFT JOIN kb_nodes n ON n.node_id=l.node_id
        LEFT JOIN local_file_pages p ON p.file_id=l.file_id AND p.parse_version=l.parse_version
        AND p.page_number=l.page_number""")


def install_schema(db):
    # A savepoint also protects direct callers and restore/revocation replay.
    # Never executescript(): its implicit commit would break the owner's transaction.
    db.execute("SAVEPOINT local_file_storage_install")
    try:
        for statement in DDL:
            db.execute(statement)
        marker = db.execute("SELECT version FROM local_file_storage_schema").fetchone()
        if marker is not None and marker[0] != STORAGE_VERSION:
            raise ValueError("unsupported local file storage schema")
        if "retry_plan_json" not in _columns(db, "local_file_jobs"):
            db.execute(
                "ALTER TABLE local_file_jobs ADD COLUMN retry_plan_json TEXT NOT NULL DEFAULT '{}'"
            )
        _migrate_legacy(db)
        _install_read_views(db)
        db.execute(
            "INSERT OR IGNORE INTO local_file_storage_schema VALUES(1,?)", (STORAGE_VERSION,)
        )
        db.execute("RELEASE local_file_storage_install")
    except BaseException:
        db.execute("ROLLBACK TO local_file_storage_install")
        db.execute("RELEASE local_file_storage_install")
        raise
