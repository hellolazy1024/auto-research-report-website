"""Read the original tool evidence for one owned turn; never rerun retrieval."""

import json

from .sse import AgentRuntimeError

SEARCH_TOOLS = ("kb_decision_search", "public_daily_search")
FIELDS = (
    "resourceId",
    "text",
    "sourceId",
    "sourceType",
    "sourceArchived",
    "score",
    "scoreKind",
    "modelId",
    "sourcePath",
    "title",
    "level",
    "reportId",
    "sectionId",
    "jsonPointer",
    "url",
    "reportUrl",
    "day",
    "fileId",
    "parseVersion",
    "locationId",
    "location",
    "representation",
    "aiReviewed",
)


def _provenance(service, db, turn_id, call_id, refs):
    recorded = service.journal.metadata(db, turn_id).get("toolProvenance", {}).get(call_id)
    if recorded is None:
        # Legacy receipts cannot prove summary retention. Keep the excerpt gate.
        return refs, ()
    if not isinstance(recorded, dict) or recorded.get("version") != 1:
        raise ValueError("invalid tool provenance")
    values = [recorded.get(key) for key in ("sources", "retained", "excerpts")]
    if any(
        not isinstance(value, list) or any(not isinstance(key, str) or not key for key in value)
        for value in values
    ):
        raise ValueError("invalid source classification")
    roots, retained, excerpts = map(set, values)
    if retained & excerpts or retained | excerpts != roots:
        raise ValueError("incomplete source classification")
    if service.journal.source_closure(db, roots) != set(refs):
        raise ValueError("tool lineage changed")
    return roots, retained


def turn_sources(service, owner, turn_id):
    turn = service.turn_payload(owner, turn_id)
    session_id = turn["sessionId"]
    session = service._recovery_session(owner, session_id)
    accepted, unavailable = [], 0
    selected_contexts = []
    if session["archived_at"] is not None:
        return dict(
            turnId=turn_id, sessionId=session_id, status="unavailable", hits=[], unavailableCount=1
        )
    with service.kb_store.connection(owner) as db:
        rows = db.execute(
            "SELECT call_id,tool_name,output_json,source_refs_json FROM agent_tool_calls WHERE turn_id=? AND tool_name IN (?,?) ORDER BY created_at,call_id LIMIT 21",
            (turn_id, *SEARCH_TOOLS),
        ).fetchall()
        for row in rows[:20]:
            try:
                output = json.loads(row["output_json"])
                refs = json.loads(row["source_refs_json"])
                if "hits" not in output and "results" not in output:
                    unavailable += 1
                    continue
                roots, retained = _provenance(service, db, turn_id, row["call_id"], refs)
                service.journal.verify_sources(
                    owner, roots, retained_source_ids=retained, session_id=session_id, db=db
                )
                hits = []
                for index, stored in enumerate(output.get("hits", output.get("results", []))[:50]):
                    if not isinstance(stored, dict):
                        continue
                    hit = {key: stored[key] for key in FIELDS if key in stored}
                    hit.setdefault("resourceId", row["call_id"] + ":" + str(index))
                    hit.setdefault("sourceId", refs[0] if refs else "")
                    hit.setdefault("sourcePath", "")
                    hit.setdefault("title", "")
                    hit.setdefault("level", 3)
                    hit.setdefault("sourceArchived", False)
                    hit.setdefault("score", None)
                    hit.setdefault("modelId", None)
                    if not isinstance(hit.get("text"), str):
                        continue
                    source = db.execute(
                        "SELECT source_type FROM kb_sources WHERE source_key=?", (hit["sourceId"],)
                    ).fetchone()
                    hit["sourceType"] = (
                        source[0]
                        if source
                        else (
                            "public_daily"
                            if row["tool_name"] == "public_daily_search"
                            else hit.get("sourceType", "unknown")
                        )
                    )
                    hits.append(hit)
                accepted.append((hits, roots, retained, refs))
            except (AgentRuntimeError, ValueError, TypeError, KeyError):
                # Do not return even titles/snippets when the old lineage is no longer readable.
                unavailable += 1
        # Full explicit input is reconstructed from immutable positions, not copied
        # into the tool journal. This bounded view does not bound the model input.
        meta = service.journal.metadata(db, turn_id)
        for selection in meta.get("selectedFileVersions", []):
            try:
                from ..local_files.policy import citation_fields

                source = "local_file:" + selection["fileId"]
                refs, _ = service.journal.verify_sources(
                    owner, (source,), session_id=session_id, db=db
                )
                records = db.execute(
                    "SELECT * FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal,location_id LIMIT 51",
                    (selection["fileId"], selection["parseVersion"]),
                ).fetchall()
                if not records:
                    raise ValueError("unavailable file context")
                group = [
                    dict(
                        resourceId=row["node_id"],
                        text=row["text"],
                        sourceId=source,
                        sourceType="local_file",
                        sourceArchived=False,
                        sourcePath=row["title"],
                        title=row["title"],
                        level=3,
                        score=None,
                        scoreKind="explicit_full_context",
                        modelId=None,
                        **citation_fields(db, row["node_id"]),
                    )
                    for row in records
                ]
                accepted.append((group, (source,), (), refs))
                selected_contexts.append(
                    dict(
                        selection,
                        contextStatus="sent" if meta.get("answerContextSent") else "prepared",
                    )
                )
            except (AgentRuntimeError, ValueError, TypeError, KeyError):
                unavailable += 1
        # Recheck only accepted groups, preserving other legal tool results if
        # a different receipt has expired or is revoked at the final boundary.
        hits = []
        for group, roots, retained, recorded_refs in accepted:
            try:
                current_refs, _ = service.journal.verify_sources(
                    owner, roots, retained_source_ids=retained, session_id=session_id, db=db
                )
                if set(current_refs) != set(recorded_refs):
                    raise ValueError("tool lineage changed during read")
                hits.extend(group)
            except (AgentRuntimeError, ValueError):
                unavailable += 1
        result = service.skills.bounded_items(
            "hits",
            hits,
            limit=50,
            turnId=turn_id,
            sessionId=session_id,
            status="unavailable"
            if unavailable and not hits
            else "ready"
            if rows or selected_contexts
            else "not_recorded",
            unavailableCount=unavailable,
            callsTruncated=len(rows) > 20,
            selectedFileContexts=selected_contexts,
        )
    service._recovery_session(owner, session_id)
    return result
