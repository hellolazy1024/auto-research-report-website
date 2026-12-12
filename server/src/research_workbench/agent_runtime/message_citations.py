"""Read saved, authorized answer citations without rerunning retrieval."""

import json

FIELDS = (
    "messageId",
    "citationId",
    "resourceId",
    "url",
    "title",
    "sourcePath",
    "reportId",
    "sectionId",
    "fileId",
    "parseVersion",
    "locationId",
    "location",
    "representation",
    "aiReviewed",
    "publicTarget",
    "paragraphIndex",
)


def message_citations(service, db, message, authorized_sources):
    if message["role"] != "assistant" or not message["turn_id"]:
        return [], None
    meta = service.journal.metadata(db, message["turn_id"])
    saved = meta.get("answerCitations")
    legacy = not isinstance(saved, list)
    if legacy:
        # Legacy recovery uses the indexed turn_id range, not a journal-wide scan.
        # Only citations actually attached to this message can be recovered.
        saved = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload_json FROM agent_turn_events "
                "WHERE turn_id=? AND event_type='citation.attached' ORDER BY seq",
                (message["turn_id"],),
            )
        ]
    citations = []
    unavailable = False
    for stored in saved:
        if not isinstance(stored, dict) or stored.get("messageId") != message["message_id"]:
            continue
        citation = {key: stored[key] for key in FIELDS if key in stored}
        if stored.get("fileId") or str(stored.get("resourceId", "")).startswith("local:"):
            if "local_file:" + str(stored.get("fileId", "")) not in authorized_sources:
                unavailable = True
                continue
            row = db.execute(
                "SELECT node_id FROM local_file_locations WHERE file_id=? "
                "AND parse_version=? AND location_id=?",
                (stored.get("fileId"), stored.get("parseVersion"), stored.get("locationId")),
            ).fetchone()
            if row is None or row[0] != stored.get("resourceId"):
                unavailable = True
                continue
        citations.append(citation)
    local = any(ref.startswith("local_file:") for ref in authorized_sources)
    notice = (
        "原位置不可用；保留当时回答，无法恢复可靠的引用位置。"
        if unavailable or (legacy and local and not citations)
        else None
    )
    return citations, notice
