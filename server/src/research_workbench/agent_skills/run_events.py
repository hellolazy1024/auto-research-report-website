"""Transaction-only, content-free persistent events. SSE reads after commit."""

import json

from ..research_contracts import SkillSseEnvelope

REPLAY_SECONDS = 900
REPLAY_EVENTS = 512


def installed(db):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_skill_run_events'").fetchone()
    )


def append_event(db, run_id, event_type, data, now):
    row = db.execute(
        "UPDATE agent_skill_runs SET event_seq=event_seq+1 WHERE run_id=? RETURNING event_seq,revision",
        (run_id,),
    ).fetchone()
    event = SkillSseEnvelope(
        schemaVersion=1, runId=run_id, seq=row[0], type=event_type, revision=row[1], data=data
    )
    db.execute(
        "INSERT INTO agent_skill_run_events VALUES(?,?,?,?,?,?)",
        (run_id, event.seq, event_type, event.revision, event.data.model_dump_json(), now),
    )
    db.execute(
        "DELETE FROM agent_skill_run_events WHERE run_id=? AND (seq<=? OR created_at<=?)",
        (run_id, event.seq - REPLAY_EVENTS, now - REPLAY_SECONDS),
    )
    return event


def decode_event(row):
    return SkillSseEnvelope(
        schemaVersion=1,
        runId=row["run_id"],
        seq=row["seq"],
        type=row["event_type"],
        revision=row["revision"],
        data=json.loads(row["payload_json"]),
    )
