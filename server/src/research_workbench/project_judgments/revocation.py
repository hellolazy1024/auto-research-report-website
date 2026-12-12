"""Small dependency hooks shared by unlink, source erasure and cold retention."""

import json


def installed(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_research_dependencies'"
        ).fetchone()
        is not None
    )


def erase_judgment(store, db, owner, identity, now):
    if not installed(db):
        return
    from ..agent_storage.memory_records import erase_memory, suppress_memory

    memories = {
        row[0]
        for row in db.execute(
            "SELECT memory_id FROM agent_research_judgments WHERE judgment_id=? AND memory_id IS NOT NULL",
            (identity,),
        )
    }
    for memory in memories:
        # Suppress before the existing eraser removes the slot metadata.
        suppress_memory(
            store,
            db,
            owner,
            memory,
            now,
            recorder=(lambda **_: None) if getattr(store, "_replaying", False) else None,
        )
    db.execute("DELETE FROM agent_mechanism_entries WHERE judgment_id=?", (identity,))
    db.execute(
        "DELETE FROM agent_research_dependencies WHERE target_kind='judgment' AND target_id=?",
        (identity,),
    )
    db.execute("DELETE FROM agent_research_judgments WHERE judgment_id=?", (identity,))
    for memory in memories:
        erase_memory(store, db, owner, memory, now=now)
    # No judgment FTS is introduced. Remove any derived node indexed by its identity.
    nodes = [
        row[0]
        for row in db.execute(
            "SELECT node_id FROM kb_nodes WHERE source_id IN (?,?)",
            (identity, "judgment:" + identity),
        )
    ]
    store._delete_nodes(db, nodes)
    db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")
    db.execute(
        "INSERT INTO kb_tombstones VALUES('judgment',?,1,1,?) "
        "ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
        (identity, now),
    )


def revoke_sources(store, db, sources, now):
    if not sources or not installed(db):
        return
    owner = db.execute("SELECT owner_user_id FROM agent_kb_meta WHERE singleton=1").fetchone()[0]
    identities = {
        row[0]
        for key in sources
        for row in db.execute(
            "SELECT target_id FROM agent_research_dependencies WHERE source_key=? AND target_kind='judgment'",
            (key,),
        )
    }
    for identity in identities:
        # Unknown excerpt boundaries: hide/erase the entire derived body, all revisions.
        erase_judgment(store, db, owner, identity, now)


def unlink_evidence(db, project, evidence_id):
    """Unlink invalidates evidence, not the author's scientific conclusion."""
    pin = db.execute(
        "SELECT projection_json FROM agent_project_evidence WHERE evidence_id=?", (evidence_id,)
    ).fetchone()
    affected = {}
    for row in db.execute(
        "SELECT * FROM agent_research_judgments WHERE study_id=?", (project,)
    ).fetchall():
        body = json.loads(row["body_json"])
        experiment = body.get("experiment") or {}
        linked = db.execute(
            "SELECT relation,body_json FROM agent_mechanism_entries WHERE judgment_id=? AND judgment_revision=? AND evidence_id=?",
            (row["judgment_id"], row["revision"], evidence_id),
        ).fetchone()
        fields = ("supportingEvidenceIds", "counterEvidenceIds")
        if not (
            linked
            or any(evidence_id in body.get(key, []) for key in fields)
            or evidence_id in experiment.get("executionEvidenceIds", [])
        ):
            continue
        affected[row["judgment_id"]] = min(
            affected.get(row["judgment_id"], row["revision"]), row["revision"]
        )
        # Preserve the author's original support/counter/execution IDs in history.
        # Only the live matrix FK is detached; its relation/reason survives below.
        if linked:
            entry = json.loads(linked["body_json"])
            relations = body.get("unlinkedRelations", [])
            if not any(item["evidenceId"] == evidence_id for item in relations):
                relations.append(
                    {
                        "evidenceId": evidence_id,
                        "relation": linked["relation"],
                        "unknownReason": entry.get("unknownReason"),
                    }
                )
            body["unlinkedRelations"] = relations
        body["needsReview"] = True
        snapshots = body.get("unlinkedEvidence", [])
        if pin is not None and not any(item["id"] == evidence_id for item in snapshots):
            snapshots.append(json.loads(pin[0]))
        body["unlinkedEvidence"] = snapshots
        body["dependencyIssues"] = list(
            dict.fromkeys([*body.get("dependencyIssues", []), "evidence_unlinked"])
        )
        db.execute(
            "UPDATE agent_research_judgments SET body_json=? WHERE judgment_id=? AND revision=?",
            (json.dumps(body, ensure_ascii=False), row["judgment_id"], row["revision"]),
        )
    # Later revisions may still contain prose copied from the affected revision.
    for identity, first_revision in affected.items():
        for row in db.execute(
            "SELECT * FROM agent_research_judgments WHERE study_id=? AND judgment_id=? AND revision>=?",
            (project, identity, first_revision),
        ).fetchall():
            body = json.loads(row["body_json"])
            body["needsReview"] = True
            body["dependencyIssues"] = list(
                dict.fromkeys([*body.get("dependencyIssues", []), "evidence_unlinked"])
            )
            db.execute(
                "UPDATE agent_research_judgments SET body_json=? WHERE judgment_id=? AND revision=?",
                (json.dumps(body, ensure_ascii=False), identity, row["revision"]),
            )
    db.execute("DELETE FROM agent_mechanism_entries WHERE evidence_id=?", (evidence_id,))
    # Retain source dependency edges so a later privacy revocation can erase excerpts.
