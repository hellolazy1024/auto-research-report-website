"""Small deterministic conversation titles; no model call or extra content copy."""

import re

DEFAULT_TITLES = {"", "新对话"}


def summarize_title(message):
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", message)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(
        r"^(?:你好[，,！!。 ]*|请(?:你|您)?(?:帮我|帮助我)?\s*|麻烦(?:你|您)?\s*)", "", text
    )
    text = text.strip(" #*`，,。！？!?：:")
    # Keep the user's topic/intent, rather than returning a generic action label.
    text = re.split(r"[。！？!?](?:\s|$)", text, maxsplit=1)[0].strip()
    if not text:
        return "对话内容"
    return text if len(text) <= 40 else text[:39].rstrip() + "…"


def install_session_titles(db):
    if "title_origin" in {row[1] for row in db.execute("PRAGMA table_info(agent_sessions)")}:
        return
    db.execute(
        "ALTER TABLE agent_sessions ADD COLUMN title_origin TEXT NOT NULL DEFAULT 'manual' CHECK(title_origin IN ('manual','pending','auto'))"
    )
    # Older clients only saved the placeholder. Custom existing titles stay manual.
    db.execute("UPDATE agent_sessions SET title_origin='pending' WHERE title IN ('','新对话')")


def apply_initial_title(db, session_id, message, now):
    changed = db.execute(
        "UPDATE agent_sessions SET title=?,title_origin='auto' WHERE session_id=? AND title_origin='pending' AND deleted_at IS NULL AND archived_at IS NULL",
        (summarize_title(message), session_id),
    ).rowcount
    if not changed:
        return
    from ..retrieval.tree_builder import build_search_text

    title = summarize_title(message)
    source = "session:" + session_id
    db.execute(
        "UPDATE kb_sources SET title=?,updated_at=? WHERE source_key=?", (title, now, source)
    )
    for row in db.execute(
        "SELECT node_id,body FROM kb_nodes WHERE source_id=? AND level=1", (source,)
    ).fetchall():
        db.execute(
            "UPDATE kb_nodes SET title=?,search_text=?,updated_at=? WHERE node_id=?",
            (title, build_search_text(title + "\n" + row["body"]), now, row["node_id"]),
        )
