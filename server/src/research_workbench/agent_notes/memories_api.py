"""Session-only memory and consent routes; no administrator content surface."""

import json

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from ..agent_storage.user_kb_store import SourceArchivedError, SourceDeletedError, _source_ancestors
from ..retrieval.tree_builder import build_search_text
from .hmac_auth import read_bounded_body, reject_duplicate_headers, require_json
from .service import query_integer, query_parameters
from .validation import (
    MAX_EVENT_BYTES,
    RESPONSE_HEADERS,
    NotesError,
    fields,
    integer,
    iso_time,
    parse_strict_json_bytes,
    require,
    string,
    uuid_value,
)


class MemoriesService:
    def __init__(self, notes_service):
        self.notes = notes_service
        self.kb = notes_service.kb

    @staticmethod
    def _memory(db, memory_id):
        row = db.execute("SELECT * FROM agent_memories WHERE memory_id=?", (memory_id,)).fetchone()
        if row is None:
            raise NotesError(404, "not_found")
        return row

    @staticmethod
    def _payload(row, db):
        payload = {
            "memoryId": row["memory_id"],
            "sessionId": row["session_id"],
            "body": row["body"] if row["state"] != "retracted" else "",
            "state": row["state"],
            "status": "confirmed" if row["state"] == "committed" else row["state"],
            "version": row["version"],
            "consentVersion": row["consent_version"],
            "sourceRefs": json.loads(row["source_refs_json"])
            if row["state"] != "retracted"
            else [],
            "createdAt": iso_time(row["created_at"]),
            "updatedAt": iso_time(row["updated_at"]),
            "deletedAt": iso_time(row["deleted_at"]) if row["deleted_at"] is not None else None,
        }
        if row["state"] != "retracted" and row["deleted_at"] is None:
            policy = db.execute(
                "SELECT * FROM agent_memory_meta WHERE memory_id=?", (row["memory_id"],)
            ).fetchone()
            if policy:
                payload.update(
                    kind=policy["kind"],
                    scope=policy["scope"],
                    studyId=policy["study_id"],
                    evidenceStatus=policy["evidence_status"],
                    manualLock=bool(policy["manual_lock"]),
                )
                payload["memoryType"] = (
                    "conclusion" if policy["kind"] == "research_finding" else "preference"
                )
                if policy["evidence_status"] == "source_supported":
                    manifest = json.loads(policy["evidence_manifest_json"])
                    node = db.execute(
                        "SELECT source_id FROM kb_nodes WHERE node_id=?", (manifest["node_id"],)
                    ).fetchone()
                    payload["evidenceSources"] = [
                        dict(
                            reportId=source["source_id"],
                            reportVersion=source["source_version"],
                            studyId=source["study_id"],
                            nodeId=manifest["node_id"],
                            readableUntil=iso_time(source["readable_until"]),
                        )
                        for source in manifest["sources"]
                        if node and source["source_key"] == node[0]
                    ]
            session = db.execute(
                "SELECT title,study_id FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL",
                (row["session_id"],),
            ).fetchone()
            if session:
                payload["sourceSessionTitle"] = session["title"]
            meta = db.execute(
                "SELECT cursor FROM note_sync_cursors WHERE source_app=?",
                ("@memory-v1:meta:" + row["memory_id"],),
            ).fetchone()
            if meta:
                payload["memoryType"] = json.loads(meta[0])["memoryType"]
        return payload

    @staticmethod
    def _prune_retracted_memory_meta(db):
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app LIKE '@memory-v1:meta:%' AND NOT EXISTS (SELECT 1 FROM agent_memories m WHERE source_app='@memory-v1:meta:'||m.memory_id AND m.state!='retracted' AND m.deleted_at IS NULL)"
        )

    def _readable(self, db, owner, memory):
        from ..agent_storage.memory_records import meta_readable

        if not meta_readable(db, memory["memory_id"], management=True):
            return False
        tomb = db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='memory' AND source_id=? AND permanently_blocked=1",
            (memory["memory_id"],),
        ).fetchone()
        if tomb:
            return False
        try:
            sources = json.loads(memory["source_refs_json"])
            for source_id in sources:
                self.kb._source(db, source_id, self.notes.clock(), excerpt=True)
            for key in _source_ancestors(db, sources):
                source = db.execute(
                    "SELECT source_type,source_id FROM kb_sources WHERE source_key=?", (key,)
                ).fetchone()
                if source and source["source_type"] == "report":
                    report = self.notes.report_state(owner, source["source_id"], db)
                    if report["deleted"] or report["archived"]:
                        return False
                    indexed = db.execute(
                        "SELECT source_version,study_id FROM kb_sources WHERE source_key=?", (key,)
                    ).fetchone()
                    if (
                        str(report["report_version"]) != indexed[0]
                        or report["study_id"] != indexed[1]
                    ):
                        return False
            return True
        except (SourceArchivedError, SourceDeletedError):
            return False
        except NotesError as error:
            if error.status_code == 404:
                return False
            raise

    def get_memory(self, member, memory_id):
        """Reauthorize provenance immediately before opening the existing reader."""
        owner = member["user_id"]
        self.notes.current_member(member)
        with self.kb.transaction(owner) as db:
            row = self._memory(db, memory_id)
            session = db.execute(
                "SELECT deleted_at FROM agent_sessions WHERE session_id=?", (row["session_id"],)
            ).fetchone()
            if (
                row["state"] != "committed"
                or row["deleted_at"] is not None
                or not session
                or session[0] is not None
                or not self._readable(db, owner, row)
            ):
                raise NotesError(404, "not_found")
            result = self._payload(row, db)
            self.notes.current_member(member)
            return result

    def list_memories(self, member, params):
        owner = member["user_id"]
        self.notes.current_member(member)
        status = params.get("status")
        require(status in (None, "proposed", "committed", "confirmed", "retracted"))
        state = "committed" if status == "confirmed" else status
        query = params.get("q", "")
        require(isinstance(query, str) and len(query) <= 200)
        kind = params.get("kind")
        require(kind in (None, "preference", "research_finding"))
        require(not ("study_id" in params and "project_id" in params))
        study = params.get("study_id", params.get("project_id"))
        if study is not None:
            study = uuid_value(study)
            self.notes.check_project(owner, study)
        limit = query_integer(params.get("limit"), 50)
        offset = query_integer(params.get("offset"), 0, minimum=0, maximum=1_000_000)
        with self.kb.transaction(owner) as db:
            self.notes.current_member(member)
            self._prune_retracted_memory_meta(db)
            rows = db.execute(
                "SELECT m.* FROM agent_memories m JOIN agent_sessions s ON s.session_id=m.session_id WHERE s.deleted_at IS NULL AND (? IS NULL OR s.study_id=?) AND ((? IS NULL AND m.state!='retracted' AND m.deleted_at IS NULL) OR m.state=?) ORDER BY m.created_at,m.memory_id",
                (study, study, state, state),
            )
            items, skipped = [], 0
            for row in rows:
                if row["state"] != "retracted" and not self._readable(db, owner, row):
                    continue
                payload = self._payload(row, db)
                session = db.execute(
                    "SELECT study_id FROM agent_sessions WHERE session_id=?", (row["session_id"],)
                ).fetchone()
                if session and session[0]:
                    with self.notes.control.connection() as control:
                        project = control.execute(
                            "SELECT name FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                            (session[0], owner),
                        ).fetchone()
                    if project:
                        payload["sourceStudyTitle"] = project[0]
                if query.casefold() not in row["body"].casefold():
                    continue
                if kind and (
                    (
                        payload.get("kind") == "research_finding"
                        or payload.get("memoryType") == "conclusion"
                    )
                    != (kind == "research_finding")
                ):
                    continue
                if skipped < offset:
                    skipped += 1
                    continue
                items.append(payload)
                if len(items) > limit:
                    break
            self.notes.current_member(member)
        return {
            "items": items[:limit],
            "limit": limit,
            "offset": offset,
            "hasMore": len(items) > limit,
        }

    def _erase_memory(self, db, owner, memory_id, *, member=None, suppress=True):
        from ..agent_storage.memory_records import erase_memory, suppress_memory

        if member is not None:
            self.notes.current_member(member)
        if suppress:
            from .service import _revocation_log

            if self.notes.revocation_recorder is None:
                _revocation_log()  # Validate the complete installed denial API first.
            suppress_memory(
                self.kb,
                db,
                owner,
                memory_id,
                self.notes.clock(),
                recorder=self.notes.record_bypass_revocation,
                revocation_dir=self.kb.revocation_dir
                or getattr(self.notes.auth_config, "revocation_dir", None),
            )
        erase_memory(
            self.kb,
            db,
            owner,
            memory_id,
            now=self.notes.clock(),
            record=self.notes.record_bypass_revocation,
            note_changed=self.notes._record,
        )

    def transition(self, member, memory_id, action):
        owner = member["user_id"]
        self.notes.current_member(member)
        with self.kb.transaction(owner) as db:
            row = self._memory(db, memory_id)
            self.notes.current_member(member, writing=action == "confirm")
            if action in {"delete", "undo"} and (
                row["state"] == "retracted" or row["deleted_at"] is not None
            ):
                return self._payload(row, db)
            if action in {"confirm", "reject"}:
                if row["state"] != "proposed" or row["deleted_at"] is not None:
                    raise NotesError(409, "state_conflict")
                if action == "confirm":
                    session = db.execute(
                        "SELECT deleted_at,archived_at FROM agent_sessions WHERE session_id=?",
                        (row["session_id"],),
                    ).fetchone()
                    if session is None or session["deleted_at"] is not None:
                        raise NotesError(404, "not_found")
                    if session["archived_at"] is not None or not self._readable(db, owner, row):
                        raise NotesError(409, "state_conflict")
                    try:
                        self.kb.confirm_memory(owner, memory_id)
                    except (ValueError, SourceDeletedError, SourceArchivedError):
                        raise NotesError(409, "state_conflict") from None
                else:
                    # agent_memories CHECK permits proposed/committed/retracted.
                    # Rejection uses the same permanent erasure as owner undo.
                    self._erase_memory(db, owner, memory_id, member=member)
            else:
                self._erase_memory(db, owner, memory_id, member=member)
            self._prune_retracted_memory_meta(db)
            self.notes.current_member(member, writing=action == "confirm")
            return self._payload(self._memory(db, memory_id), db)

    def patch_memory(self, member, memory_id, body):
        fields(body, ("body", "version", "confirm", "memoryType"), ("body", "version"))
        original = string(body["body"])
        text = original.strip()
        require(bool(text) and len(original.encode("utf-8")) <= 40_000)
        expected = integer(body["version"])
        if "confirm" in body:
            require(type(body["confirm"]) is bool)
        if "memoryType" in body:
            require(body["memoryType"] in ("conclusion", "preference", "hypothesis"))
        owner = member["user_id"]
        self.notes.current_member(member)
        with self.notes.control.transaction():
            with self.kb.transaction(owner) as db:
                row = self._memory(db, memory_id)
                self.notes.current_member(member, writing=True)
                if row["state"] == "retracted" or row["deleted_at"] is not None:
                    raise NotesError(409, "state_conflict")
                if row["version"] != expected:
                    raise NotesError(409, "version_conflict")
                session = db.execute(
                    "SELECT deleted_at,archived_at FROM agent_sessions WHERE session_id=?",
                    (row["session_id"],),
                ).fetchone()
                if session is None or session["deleted_at"] is not None:
                    raise NotesError(404, "not_found")
                if session["archived_at"] is not None or not self._readable(db, owner, row):
                    raise NotesError(409, "state_conflict")
                now = self.notes.clock()
                policy = db.execute(
                    "SELECT * FROM agent_memory_meta WHERE memory_id=?", (memory_id,)
                ).fetchone()
                if policy:
                    from ..agent_runtime.memory_policy import safe_text
                    from ..agent_storage.memory_records import replace_manual

                    require(safe_text(text))
                    identity = replace_manual(
                        self.kb,
                        db,
                        owner,
                        row,
                        policy,
                        text,
                        now,
                        erase=lambda: self._erase_memory(
                            db, owner, memory_id, member=member, suppress=False
                        ),
                    )
                    return self._payload(self._memory(db, identity), db)
                changed = db.execute(
                    "UPDATE agent_memories SET body=?,version=version+1,updated_at=? WHERE memory_id=? AND version=?",
                    (text, now, memory_id, expected),
                ).rowcount
                if changed != 1:
                    raise NotesError(409, "version_conflict")
                if "memoryType" in body:
                    db.execute(
                        "INSERT INTO note_sync_cursors VALUES(?,?,?) ON CONFLICT(source_app) DO UPDATE SET cursor=excluded.cursor,updated_at=excluded.updated_at",
                        (
                            "@memory-v1:meta:" + memory_id,
                            json.dumps({"memoryType": body["memoryType"]}, separators=(",", ":")),
                            now,
                        ),
                    )
                if body.get("confirm") is True and row["state"] == "proposed":
                    try:
                        self.kb._commit_memory(db, self._memory(db, memory_id), now, None)
                    except (ValueError, SourceDeletedError, SourceArchivedError):
                        raise NotesError(409, "state_conflict") from None
                updated = self._memory(db, memory_id)
                if updated["state"] == "committed":
                    for node in db.execute(
                        "SELECT node_id,title FROM kb_nodes WHERE memory_id=? OR node_id=?",
                        (memory_id, "memory:" + memory_id),
                    ).fetchall():
                        db.execute(
                            "UPDATE kb_nodes SET body=?,search_text=?,updated_at=? WHERE node_id=?",
                            (
                                text,
                                build_search_text(node["title"] + "\n" + text),
                                now,
                                node["node_id"],
                            ),
                        )
                    db.execute(
                        "UPDATE kb_sources SET source_version=?,updated_at=? WHERE source_type='memory' AND source_id=?",
                        (str(updated["version"]), now, memory_id),
                    )
                    self.kb._bump(db, generation=True)
                    db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")
                else:
                    self.kb._bump(db)
                self._prune_retracted_memory_meta(db)
                self.notes.current_member(member, writing=True)
                return self._payload(updated, db)

    def memory_mode(self, member, session_id, body):
        fields(body, ("memoryMode", "consentVersion", "memory_mode", "consent_version"))
        require(not ({"memoryMode", "memory_mode"} <= body.keys()))
        require(not ({"consentVersion", "consent_version"} <= body.keys()))
        mode = body.get("memoryMode", body.get("memory_mode", "confirm_first"))
        consent = body.get("consentVersion", body.get("consent_version"))
        require(mode in ("confirm_first", "auto_commit_with_undo"))
        if consent is not None:
            string(consent, 1, 200)
        if mode == "auto_commit_with_undo":
            require(isinstance(consent, str) and bool(consent.strip()))
        owner = member["user_id"]
        self.notes.current_member(member)
        with self.kb.transaction(owner) as db:
            row = db.execute(
                "SELECT deleted_at,archived_at FROM agent_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                raise NotesError(404, "not_found")
            self.notes.current_member(member, writing=mode == "auto_commit_with_undo")
            if row["archived_at"] is not None:
                raise NotesError(409, "state_conflict")
            self.kb.set_session_memory_mode(owner, session_id, mode, consent_version=consent)
            self._prune_retracted_memory_meta(db)
            self.notes.current_member(member, writing=mode == "auto_commit_with_undo")
        return {
            "sessionId": session_id,
            "memoryMode": mode,
            "consentVersion": consent if mode == "auto_commit_with_undo" else None,
        }


def add_memories_routes(router, notes_service):
    memories = MemoriesService(notes_service)

    async def prepare(request, allowed=(), *, body=False):
        raw = await read_bounded_body(request, MAX_EVENT_BYTES)
        reject_duplicate_headers(request)
        params = query_parameters(request, allowed)
        member = await notes_service.authenticate_user(request, session_only=True)
        if not body and raw:
            raise NotesError(400, "invalid_request")
        return member, params, raw

    @router.get("/api/agent/memories")
    async def list_memories(request: Request):
        member, params, _ = await prepare(
            request, ("status", "study_id", "project_id", "limit", "offset", "q", "kind")
        )
        result = await run_in_threadpool(memories.list_memories, member, params)
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    @router.get("/api/agent/memories/{memory_id}")
    async def get_memory(request: Request):
        member, _, _ = await prepare(request)
        result = await run_in_threadpool(
            memories.get_memory, member, request.path_params["memory_id"]
        )
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    async def transition(request: Request):
        member, _, _ = await prepare(request)
        memory_id = request.path_params["memory_id"]
        action = request.url.path.rsplit("/", 1)[-1] if request.method == "POST" else "delete"
        result = await run_in_threadpool(memories.transition, member, memory_id, action)
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    for action in ("confirm", "reject", "undo"):
        router.add_api_route(
            "/api/agent/memories/{memory_id}/" + action,
            transition,
            methods=["POST"],
            name="memory_" + action,
        )
    router.add_api_route(
        "/api/agent/memories/{memory_id}", transition, methods=["DELETE"], name="memory_delete"
    )

    @router.patch("/api/agent/memories/{memory_id}")
    async def patch_memory(request: Request):
        member, _, raw = await prepare(request, body=True)
        require_json(request)
        result = await run_in_threadpool(
            memories.patch_memory,
            member,
            request.path_params["memory_id"],
            parse_strict_json_bytes(raw),
        )
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    @router.patch("/api/agent/sessions/{session_id}/memory-mode")
    async def memory_mode(request: Request):
        member, _, raw = await prepare(request, body=True)
        require_json(request)
        result = await run_in_threadpool(
            memories.memory_mode,
            member,
            request.path_params["session_id"],
            parse_strict_json_bytes(raw),
        )
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    return memories
