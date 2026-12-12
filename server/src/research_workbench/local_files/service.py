"""Transactional admission, private originals, bindings and versioned publication."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from time import time
from uuid import UUID, uuid4

from .errors import fail
from .policy import allowed, citation_fields

DEFAULT_LIMITS = dict(
    singleFileBytes=dict(pdf=20 * 1048576, txt=2 * 1048576, md=2 * 1048576, html=2 * 1048576),
    accountBytes=200 * 1048576,
    accountFiles=100,
)
MIMES = {
    "pdf": {"application/pdf"},
    "txt": {"text/plain"},
    "md": {"text/markdown", "text/x-markdown", "text/plain"},
    "html": {"text/html", "application/xhtml+xml"},
}


def uuid_value(value):
    try:
        result = str(UUID(value))
        if result != value.lower():
            raise ValueError()
        return result
    except (ValueError, TypeError, AttributeError):
        raise fail("invalid_request") from None


def checked_limits(value):
    if type(value) is not dict or set(value) != set(DEFAULT_LIMITS):
        raise fail("invalid_request")
    sizes = value["singleFileBytes"]
    if type(sizes) is not dict or set(sizes) != set(MIMES):
        raise fail("invalid_request")
    for number in [*sizes.values(), value["accountBytes"], value["accountFiles"]]:
        if type(number) is not int or not 1 <= number <= 10**12:
            raise fail("invalid_request")
    if max(sizes.values()) > 512 * 1048576 or value["accountFiles"] > 100000:
        raise fail("invalid_request")
    return value


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class LocalFileService:
    def __init__(self, control_store, kb_store, *, clock=time, tree_cache=None):
        self.control, self.kb, self.clock, self.tree_cache = (
            control_store,
            kb_store,
            clock,
            tree_cache,
        )
        self.root = Path(kb_store.data_dir)
        with self.control.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO wb_runtime_meta(key,value) VALUES('@local-files:limits:v1',?)",
                (json_text(DEFAULT_LIMITS),),
            )

    def limits(self, owner=None):
        with self.control.connection() as db:
            limits = json.loads(
                db.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='@local-files:limits:v1'"
                ).fetchone()[0]
            )
            if owner is not None:
                member = db.execute(
                    "SELECT local_file_bytes_limit,local_file_count_limit FROM wb_auth_members WHERE user_id=?",
                    (owner,),
                ).fetchone()
                if member is None:
                    raise fail("not_found")
                for field, value in zip(("accountBytes", "accountFiles"), member):
                    if type(value) is not int or value < 1:
                        raise fail("storage_unavailable")
                    limits[field] = value
            return limits

    def set_limits(self, value):
        value = checked_limits(value)
        with self.control.transaction() as db:
            db.execute(
                "UPDATE wb_runtime_meta SET value=? WHERE key='@local-files:limits:v1'",
                (json_text(value),),
            )
        return dict(limits=value)

    def usage(self, owner):
        limits = self.limits(owner)
        with self.kb.connection(owner) as db:
            used = db.execute(
                "SELECT COALESCE(sum(byte_length),0),count(*) FROM local_files WHERE deleted_at IS NULL"
            ).fetchone()
            reserved = db.execute(
                "SELECT COALESCE(sum(reserved_bytes),0),COALESCE(sum(reserved_files),0) FROM local_file_uploads WHERE state='receiving'"
            ).fetchone()
        return dict(
            limits=limits,
            usage=dict(
                bytes=used[0], files=used[1], reservedBytes=reserved[0], reservedFiles=reserved[1]
            ),
            remaining=dict(
                bytes=max(0, limits["accountBytes"] - used[0] - reserved[0]),
                files=max(0, limits["accountFiles"] - used[1] - reserved[1]),
            ),
        )

    @contextmanager
    def directory(self, owner):
        # Reuse the owner directory validation (no symlink ancestry, strict 0700).
        from ..agent_storage.user_kb_store import private_user_directory

        with private_user_directory(self.root, owner, create=True) as parent_fd:
            try:
                os.mkdir("local-files", 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            descriptor = os.open(
                "local-files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
            )
            try:
                if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o700:
                    raise fail("storage_unavailable")
                yield descriptor
            finally:
                os.close(descriptor)

    def target(self, owner, value):
        if type(value) is not dict:
            raise fail("invalid_request")
        scope = value.get("scope")
        if scope == "session" and set(value) == {"scope", "sessionId"}:
            target = uuid_value(value["sessionId"])
            with self.kb.connection(owner) as db:
                if (
                    db.execute(
                        "SELECT 1 FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL",
                        (target,),
                    ).fetchone()
                    is None
                ):
                    raise fail("not_found")
        elif scope == "study" and set(value) == {"scope", "studyId"}:
            target = uuid_value(value["studyId"])
            with self.control.connection() as db:
                if (
                    db.execute(
                        "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                        (target, owner),
                    ).fetchone()
                    is None
                ):
                    raise fail("not_found")
        elif scope == "global" and set(value) == {"scope"}:
            target = ""
        else:
            raise fail("invalid_request")
        return scope, target

    def _get(self, db, file_id, *, deleted=False):
        row = db.execute(
            "SELECT * FROM local_files_read WHERE file_id=?", (uuid_value(file_id),)
        ).fetchone()
        if row is None:
            raise fail("not_found")
        if row["deleted_at"] is not None and not deleted:
            raise fail("source_deleted")
        return row

    def authorize(self, owner, db, file_id, *, session_id=None, study_id=None, manage=False):
        row = self._get(db, file_id)
        if manage and session_id is None and study_id is None:
            return row
        if session_id is None and study_id is None:
            raise fail("invalid_request")
        if session_id:
            uuid_value(session_id)
        if study_id:
            self.target(owner, dict(scope="study", studyId=study_id))
        with self.control.connection() as control:
            if not allowed(
                db, file_id, session_id, study_id=study_id, control=control, owner=owner
            ):
                raise fail("file_scope_unavailable")
        return row

    def _view(self, db, row):
        bindings = []
        for b in db.execute(
            "SELECT * FROM local_file_bindings WHERE file_id=? ORDER BY created_at,binding_id",
            (row["file_id"],),
        ):
            item = dict(bindingId=b["binding_id"], scope=b["scope"])
            if b["scope"] != "global":
                item["sessionId" if b["scope"] == "session" else "studyId"] = b["target_id"]
            bindings.append(item)
        return dict(
            fileId=row["file_id"],
            filename=row["filename"],
            format=row["format"],
            byteLength=row["byte_length"],
            sha256=row["sha256"],
            state=row["state"],
            phase=row["phase"],
            parseVersion=row["parse_version"],
            error=json.loads(row["error_json"]) if row["error_json"] else None,
            coverage=dict(totalPages=0, usablePages=[], missing=[], issues=[])
            | json.loads(row["coverage_json"]),
            bindings=bindings,
            createdAt=row["created_at"],
            updatedAt=row["updated_at"],
        )

    def detail(self, owner, file_id, *, session_id=None, study_id=None):
        with self.kb.connection(owner) as db:
            row = self.authorize(
                owner,
                db,
                file_id,
                session_id=session_id,
                study_id=study_id,
                manage=session_id is None and study_id is None,
            )
            return dict(file=self._view(db, row))

    def reader(self, owner, file_id, *, session_id=None, study_id=None):
        """Reading metadata only; management diagnostics stay on the detail route."""
        with self.kb.connection(owner) as db:
            row = self.authorize(
                owner,
                db,
                file_id,
                session_id=session_id,
                study_id=study_id,
                manage=session_id is None and study_id is None,
            )
            # Project the count inside SQLite instead of materializing all coverage issues.
            total_pages = db.execute(
                "SELECT COALESCE(json_extract(coverage_json, '$.totalPages'), 0) "
                "FROM local_files_read WHERE file_id=?",
                (row["file_id"],),
            ).fetchone()[0]
            return dict(
                file=dict(
                    fileId=row["file_id"],
                    filename=row["filename"],
                    format=row["format"],
                    byteLength=row["byte_length"],
                    parseVersion=row["parse_version"],
                    totalPages=total_pages,
                )
            )

    def list(self, owner, *, session_id=None, study_id=None, limit=50, offset=0):
        if session_id:
            self.target(owner, dict(scope="session", sessionId=session_id))
        if study_id:
            self.target(owner, dict(scope="study", studyId=study_id))
        self.prune_bindings(owner)
        with self.kb.connection(owner) as db, self.control.connection() as control:
            actual_study = study_id
            if session_id:
                actual_study = db.execute(
                    "SELECT study_id FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL",
                    (session_id,),
                ).fetchone()[0]
            where = "f.deleted_at IS NULL"
            parameters = ()
            if session_id or study_id:
                where += " AND EXISTS (SELECT 1 FROM local_file_bindings b WHERE b.file_id=f.file_id AND (b.scope='global' OR (b.scope='session' AND b.target_id=?) OR (b.scope='study' AND b.target_id=?)))"
                parameters = (session_id or "", actual_study or "")
            total = db.execute(
                "SELECT count(*) FROM local_files f WHERE " + where, parameters
            ).fetchone()[0]
            rows = db.execute(
                "SELECT f.* FROM local_files_read f WHERE "
                + where
                + " ORDER BY f.created_at DESC,f.file_id LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            ).fetchall()
            rows = [
                r
                for r in rows
                if not (session_id or study_id)
                or allowed(
                    db, r["file_id"], session_id, study_id=study_id, control=control, owner=owner
                )
            ]
            return dict(
                files=[self._view(db, r) for r in rows], total=total, limit=limit, offset=offset
            )

    def prune_bindings(self, owner):
        with self.kb.connection(owner) as db, self.control.connection() as control:
            stale = [
                b["binding_id"]
                for b in db.execute("SELECT * FROM local_file_bindings WHERE scope!='global'")
                if (
                    b["scope"] == "session"
                    and not db.execute(
                        "SELECT 1 FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL",
                        (b["target_id"],),
                    ).fetchone()
                )
                or (
                    b["scope"] == "study"
                    and not control.execute(
                        "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                        (b["target_id"], owner),
                    ).fetchone()
                )
            ]
        if stale:
            with self.kb.transaction(owner) as db:
                db.executemany(
                    "DELETE FROM local_file_bindings WHERE binding_id=?", [(b,) for b in stale]
                )
                self.kb._bump(db, generation=True)

    def bind(self, owner, file_id, value):
        scope, target = self.target(owner, value)
        with self.kb.transaction(owner) as db:
            self._get(db, file_id)
            self._bind(db, file_id, scope, target)
            self.kb._bump(db, generation=True)
        return self.detail(owner, file_id)

    def _bind(self, db, file_id, scope, target):
        db.execute(
            "INSERT OR IGNORE INTO local_file_bindings VALUES(?,?,?,?,?)",
            (str(uuid4()), file_id, scope, target, self.clock()),
        )

    def unbind(self, owner, file_id, binding_id):
        with self.kb.transaction(owner) as db:
            self._get(db, file_id)
            db.execute(
                "DELETE FROM local_file_bindings WHERE file_id=? AND binding_id=?",
                (file_id, uuid_value(binding_id)),
            )
            self.kb._bump(db, generation=True)
        self.invalidate(owner)
        return self.detail(owner, file_id)

    def invalidate(self, owner):
        # Generation + per-query checks protect correctness; clear held text eagerly.
        if self.tree_cache is not None:
            invalidate = getattr(self.tree_cache, "invalidate_owner", None)
            if invalidate:
                invalidate(owner)

    def begin(self, owner, filename, mime, key, target, length=None):
        if (
            not isinstance(filename, str)
            or not 1 <= len(filename) <= 240
            or re.search(r"[\x00-\x1f/\\\x7f]", filename)
        ):
            raise fail("invalid_request")
        fmt = Path(filename).suffix.lower().lstrip(".")
        fmt = "html" if fmt == "htm" else fmt
        if fmt not in MIMES:
            raise fail("unsupported_format")
        mime = mime.split(";", 1)[0].strip().lower()
        if mime not in MIMES[fmt] | {"application/octet-stream", ""}:
            raise fail("invalid_content")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
            raise fail("invalid_request")
        scope, target_id = self.target(owner, target)
        limits = self.limits(owner)
        descriptor = json_text([filename, fmt, scope, target_id])
        request_key = hashlib.sha256(key.encode()).hexdigest()
        upload_id = uuid4().hex
        with self.kb.transaction(owner) as db:
            old = db.execute(
                "SELECT * FROM local_file_uploads WHERE request_key=?", (request_key,)
            ).fetchone()
            if old:
                if old["descriptor"] != descriptor:
                    raise fail("idempotency_conflict")
                if old["state"] == "receiving":
                    raise fail("upload_in_progress")
                limits = json.loads(old["limits_json"])
                if old["state"] == "done":
                    if (
                        db.execute(
                            "SELECT count(*) FROM local_file_uploads WHERE state='receiving'"
                        ).fetchone()[0]
                        >= 4
                    ):
                        raise fail("upload_in_progress")
                    db.execute(
                        "UPDATE local_file_uploads SET upload_id=?,state='receiving',updated_at=? WHERE request_key=?",
                        (upload_id, self.clock(), request_key),
                    )
                    return dict(
                        uploadId=upload_id,
                        format=fmt,
                        limits=limits,
                        prior=dict(old),
                        descriptor=descriptor,
                        requestKey=request_key,
                    )
                db.execute("DELETE FROM local_file_uploads WHERE request_key=?", (request_key,))
            if length is not None and (length < 1 or length > limits["singleFileBytes"][fmt]):
                raise fail("file_too_large" if length else "invalid_content")
            current = db.execute(
                "SELECT COALESCE(sum(byte_length),0),count(*) FROM local_files WHERE deleted_at IS NULL"
            ).fetchone()
            reserve = db.execute(
                "SELECT COALESCE(sum(reserved_bytes),0),COALESCE(sum(reserved_files),0),count(*) FROM local_file_uploads WHERE state='receiving'"
            ).fetchone()
            if reserve[2] >= 4:
                raise fail("upload_in_progress")
            # At capacity, bounded transfer is admitted solely for content-hash reuse.
            reservation = min(
                length or limits["singleFileBytes"][fmt],
                max(0, limits["accountBytes"] - current[0] - reserve[0]),
            )
            slot = int(current[1] + reserve[1] < limits["accountFiles"])
            db.execute(
                "INSERT INTO local_file_uploads VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    upload_id,
                    request_key,
                    descriptor,
                    "receiving",
                    reservation,
                    slot,
                    json_text(limits),
                    None,
                    None,
                    self.clock(),
                    self.clock(),
                ),
            )
        return dict(
            uploadId=upload_id,
            format=fmt,
            limits=limits,
            prior=None,
            descriptor=descriptor,
            requestKey=request_key,
        )

    def abort(self, owner, upload):
        with self.kb.transaction(owner) as db:
            db.execute(
                "UPDATE local_file_uploads SET state=?,reserved_bytes=0,reserved_files=0 WHERE upload_id=? AND state='receiving'",
                ("done" if upload.get("prior") else "aborted", upload["uploadId"]),
            )
        orphan = upload.get("newFileId")
        if orphan:
            with self.kb.connection(owner) as db:
                if db.execute("SELECT 1 FROM local_files WHERE file_id=?", (orphan,)).fetchone():
                    orphan = None
        with self.directory(owner) as fd:
            for name in [upload["uploadId"] + ".part"] + ([orphan + ".raw"] if orphan else []):
                try:
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass

    def finish(self, owner, upload, digest, size):
        fmt = upload["format"]
        limits = upload["limits"]
        file_id = str(uuid4())
        reused = False
        filename, _, scope, target = json.loads(upload["descriptor"])
        if size < 1:
            raise fail("invalid_content")
        with self.kb.transaction(owner) as db:
            prior = upload["prior"]
            if prior:
                if digest != prior["sha256"]:
                    raise fail("idempotency_conflict")
                self._get(db, prior["file_id"])
                file_id = prior["file_id"]
                reused = True
                receipt = db.execute(
                    "SELECT state FROM local_file_uploads WHERE upload_id=?", (upload["uploadId"],)
                ).fetchone()
                if receipt is None or receipt[0] != "receiving":
                    raise fail("idempotency_conflict")
                db.execute(
                    "UPDATE local_file_uploads SET state='done',updated_at=? WHERE upload_id=?",
                    (self.clock(), upload["uploadId"]),
                )
            else:
                reservation = db.execute(
                    "SELECT * FROM local_file_uploads WHERE upload_id=? AND state='receiving'",
                    (upload["uploadId"],),
                ).fetchone()
                if reservation is None:
                    raise fail("idempotency_conflict")
                found = db.execute(
                    "SELECT * FROM local_files_read WHERE format=? AND sha256=? AND deleted_at IS NULL",
                    (fmt, digest),
                ).fetchone()
                if found:
                    file_id = found["file_id"]
                    reused = True
                else:
                    used = db.execute(
                        "SELECT COALESCE(sum(byte_length),0),count(*) FROM local_files WHERE deleted_at IS NULL"
                    ).fetchone()
                    reserved = db.execute(
                        "SELECT COALESCE(sum(reserved_bytes),0),COALESCE(sum(reserved_files),0) FROM local_file_uploads WHERE state='receiving' AND upload_id!=?",
                        (upload["uploadId"],),
                    ).fetchone()
                    if used[1] + reserved[1] + 1 > limits["accountFiles"]:
                        raise fail("account_files_exceeded")
                    if used[0] + reserved[0] + size > limits["accountBytes"]:
                        raise fail("account_bytes_exceeded")
                    now = self.clock()
                    upload["newFileId"] = file_id
                    with self.directory(owner) as fd:
                        os.rename(
                            upload["uploadId"] + ".part",
                            file_id + ".raw",
                            src_dir_fd=fd,
                            dst_dir_fd=fd,
                        )
                        os.fsync(fd)
                    db.execute(
                        "INSERT INTO local_files(file_id,filename,format,byte_length,sha256,state,phase,created_at,updated_at) VALUES(?,?,?,?,?,'processing','queued',?,?)",
                        (file_id, filename, fmt, size, digest, now, now),
                    )
                    self._enqueue(db, file_id)
                db.execute(
                    "UPDATE local_file_uploads SET state='done',reserved_bytes=0,reserved_files=0,file_id=?,sha256=?,updated_at=? WHERE upload_id=?",
                    (file_id, digest, self.clock(), upload["uploadId"]),
                )
            if reused:
                with self.directory(owner) as fd:
                    try:
                        os.stat(file_id + ".raw", dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        os.rename(
                            upload["uploadId"] + ".part",
                            file_id + ".raw",
                            src_dir_fd=fd,
                            dst_dir_fd=fd,
                        )
                        os.fsync(fd)
                        old_file = self._get(db, file_id)
                        if old_file["state"] == "failed" and old_file["parse_version"] is None:
                            db.execute(
                                "UPDATE local_files SET state='processing',phase='queued',error_json=NULL WHERE file_id=?",
                                (file_id,),
                            )
                            self._enqueue(db, file_id)
            self._bind(db, file_id, scope, target)
            self.kb._bump(db, generation=True)
        with self.directory(owner) as fd:
            try:
                os.unlink(upload["uploadId"] + ".part", dir_fd=fd)
            except FileNotFoundError:
                pass
        return dict(file=self.detail(owner, file_id)["file"], reused=reused)

    def _enqueue(self, db, file_id, *, plan=None):
        version = "v" + str(
            db.execute(
                "SELECT count(*)+1 FROM local_file_jobs WHERE file_id=?", (file_id,)
            ).fetchone()[0]
        )
        now = self.clock()
        db.execute(
            "INSERT INTO local_file_jobs(job_id,file_id,parse_version,state,created_at,updated_at,retry_plan_json) VALUES(?,?,?,'queued',?,?,?)",
            (str(uuid4()), file_id, version, now, now, json_text(plan or {})),
        )

    def retry(self, owner, file_id, *, retry_missing=False):
        with self.kb.transaction(owner) as db:
            row = self._get(db, file_id)
            # A published parse is immutable. Navigation and retries reuse it.
            coverage = json.loads(row["coverage_json"])
            if row["state"] == "failed" or (
                retry_missing
                and row["state"] == "ready"
                and (coverage.get("missing") or coverage.get("issues"))
            ):
                with self.directory(owner) as fd:
                    try:
                        descriptor = os.open(
                            file_id + ".raw", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd
                        )
                        os.close(descriptor)
                    except FileNotFoundError:
                        raise fail("not_found") from None
                db.execute(
                    "UPDATE local_files SET state='processing',phase='queued',error_json=NULL,updated_at=? WHERE file_id=?",
                    (self.clock(), file_id),
                )
                from .retry import full_retry, retry_plan

                locations = [
                    dict(
                        location=json.loads(item["location_json"]),
                        representation=item["representation"],
                    )
                    for item in db.execute(
                        "SELECT location_json,representation FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal",
                        (file_id, row["parse_version"]),
                    )
                ]
                plan = (
                    retry_plan(row["format"], row["parse_version"], coverage, locations)
                    if retry_missing
                    else full_retry("previous_parse_failed", row["parse_version"])
                )
                self._enqueue(db, file_id, plan=plan)
        return self.detail(owner, file_id)

    def location(self, owner, file_id, location_id, *, session_id=None, manage=False):
        with self.kb.connection(owner) as db:
            self.authorize(owner, db, file_id, session_id=session_id, manage=manage)
            row = db.execute(
                "SELECT * FROM local_file_locations_read WHERE file_id=? AND location_id=?",
                (file_id, location_id),
            ).fetchone()
            if row is None:
                raise fail("location_unavailable")
            return dict(
                segment=dict(
                    resourceId=row["node_id"],
                    text=row["text"],
                    title=row["title"],
                    **citation_fields(db, row["node_id"]),
                )
            )

    def content(
        self, owner, file_id, *, session_id=None, manage=False, version=None, limit=50, offset=0
    ):
        with self.kb.connection(owner) as db:
            file = self.authorize(owner, db, file_id, session_id=session_id, manage=manage)
            if file["parse_version"] is None:
                raise fail("file_not_ready")
            version = version or file["parse_version"]
            rows = db.execute(
                "SELECT * FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal LIMIT ? OFFSET ?",
                (file_id, version, limit, offset),
            ).fetchall()
            total = db.execute(
                "SELECT count(*) FROM local_file_locations WHERE file_id=? AND parse_version=?",
                (file_id, version),
            ).fetchone()[0]
            if not total:
                raise fail("location_unavailable")
            version_coverage = db.execute(
                "SELECT coverage_json FROM local_file_versions WHERE file_id=? AND parse_version=?",
                (file_id, version),
            ).fetchone()
            return dict(
                file=self._view(db, file),
                parseVersion=version,
                segments=[
                    dict(
                        resourceId=r["node_id"],
                        text=r["text"],
                        title=r["title"],
                        **citation_fields(db, r["node_id"]),
                    )
                    for r in rows
                ],
                total=total,
                limit=limit,
                offset=offset,
                coverage=json.loads(
                    version_coverage[0] if version_coverage else file["coverage_json"]
                ),
            )

    def delete(self, owner, file_id):
        with self.kb.connection(owner) as db:
            self._get(db, file_id, deleted=True)
        # Durable authority precedes DB effects. Restore replay repeats erasure.
        from ..agent_storage.revocation_log import record_revocation

        record_revocation(
            self.root,
            kind="local_file",
            owner_user_id=owner,
            target_id=file_id,
            revocation_dir=self.kb.revocation_dir,
        )
        if getattr(self, "worker", None):
            self.worker.cancel_file(owner, file_id)
        # Opening the owner connection replays the fact and physically scrubs copies.
        with self.kb.connection(owner):
            pass
        self.invalidate(owner)
        return dict(fileId=file_id, state="deleted")
