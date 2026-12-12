"""Recoverable lease queue. Expensive parsing runs outside all write transactions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
from time import time
from uuid import uuid4

from .errors import issue
from .schema import pack_location, write_pages
from .service import json_text


class LocalFileWorker:
    def __init__(self, service, *, parser=None, concurrency=2, timeout=180, options=None):
        if not 1 <= concurrency <= 4 or not 1 <= timeout <= 600:
            raise ValueError("invalid local parser limits")
        from .config import LocalFilesConfig

        self.options = options if options is not None else LocalFilesConfig().parser_options()
        self.service = service
        service.worker = self
        self.parser = parser
        self.concurrency = concurrency
        self.timeout = timeout
        self.stopping = threading.Event()
        self.processes = {}
        self.lock = threading.Lock()
        self.cursor = 0
        self.counters = dict(files=0, ocrCalls=0, visionCalls=0)

    def owners(self):
        with self.service.control.connection() as db:
            return [
                r[0]
                for r in db.execute(
                    "SELECT user_id FROM wb_auth_members WHERE status='active' ORDER BY user_id"
                )
            ]

    def claim(self):
        owners = self.owners()
        if not owners:
            return None
        start = self.cursor % len(owners)
        self.cursor += 1
        for owner in owners[start:] + owners[:start]:
            # Do not create every member's KB just to inspect a queue.
            path = self.service.root / "private-agents" / owner / "agent_kb.sqlite3"
            if not path.is_file():
                continue
            now = self.service.clock()
            with self.service.kb.transaction(owner) as db:
                row = db.execute(
                    """SELECT j.*,f.format,f.sha256,f.byte_length FROM local_file_jobs j JOIN local_files f ON f.file_id=j.file_id
                   WHERE f.deleted_at IS NULL AND f.state='processing' AND (j.state='queued' OR (j.state='running' AND j.lease_until<?))
                   ORDER BY j.created_at,j.job_id LIMIT 1""",
                    (now,),
                ).fetchone()
                if row is None:
                    continue
                token = str(uuid4())
                db.execute(
                    "UPDATE local_file_jobs SET state='running',attempt=attempt+1,claim_token=?,lease_until=?,updated_at=? WHERE job_id=?",
                    (token, now + self.timeout + 60, now, row["job_id"]),
                )
                db.execute(
                    "UPDATE local_files SET phase='parsing',updated_at=? WHERE file_id=?",
                    (now, row["file_id"]),
                )
                return owner, dict(row) | dict(claim_token=token)
        return None

    def parse(self, owner, job):
        if self.parser:
            return self.parser(owner, job)
        with self.service.directory(owner) as directory:
            try:
                descriptor = os.open(
                    job["file_id"] + ".raw", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory
                )
            except FileNotFoundError:
                return dict(ok=False, error=issue("original_missing", "storage"))
        scratch_name = "parse-" + job["file_id"] + "-" + job["claim_token"]
        scratch_path = self.service.root / "private-agents" / owner / "local-files" / scratch_name
        scratch_created = False
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != job["byte_length"]
            ):
                return dict(ok=False, error=issue("original_missing", "storage"))
            with os.fdopen(os.dup(descriptor), "rb") as original:
                if hashlib.file_digest(original, "sha256").hexdigest() != job["sha256"]:
                    return dict(ok=False, error=issue("original_missing", "storage"))
            with self.service.directory(owner) as directory:
                os.mkdir(scratch_name, 0o700, dir_fd=directory)
                scratch_created = True
            # Parent holds no transaction during the process, OCR or model I/O.
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "research_workbench.local_files.parse_process",
                    "--fd",
                    str(descriptor),
                    "--bytes",
                    str(job["byte_length"]),
                    "--sha256",
                    job["sha256"],
                    job["format"],
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                pass_fds=(descriptor,),
                start_new_session=True,
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "LANG": "C.UTF-8",
                    "TMPDIR": str(scratch_path),
                    "PYTHONNOUSERSITE": "1",
                },
            )
            with self.lock:
                self.processes[process.pid] = (process, owner, job["file_id"])
                if self.stopping.is_set():
                    os.killpg(process.pid, signal.SIGKILL)
            try:
                options = dict(self.options)
                plan = json.loads(job.get("retry_plan_json") or "{}")
                if plan.get("mode") == "partial":
                    options["retryPlan"] = plan
                raw, _ = process.communicate(json_text(options).encode(), timeout=self.timeout)
                if process.returncode or len(raw) > 20 * 1024 * 1024:
                    return dict(
                        ok=False, error=issue("parse_resource_limit", "service", retryable=True)
                    )
                return json.loads(raw)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                return dict(ok=False, error=issue("parse_timeout", "service", retryable=True))
            except (ValueError, KeyError):
                return dict(ok=False, error=issue("parser_failed", "service", retryable=True))
            finally:
                with self.lock:
                    self.processes.pop(process.pid, None)
        finally:
            os.close(descriptor)
            if scratch_created:
                with self.service.directory(owner) as directory:
                    try:
                        shutil.rmtree(scratch_name, dir_fd=directory)
                    except FileNotFoundError:
                        pass

    def publish(self, owner, job, output):
        service = self.service
        kb = service.kb
        now = service.clock()
        file_id = job["file_id"]
        version = job["parse_version"]
        plan = json.loads(job.get("retry_plan_json") or "{}")
        # Read immutable base units and merge outside the publication transaction.
        if output.get("ok") and plan.get("mode") == "partial":
            from .retry import merge_result

            with kb.connection(owner) as db:
                saved = db.execute(
                    "SELECT coverage_json FROM local_file_versions WHERE file_id=? AND parse_version=?",
                    (file_id, plan["baseVersion"]),
                ).fetchone()
                rows = db.execute(
                    "SELECT * FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal",
                    (file_id, plan["baseVersion"]),
                ).fetchall()
                filename = db.execute(
                    "SELECT filename FROM local_files WHERE file_id=?", (file_id,)
                ).fetchone()
            if saved is None or not rows or filename is None:
                return False
            prefix = filename[0] + " · "
            base = [
                dict(
                    text=r["text"],
                    title=r["title"].removeprefix(prefix),
                    location=json.loads(r["location_json"]),
                    representation=r["representation"],
                    aiReviewed=bool(r["ai_reviewed"]),
                )
                for r in rows
            ]
            output = output | dict(
                result=merge_result(base, json.loads(saved[0]), output["result"], plan)
            )
        with kb.transaction(owner) as db:
            current = db.execute(
                "SELECT * FROM local_file_jobs WHERE job_id=?", (job["job_id"],)
            ).fetchone()
            file = db.execute("SELECT * FROM local_files WHERE file_id=?", (file_id,)).fetchone()
            if (
                file is None
                or file["deleted_at"] is not None
                or current is None
                or current["state"] != "running"
                or current["claim_token"] != job["claim_token"]
                or (plan.get("mode") == "partial" and file["parse_version"] != plan["baseVersion"])
            ):
                return False
            if not output.get("ok"):
                db.execute(
                    "UPDATE local_files SET state=?,phase='failed',error_json=?,updated_at=? WHERE file_id=?",
                    (
                        "ready" if file["parse_version"] else "failed",
                        json_text(output["error"]),
                        now,
                        file_id,
                    ),
                )
                db.execute(
                    "UPDATE local_file_jobs SET state='failed',lease_until=0,updated_at=? WHERE job_id=?",
                    (now, job["job_id"]),
                )
                return True
            result = output["result"]
            segments = result["segments"]
            source = "local_file:" + file_id
            if not segments:
                raise ValueError("empty parse")
            # Old versions and locations remain immutable for historical citations.
            if db.execute(
                "SELECT 1 FROM local_file_locations WHERE file_id=? AND parse_version=?",
                (file_id, version),
            ).fetchone():
                return False
            db.execute(
                "INSERT INTO kb_sources(source_key,source_id,source_type,source_version,title,state,created_at,updated_at) VALUES(?,?,'local_file',?,?,'ready',?,?) ON CONFLICT(source_key) DO UPDATE SET source_version=excluded.source_version,updated_at=excluded.updated_at",
                (source, file_id, version, file["filename"], now, now),
            )

            def node(identity, level, kind, title, body="", parent=None, search=""):
                return db.execute(
                    "INSERT INTO kb_nodes(node_id,source_id,parent_id,level,kind,retention_class,title,body,search_text,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        source,
                        parent,
                        level,
                        kind,
                        "source_excerpt" if body else "metadata",
                        title,
                        body,
                        search,
                        now,
                        now,
                    ),
                ).lastrowid

            prefix = f"local:{file_id}:{version}:"
            root = node(prefix + "space", 0, "space", "本地文件")
            document = node(prefix + "file", 1, "local_file", file["filename"], parent=root)
            sections = {}
            from ..retrieval.tree_builder import build_search_text

            pages = {}
            for index, segment in enumerate(segments):
                loc = segment["location"]
                section = str(loc.get("page") or loc.get("heading") or "正文")
                if section not in sections:
                    sections[section] = node(
                        prefix + "section:" + str(len(sections)),
                        2,
                        "page" if "page" in loc else "section",
                        section,
                        parent=document,
                    )
                location_id = hashlib.sha256(
                    (prefix + str(index) + json_text(loc)).encode()
                ).hexdigest()[:32]
                identity = prefix + location_id
                title = file["filename"] + " · " + segment["title"]
                node(
                    identity,
                    3,
                    "local_file_segment",
                    title,
                    segment["text"],
                    parent=sections[section],
                    search=build_search_text(title + " " + segment["text"]),
                )
                stored_location, page, page_fields = pack_location(loc, pages)
                db.execute(
                    "INSERT INTO local_file_locations(location_id,file_id,parse_version,node_id,ordinal,location_json,representation,ai_reviewed,page_number,page_fields) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        location_id,
                        file_id,
                        version,
                        identity,
                        index,
                        json_text(stored_location),
                        segment["representation"],
                        int(segment["aiReviewed"]),
                        page,
                        page_fields,
                    ),
                )
            write_pages(db, file_id, version, pages)
            # FTS triggers and source/location publication share the same commit.
            db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
            coverage = result["coverage"] | dict(
                parserVersion=result.get("parserVersion"), metrics=result.get("metrics", {})
            )
            if plan:
                coverage["retry"] = dict(
                    mode=plan["mode"],
                    reason=plan["reason"],
                    baseVersion=plan.get("baseVersion"),
                    pages=[t["page"] for t in plan.get("targets", [])],
                )
            db.execute(
                "INSERT INTO local_file_versions VALUES(?,?,?)",
                (file_id, version, json_text(coverage)),
            )
            db.execute(
                "UPDATE local_files SET state='ready',phase='complete',parse_version=?,error_json=NULL,updated_at=? WHERE file_id=?",
                (version, now, file_id),
            )
            db.execute(
                "UPDATE local_file_jobs SET state='done',lease_until=0,updated_at=? WHERE job_id=?",
                (now, job["job_id"]),
            )
            kb._bump(db, generation=True)
        with self.lock:
            self.counters["files"] += 1
            for key in ("ocrCalls", "visionCalls"):
                self.counters[key] += result.get("metrics", {}).get(key, 0)
        service.invalidate(owner)
        return True

    def run_once(self):
        from ..archive_backup import RECOVERY_GENERATION_BLOCK

        if self.stopping.is_set() or (self.service.root / RECOVERY_GENERATION_BLOCK).exists():
            return False
        if getattr(self, "maintenance", False):
            return False
        claimed = self.claim()
        if claimed is None:
            return False
        owner, job = claimed
        try:
            result = self.parse(owner, job)
        except Exception:
            result = dict(ok=False, error=issue("parser_failed", "service", retryable=True))
        if self.stopping.is_set():
            with self.service.kb.transaction(owner) as db:
                db.execute(
                    "UPDATE local_file_jobs SET state='queued',lease_until=0 WHERE job_id=? AND claim_token=? AND state='running'",
                    (job["job_id"], job["claim_token"]),
                )
            return False
        try:
            self.publish(owner, job, result)
        except Exception:
            self.publish(
                owner, job, dict(ok=False, error=issue("index_failed", "storage", retryable=True))
            )
        return True

    def recover(self, *, startup=False):
        now = self.service.clock()
        for owner in self.owners():
            path = self.service.root / "private-agents" / owner / "agent_kb.sqlite3"
            if not path.is_file():
                continue
            with self.service.kb.transaction(owner) as db:
                db.execute(
                    "UPDATE local_file_uploads SET state=CASE WHEN file_id IS NULL THEN 'aborted' ELSE 'done' END,reserved_bytes=0,reserved_files=0 WHERE state='receiving' AND (? OR updated_at<?)",
                    (int(startup), now - 3600),
                )
                known = {
                    r[0]
                    for r in db.execute("SELECT file_id FROM local_files WHERE deleted_at IS NULL")
                }
                active = {
                    r[0] + ".part"
                    for r in db.execute(
                        "SELECT upload_id FROM local_file_uploads WHERE state='receiving'"
                    )
                }
            with self.service.directory(owner) as fd:
                for name in os.listdir(fd):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if (
                        stat.S_ISDIR(info.st_mode)
                        and name.startswith("parse-")
                        and (startup or info.st_mtime < time() - 3600)
                    ):
                        shutil.rmtree(name, dir_fd=fd)
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    if (name.endswith(".raw") and name[:-4] not in known) or (
                        name.endswith(".part")
                        and name not in active
                        and (startup or info.st_mtime < time() - 3600)
                    ):
                        os.unlink(name, dir_fd=fd)
            self.service.prune_bindings(owner)

    async def loop(self):
        async def slot():
            while not self.stopping.is_set():
                try:
                    worked = await asyncio.to_thread(self.run_once)
                except Exception:
                    # A transient claim/store failure backs off only this slot.
                    worked = False
                if not worked and not self.stopping.is_set():
                    await asyncio.sleep(1)

        # Keep exactly the configured number of slots. Each successful job frees
        # its own slot immediately, even while another parser is still running.
        tasks = [asyncio.create_task(slot()) for _ in range(self.concurrency)]
        try:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks))
        except asyncio.CancelledError:
            # Shield the slots so cancellation cannot abandon a to_thread job.
            # stop kills child groups; run_once requeues before the stores close.
            self.stop()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    def stop(self):
        self.stopping.set()
        with self.lock:
            for process, _, _ in self.processes.values():
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def cancel_file(self, owner, file_id):
        with self.lock:
            for process, process_owner, process_file in self.processes.values():
                if (process_owner, process_file) == (owner, file_id):
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
