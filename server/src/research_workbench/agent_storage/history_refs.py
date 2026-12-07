"""Content-free message identities shared by runtime and durable source readers."""

import hashlib
import json


def _json(value):
    return (
        json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        )
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def history_ref(db, message):
    version = hashlib.sha256(
        _json({k: message[k] for k in ("body", "role", "created_at", "source_refs_json")}).encode()
    ).hexdigest()
    return "history:" + _json(
        [
            db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0],
            message["session_id"],
            message["turn_id"],
            message["message_id"],
            version,
        ]
    )


def history_message(db, key, *, session_check):
    identity = json.loads(key.removeprefix("history:"))
    if (
        not isinstance(identity, list)
        or len(identity) != 5
        or any(not isinstance(part, str) or not part for part in identity)
    ):
        raise ValueError("invalid history identity")
    owner, session_id, turn_id, message_id, _ = identity
    if owner != db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0]:
        raise ValueError("foreign history owner")
    session_check(db, session_id)
    row = db.execute(
        "SELECT m.* FROM agent_messages m JOIN agent_turns t ON t.turn_id=m.turn_id "
        "AND t.session_id=m.session_id WHERE m.message_id=? AND m.session_id=? "
        "AND m.turn_id=? AND (m.role='user' OR (m.role='assistant' AND t.state='completed'))",
        (message_id, session_id, turn_id),
    ).fetchone()
    if row is None or not row["body"] or history_ref(db, row) != key:
        raise ValueError("changed history message")
    if db.execute(
        "SELECT 1 FROM kb_tombstones WHERE permanently_blocked=1 AND "
        "((source_type='turn' AND source_id=?) OR (source_type='message' AND source_id=?))",
        (turn_id, message_id),
    ).fetchone():
        raise ValueError("revoked history message")
    return row
