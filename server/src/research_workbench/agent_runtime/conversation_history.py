"""Ephemeral, owner-scoped answer history with the same replay gates as session views."""

import json

from ..retrieval.tree_builder import estimate_tokens
from .sse import AgentRuntimeError, fail

TRUNCATED = "\n[History truncated]"
MESSAGE_TOKENS = 4  # Allow for role/message framing as well as estimated body tokens.


def message_sources(service, owner, session_id, db, message):
    """Validate the body, including retained-summary exceptions, without replaying evidence."""
    if db.execute(
        "SELECT 1 FROM kb_tombstones WHERE permanently_blocked=1 "
        "AND ((source_type='turn' AND source_id=?) OR (source_type='message' AND source_id=?))",
        (message["turn_id"], message["message_id"]),
    ).fetchone():
        raise fail("stream_resume_unavailable")
    retained = (
        service.journal.metadata(db, message["turn_id"])
        .get("retainedMessages", {})
        .get(message["message_id"], [])
    )
    source_ids = json.loads(message["source_refs_json"])
    refs, _ = service.journal.verify_sources(
        owner,
        source_ids,
        retained_source_ids=retained,
        session_id=session_id,
        db=db,
    )
    excerpts = service.journal.source_closure(db, set(source_ids) - set(retained), excerpt=True)
    return refs, refs - excerpts


def message_bytes(message):
    # A message adds its encoded object and a comma/space to the existing list.
    return len(json.dumps(message, ensure_ascii=False).encode()) + 2


def _truncate(text, budget, byte_budget):
    def fits(value):
        return (
            estimate_tokens(value) <= budget
            and len(json.dumps(value, ensure_ascii=False).encode()) <= byte_budget
        )

    if fits(text):
        return text
    if not fits(TRUNCATED):
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(text[:mid] + TRUNCATED):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + TRUNCATED


def enabled_history_sources(db, refs, settings):
    """A disabled corpus cannot re-enter the request through older answer text."""
    for ref in refs:
        if ref.startswith("note:") and not settings["use_notes"]:
            return False
        if ref.startswith("memory:") and not settings["use_global_memory"]:
            return False
        source = db.execute(
            "SELECT source_type FROM kb_sources WHERE source_key=?", (ref,)
        ).fetchone()
        if source is None:
            continue
        flag = {
            "report": "use_reports",
            "note": "use_notes",
            "public_daily": "use_public_daily",
            "memory": "use_global_memory",
        }.get(source[0])
        if flag and not settings[flag]:
            return False
    return True


def conversation_history(service, state, *, max_turns, max_tokens, max_bytes=128 * 1024):
    """Return recent turns oldest first; register only the history actually sent.

    Call after the final checkpoint under the turn lock. No contents are cached,
    logged, loaded from cold archives, or read from another owner's database.
    """
    if not max_turns or not max_tokens or max_bytes <= 0:
        return []
    owner, session_id = state.owner_user_id, state.session_id
    from .engine import SkillContext

    settings = service.skills.settings(SkillContext(service.skills, state))
    session = service.live_session(owner, session_id)
    if session["archived_at"] is not None:
        raise fail("stream_resume_unavailable")
    selected, used, used_bytes = [], 0, 0
    with service.kb_store.connection(owner) as db:
        try:
            service.kb_store._session(db, session_id)
        except ValueError:
            raise fail("stream_resume_unavailable") from None
        # rowid breaks same-clock ties by insertion order, unlike random turn UUIDs.
        turns = db.execute(
            "SELECT t.* FROM agent_turns t JOIN agent_turns current ON current.turn_id=? "
            "AND current.session_id=t.session_id WHERE t.session_id=? "
            "AND (t.created_at,t.rowid)<(current.created_at,current.rowid) "
            "ORDER BY t.created_at DESC,t.rowid DESC LIMIT ?",
            (state.turn_id, session_id, max_turns),
        ).fetchall()
        for turn in turns:
            entries = []
            for message in db.execute(
                "SELECT * FROM agent_messages WHERE session_id=? AND turn_id=? "
                "AND role IN ('user','assistant') "
                "ORDER BY CASE role WHEN 'user' THEN 0 ELSE 1 END,created_at,rowid",
                (session_id, turn["turn_id"]),
            ):
                if not message["body"].strip() or (
                    message["role"] == "assistant" and turn["state"] != "completed"
                ):
                    continue
                try:
                    refs, retained = message_sources(service, owner, session_id, db, message)
                    from types import SimpleNamespace

                    from ..local_files.retrieval import filter_refs

                    filter_refs(SimpleNamespace(state=state), db, refs)
                except AgentRuntimeError:
                    continue
                if not enabled_history_sources(db, refs, settings):
                    continue
                if refs & getattr(state, "memory_replacements", set()):
                    continue
                entries.append(
                    (
                        dict(role=message["role"], content=message["body"]),
                        refs | {service.journal.history_ref(db, message)},
                        retained,
                    )
                )
            if not entries or entries[0][0]["role"] != "user":
                continue
            cost = sum(MESSAGE_TOKENS + estimate_tokens(msg["content"]) for msg, _, _ in entries)
            size = sum(message_bytes(msg) for msg, _, _ in entries)
            if (cost > max_tokens or size > max_bytes) and not selected:
                # Keep the newest usable turn even if one message is unusually long.
                allowance = max(0, max_tokens // len(entries) - MESSAGE_TOKENS)
                entries = [
                    (dict(msg, content=body), refs, retained)
                    for msg, refs, retained in entries
                    if (
                        body := _truncate(
                            msg["content"],
                            allowance,
                            max_bytes // len(entries) - message_bytes(dict(msg, content="")) + 2,
                        )
                    )
                ]
                if not entries or entries[0][0]["role"] != "user":
                    break
                cost = sum(
                    MESSAGE_TOKENS + estimate_tokens(msg["content"]) for msg, _, _ in entries
                )
                size = sum(message_bytes(msg) for msg, _, _ in entries)
            if used + cost > max_tokens or used_bytes + size > max_bytes:
                break  # Evict whole oldest turns, never isolated questions or answers.
            selected.append(entries)
            used += cost
            used_bytes += size
    history = []
    for entries in reversed(selected):
        for message, refs, retained in entries:
            service.track_sources(state, refs, retained)
            history.append(message)
    return history
