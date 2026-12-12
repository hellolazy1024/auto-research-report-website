"""Erase all derived text in the caller's privacy transaction, including replay.

No checkpoint or event prose survives. Unknown excerpt boundaries deliberately
revoke the whole artifact. Epoch advancement also fences executors in flight.
"""

import json
from datetime import datetime, timezone
from time import time

from .run_events import append_event, installed


def revoke_runs(db, identities, *, reason, source_key="authorization", now=None):
    now = time() if now is None else now
    v2 = installed(db)
    for identity in set(identities):
        row = db.execute("SELECT * FROM agent_skill_runs WHERE run_id=?", (identity,)).fetchone()
        if row is None:
            continue
        changed = row["state"] != "revoked" or row["checkpoint_json"] != "{}"
        db.execute(
            "UPDATE agent_skill_runs SET state='revoked',checkpoint_json='{}',revision=revision+?,updated_at=?"
            + (",lease_epoch=lease_epoch+1,lease_token=NULL,lease_until=NULL" if v2 else "")
            + " WHERE run_id=?",
            (int(changed), now, identity),
        )
        for artifact in db.execute(
            "SELECT * FROM agent_skill_artifacts WHERE run_id=?", (identity,)
        ).fetchall():
            clean = dict(
                id=artifact["artifact_id"],
                runId=identity,
                revision=artifact["revision"],
                schemaVersion=1,
                kind=artifact["kind"],
                retentionClass=artifact["retention_class"],
                readableUntil=datetime.fromtimestamp(
                    artifact["readable_until"], timezone.utc
                ).isoformat()
                if artifact["readable_until"] is not None
                else None,
            )
            clean.update(
                markdown="",
                evidenceIds=[],
                judgmentIds=[],
                state="revoked",
                readLimitations=[reason],
            )
            db.execute(
                "UPDATE agent_skill_artifacts SET state='revoked',body_json=? WHERE artifact_id=?",
                (json.dumps(clean), artifact["artifact_id"]),
            )
        if v2:
            if (
                changed
                or not db.execute(
                    "SELECT 1 FROM agent_skill_run_events WHERE run_id=? AND event_type='source.revoked'",
                    (identity,),
                ).fetchone()
            ):
                db.execute("DELETE FROM agent_skill_run_events WHERE run_id=?", (identity,))
                append_event(
                    db, identity, "source.revoked", {"sourceKey": source_key, "reason": reason}, now
                )
            db.execute(
                "UPDATE agent_skill_stage_attempts SET state='revoked',finished_at=COALESCE(finished_at,?) "
                "WHERE run_id=? AND state='running'",
                (now, identity),
            )


def revoke_scope(db, *, reason, session=None, project=None, epoch=None, now=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_skill_runs'").fetchone():
        return
    where, params = "1=1", []
    if session is not None:
        where, params = "m.session_id=?", [session]
    elif project is not None:
        where, params = "m.study_id=?", [project]
    elif epoch is not None:
        where, params = "m.authz_version<?", [epoch]
    identities = [
        r[0]
        for r in db.execute(
            "SELECT m.manifest_id FROM agent_material_manifests m WHERE " + where,
            params,
        )
    ]
    from .material_manifest import revoke_manifest_records

    revoke_manifest_records(db, identities, reason=reason, now=now)


def revoke_private_scope(data_dir, owner, *, revocation_dir=None, **scope):
    """Control writer -> private writer, matching the manifest lock order."""
    from pathlib import Path

    from ..agent_storage.user_kb_store import UserKBStore

    if not (Path(data_dir) / "private-agents" / owner / "agent_kb.sqlite3").exists():
        return
    store = UserKBStore(data_dir, revocation_dir=revocation_dir)
    try:
        with store.transaction(owner) as db:
            revoke_scope(db, **scope)
    finally:
        store.pool.close_all()
