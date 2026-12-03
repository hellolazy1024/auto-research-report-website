"""Small real-schema fixtures shared by the recovery fault matrix."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from test_agent_v4_storage_and_kb import ADMIN, NOW, OTHER, OWNER, REPORT

from research_workbench.auth import AuthStore
from research_workbench.research.schema import (
    CATALOG_SCHEMA,
    DELIVERY_SCHEMA,
    SCHEMA,
    WORKSPACE_SCHEMA,
)

DISABLED = "55555555-5555-4555-8555-555555555555"
ORPHAN = "66666666-6666-4666-8666-666666666666"
PROJECT = "77777777-7777-4777-8777-777777777777"
COMMIT = "a" * 40
QUOTA_FIELDS = (
    "daily_turn_limit",
    "daily_token_limit",
    "daily_cost_nusd_limit",
    "execution_limit",
    "stream_limit",
    "burst_60s_limit",
)


def make_baseline(path, *, workspace=False, legacy=False, auth_version=3, user_version=0):
    """Reproduce the catalog upgrade's additive columns without retrofitted constraints."""
    if auth_version != 3:
        from test_agent_v4_storage_and_kb import baseline

        baseline(path, auth_version)
        with closing(sqlite3.connect(path)) as db, db:
            if workspace:
                db.executescript(WORKSPACE_SCHEMA)
            db.execute(f"PRAGMA user_version={user_version}")
        return path
    AuthStore(path).initialize()
    schema = SCHEMA
    if legacy:
        schema = schema.replace(", UNIQUE(id,owner_user_id)", "")
        schema = schema.replace(
            ", FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(id,owner_user_id) ON DELETE CASCADE",
            "",
        )
        schema = schema.replace(" study_name_snapshot TEXT NOT NULL DEFAULT '',\n", "")
        schema = schema.replace(", report_id TEXT", "")
    with closing(sqlite3.connect(path)) as db:
        db.executescript(schema + DELIVERY_SCHEMA)
        if legacy:
            db.execute("ALTER TABLE wb_research_jobs ADD COLUMN report_id TEXT")
            db.execute(
                "ALTER TABLE wb_research_jobs ADD COLUMN study_name_snapshot TEXT NOT NULL DEFAULT ''"
            )
            db.executescript(SCHEMA)
        db.executescript(CATALOG_SCHEMA)
        if workspace:
            db.executescript(WORKSPACE_SCHEMA)
        db.execute("INSERT INTO wb_research_meta VALUES(3)")
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        for index, user in enumerate((OWNER, ADMIN, OTHER, DISABLED)):
            db.execute(
                "INSERT INTO wb_auth_members(user_id,auth_provider,github_id,github_login,username,display_name,is_admin,status,daily_generation_limit,active_job_limit,created_at) VALUES(?,?,?,?,?,?,1,'active',10,2,?)",
                (
                    user,
                    "local" if index == 0 else "github",
                    None if index == 0 else index,
                    "" if index == 0 else "admin",
                    f"admin-{index}",
                    f"Admin {index}",
                    NOW,
                ),
            )
        db.execute(
            "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,2,?)",
            (OWNER, "admin-0", "admin-0", "opaque-password-hash", NOW, NOW, NOW, NOW + 60),
        )
        db.execute(
            "INSERT INTO wb_auth_audit VALUES('audit',?,'local.login',?,?,'success')",
            (OWNER, OWNER, NOW),
        )
        db.execute(
            "INSERT INTO wb_research_studies VALUES(?,?,?,'',?,?,1)",
            (PROJECT, OWNER, "Project", NOW, NOW),
        )
        db.execute(
            "INSERT INTO wb_research_jobs(id,study_id,owner_user_id,number,query,days,fingerprint,model_json,status,created_at,updated_at) VALUES(?,?,?,1,'private query',7,'digest','{}','failed',?,?)",
            (REPORT, PROJECT, OWNER, NOW, NOW),
        )
        db.execute(f"PRAGMA user_version={user_version}")
        db.commit()
    path.chmod(0o600)
    return path


def add_member(db, user, *, role="researcher", status="active", github_id=90):
    db.execute(
        "INSERT INTO wb_auth_members(user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,role) VALUES(?,?,?, ?,?,10,2,?,?)",
        (user, github_id, "member", int(role == "admin"), status, NOW, role),
    )


def add_report(control, *, report_id=REPORT):
    """A real catalog pointer and private artifact, including purge-compatible metadata."""
    root = control.database_path.parent / "report-artifacts"
    key = f"objects/{report_id}/{'b' * 64}/report.html"
    path = root / key
    path.parent.mkdir(parents=True, mode=0o700)
    for parent in (root, root / "objects", path.parent.parent, path.parent):
        parent.chmod(0o700)
    raw = b"<h1>private-report-content</h1>"
    path.write_bytes(raw)
    path.chmod(0o600)
    with control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_studies VALUES(?,?,?,'',?,?,2)",
            (PROJECT, OWNER, "Project", NOW, NOW),
        )
        db.execute(
            "INSERT INTO wb_research_jobs(id,study_id,owner_user_id,number,query,days,fingerprint,model_json,status,created_at,updated_at,report_id) VALUES(?,?,?,1,'private query',7,'digest','{}','complete',?,?,?)",
            (report_id, PROJECT, OWNER, NOW, NOW, report_id),
        )
        db.execute(
            "INSERT INTO wb_research_reports(report_id,job_id,owner_user_id,study_id,job_number,study_name_snapshot,query_snapshot,days,generation_config_identity,report_version,finished_at,user_readable_until,visibility_days,policy_version,archive_state,content_state,quality_summary_json,created_at,updated_at) VALUES(?,?,?,?,1,'Project','private query',7,'config','v1',?,?,30,'v1','online','ready','{}',?,?)",
            (report_id, report_id, OWNER, PROJECT, NOW, NOW + 86400, NOW, NOW),
        )
        db.execute(
            "INSERT INTO wb_research_artifacts VALUES(?,'html',1,'local-private-v1',?,?,?,'text/html','ready',?)",
            (report_id, key, len(raw), hashlib.sha256(raw).hexdigest(), NOW),
        )
    return path


def source_snapshot(root):
    """Compare the exact payload, main/WAL/SHM bytes and directory inventory."""
    return {
        str(path.relative_to(root)): (
            path.stat().st_mode & 0o777,
            path.read_bytes() if path.is_file() else None,
        )
        for path in sorted(root.rglob("*"))
        if not path.name.endswith(".lock")
    }


def cli(*arguments):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-W",
            "error::ResourceWarning",
            "-m",
            "research_workbench.operations",
            *map(str, arguments),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def canonical(value):
    return (
        json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        )
        + "\n"
    )
