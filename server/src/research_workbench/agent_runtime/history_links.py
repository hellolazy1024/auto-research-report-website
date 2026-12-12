"""Recover source cards from existing durable events, never from answer prose."""

import json
from collections import defaultdict

from .sse import AgentRuntimeError, TurnRuntimeState


def index_cold_history_links(records):
    citations = defaultdict(list)
    runtime_metadata = {}
    for record in records:
        row = record["row"]
        if record["table"] == "agent_turn_events" and row["event_type"] == "citation.attached":
            citations[row["turn_id"]].append(row)
        elif (
            record["table"] == "agent_tool_calls" and row["call_id"] == row["turn_id"] + ":runtime"
        ):
            runtime_metadata[row["turn_id"]] = row["output_json"]
    return citations, runtime_metadata


def restore_links(service, owner, session, message, *, cold_index=None):
    from .engine import SkillContext, public_url

    result = {"citations": [], "references": []}
    if message.get("source_redacted") or not message.get("turn_id"):
        return result
    turn_id, session_id = message["turn_id"], session["session_id"]
    state = TurnRuntimeState(turn_id, owner, session_id, 0)
    context = SkillContext(service.skills, state)
    with service.kb_store.connection(owner) as db:
        try:
            if cold_index is None:
                events = db.execute(
                    "SELECT * FROM agent_turn_events WHERE turn_id=? AND event_type='citation.attached' ORDER BY seq",
                    (turn_id,),
                ).fetchall()
                meta = service.journal.metadata(db, turn_id)
            else:
                citations, runtime_metadata = cold_index
                events = citations.get(turn_id, ())
                meta = json.loads(runtime_metadata.get(turn_id) or "{}")
        except (ValueError, TypeError, RecursionError):
            return result
        if type(meta) is not dict:
            return result
        if message["role"] == "user":
            request = meta.get("request")
            references = request.get("references") if type(request) is dict else None
            if type(references) is not list:
                return result
            for chip in references:
                try:
                    result["references"].extend(
                        service.references.resolve(owner, [chip], context=context, resolved=True)
                    )
                except (AgentRuntimeError, ValueError, TypeError, KeyError):
                    continue
        else:
            retained = meta.get("retainedEvents", {})
            if type(retained) is not dict:
                return result
            for event in events:
                try:
                    payload = json.loads(event["payload_json"])
                    if (
                        type(payload) is not dict
                        or payload.get("messageId") != message["message_id"]
                    ):
                        continue
                    if cold_index is None:
                        service.journal.event_provenance(db, turn_id, event)
                    else:
                        service.journal.verify_sources(
                            owner,
                            json.loads(event["source_refs_json"]),
                            retained_source_ids=retained.get(str(event["seq"]), []),
                            session_id=session_id,
                            db=db,
                        )
                    # Public targets are only issued by the verified publication
                    # adapter; their fixed source identity is checked above.
                    if payload.get("fileId"):
                        # File citations are restored below from their durable receipt;
                        # a fresh empty turn has no original file selection policy.
                        continue
                    if "url" in payload:
                        public_url(payload["url"])
                    elif "publicTarget" not in payload:
                        node = db.execute(
                            "SELECT * FROM kb_nodes WHERE node_id=?", (payload["resourceId"],)
                        ).fetchone()
                        if node is None:
                            continue
                        # Historical reads use current source permissions, without
                        # inventing an active paid-turn authorization version.
                        service.skills.authorize_node(context, db, node)
                    result["citations"].append(
                        {
                            key: payload[key]
                            for key in (
                                "messageId",
                                "citationId",
                                "resourceId",
                                "url",
                                "title",
                                "publicTarget",
                                "paragraphIndex",
                            )
                            if key in payload
                        }
                    )
                except (AgentRuntimeError, ValueError, TypeError, KeyError):
                    continue
            saved = meta.get("answerCitations")
            if not isinstance(saved, list):
                saved = []
                for event in events:
                    try:
                        saved.append(json.loads(event["payload_json"]))
                    except (ValueError, TypeError, KeyError):
                        continue
            from ..local_files.policy import allowed
            from .message_citations import FIELDS

            for citation in saved:
                if (
                    not isinstance(citation, dict)
                    or citation.get("messageId") != message["message_id"]
                    or not citation.get("fileId")
                ):
                    continue
                row = db.execute(
                    "SELECT node_id FROM local_file_locations WHERE file_id=? AND parse_version=? AND location_id=?",
                    (citation["fileId"], citation.get("parseVersion"), citation.get("locationId")),
                ).fetchone()
                with service.control_store.connection() as control:
                    permitted = allowed(
                        db, citation["fileId"], session_id, control=control, owner=owner
                    )
                if row is not None and row[0] == citation.get("resourceId") and permitted:
                    result["citations"].append(
                        {key: citation[key] for key in FIELDS if key in citation}
                    )
    if message["role"] == "assistant":
        from .answer_paragraphs import restore_paragraphs

        paragraphs = restore_paragraphs(meta, message.get("body", ""), result["citations"])
        if paragraphs is not None:
            result["paragraphs"] = paragraphs
    return result
