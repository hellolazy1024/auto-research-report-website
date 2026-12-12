"""Explicit selections bypass lexical retrieval; originals remain owner-private."""

import hashlib
import json

from ..agent_runtime.sse import fail
from .policy import verify_selected_versions

MAX_CONTEXT_SEGMENTS = 12000
MAX_CONTEXT_TEXT_BYTES = 16 * 1024 * 1024


def selected_context(service, state):
    """Read one immutable published version per selected file, in selection order."""
    files, seen, evidence, sources = [], set(), set(), set()
    from ..agent_runtime.context_work import check_cancelled

    text_bytes, visited = 0, 0
    remaining_files = len(
        {chip["fileId"] for chip in state.references if chip.get("kind") == "local_file"}
    )
    state.selected_file_revisions = {}
    with (
        service.kb_store.connection(state.owner_user_id) as db,
        service.control_store.connection() as control,
    ):
        verify_selected_versions(db, control, state)
        for chip in state.references:
            check_cancelled(state)
            if chip.get("kind") != "local_file" or chip["fileId"] in seen:
                continue
            identity, version = chip["fileId"], chip["parseVersion"]
            if identity in getattr(state, "excluded_file_ids", ()):
                raise fail("invalid_request")
            seen.add(identity)
            row = db.execute(
                "SELECT * FROM local_files WHERE file_id=? AND deleted_at IS NULL", (identity,)
            ).fetchone()
            if row is None:
                raise fail("source_deleted")
            if row["parse_version"] is None or row["state"] not in {"ready", "processing"}:
                raise fail("version_conflict")
            state.selected_file_revisions[identity] = tuple(
                row[key] for key in ("parse_version", "sha256", "updated_at")
            )
            published = db.execute(
                "SELECT coverage_json FROM local_file_versions WHERE file_id=? AND parse_version=?",
                (identity, version),
            ).fetchone()
            if published is None:
                verify_selected_versions(db, control, state)
                raise fail("version_conflict")
            stats = db.execute(
                "SELECT count(*),COALESCE(sum(length(CAST(text AS BLOB))),0) "
                "FROM local_file_locations_read WHERE file_id=? AND parse_version=?",
                (identity, version),
            ).fetchone()
            segments = []
            # Reserve each remaining file a share before reading any segments;
            # one large selection must not consume the later files' read cap.
            remaining = (MAX_CONTEXT_SEGMENTS - visited) // remaining_files
            byte_share = (MAX_CONTEXT_TEXT_BYTES - text_bytes) // remaining_files
            remaining_files -= 1
            if remaining <= 0 or byte_share <= 0:
                raise fail("local_file_context_too_large")
            stride = max(
                1,
                (stats[0] + remaining - 1) // remaining,
                (stats[1] + byte_share - 1) // byte_share,
            )
            file_text_bytes = 0
            for location in db.execute(
                "SELECT * FROM local_file_locations_read WHERE file_id=? AND parse_version=? "
                "AND ordinal % ? = 0 ORDER BY ordinal,location_id LIMIT ?",
                (identity, version, stride, remaining),
            ):
                check_cancelled(state)
                visited += 1
                size = len(location["text"].encode())
                if file_text_bytes + size > byte_share:
                    break
                file_text_bytes += size
                text_bytes += size
                segments.append(
                    dict(
                        resourceId=location["node_id"],
                        text=location["text"],
                        title=location["title"],
                        fileId=identity,
                        parseVersion=version,
                        locationId=location["location_id"],
                        location=json.loads(location["location_json"]),
                        representation=location["representation"],
                        aiReviewed=bool(location["ai_reviewed"]),
                    )
                )
                evidence.add(location["node_id"])
            if not segments:
                raise fail("local_file_context_too_large" if stats[0] else "version_conflict")
            files.append(
                dict(
                    fileId=identity,
                    parseVersion=version,
                    filename=row["filename"],
                    coverage=json.loads(published[0]),
                    contextStats=dict(totalSegments=stats[0], textBytes=stats[1]),
                    segments=segments,
                )
            )
            sources.add("local_file:" + identity)
    state.local_file_evidence = evidence
    service.track_sources(state, sources)
    service.verify_sources(state, sources)
    state.full_file_context_bytes = json.dumps(
        files, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return files


async def prepare_selected_context(service, state, query):
    import inspect

    from ..agent_runtime.context_work import context_work
    from ..agent_runtime.engine import SkillContext

    if not any(chip.get("kind") == "local_file" for chip in state.references):
        return
    check_budget = getattr(service.answer_generator, "check_budget", None)
    if check_budget is not None:
        check_budget(query)
    context = SkillContext(service.skills, state)
    feature_flags = {
        "report": "use_reports",
        "section": "use_reports",
        "note": "use_notes",
        "daily_report": "use_public_daily",
        "public_selection": "use_public_daily",
    }
    flags = {
        feature_flags[chip["kind"]] for chip in state.references if chip["kind"] in feature_flags
    }
    if flags:
        settings = await context_work(
            service,
            state,
            lambda worker, snapshot: worker.skills.settings(SkillContext(worker.skills, snapshot)),
            content=False,
        )
        if any(not settings[flag] for flag in flags):
            from ..agent_runtime.engine import SkillNotAllowedError

            raise SkillNotAllowedError()
    state.full_file_context = await context_work(
        service,
        state,
        selected_context,
        publish=("local_file_evidence", "selected_file_revisions", "full_file_context_bytes"),
    )
    # The existing selected report/note rules are bounded independently of files.
    selected = await service.skills._private_decision_search(context, query)
    service.track_sources(state, selected.source_refs, selected.retained_source_ids)
    await context_work(
        service,
        state,
        lambda worker, snapshot: worker.verify_sources(snapshot, selected.source_refs),
        content=False,
    )
    required = dict(selectedMaterials=selected.data)
    selections = []
    for index, chip in enumerate(state.references):
        if chip["kind"] == "public_selection":
            item = service.references.public_selection(chip)
            service.register_public_source(state, item["target"], item["highlightText"])
            selections.append(dict(target=item["target"], excerpt=item["highlightText"]))
        elif chip["kind"] == "section" and "anchor" in chip:

            def resolve_selection(worker, snapshot, position=index):
                from ..agent_runtime.context_work import check_cancelled

                check_cancelled(snapshot)
                return worker.references.private_selection(
                    snapshot.owner_user_id,
                    snapshot.references[position],
                    context=SkillContext(worker.skills, snapshot),
                )

            item = await context_work(service, state, resolve_selection, content=False)
            selections.append(dict(target=item["target"], excerpt=item["highlightText"]))
    if selections:
        required["selectedContent"] = service.skills.bounded_items("items", selections)
    state.required_answer_data = required
    preflight = getattr(service.answer_generator, "preflight", None)
    if preflight is not None:
        result = preflight(context=context, query=query)
        if inspect.isawaitable(result):
            await result
    await context_work(service, state, persist_selected_context)


def persist_selected_context(service, state):
    with service.kb_store.transaction(state.owner_user_id) as db:
        service.journal.persist_refs(
            state.owner_user_id,
            db,
            {"local_file:" + file["fileId"] for file in state.full_file_context},
            "turn",
            state.turn_id,
            session_id=state.session_id,
        )
    # No original text is duplicated into history, events or performance logs.
    service.journal.update_metadata(
        state.owner_user_id,
        state.turn_id,
        selectedFileVersions=[
            dict(
                fileId=f["fileId"],
                parseVersion=f["parseVersion"],
                segmentCount=len(f["segments"]),
                contentSha256=hashlib.sha256(
                    json.dumps(f["segments"], ensure_ascii=False, sort_keys=True).encode()
                ).hexdigest(),
            )
            for f in state.full_file_context
        ],
    )
