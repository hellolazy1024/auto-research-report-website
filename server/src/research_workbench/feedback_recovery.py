"""Offline feedback restore barrier, kept in the workbench revocation directory."""

import os
import stat
from pathlib import Path
from uuid import uuid4


def private_folder(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode & 0o077:
        raise ValueError("feedback storage requires a private directory")
    return folder


def private_database(path, *, create):
    flags = os.O_RDWR | os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            raise ValueError("invalid feedback database")
    finally:
        os.close(fd)


def attach(db, path):
    db.execute("ATTACH DATABASE ? AS barrier", (path.as_uri() + "?mode=rw",))
    # SQLite's super-journal commits both files together in rollback-journal mode.
    for schema in ("main", "barrier"):
        if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete":
            raise ValueError("feedback requires DELETE journal mode")
        db.execute(f"PRAGMA {schema}.synchronous=EXTRA")


def initialize(db):
    db.execute("CREATE TABLE recovery_cursor (seq INTEGER NOT NULL, token TEXT NOT NULL)")
    db.execute("""CREATE TABLE barrier.events (
        seq INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE, id TEXT, owner TEXT,
        request_key TEXT, action TEXT NOT NULL, revision INTEGER, updated TEXT)""")
    db.execute("CREATE INDEX barrier.events_by_feedback ON events(id,action)")
    token = str(uuid4())
    db.execute("INSERT INTO barrier.events(seq,token,action) VALUES (0,?,'init')", (token,))
    db.execute("INSERT INTO recovery_cursor VALUES (0,?)", (token,))
    db.execute("PRAGMA user_version=2")


def record(db, fid, action, revision, updated):
    owner, request_key = db.execute(
        "SELECT owner,request_key FROM creation_receipts WHERE id=?", (fid,)
    ).fetchone()
    if action == "delete":
        # Keep chain checkpoints for old backups; erase superseded withdrawal metadata.
        db.execute(
            """UPDATE barrier.events SET id=NULL,owner=NULL,request_key=NULL,action='superseded',
            revision=NULL,updated=NULL WHERE id=? AND action IN ('withdraw','clear_route')""",
            (fid,),
        )
    token = str(uuid4())
    seq = db.execute(
        """INSERT INTO barrier.events(token,id,owner,request_key,action,revision,updated)
        VALUES (?,?,?,?,?,?,?)""",
        (token, fid, owner, request_key, action, revision, updated),
    ).lastrowid
    db.execute("UPDATE recovery_cursor SET seq=?,token=?", (seq, token))


def verify(db, *, replay=False):
    cursor = db.execute("SELECT seq,token FROM recovery_cursor").fetchone()
    if (
        not cursor
        or not db.execute(
            "SELECT 1 FROM barrier.events WHERE seq=? AND token=?", tuple(cursor)
        ).fetchone()
    ):
        raise ValueError("feedback recovery requires the matching current revocation journal")
    head = db.execute("SELECT seq,token FROM barrier.events ORDER BY seq DESC LIMIT 1").fetchone()
    if cursor[0] == head[0]:
        return
    if not replay:
        raise ValueError("feedback database requires offline revocation replay")
    # A later deletion also covers an earlier withdrawal whose edit is absent from the backup.
    events = db.execute(
        """SELECT e.* FROM barrier.events e JOIN
        (SELECT id,MAX(seq) AS seq FROM barrier.events WHERE seq>? AND id IS NOT NULL GROUP BY id) last
        ON last.seq=e.seq ORDER BY e.seq""",
        (cursor[0],),
    )
    for event in events:
        fid, revision = event["id"], event["revision"]
        if event["action"] == "delete":
            db.execute("DELETE FROM feedback WHERE id=?", (fid,))
            db.execute(
                """INSERT INTO creation_receipts(owner,request_key,digest,id) VALUES (?,?,NULL,?)
                ON CONFLICT(owner,request_key) DO UPDATE SET digest=NULL WHERE id=excluded.id""",
                (event["owner"], event["request_key"], fid),
            )
            receipt = db.execute(
                "SELECT id FROM creation_receipts WHERE owner=? AND request_key=?",
                (event["owner"], event["request_key"]),
            ).fetchone()
            if receipt[0] != fid:
                raise ValueError("feedback creation receipt diverged")
        elif event["action"] == "clear_route":
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_routes'"
            ).fetchone():
                db.execute("DELETE FROM feedback_routes WHERE id=?", (fid,))
        elif event["action"] == "withdraw":
            changed = db.execute(
                """UPDATE feedback SET revision=?,state='withdrawn',updated=?
                WHERE id=? AND revision=? AND state='active'""",
                (revision, event["updated"], fid, revision - 1),
            )
            if changed.rowcount != 1:
                raise ValueError("withdrawn feedback requires a backup containing its last edit")
            db.execute(
                """INSERT INTO versions SELECT id,?,rating,reason,note,? FROM versions
                WHERE id=? AND revision=?""",
                (revision, event["updated"], fid, revision - 1),
            )
        else:
            raise ValueError("unsupported feedback revocation")
    db.execute("UPDATE recovery_cursor SET seq=?,token=?", tuple(head))


if __name__ == "__main__":
    import argparse

    from .feedback_store import FeedbackStore

    parser = argparse.ArgumentParser(
        description="Upgrade the verified live v1 feedback database offline"
    )
    parser.add_argument("--adopt-live-v1", action="store_true", required=True)
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("revocation_dir", type=Path)
    args = parser.parse_args()
    FeedbackStore(args.data_dir.resolve(), args.revocation_dir.resolve(), adopt_live_v1=True)
