"""Bounded replay projections and exact, typed provenance (never prose matching)."""

import json

PAGE_ROWS = 100
CELL_BYTES = 256 * 1024
BATCH_BYTES = 4 * 1024 * 1024
FIELD_KINDS = {
    "source_id": "source",
    "sourceId": "source",
    "source_key": "source",
    "node_id": "kb_node",
    "nodeId": "kb_node",
    "parent_node_id": "kb_node",
    "report": "report",  # Legacy structured notepad provenance.
    "report_id": "report",
    "reportId": "report",
    "fileId": "local_file",
    "file_id": "local_file",
    "note_id": "note",
    "noteId": "note",
    "memory_id": "memory",
    "memoryId": "memory",
    "session_id": "session",
    "sessionId": "session",
    "turn_id": "turn",
    "turnId": "turn",
}
JSON_FIELDS = {"source_refs_json", "input_json", "output_json", "payload_json", "notepad_json"}
REF_FIELDS = {"source_refs_json", "source_refs", "sourceRefs"}


def _fail():
    from .revocation_log import RevocationReplayError

    raise RevocationReplayError()


def bounded_rows(db, table, columns, *, where="1", params=()):
    """Keyset pages, checked in SQL before payloads cross the Python boundary.

    Size-only pages contain at most 100 rows. Payload pages total at most 4 MiB;
    each cell is capped at 256 KiB. Rechecking lengths in the payload statement
    also rejects a changed row instead of fetching a concurrently enlarged cell.
    """
    columns = tuple(columns)
    lengths = [f"COALESCE(length(CAST({col} AS BLOB)),0)" for col in columns]
    last, operator = -(2**63), ">="
    while True:
        sizes = db.execute(
            f"SELECT rowid,{','.join(lengths)} FROM {table} WHERE ({where}) AND rowid{operator}? ORDER BY rowid ASC LIMIT ?",
            (*params, last, PAGE_ROWS),
        ).fetchall()
        if not sizes:
            return
        offset = 0
        while offset < len(sizes):
            group, used = [], 0
            while offset < len(sizes):
                row = sizes[offset]
                if any(size > CELL_BYTES for size in row[1:]) or sum(row[1:]) > BATCH_BYTES:
                    _fail()
                size = sum(row[1:])
                if group and used + size > BATCH_BYTES:
                    break
                group.append(row)
                used += size
                offset += 1
            clauses, values = [], []
            for row in group:
                clauses.append(
                    "(rowid=? AND " + " AND ".join(f"{expr}=?" for expr in lengths) + ")"
                )
                values.extend(row)
            page = db.execute(
                f"SELECT rowid,{','.join(columns)} FROM {table} WHERE "
                + " OR ".join(clauses)
                + " ORDER BY rowid ASC LIMIT ?",
                (*values, PAGE_ROWS),
            ).fetchall()
            if len(page) != len(group):
                _fail()
            for row in page:
                yield dict(zip(("_rowid", *columns), row, strict=True))
            del page
        last, operator = sizes[-1][0], ">"


def _decode(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        _fail()


def reference_pairs(value, *, source_refs=False, depth=0):
    """Only schema-defined identity fields and explicit reference arrays are evidence."""
    if depth > 32:
        _fail()
    if source_refs:
        value = _decode(value)
        if isinstance(value, str):
            yield "source", value
            return
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FIELD_KINDS and isinstance(child, str):
                typed = FIELD_KINDS[key]
                if key in {"source_id", "sourceId"} and isinstance(
                    value.get("source_type", value.get("sourceType")), str
                ):
                    typed = value.get("source_type", value.get("sourceType"))
                yield typed, child
            elif key in REF_FIELDS:
                yield from reference_pairs(child, source_refs=True, depth=depth + 1)
            elif key in JSON_FIELDS:
                yield from reference_pairs(_decode(child), depth=depth + 1)
            elif isinstance(child, (dict, list)):
                yield from reference_pairs(child, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for child in value:
            if source_refs and isinstance(child, str):
                yield "source", child
            elif isinstance(child, (dict, list)):
                yield from reference_pairs(child, source_refs=source_refs, depth=depth + 1)


def references(value, identities, *, kind=None, source_refs=False):
    if isinstance(identities, dict):
        typed_identities = identities
    else:
        identities = {identities} if isinstance(identities, str) else set(identities)
        if kind is None:
            raise ValueError("typed identities required")
        typed_identities = {kind: identities}
    if isinstance(value, str) and not source_refs:
        # Callers pass only structured JSON columns, never body/title/summary text.
        value = _decode(value)
    from .revocation_log import KINDS, revocation_selector

    for typed, identity in reference_pairs(value, source_refs=source_refs):
        allowed = typed_identities.get(typed, ())
        if identity in allowed:
            return True
        # Opaque facts can outlive their original hot identity row. Compare a
        # structured reference's domain-separated selector, never its prose.
        if typed in KINDS and revocation_selector(typed, identity) in allowed:
            return True
    return False


def replay_projection(table):
    return {
        "agent_memories": ("memory_id", "session_id", "source_refs_json"),
        "agent_messages": ("message_id", "session_id", "turn_id", "source_refs_json"),
        "agent_tool_calls": ("call_id", "turn_id", "input_json", "output_json", "source_refs_json"),
        "agent_turn_events": ("turn_id", "seq", "payload_json", "source_refs_json"),
        "agent_sessions": ("session_id", "notepad_json"),
        "agent_turns": ("turn_id", "session_id"),
        "kb_nodes": ("node_id", "source_id", "session_id", "memory_id", "note_id"),
        "highlight_notes": ("note_id", "source_id", "report_id", "version", "deleted_at"),
    }[table]
