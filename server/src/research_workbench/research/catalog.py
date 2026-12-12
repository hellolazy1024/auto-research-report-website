"""Report directory, explicit read authorization and recoverable content deletion."""

import base64
import json
import math
import sqlite3
from datetime import datetime
from uuid import uuid4

from ..archive_contract import ADMIN_REPORTS
from .common import _field, _hash, _iso, _json
from .engine_client import EngineError
from .errors import ResearchError, missing
from .files import ArtifactFileError
from .publication import _enqueue_catalog_outbox
from .quality import quality_projection, short_title
from .schema import JOB_COLUMNS


def _enqueue_source_deleted_outbox(conn, owner, identity, now):
    _enqueue_catalog_outbox(
        conn,
        owner,
        identity,
        1,
        now,
        kind="source_deleted",
        event_key=f"source_deleted:report:{identity}",
    )


def _time(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not value.endswith("Z") or len(value) > 40:
            raise ValueError
        parsed = datetime.fromisoformat(value[:-1] + "+00:00").timestamp()
        if not math.isfinite(parsed):
            raise ValueError
        return parsed
    except (ValueError, OverflowError):
        raise ResearchError("invalid_input", "请使用有效的UTC时间。", 422) from None


def _identifier(value):
    if value is not None and (
        not isinstance(value, str) or not 1 <= len(value) <= 200 or not value.isprintable()
    ):
        raise ResearchError("invalid_input", "筛选编号无效。", 422)
    return value


def page_cursor(cursor, filters, limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ResearchError("invalid_input", "分页参数无效。", 422)
    if cursor is None:
        return None
    try:
        if not isinstance(cursor, str) or len(cursor) > 1024:
            raise ValueError
        value = json.loads(base64.b64decode(cursor.encode(), altchars=b"-_", validate=True))
        if (
            not isinstance(value, list)
            or len(value) != 3
            or value[0] != _hash(filters)
            or type(value[1]) not in (int, float)
            or not math.isfinite(value[1])
            or not isinstance(value[2], str)
            or len(value[2]) > 200
        ):
            raise ValueError
        return value[1:]
    except (ValueError, TypeError, UnicodeError):
        raise ResearchError("invalid_input", "分页游标无效，请重新查询。", 422) from None


def next_cursor(rows, limit, filters, time_field, id_field):
    if len(rows) <= limit:
        return None
    row = rows[limit - 1]
    return base64.urlsafe_b64encode(
        _json([_hash(filters), row[time_field], row[id_field]]).encode()
    ).decode()


class CatalogStoreMixin:
    def _operation(
        self, conn, kind, report_id, owner, study_id, *, manifest=None, execution_id=None
    ):
        manifest = {} if manifest is None else manifest
        digest = _hash(manifest)
        old = conn.execute(
            "SELECT * FROM wb_artifact_operations WHERE kind=? AND report_id=?", (kind, report_id)
        ).fetchone()
        if old:
            if (
                old["owner_user_id"] != owner
                or old["study_id"] != study_id
                or kind == "publish"
                and old["manifest_hash"] != digest
            ):
                raise EngineError("engine_artifact_invalid")
            return old
        now = self.clock()
        conn.execute(
            """INSERT INTO wb_artifact_operations
            (operation_id,kind,report_id,execution_id,owner_user_id,study_id,manifest_json,manifest_hash,state,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,'pending',?,?)""",
            (
                str(uuid4()),
                kind,
                report_id,
                execution_id,
                owner,
                study_id,
                _json(manifest),
                digest,
                now,
                now,
            ),
        )
        return conn.execute(
            "SELECT * FROM wb_artifact_operations WHERE kind=? AND report_id=?", (kind, report_id)
        ).fetchone()

    def _catalog_deletion(self, conn, fact):
        if fact["kind"] == "study":
            rows = conn.execute(
                "SELECT report_id,owner_user_id,study_id FROM wb_research_reports WHERE study_id=? AND owner_user_id=?",
                (fact["studyId"], fact["ownerUserId"]),
            ).fetchall()
            for row in rows:
                self._catalog_deletion(conn, {**fact, "kind": "job", "objectId": row["report_id"]})
            return
        identity = fact["objectId"]
        row = conn.execute(
            "SELECT owner_user_id,study_id,report_version FROM wb_research_reports WHERE report_id=?",
            (identity,),
        ).fetchone()
        if row and (
            row["owner_user_id"] != fact["ownerUserId"] or row["study_id"] != fact["studyId"]
        ):
            raise ValueError("Conflicting catalog deletion")
        # Includes absent catalog rows: partial receives and older restored snapshots still purge.
        self._operation(conn, "purge", identity, fact["ownerUserId"], fact["studyId"])
        conn.execute(
            """UPDATE wb_research_reports SET content_state='deleting',delete_requested_at=COALESCE(delete_requested_at,?),
            query_snapshot='',study_name_snapshot='',generation_config_identity='',quality_summary_json='{}',coverage_json='{}',synthesis_status=NULL,review_status=NULL,updated_at=?
            WHERE report_id=? AND owner_user_id=?""",
            (fact["at"], self.clock(), identity, fact["ownerUserId"]),
        )
        conn.execute(
            "UPDATE wb_research_artifacts SET state='deleting' WHERE report_id=?", (identity,)
        )
        conn.execute(
            "UPDATE wb_artifact_operations SET manifest_json='{}',report_version=NULL WHERE report_id=? AND kind='publish'",
            (identity,),
        )

        if fact.get("reason") == "expired":
            _enqueue_catalog_outbox(
                conn,
                fact["ownerUserId"],
                identity,
                row["report_version"] if row else 1,
                self.clock(),
                kind="source_expired",
                event_key=f"source_expired:report:{identity}",
            )
        else:
            _enqueue_source_deleted_outbox(conn, fact["ownerUserId"], identity, self.clock())

    @staticmethod
    def _permanent_report_denial(conn, report_id):
        from ..agent_storage.revocation_log import control_denial_key

        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='wb_runtime_meta'").fetchone():
            return False
        return (
            conn.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key=?",
                (control_denial_key("report", report_id),),
            ).fetchone()
            is not None
        )

    def _revoked(self, conn, report_id, study_id):
        return self._permanent_report_denial(conn, report_id) or (
            conn.execute(
                """SELECT 1 FROM wb_research_tombstones WHERE
            (kind='study' AND object_id=?) OR (kind IN ('job','report') AND object_id=?) LIMIT 1""",
                (study_id, report_id),
            ).fetchone()
            is not None
        )

    def _record_deleted(self, conn, job_id, study_id):
        return self._permanent_report_denial(conn, job_id) or (
            conn.execute(
                "SELECT 1 FROM wb_research_tombstones WHERE (kind='study' AND object_id=?) OR (kind='job' AND object_id=?) OR (kind='report' AND object_id=? AND reason='deleted') LIMIT 1",
                (study_id, job_id, job_id),
            ).fetchone()
            is not None
        )

    def _report(self, conn, report_id):
        row = conn.execute(
            "SELECT * FROM wb_research_reports WHERE report_id=?", (report_id,)
        ).fetchone()
        if (
            row is None
            or row["delete_requested_at"] is not None
            or self._revoked(conn, report_id, row["study_id"])
        ):
            raise missing()
        return row

    def _authorized_report(self, conn, user, report_id, *, study_id=None, admin=False):
        actor = _field(self._admin(conn, user) if admin else self._member(conn, user), "user_id")
        if admin:
            row = self._report(conn, report_id)
        else:
            job = self._job(conn, actor, study_id, report_id)
            if job["status"] != "complete":
                raise ResearchError("report_not_ready", "报告尚未生成，请稍后查看。")
            if not job["report_id"]:
                raise ResearchError("report_archived", "旧报告内容已不可用。", 410)
            row = self._report(conn, report_id)
            if row["owner_user_id"] != actor or row["study_id"] != study_id:
                raise missing()
            if self.clock() >= row["user_readable_until"]:
                raise ResearchError("report_archived", "报告已到期归档，仍可在归档目录删除。", 410)
        if row["content_state"] != "ready":
            raise ResearchError("artifact_unavailable", "报告文件暂不可用。", 503)
        return actor, row

    def open_artifact(self, user, report_id, fmt, *, study_id=None, admin=False, head=False):
        if fmt not in {"html", "json", "pdf"}:
            raise missing()
        # Keep the authorization transaction short; hash/read only this selected file outside it.
        with self._connection(write=True) as conn:
            actor, row = self._authorized_report(
                conn, user, report_id, study_id=study_id, admin=admin
            )
            artifact = conn.execute(
                "SELECT * FROM wb_research_artifacts WHERE report_id=? AND format=? AND state='ready'",
                (report_id, fmt),
            ).fetchone()
            if artifact is None:
                raise ResearchError("format_unavailable", "这份报告没有所选格式。", 404)
            item = dict(artifact)
        try:
            stream = self.files.open(
                item["storage_key"],
                dict(bytes=item["byte_length"], sha256=item["sha256"]),
                report_id=report_id,
                fmt=fmt,
                verify=not head,
                strict=self.config.strict_artifact_verification,
            )
        except (ArtifactFileError, OSError):
            with self._connection(write=True) as conn:
                conn.execute(
                    "UPDATE wb_research_artifacts SET state='unavailable' WHERE report_id=? AND format=? AND state='ready'",
                    (report_id, fmt),
                )
                conn.execute(
                    "UPDATE wb_research_reports SET content_state='unavailable' WHERE report_id=? AND delete_requested_at IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM wb_research_artifacts WHERE report_id=wb_research_reports.report_id AND state='ready')",
                    (report_id,),
                )
            raise ResearchError("artifact_unavailable", "报告文件暂不可用。", 503) from None
        try:
            # A revoke/disable/delete arriving during file verification takes priority.
            with self._connection(write=True) as conn:
                actor, row = self._authorized_report(
                    conn, user, report_id, study_id=study_id, admin=admin
                )
                self._audit(
                    conn,
                    actor,
                    "report.admin_read" if admin else "report.read",
                    row["study_id"],
                    report_id,
                    target=row["owner_user_id"],
                    fmt=fmt,
                )
        except BaseException:
            stream.close()
            raise
        return stream, item

    def delete_archive(self, user, report_id):
        with self._connection(write=True) as conn:
            owner = _field(self._member(conn, user), "user_id")
            operation = conn.execute(
                "SELECT * FROM wb_artifact_operations WHERE kind='purge' AND report_id=? AND owner_user_id=?",
                (report_id, owner),
            ).fetchone()
            if operation is None:
                row = conn.execute(
                    "SELECT * FROM wb_research_reports WHERE report_id=? AND owner_user_id=?",
                    (report_id, owner),
                ).fetchone()
                if row is None:
                    raise missing()
                self._journal_fact(conn, "job", report_id, owner, row["study_id"], "deleted")
                self._audit(conn, owner, "report.delete", row["study_id"], report_id, target=owner)
                operation = conn.execute(
                    "SELECT * FROM wb_artifact_operations WHERE kind='purge' AND report_id=?",
                    (report_id,),
                ).fetchone()
            elif not conn.execute(
                "SELECT 1 FROM wb_research_tombstones WHERE owner_user_id=? AND reason!='expired' AND ((kind='study' AND object_id=?) OR (kind IN ('job','report') AND object_id=?))",
                (owner, operation["study_id"], report_id),
            ).fetchone():
                # An earlier expiry purge is not an explicit user deletion.
                # Persist that stronger fact even if its file purge already finished.
                self._journal_fact(conn, "job", report_id, owner, operation["study_id"], "deleted")
                self._audit(
                    conn, owner, "report.delete", operation["study_id"], report_id, target=owner
                )
            _enqueue_source_deleted_outbox(conn, owner, report_id, self.clock())
            return dict(
                reportId=report_id,
                deleteState="complete" if operation["state"] == "complete" else "pending",
                operationId=operation["operation_id"],
            )

    def process_artifact_operations(self, limit=20):
        self._page(limit, 0)
        now = self.clock()
        done = 0
        failed = 0
        # Finalized failures can outlive a crashed publisher (including a cleaned remote job).
        with self._connection(write=True) as conn:
            rows = conn.execute(
                "SELECT d.* FROM wb_research_deliveries d WHERE d.finalized=1 "
                "AND NOT EXISTS (SELECT 1 FROM wb_research_reports r WHERE r.report_id=d.job_id AND r.delete_requested_at IS NULL) "
                "AND NOT EXISTS (SELECT 1 FROM wb_artifact_operations p WHERE p.report_id=d.job_id AND p.kind='purge') LIMIT ?",
                (limit,),
            ).fetchall()
            for row in rows:
                self._queue_failed_publication_purge(conn, row)
        with self._connection() as conn:
            candidates = conn.execute(
                "SELECT operation_id FROM wb_artifact_operations WHERE state!='complete' AND next_at<=? AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_at,created_at,operation_id LIMIT ?",
                (now, now, limit),
            ).fetchall()
        for candidate in candidates:
            token = str(uuid4())
            with self._connection(write=True) as conn:
                changed = conn.execute(
                    "UPDATE wb_artifact_operations SET state='running',attempts=attempts+1,lease_token=?,lease_until=?,updated_at=? WHERE operation_id=? AND state!='complete' AND (lease_until IS NULL OR lease_until<=?)",
                    (
                        token,
                        now + self.config.delivery_lease_seconds,
                        now,
                        candidate["operation_id"],
                        now,
                    ),
                ).rowcount
                if not changed:
                    continue
                op = dict(
                    conn.execute(
                        "SELECT * FROM wb_artifact_operations WHERE operation_id=?",
                        (candidate["operation_id"],),
                    ).fetchone()
                )
            try:
                if op["kind"] == "publish":
                    # Remote identity/revision remains authoritative. Dispatcher verifies local files
                    # and finishes the original publish; maintenance never executes a query.
                    with self._connection(write=True) as conn:
                        delivery = conn.execute(
                            "SELECT * FROM wb_research_deliveries WHERE job_id=?",
                            (op["report_id"],),
                        ).fetchone()
                        if delivery and delivery["finalized"]:
                            self._queue_failed_publication_purge(conn, delivery)
                        conn.execute(
                            "UPDATE wb_research_deliveries SET next_at=0 WHERE job_id=? AND finalized=0",
                            (op["report_id"],),
                        )
                        conn.execute(
                            "UPDATE wb_artifact_operations SET state='pending',lease_token=NULL,lease_until=NULL,next_at=? WHERE operation_id=? AND lease_token=?",
                            (
                                now + self.config.reconcile_interval_seconds,
                                op["operation_id"],
                                token,
                            ),
                        )
                    continue
                self.files.purge(op["report_id"])
                with self._connection(write=True) as conn:
                    current = conn.execute(
                        "SELECT lease_token FROM wb_artifact_operations WHERE operation_id=?",
                        (op["operation_id"],),
                    ).fetchone()
                    if current is None or current["lease_token"] != token:
                        continue
                    # File lock has been released; no publish can pass the durable tombstone.
                    conn.execute(
                        "DELETE FROM wb_research_artifacts WHERE report_id=?", (op["report_id"],)
                    )
                    conn.execute(
                        "DELETE FROM wb_research_reports WHERE report_id=? AND delete_requested_at IS NOT NULL",
                        (op["report_id"],),
                    )
                    if conn.execute(
                        "SELECT 1 FROM wb_research_tombstones WHERE (kind='study' AND object_id=?) OR (kind IN ('job','report') AND object_id=? AND reason='deleted')",
                        (op["study_id"], op["report_id"]),
                    ).fetchone():
                        conn.execute(
                            "DELETE FROM wb_research_jobs WHERE id=? AND owner_user_id=? AND status NOT IN ('queued','running')",
                            (op["report_id"], op["owner_user_id"]),
                        )
                    conn.execute(
                        "UPDATE wb_artifact_operations SET state='complete',manifest_json='{}',report_version=NULL,lease_token=NULL,lease_until=NULL,error_code=NULL,updated_at=? WHERE report_id=?",
                        (self.clock(), op["report_id"]),
                    )
                    self._audit(
                        conn,
                        "system",
                        "report.purge",
                        op["study_id"],
                        op["report_id"],
                        target=op["owner_user_id"],
                        system=True,
                    )
                done += 1
            except (OSError, ArtifactFileError, sqlite3.Error):
                failed += 1
                with self._connection(write=True) as conn:
                    conn.execute(
                        "UPDATE wb_artifact_operations SET state='pending',lease_token=NULL,lease_until=NULL,error_code='artifact_unavailable',next_at=?,updated_at=? WHERE operation_id=? AND lease_token=?",
                        (
                            self.clock() + self.config.reconcile_interval_seconds,
                            self.clock(),
                            op["operation_id"],
                            token,
                        ),
                    )
        return dict(completed=done, failed=failed)

    def _queue_failed_publication_purge(self, conn, delivery):
        if (
            delivery["finalized"]
            and not conn.execute(
                "SELECT 1 FROM wb_research_reports WHERE report_id=? AND delete_requested_at IS NULL",
                (delivery["job_id"],),
            ).fetchone()
        ):
            self._operation(
                conn, "purge", delivery["job_id"], delivery["owner_user_id"], delivery["study_id"]
            )
            conn.execute(
                "UPDATE wb_artifact_operations SET state='complete',manifest_json='{}',lease_token=NULL,lease_until=NULL "
                "WHERE kind='publish' AND report_id=?",
                (delivery["job_id"],),
            )

    def _login(self, conn, owner, *, username=False):
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_auth_members'"
        ).fetchone():
            columns = {row[1] for row in conn.execute("PRAGMA table_info(wb_auth_members)")}
            field = "username" if username and "username" in columns else "github_login"
            if not username and "auth_provider" in columns:
                field = "CASE WHEN auth_provider='local' THEN NULL ELSE github_login END"
            row = conn.execute(
                f"SELECT {field} FROM wb_auth_members WHERE user_id=?", (owner,)
            ).fetchone()
            return (row[0] or None) if row else None
        return None

    def _report_payload(self, conn, row):
        archived = self.clock() >= row["user_readable_until"] or row["archive_state"] == "archived"
        quality = json.loads(row["quality_summary_json"])
        formats = (
            {
                a[0]: f"{ADMIN_REPORTS}/{row['report_id']}/report.{a[0]}"
                for a in conn.execute(
                    "SELECT format FROM wb_research_artifacts WHERE report_id=? AND state='ready'",
                    (row["report_id"],),
                )
            }
            if row["content_state"] == "ready"
            else {}
        )
        return dict(
            id=row["report_id"],
            reportId=row["report_id"],
            jobId=row["job_id"],
            userId=row["owner_user_id"],
            githubLogin=self._login(conn, row["owner_user_id"]),
            username=self._login(conn, row["owner_user_id"], username=True),
            studyId=row["study_id"],
            studyName=row["study_name_snapshot"],
            number=row["job_number"],
            query=row["query_snapshot"],
            title=short_title(
                quality.get("title") if isinstance(quality, dict) else None, row["query_snapshot"]
            ),
            **quality_projection(quality),
            days=row["days"],
            finishedAt=_iso(row["finished_at"]),
            userReadableUntil=_iso(row["user_readable_until"]),
            reportArchived=archived,
            contentState=row["content_state"],
            reportVersion=row["report_version"],
            quality=quality,
            coverage=json.loads(row["coverage_json"]),
            formats=formats,
        )

    def admin_report(self, user, report_id):
        with self._connection(write=True) as conn:
            actor = _field(self._admin(conn, user), "user_id")
            row = self._report(conn, report_id)
            self._audit(
                conn,
                actor,
                "report.admin_read",
                row["study_id"],
                report_id,
                target=row["owner_user_id"],
            )
            return self._report_payload(conn, row)

    def _record_payload(self, conn, row):
        return dict(
            id=row["id"],
            userId=row["owner_user_id"],
            githubLogin=self._login(conn, row["owner_user_id"]),
            username=self._login(conn, row["owner_user_id"], username=True),
            studyId=row["study_id"],
            studyName=row["study_name"],
            number=row["number"],
            query=row["query"],
            days=row["days"],
            status=row["status"],
            stage=row["stage"],
            stageHistory=json.loads(row["stages_json"]),
            createdAt=_iso(row["created_at"]),
            updatedAt=_iso(row["updated_at"]),
            startedAt=_iso(row["started_at"]),
            finishedAt=_iso(row["finished_at"]),
            errorCode=row["error_code"],
            retryable=bool(row["retryable"]),
            reportId=row["report_id"],
        )

    def _history_predicate(self):
        return """(s.updated_at>? OR EXISTS (SELECT 1 FROM wb_research_jobs active WHERE active.study_id=s.id AND active.status IN ('queued','running')) OR EXISTS (SELECT 1 FROM wb_research_reports protected WHERE protected.study_id=s.id AND protected.delete_requested_at IS NULL AND protected.user_readable_until>?))"""

    def admin_record(self, user, job_id):
        with self._connection(write=True) as conn:
            actor = _field(self._admin(conn, user), "user_id")
            row = conn.execute(
                "SELECT "
                + JOB_COLUMNS
                + ",s.name AS study_name FROM wb_research_jobs j JOIN wb_research_studies s ON s.id=j.study_id AND s.owner_user_id=j.owner_user_id WHERE j.id=? AND "
                + self._history_predicate(),
                (job_id, self.clock() - self.config.study_retention_seconds, self.clock()),
            ).fetchone()
            if row is None or self._record_deleted(conn, row["id"], row["study_id"]):
                raise missing()
            self._audit(
                conn,
                actor,
                "job.admin_read",
                row["study_id"],
                row["id"],
                target=row["owner_user_id"],
            )
            return self._record_payload(conn, row)

    def _filters(
        self,
        *,
        user_id=None,
        study_id=None,
        status=None,
        archive=None,
        from_=None,
        until=None,
        cursor=None,
        limit=20,
        kind,
    ):
        user_id, study_id = _identifier(user_id), _identifier(study_id)
        since, end = _time(from_), _time(until)
        if (
            since is not None
            and end is not None
            and since >= end
            or status is not None
            and status not in {"queued", "running", "failed", "complete"}
            or archive is not None
            and archive not in {"all", "online", "archived"}
        ):
            raise ResearchError("invalid_input", "筛选范围无效。", 422)
        filters = dict(
            kind=kind,
            user=user_id,
            study=study_id,
            status=status,
            archive=archive,
            from_=since,
            until=end,
        )
        position = page_cursor(cursor, filters, limit)
        return filters, position

    def list_archives(self, user, *, study_id=None, cursor=None, limit=20):
        with self._connection() as conn:
            owner = _field(self._member(conn, user), "user_id")
            filters, position = self._filters(
                user_id=owner, study_id=study_id, cursor=cursor, limit=limit, kind="owner"
            )
            # Online reports also remain deletable here; no content or quality fields in this DTO.
            where = "owner_user_id=?"
            args = [owner]
            if study_id is not None:
                where += " AND study_id=?"
                args.append(study_id)
            if position:
                where += " AND (finished_at,report_id)<(?,?)"
                args.extend(position)
            rows = conn.execute(
                "SELECT report_id,study_id,study_name_snapshot,job_number,finished_at,user_readable_until,archived_at,delete_requested_at FROM wb_research_reports WHERE "
                + where
                + " ORDER BY finished_at DESC,report_id DESC LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
            reports = [
                dict(
                    reportId=r["report_id"],
                    studyId=r["study_id"],
                    studyName=r["study_name_snapshot"],
                    number=r["job_number"],
                    finishedAt=_iso(r["finished_at"]),
                    userReadableUntil=_iso(r["user_readable_until"]),
                    archivedAt=_iso(r["archived_at"]),
                    deleteState="pending" if r["delete_requested_at"] is not None else None,
                )
                for r in rows[:limit]
            ]
            return dict(
                reports=reports,
                next_cursor=next_cursor(rows, limit, filters, "finished_at", "report_id"),
            )

    def admin_reports(
        self,
        user,
        *,
        user_id=None,
        study_id=None,
        archive="all",
        from_=None,
        until=None,
        cursor=None,
        limit=20,
    ):
        filters, position = self._filters(
            user_id=user_id,
            study_id=study_id,
            archive=archive,
            from_=from_,
            until=until,
            cursor=cursor,
            limit=limit,
            kind="reports",
        )
        with self._connection(write=True) as conn:
            actor = _field(self._admin(conn, user), "user_id")
            where = "r.delete_requested_at IS NULL AND NOT EXISTS (SELECT 1 FROM wb_research_tombstones t WHERE (t.kind='study' AND t.object_id=r.study_id) OR (t.kind IN ('job','report') AND t.object_id=r.report_id))"
            args = []
            for value, column in ((user_id, "r.owner_user_id"), (study_id, "r.study_id")):
                if value is not None:
                    where += " AND " + column + "=?"
                    args.append(value)
            if archive != "all":
                where += " AND r.user_readable_until" + (">?" if archive == "online" else "<=?")
                args.append(self.clock())
            for bound, operator in ((filters["from_"], ">="), (filters["until"], "<")):
                if bound is not None:
                    where += " AND r.finished_at" + operator + "?"
                    args.append(bound)
            if position:
                where += " AND (r.finished_at,r.report_id)<(?,?)"
                args.extend(position)
            rows = conn.execute(
                "SELECT r.* FROM wb_research_reports r WHERE "
                + where
                + " ORDER BY r.finished_at DESC,r.report_id DESC LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
            for row in rows[:limit]:
                self._audit(
                    conn,
                    actor,
                    "report.admin_read",
                    row["study_id"],
                    row["report_id"],
                    target=row["owner_user_id"],
                )
            return dict(
                reports=[self._report_payload(conn, r) for r in rows[:limit]],
                next_cursor=next_cursor(rows, limit, filters, "finished_at", "report_id"),
            )

    def admin_records(
        self,
        user,
        *,
        user_id=None,
        study_id=None,
        status=None,
        from_=None,
        until=None,
        cursor=None,
        limit=20,
    ):
        filters, position = self._filters(
            user_id=user_id,
            study_id=study_id,
            status=status,
            from_=from_,
            until=until,
            cursor=cursor,
            limit=limit,
            kind="records",
        )
        with self._connection(write=True) as conn:
            actor = _field(self._admin(conn, user), "user_id")
            where = (
                self._history_predicate()
                + " AND NOT EXISTS (SELECT 1 FROM wb_research_tombstones t WHERE (t.kind='study' AND t.object_id=j.study_id) OR (t.kind='job' AND t.object_id=j.id) OR (t.kind='report' AND t.object_id=j.id AND t.reason='deleted'))"
            )
            args = [self.clock() - self.config.study_retention_seconds, self.clock()]
            for value, column in (
                (user_id, "j.owner_user_id"),
                (study_id, "j.study_id"),
                (status, "j.status"),
            ):
                if value is not None:
                    where += " AND " + column + "=?"
                    args.append(value)
            for bound, operator in ((filters["from_"], ">="), (filters["until"], "<")):
                if bound is not None:
                    where += " AND j.created_at" + operator + "?"
                    args.append(bound)
            if position:
                where += " AND (j.created_at,j.id)<(?,?)"
                args.extend(position)
            rows = conn.execute(
                "SELECT "
                + JOB_COLUMNS
                + ",s.name AS study_name FROM wb_research_jobs j JOIN wb_research_studies s ON s.id=j.study_id AND s.owner_user_id=j.owner_user_id WHERE "
                + where
                + " ORDER BY j.created_at DESC,j.id DESC LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
            for row in rows[:limit]:
                self._audit(
                    conn,
                    actor,
                    "job.admin_read",
                    row["study_id"],
                    row["id"],
                    target=row["owner_user_id"],
                )
            return dict(
                jobs=[self._record_payload(conn, r) for r in rows[:limit]],
                next_cursor=next_cursor(rows, limit, filters, "created_at", "id"),
            )
