"""Local file note targets reuse immutable, ingest-time locations."""

from ..agent_notes.validation import NotesError
from .policy import allowed


def validate_target(target):
    from ..agent_notes.validation import fields, integer, require, string, uuid_value

    fields(
        target,
        (
            "fileId",
            "parseVersion",
            "locationId",
            "sessionId",
            "selection",
            "textSelection",
            "title",
        ),
        ("fileId", "parseVersion", "locationId", "sessionId"),
    )
    target["fileId"] = uuid_value(target["fileId"])
    target["sessionId"] = uuid_value(target["sessionId"])
    string(target["parseVersion"], 1, 100)
    string(target["locationId"], 1, 100)
    if "title" in target:
        string(target["title"], 0, 500)
    require(not ("selection" in target and "textSelection" in target))
    for name in ("selection", "textSelection"):
        if name in target:
            selection = target[name]
            fields(selection, ("start", "end"), ("start", "end"))
            require(integer(selection["end"]) > integer(selection["start"], 0))
    return target


def preflight(service, db, owner, event):
    target = event.get("target", {})
    if "fileId" not in target:
        return
    with service.control.connection() as control:
        if not allowed(db, target["fileId"], target["sessionId"], control=control, owner=owner):
            raise NotesError(404, "not_found")
    file = db.execute(
        "SELECT * FROM local_files WHERE file_id=? AND parse_version IS NOT NULL AND deleted_at IS NULL",
        (target["fileId"],),
    ).fetchone()
    loc = db.execute(
        "SELECT * FROM local_file_locations_read WHERE file_id=? AND parse_version=? AND location_id=?",
        (target["fileId"], target["parseVersion"], target["locationId"]),
    ).fetchone()
    if file is None or loc is None:
        raise NotesError(409, "version_conflict")
    text = loc["text"]
    selection = target.get("selection")
    original_selection = target.get("textSelection")
    if original_selection:
        # TXT coordinates use the immutable original, never OCR or regenerated text.
        import os
        import stat

        from .parsing import decode
        from .service import LocalFileService

        if file["format"] != "txt" or loc["representation"] != "native":
            raise NotesError(400, "validation_failed")
        with LocalFileService(service.control, service.kb).directory(owner) as directory:
            try:
                descriptor = os.open(
                    target["fileId"] + ".raw", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory
                )
            except OSError:
                raise NotesError(409, "source_deleted") from None
        with os.fdopen(descriptor, "rb") as original:
            info = os.fstat(original.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != file["byte_length"]
            ):
                raise NotesError(409, "source_deleted")
            text = decode(original.read())
        if original_selection["end"] > len(text):
            raise NotesError(400, "validation_failed")
        text = text[original_selection["start"] : original_selection["end"]]
    elif selection:
        if selection["end"] > len(text):
            raise NotesError(400, "validation_failed")
        text = text[selection["start"] : selection["end"]]
    highlight = event.get("highlightText", "")
    if highlight and (
        highlight != text if selection or original_selection else highlight not in text
    ):
        raise NotesError(400, "validation_failed")


def view(service, db, owner, record, row, event, *, session_id=None, external=False):
    if external:
        return None
    target = event["target"]
    file = db.execute("SELECT * FROM local_files WHERE file_id=?", (target["fileId"],)).fetchone()
    deleted = file is None or file["deleted_at"] is not None
    permitted = False
    if not deleted:
        with service.control.connection() as control:
            permitted = allowed(
                db,
                target["fileId"],
                session_id or target["sessionId"],
                control=control,
                owner=owner,
            )
    state = "deleted" if deleted else "available" if permitted else "scope_unavailable"
    if not permitted:
        event["target"] = {
            k: v
            for k, v in target.items()
            if k
            in {"fileId", "parseVersion", "locationId", "sessionId", "selection", "textSelection"}
        }
    event.update(
        version=record["version"],
        updatedAt=record["updatedAt"],
        highlightText=row["highlight_text"] if permitted else "",
        noteMarkdown=row["note_markdown"] if session_id is None or permitted else "",
        noteId=record["noteId"],
        indexState=record["indexState"],
        sourceState=state,
        sourceMessage="来源已删除" if deleted else "当前范围不可用" if not permitted else None,
    )
    return event
