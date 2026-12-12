"""Website-owned studies, reports and the unique personal generation ledger.

The auth resolver is called with this store's connection, including inside the
same write transaction that accepts a job and reserves its personal quota.
"""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import time
from uuid import uuid4

from ..archive_contract import ARCHIVE_SCHEMA_VERSION, require_archive_schema
from .catalog import CatalogStoreMixin
from .common import _day, _field, _hash, _iso, _json, _reset
from .config import ResearchConfig
from .delivery import DeliveryStoreMixin
from .errors import ResearchError, missing
from .files import ReportFiles
from .journal import (
    JournalError,
    atomic_write,
    frame,
    locked,
    records,
    sync_directory,
    validate_fact,
)
from .quality import quality_projection, short_title
from .schema import CATALOG_SCHEMA, DELIVERY_SCHEMA, JOB_SELECT, SCHEMA, WORKSPACE_SCHEMA
from .workspace import WorkspaceStoreMixin

Pathish = str | os.PathLike[str]

ACTIVE = ("queued", "running")
STAGES = {
    "planning",
    "searching",
    "summarizing",
    "analyzing",
    "synthesizing",
    "supplementing",
    "reviewing",
    "revising",
    "verifying",
    "rendering",
    "processing",
}
FAILURES = {
    "generation_failed": "报告生成失败，请稍后重试。",
    "site_budget_exhausted": "全站试用额度暂不可用，请稍后重试或联系管理员",
    "configuration_changed": "服务配置已变更，请重新提交生成。",
    "interrupted": "服务重启中断了生成，请在本研究中重试。",
    "member_inactive": "成员资格已停用，本次生成已停止。",
    "execution_expired": "生成请求已超出受理期限，请明确重试。",
    "cancelled": "本次生成已停止。",
    "artifact_unavailable": "引擎结果已清理，请明确重试。",
}
BEIJING = timezone(timedelta(hours=8))


class ResearchStore(WorkspaceStoreMixin, CatalogStoreMixin, DeliveryStoreMixin):
    def __init__(
        self,
        database_path,
        *,
        member_resolver=None,
        config=None,
        clock=time,
        revocation_dir: Pathish | None = None,
    ):
        self.path = Path(database_path).expanduser()
        if not self.path.is_absolute():
            raise ValueError("Research requires an absolute database path")
        require_archive_schema(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.config = config or ResearchConfig.from_env()
        self.member_resolver = member_resolver
        self.clock = clock
        self.revocation_dir = revocation_dir
        self._next_prune_at = 0
        self._generation_config = None
        self._request_ttl_seconds = None
        self._journal_session = uuid4().hex
        self.journal = Path(
            self.config.deletion_journal or self.path.with_suffix(".deletions.jsonl")
        )
        if not self.journal.is_absolute() or self.journal == self.path:
            raise ValueError("Invalid deletion journal path")
        self.files = ReportFiles(self.config.artifact_root or self.path.parent / "report-artifacts")
        self.initialize()

    @contextmanager
    def _connection(self, *, write=False):
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            from ..agent_storage.writer_metrics import writer_transaction

            self._replay_revocations(connection)
            with writer_transaction(connection) if write else nullcontext():
                yield connection
        finally:
            connection.close()

    def _replay_revocations(self, connection):
        from ..agent_storage.revocation_log import ensure_control_revocations_replayed

        ensure_control_revocations_replayed(
            self.path.parent,
            connection=connection,
            revocation_dir=self.revocation_dir,
            artifact_root=self.files.root,
            research_journal=self.journal,
        )

    def initialize(self):
        with self._connection() as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if {"jobs", "service_metadata"} & tables:
                raise ValueError("Workbench requires a separate database from anonymous research")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            conn.executescript(CATALOG_SCHEMA)
            versions = [r[0] for r in conn.execute("SELECT version FROM wb_research_meta")]
            if versions not in ([], [ARCHIVE_SCHEMA_VERSION]):
                raise ValueError("Unsupported workbench research schema")
            conn.executescript(DELIVERY_SCHEMA)
            conn.executescript(WORKSPACE_SCHEMA)
            if [row[0] for row in conn.execute("SELECT version FROM wb_workspace_meta")] != [1]:
                raise ValueError("Unsupported conversation workspace schema")
            self._replay_batches()
            unknown = conn.execute(
                "SELECT 1 FROM wb_research_jobs j WHERE status IN ('queued','running') "
                "AND NOT EXISTS (SELECT 1 FROM wb_research_deliveries d WHERE d.job_id=j.id) LIMIT 1"
            ).fetchone()
            if unknown:
                raise ValueError(
                    "Legacy active research requires an explicit handoff before migration"
                )
            if not versions:
                conn.execute("INSERT INTO wb_research_meta VALUES (?)", (ARCHIVE_SCHEMA_VERSION,))

        os.chmod(self.path, 0o600)

    def _member(self, conn, user):
        user_id = user if isinstance(user, str) else _field(user, "user_id")
        if self.member_resolver is None or not user_id:
            raise ResearchError("unauthenticated", "请先登录后再访问研究。", 401)
        try:
            member = self.member_resolver(user_id, connection=conn)
        except sqlite3.Error:
            raise
        except Exception:
            raise ResearchError(
                "member_inactive", "当前账号无研究权限，请重新登录或联系管理员。", 403
            ) from None
        if _field(member, "user_id") != user_id or _field(member, "status") != "active":
            raise ResearchError(
                "member_inactive", "当前账号无研究权限，请重新登录或联系管理员。", 403
            )
        return member

    def _admin(self, conn, user):
        member = self._member(conn, user)
        if _field(member, "is_admin") is not True:
            raise ResearchError("admin_required", "此操作需要管理员权限。", 403)
        return member

    def _audit(
        self,
        conn,
        user_id,
        action,
        study_id=None,
        job_id=None,
        *,
        target=None,
        fmt=None,
        system=False,
    ):
        conn.execute(
            "INSERT INTO wb_research_audit(actor_user_id,action,study_id,job_id,at,result,actor_kind,target_user_id,artifact_format) VALUES (?,?,?,?,?,'ok',?,?,?)",
            (
                user_id,
                action,
                study_id,
                job_id,
                self.clock(),
                "system" if system else "member",
                target or user_id,
                fmt,
            ),
        )

    def _journal_fact(self, conn, kind, object_id, owner, study_id, reason, *, at=None):
        existing = conn.execute(
            "SELECT reason FROM wb_research_tombstones WHERE kind=? AND object_id=?",
            (kind, object_id),
        ).fetchone()
        if existing and (existing["reason"] != "expired" or reason == "expired"):
            return
        if kind == "study":
            children = conn.execute(
                "SELECT id AS job_id FROM wb_research_jobs WHERE study_id=? UNION "
                "SELECT job_id FROM wb_research_deliveries WHERE study_id=? UNION "
                "SELECT report_id FROM wb_research_reports WHERE study_id=? AND owner_user_id=?",
                (study_id, study_id, study_id, owner),
            ).fetchall()
            for child in children:
                self._journal_fact(conn, "job", child["job_id"], owner, study_id, reason, at=at)
        fact = dict(
            kind=kind,
            objectId=object_id,
            ownerUserId=owner,
            studyId=study_id,
            at=self.clock() if at is None else at,
            reason=reason,
        )
        delivery = (
            conn.execute(
                "SELECT * FROM wb_research_deliveries WHERE job_id=?", (object_id,)
            ).fetchone()
            if kind != "study"
            else None
        )
        if delivery is not None:
            fact["execution"] = {
                "id": delivery["execution_id"],
                "requestDigest": delivery["request_digest"],
                "generationConfig": delivery["generation_config"],
                "expiresAt": delivery["expires_at"],
            }
        keys = conn.execute(
            "SELECT operation,key_hash,body_hash,target_id,study_id FROM wb_research_keys "
            "WHERE owner_user_id=? AND target_id=?",
            (owner, object_id),
        ).fetchall()
        if keys:
            fact["confirmations"] = [dict(r) for r in keys]
        usage = (
            conn.execute(
                "SELECT job_id,owner_user_id,study_id,day,accepted_at,charged,refunded,outcome "
                "FROM wb_research_usage WHERE job_id=?",
                (object_id,),
            ).fetchone()
            if kind != "study"
            else None
        )
        if usage is not None:
            fact["accounting"] = dict(usage)
        if reason == "deleted" and kind in {"job", "report"}:
            from ..agent_storage.revocation_log import record_revocation

            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='wb_agent_meta'").fetchone():
                record_revocation(
                    self.path.parent,
                    kind="report",
                    owner_user_id=owner,
                    target_id=object_id,
                    revocation_dir=self.revocation_dir,
                )
        self.journal.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (
            locked(self.journal),
            os.fdopen(
                os.open(
                    self.journal,
                    os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                ),
                "ab",
            ) as stream,
        ):
            # Refuse appending behind an uncertain deletion instruction.
            with self.journal.open("rb") as existing:
                for _, prior in records(existing, self._journal_offset(existing)):
                    self._apply_fact(conn, prior)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(frame(fact))
            stream.flush()
            os.fsync(stream.fileno())
            sync_directory(self.journal.parent)
        # Write-ahead deletion fact survives a crash or restoration of an older DB.
        self._apply_fact(conn, fact)

    def _apply_fact(self, conn, fact):
        validate_fact(fact)
        prior = conn.execute(
            "SELECT reason,deleted_at FROM wb_research_tombstones WHERE kind=? AND object_id=?",
            (fact["kind"], fact["objectId"]),
        ).fetchone()
        if prior and prior["reason"] != "expired" and fact["reason"] == "expired":
            fact = {**fact, "reason": prior["reason"], "at": prior["deleted_at"]}
        self._revoke_delivery(conn, fact)
        conn.execute(
            "INSERT INTO wb_research_tombstones VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(kind,object_id) DO UPDATE SET reason=excluded.reason,deleted_at=excluded.deleted_at "
            "WHERE wb_research_tombstones.reason='expired' AND excluded.reason!='expired'",
            (
                fact["kind"],
                fact["objectId"],
                fact["ownerUserId"],
                fact["studyId"],
                fact["at"],
                fact["reason"],
            ),
        )
        if fact["kind"] != "conversation":
            self._catalog_deletion(conn, fact)
        if fact["kind"] == "conversation":
            conn.execute(
                "DELETE FROM wb_research_conversations WHERE id=? AND owner_user_id=?",
                (fact["objectId"], fact["ownerUserId"]),
            )
        elif fact["kind"] == "study":
            from ..agent_skills.run_revocation import revoke_private_scope

            revoke_private_scope(
                self.path.parent,
                fact["ownerUserId"],
                revocation_dir=getattr(self, "revocation_dir", None),
                reason="project_deleted",
                project=fact["objectId"],
                now=fact["at"],
            )
            conn.execute(
                "DELETE FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                (fact["objectId"], fact["ownerUserId"]),
            )
        elif fact["kind"] == "report" and fact["reason"] == "expired":
            conn.execute(
                "UPDATE wb_research_jobs SET report_id=NULL,report_json=NULL,html=NULL,pdf=NULL WHERE id=? AND owner_user_id=? AND study_id=?",
                (fact["objectId"], fact["ownerUserId"], fact["studyId"]),
            )
        else:
            conn.execute(
                "DELETE FROM wb_research_jobs WHERE id=? AND owner_user_id=? AND study_id=?",
                (fact["objectId"], fact["ownerUserId"], fact["studyId"]),
            )

    def _replay(self, conn):
        if self.journal.exists():
            with locked(self.journal), self.journal.open("rb") as stream:
                for offset, fact in records(stream):
                    try:
                        self._apply_fact(conn, fact)
                    except ValueError:
                        raise JournalError(offset, "invalid deletion instruction") from None

    @property
    def journal_cursor(self):
        return self.path.with_name(self.path.name + ".deletion-cursor.json")

    @staticmethod
    def _journal_prefix(stream, offset):
        stream.seek(0)
        first = stream.read(min(4096, offset))
        stream.seek(max(0, offset - 4096))
        return hashlib.sha256(first + stream.read(min(4096, offset))).hexdigest()

    def _journal_offset(self, stream):
        try:
            cursor = json.loads(self.journal_cursor.read_text())
            info = os.fstat(stream.fileno())
            offset = cursor["offset"]
            if (
                cursor["session"] != self._journal_session
                or type(offset) is not int
                or not 0 <= offset <= info.st_size
                or cursor["identity"] != [info.st_dev, info.st_ino]
                or cursor["prefix"] != self._journal_prefix(stream, offset)
                or offset == info.st_size
                and cursor["ctime"] != info.st_ctime_ns
            ):
                return 0
            return offset
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def _replay_batches(self):
        # Lock order is always SQLite -> journal. Commit each bounded batch BEFORE the
        # cursor: a crash can repeat facts, never skip uncommitted deletions. A fresh store
        # fully replays, so restoring an older DB can never inherit a newer cursor.
        while self.journal.exists():
            with (
                self._connection(write=True) as conn,
                locked(self.journal),
                self.journal.open("rb") as stream,
            ):
                start = self._journal_offset(stream)
                count, offset = 0, start
                for offset, fact in records(stream, start):
                    try:
                        self._apply_fact(conn, fact)
                    except ValueError:
                        raise JournalError(offset, "invalid deletion instruction") from None
                    count += 1
                    if count == 100:
                        break
                if count < 100:
                    offset = stream.tell()
                conn.commit()
                info = os.fstat(stream.fileno())
                atomic_write(
                    self.journal_cursor,
                    _json(
                        dict(
                            session=self._journal_session,
                            identity=[info.st_dev, info.st_ino],
                            offset=offset,
                            prefix=self._journal_prefix(stream, offset),
                            ctime=info.st_ctime_ns,
                        )
                    ).encode(),
                )
            if count < 100:
                break

    def _prune(self, conn):
        now = self.clock()
        expired = conn.execute(
            "SELECT report_id,owner_user_id,study_id FROM wb_research_reports WHERE archived_at IS NULL AND delete_requested_at IS NULL AND user_readable_until<=? ORDER BY user_readable_until,report_id LIMIT 100",
            (now,),
        ).fetchall()
        for row in expired:
            conn.execute(
                "UPDATE wb_research_reports SET archive_state='archived',archived_at=?,updated_at=? WHERE report_id=? AND delete_requested_at IS NULL",
                (now, now, row["report_id"]),
            )
            self._audit(
                conn,
                "system",
                "report.archive",
                row["study_id"],
                row["report_id"],
                target=row["owner_user_id"],
                system=True,
            )
        # Natural parent/history expiry is not a deletion fact and never purges a report.
        studies = conn.execute(
            """SELECT id FROM wb_research_studies s WHERE updated_at<=?
            AND NOT EXISTS (SELECT 1 FROM wb_research_jobs j WHERE j.study_id=s.id AND j.status IN ('queued','running'))
            AND NOT EXISTS (SELECT 1 FROM wb_research_reports r WHERE r.study_id=s.id AND r.delete_requested_at IS NULL AND r.user_readable_until>?) LIMIT 100""",
            (now - self.config.study_retention_seconds, now),
        ).fetchall()
        for row in studies:
            conn.execute("DELETE FROM wb_research_studies WHERE id=?", (row["id"],))
        conn.execute(
            "DELETE FROM wb_research_audit WHERE sequence IN (SELECT sequence FROM wb_research_audit WHERE at<=? ORDER BY at LIMIT 100)",
            (now - self.config.audit_retention_seconds,),
        )
        return {"reports": len(expired), "studies": len(studies)}

    def prune(self):
        self._replay_batches()
        with self._connection(write=True) as conn:
            result = self._prune(conn)
        self._next_prune_at = self.clock() + self.config.maintenance_interval_seconds
        return result

    def replay_deletions(self):
        """Replay the configured authoritative journal before opening a restored DB."""
        return self.prune()

    def _study(self, conn, owner, study_id):
        row = conn.execute(
            "SELECT * FROM wb_research_studies WHERE id=? AND owner_user_id=?", (study_id, owner)
        ).fetchone()
        if row is None:
            raise missing()
        protected = conn.execute(
            """SELECT 1 FROM wb_research_jobs WHERE study_id=? AND
            (status IN ('queued','running') OR EXISTS (SELECT 1 FROM wb_research_reports r WHERE r.report_id=wb_research_jobs.report_id AND r.content_state='ready' AND r.delete_requested_at IS NULL AND r.user_readable_until>?)) LIMIT 1""",
            (study_id, self.clock()),
        ).fetchone()
        if (
            row["updated_at"] + self.config.study_retention_seconds <= self.clock()
            and not protected
        ):
            raise missing()
        return row

    def _job(self, conn, owner, study_id, job_id):
        self._study(conn, owner, study_id)
        row = conn.execute(
            JOB_SELECT + "WHERE j.id=? AND j.study_id=? AND j.owner_user_id=?",
            (job_id, study_id, owner),
        ).fetchone()
        if row is None:
            raise missing()
        return row

    def _study_payload(self, conn, row):
        now = self.clock()
        reports = conn.execute(
            "SELECT COUNT(*),MAX(user_readable_until) FROM wb_research_reports WHERE study_id=? AND owner_user_id=? AND content_state='ready' AND delete_requested_at IS NULL AND user_readable_until>?",
            (row["id"], row["owner_user_id"], now),
        ).fetchone()
        active = conn.execute(
            "SELECT COUNT(*) FROM wb_research_jobs WHERE study_id=? AND status IN ('queued','running')",
            (row["id"],),
        ).fetchone()[0]
        expires = max(row["updated_at"] + self.config.study_retention_seconds, reports[1] or 0)
        return dict(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            createdAt=_iso(row["created_at"]),
            updatedAt=_iso(row["updated_at"]),
            expiresAt=None if active else _iso(expires),
            reportCount=reports[0],
            activeJobCount=active,
        )

    def _job_payload(self, row):
        values = dict(row)
        cutoff = values.get("user_readable_until")
        readable = (
            row["status"] == "complete"
            and values.get("report_content_state") == "ready"
            and values.get("delete_requested_at") is None
            and cutoff is not None
            and cutoff > self.clock()
        )
        archived = cutoff is not None and cutoff <= self.clock()
        prefix = f"/api/research/studies/{row['study_id']}/jobs/{row['id']}"
        available = (values.get("report_formats") or "").split(",")
        formats = {fmt: f"{prefix}/report.{fmt}" for fmt in available if fmt} if readable else {}
        quality = (
            json.loads(values["quality_summary_json"])
            if readable and values.get("quality_summary_json")
            else None
        )
        return dict(
            id=row["id"],
            studyId=row["study_id"],
            number=row["number"],
            query=row["query"],
            title=short_title(
                quality.get("title") if isinstance(quality, dict) else None, row["query"]
            ),
            **quality_projection(quality),
            days=row["days"],
            retryOf=row["retry_of"],
            status=row["status"],
            stage=row["stage"],
            stageHistory=json.loads(row["stages_json"]),
            createdAt=_iso(row["created_at"]),
            updatedAt=_iso(row["updated_at"]),
            finishedAt=_iso(row["finished_at"]),
            generatedAt=_iso(row["finished_at"]) if row["status"] == "complete" else None,
            reportExpiresAt=_iso(cutoff or row["report_expires_at"]),
            reportId=row["report_id"],
            userReadableUntil=_iso(cutoff),
            reportArchived=archived,
            deleteState="pending" if values.get("delete_requested_at") else None,
            coverage=json.loads(values["coverage_json"])
            if values.get("coverage_json")
            else {"startDate": None, "endDate": None},
            quality=quality,
            reportExpired=row["status"] == "complete" and not readable,
            reportVersion=row["report_version"],
            synthesisStatus=row["synthesis_status"],
            reviewStatus=row["review_status"],
            hasPdf="pdf" in formats,
            report=formats,
            errorCode=row["error_code"],
            error=FAILURES.get(row["error_code"]),
            retryable=bool(row["retryable"]),
        )

    def _key(self, key):
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 128
            or any(not 33 <= ord(c) <= 126 for c in key)
        ):
            raise ResearchError("invalid_idempotency_key", "请使用有效的提交确认标记。", 422)
        return _hash(key)

    def _prior(self, conn, owner, operation, key, body):
        row = conn.execute(
            "SELECT * FROM wb_research_keys WHERE owner_user_id=? AND operation=? AND key_hash=?",
            (owner, operation, self._key(key)),
        ).fetchone()
        if row is not None and row["body_hash"] != _hash(body):
            raise ResearchError(
                "idempotency_conflict", "本次提交标记已用于其他参数，请检查原提交结果。"
            )
        return row

    def _save_key(self, conn, owner, operation, key, body, target, study_id):
        conn.execute(
            "INSERT INTO wb_research_keys VALUES (?,?,?,?,?,?)",
            (owner, operation, self._key(key), _hash(body), target, study_id),
        )

    @staticmethod
    def _study_text(name, description):
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 120
            or not name.strip().isprintable()
            or not isinstance(description, str)
            or len(description) > 2000
            or any(ord(c) < 32 and c not in "\n\t" for c in description)
        ):
            raise ResearchError(
                "invalid_input", "研究名称需为1–120个字符，说明最多2000个字符。", 422
            )
        return name.strip(), description.strip()

    def create_study(self, user, name, description="", *, idempotency_key):
        name, description = self._study_text(name, description)
        body = dict(name=name, description=description)
        with self._connection(write=True) as conn:
            member = self._member(conn, user)
            owner = _field(member, "user_id")
            prior = self._prior(conn, owner, "study", idempotency_key, body)
            if prior:
                try:
                    return self._study_payload(
                        conn, self._study(conn, owner, prior["target_id"])
                    ), True
                except ResearchError:
                    raise ResearchError(
                        "content_gone", "原提交内容已不可用，请明确新建另一项研究。", 410
                    ) from None
            study_id, now = str(uuid4()), self.clock()
            conn.execute(
                "INSERT INTO wb_research_studies(id,owner_user_id,name,description,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (study_id, owner, name, description, now, now),
            )
            self._save_key(conn, owner, "study", idempotency_key, body, study_id, study_id)
            self._audit(conn, owner, "study.create", study_id)
            return self._study_payload(conn, self._study(conn, owner, study_id)), False

    def list_studies(self, user, *, limit=20, offset=0, search=""):
        self._page(limit, offset)
        if not isinstance(search, str) or len(search) > 120:
            raise ResearchError("invalid_input", "搜索条件过长。", 422)
        with self._connection() as conn:
            owner = _field(self._member(conn, user), "user_id")
            # SQL filters owner and visibility before returning any row to the caller.
            predicate = """NOT EXISTS (SELECT 1 FROM wb_research_independent_roots z WHERE z.study_id=wb_research_studies.id) AND owner_user_id=? AND instr(lower(name),lower(?))>0 AND
            (updated_at>? OR EXISTS (SELECT 1 FROM wb_research_jobs j WHERE j.study_id=wb_research_studies.id
            AND (j.status IN ('queued','running') OR EXISTS (SELECT 1 FROM wb_research_reports r WHERE r.report_id=j.report_id AND r.content_state='ready' AND r.delete_requested_at IS NULL AND r.user_readable_until>?))))"""
            args = (owner, search, self.clock() - self.config.study_retention_seconds, self.clock())
            total = conn.execute(
                f"SELECT COUNT(*) FROM wb_research_studies WHERE {predicate}", args
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM wb_research_studies WHERE {predicate} ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
            return dict(
                studies=[self._study_payload(conn, r) for r in rows],
                limit=limit,
                offset=offset,
                total=total,
            )

    def get_study(self, user, study_id):
        with self._connection() as conn:
            owner = _field(self._member(conn, user), "user_id")
            return self._study_payload(conn, self._study(conn, owner, study_id))

    def update_study(self, user, study_id, **changes):
        if not changes or set(changes) - {"name", "description"}:
            raise ResearchError("invalid_input", "请提供研究名称或说明。", 422)
        with self._connection(write=True) as conn:
            owner = _field(self._member(conn, user), "user_id")
            row = self._study(conn, owner, study_id)
            name, description = self._study_text(
                changes.get("name", row["name"]), changes.get("description", row["description"])
            )
            conn.execute(
                "UPDATE wb_research_studies SET name=?,description=?,updated_at=? WHERE id=?",
                (name, description, self.clock(), study_id),
            )
            self._audit(conn, owner, "study.update", study_id)
            return self._study_payload(conn, self._study(conn, owner, study_id))

    def delete_study(self, user, study_id):
        with self._connection(write=True) as conn:
            owner = _field(self._member(conn, user), "user_id")
            self._study(conn, owner, study_id)
            if conn.execute(
                "SELECT 1 FROM wb_research_jobs WHERE study_id=? AND status IN ('queued','running')",
                (study_id,),
            ).fetchone():
                raise ResearchError("active_jobs", "研究仍有生成未结束，请结束后再删除。")
            self._audit(conn, owner, "study.delete", study_id)
            self._journal_fact(conn, "study", study_id, owner, study_id, "deleted")

    @staticmethod
    def _page(limit, offset):
        if (
            type(limit) is not int
            or not 1 <= limit <= 100
            or type(offset) is not int
            or not 0 <= offset <= 100000
        ):
            raise ResearchError("invalid_input", "分页参数无效。", 422)

    @staticmethod
    def _query(query, days):
        if (
            not isinstance(query, str)
            or not 2 <= len(query.strip()) <= 120
            or not query.strip().isprintable()
            or not any(c.isalnum() for c in query)
            or type(days) is not int
            or days not in {7, 30, 90, 180, 365}
        ):
            raise ResearchError(
                "invalid_input", "请输入2–120个字符的问题，并选择有效检索时间。", 422
            )
        return " ".join(query.split())

    def enqueue(
        self,
        user,
        study_id,
        query,
        days=30,
        *,
        idempotency_key,
        retry_of=None,
        model=None,
        ready=True,
        conversation_id=None,
    ):
        query = self._query(query, days)
        if len(_json(model).encode()) > 4096:
            raise ResearchError("policy_unavailable", "生成配置身份过长，请联系管理员。", 503)
        body = dict(studyId=study_id, query=query, days=days, retryOf=retry_of)
        if conversation_id is not None:
            body["conversationId"] = conversation_id
        with self._connection(write=True) as conn:
            member = self._member(conn, user)
            owner = _field(member, "user_id")
            conversation = (
                self._conversation(conn, owner, conversation_id) if conversation_id else None
            )
            if conversation and conversation["storage_study_id"] != study_id:
                raise missing()
            if conversation_id and retry_of:
                self._conversation_job(conn, owner, conversation_id, retry_of)
            prior = self._prior(conn, owner, "job", idempotency_key, body)
            if prior:
                try:
                    return self._job_payload(
                        self._job(conn, owner, study_id, prior["target_id"])
                    ), True
                except ResearchError:
                    raise ResearchError(
                        "content_gone", "原提交内容已不可用，不会自动重新生成。", 410
                    ) from None
            self._study(conn, owner, study_id)
            if retry_of is not None:
                failed = self._job(conn, owner, study_id, retry_of)
                if failed["status"] != "failed" or not failed["retryable"]:
                    raise ResearchError("not_retryable", "仅可重试允许重试的失败记录。")
                if (failed["query"], failed["days"]) != (query, days):
                    raise ResearchError("idempotency_conflict", "重试需保留原问题和检索时间。")
            fingerprint = _hash(dict(query=query.casefold(), days=days))
            scope, scope_args = (
                self._conversation_scope(conversation)
                if conversation
                else (
                    "NOT EXISTS (SELECT 1 FROM wb_research_conversation_jobs x WHERE x.job_id=j.id)",
                    (),
                )
            )
            existing = conn.execute(
                JOB_SELECT
                + "WHERE j.owner_user_id=? AND j.study_id=? AND j.fingerprint=? AND j.status IN ('queued','running') AND "
                + scope
                + " ORDER BY j.created_at,j.id LIMIT 1",
                (owner, study_id, fingerprint, *scope_args),
            ).fetchone()
            if existing:
                self._save_key(conn, owner, "job", idempotency_key, body, existing["id"], study_id)
                return self._job_payload(existing), True
            if not ready:
                raise ResearchError("not_ready", "生成服务暂未就绪，请稍后重试。", 503)
            wallet = getattr(self, "site_budget", None)
            if wallet is not None:
                from ..site_budget import MESSAGE, SiteBudgetError

                try:
                    wallet.ensure_available(conn)
                except SiteBudgetError as exc:
                    raise ResearchError(exc.code, MESSAGE, 429) from None
            now = self.clock()
            day = _day(now)
            used = conn.execute(
                "SELECT COALESCE(SUM(charged),0) FROM wb_research_usage WHERE owner_user_id=? AND day=?",
                (owner, day),
            ).fetchone()[0]
            daily, active_limit = (
                _field(member, "daily_generation_limit"),
                _field(member, "active_job_limit"),
            )
            if (
                type(daily) is not int
                or daily < 0
                or type(active_limit) is not int
                or active_limit < 1
            ):
                raise ResearchError("policy_unavailable", "成员额度尚未配置，请联系管理员。", 503)
            if used >= daily:
                raise ResearchError(
                    "daily_limit",
                    "今日生成额度已用完，仍可查看已有研究与报告。",
                    429,
                    retry_after=_reset(now) - now,
                )
            active = conn.execute(
                "SELECT COUNT(*) FROM wb_research_jobs WHERE owner_user_id=? AND status IN ('queued','running')",
                (owner,),
            ).fetchone()[0]
            if active >= active_limit:
                raise ResearchError(
                    "active_limit", "你有生成尚未结束，请稍后再试。", 429, retry_after=30
                )
            total = conn.execute(
                "SELECT COUNT(*) FROM wb_research_jobs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            if total >= self.config.max_active_jobs:
                raise ResearchError("queue_full", "生成队列已满，请稍后重试。", 429, retry_after=30)
            study = self._study(conn, owner, study_id)
            job_id = str(uuid4())
            conn.execute(
                """INSERT INTO wb_research_jobs
                (id,study_id,owner_user_id,number,query,days,fingerprint,model_json,retry_of,status,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,'queued',?,?)""",
                (
                    job_id,
                    study_id,
                    owner,
                    study["next_number"],
                    query,
                    days,
                    fingerprint,
                    _json(model),
                    retry_of,
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE wb_research_jobs SET study_name_snapshot=? WHERE id=?",
                (study["name"], job_id),
            )
            conn.execute(
                "UPDATE wb_research_studies SET next_number=next_number+1,updated_at=? WHERE id=?",
                (now, study_id),
            )
            conn.execute(
                "INSERT INTO wb_research_usage(job_id,owner_user_id,study_id,day,accepted_at) VALUES (?,?,?,?,?)",
                (job_id, owner, study_id, day, now),
            )
            if conversation and not conversation.get("legacy"):
                conn.execute(
                    "INSERT INTO wb_research_conversation_jobs VALUES (?,?)",
                    (job_id, conversation_id),
                )
                conn.execute(
                    "UPDATE wb_research_conversations SET updated_at=? WHERE id=?",
                    (now, conversation_id),
                )
            self._new_delivery(conn, job_id, owner, study_id, query, days, now)
            self._save_key(conn, owner, "job", idempotency_key, body, job_id, study_id)
            self._audit(conn, owner, "job.submit", study_id, job_id)
            return self._job_payload(self._job(conn, owner, study_id, job_id)), False

    def retry(self, user, study_id, job_id, *, idempotency_key, model=None, ready=True):
        # The second transaction repeats all ownership and status checks.
        old = self.get_job(user, study_id, job_id)
        return self.enqueue(
            user,
            study_id,
            old["query"],
            old["days"],
            idempotency_key=idempotency_key,
            retry_of=job_id,
            model=model,
            ready=ready,
        )

    def get_job(self, user, study_id, job_id):
        with self._connection() as conn:
            owner = _field(self._member(conn, user), "user_id")
            return self._job_payload(self._job(conn, owner, study_id, job_id))

    def list_jobs(self, user, study_id, *, limit=20, offset=0):
        self._page(limit, offset)
        with self._connection() as conn:
            owner = _field(self._member(conn, user), "user_id")
            self._study(conn, owner, study_id)
            total = conn.execute(
                "SELECT COUNT(*) FROM wb_research_jobs WHERE owner_user_id=? AND study_id=?",
                (owner, study_id),
            ).fetchone()[0]
            rows = conn.execute(
                JOB_SELECT
                + "WHERE j.owner_user_id=? AND j.study_id=? ORDER BY j.number DESC LIMIT ? OFFSET ?",
                (owner, study_id, limit, offset),
            ).fetchall()
            return dict(
                jobs=[self._job_payload(r) for r in rows], total=total, limit=limit, offset=offset
            )

    def artifacts(self, user, study_id, job_id, *, raw_json=False):
        """Compatibility helper for offline callers. HTTP only opens a selected format."""
        result = []
        for fmt in ("json", "html", "pdf"):
            try:
                stream, _ = self.open_artifact(user, job_id, fmt, study_id=study_id)
            except ResearchError as exc:
                if fmt == "pdf" and exc.code == "format_unavailable":
                    result.append(None)
                    continue
                raise
            with stream:
                raw = stream.read()
            result.append(
                raw
                if fmt == "pdf"
                else raw.decode("utf-8")
                if fmt == "html" or raw_json
                else json.loads(raw)
            )
        return tuple(result)

    def delete_job(self, user, study_id, job_id):
        with self._connection(write=True) as conn:
            owner = _field(self._member(conn, user), "user_id")
            row = self._job(conn, owner, study_id, job_id)
            if row["status"] in ACTIVE:
                raise ResearchError("active_jobs", "生成尚未结束，请结束后再删除。")
            self._audit(conn, owner, "job.delete", study_id, job_id)
            self._journal_fact(conn, "job", job_id, owner, study_id, "deleted")

    def _usage(self, conn, owner, day):
        row = conn.execute(
            """SELECT COUNT(*),COALESCE(SUM(charged),0),COALESCE(SUM(refunded),0),
            COALESCE(SUM(outcome='complete'),0),COALESCE(SUM(outcome='failed'),0)
            FROM wb_research_usage WHERE owner_user_id=? AND day=?""",
            (owner, day),
        ).fetchone()
        active = conn.execute(
            "SELECT COUNT(*) FROM wb_research_jobs WHERE owner_user_id=? AND status IN ('queued','running')",
            (owner,),
        ).fetchone()[0]
        return dict(
            userId=owner,
            day=day,
            accepted=row[0],
            charged=row[1],
            refunded=row[2],
            succeeded=row[3],
            failed=row[4],
            active=active,
            resourceUsage=None,
        )

    def usage(self, user):
        with self._connection() as conn:
            member = self._member(conn, user)
            result = self._usage(conn, _field(member, "user_id"), _day(self.clock()))
            result.update(
                dailyGenerationLimit=_field(member, "daily_generation_limit"),
                activeJobLimit=_field(member, "active_job_limit"),
                resetsAt=_iso(_reset(self.clock())),
            )
            return result

    def admin_queue(self, user, *, limit=20, offset=0):
        self._page(limit, offset)
        with self._connection() as conn:
            self._admin(conn, user)
            # Deliberate allowlist: never select title/query/model/artifacts or exception text.
            total = conn.execute(
                "SELECT COUNT(*) FROM wb_research_jobs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            rows = conn.execute(
                """SELECT id,study_id,owner_user_id,status,stage,created_at,updated_at,started_at
                FROM wb_research_jobs WHERE status IN ('queued','running') ORDER BY created_at,id LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
            now = self.clock()
            jobs = [
                dict(
                    id=r["id"],
                    studyId=r["study_id"],
                    userId=r["owner_user_id"],
                    status=r["status"],
                    stage=r["stage"],
                    createdAt=_iso(r["created_at"]),
                    updatedAt=_iso(r["updated_at"]),
                    waitSeconds=max(0, (r["started_at"] or now) - r["created_at"]),
                    runningSeconds=max(0, now - r["started_at"])
                    if r["started_at"] is not None
                    else None,
                )
                for r in rows
            ]
            return dict(jobs=jobs, total=total, limit=limit, offset=offset)

    def admin_usage(self, user, *, day=None):
        if day is None:
            day = _day(self.clock())
        try:
            if datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day:
                raise ValueError
        except (ValueError, TypeError):
            raise ResearchError("invalid_input", "用量日期无效。", 422) from None
        with self._connection() as conn:
            self._admin(conn, user)
            owners = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT owner_user_id FROM wb_research_usage WHERE day=? ORDER BY owner_user_id",
                    (day,),
                )
            ]
            return dict(day=day, usage=[self._usage(conn, owner, day) for owner in owners])

    def healthcheck(self):
        with self._connection() as conn:
            return (
                conn.execute("SELECT version FROM wb_research_meta").fetchone()[0]
                == ARCHIVE_SCHEMA_VERSION
            )


class _RecoveryResearchStore(ResearchStore):
    """Internal to offline restore while its public pending marker remains present."""

    def _replay_revocations(self, connection):
        from ..agent_storage.revocation_log import _replay_control

        _replay_control(
            self.path.parent,
            connection=connection,
            revocation_dir=self.revocation_dir,
            artifact_root=self.files.root,
            research_journal=self.journal,
        )
