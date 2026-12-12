"""Controlled archive/file matrix using actual HTTP and two isolated SQLite stores."""

import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from test_research import env as source_env
from test_research import error, website

from research_workbench.archive_contract import ONLINE_REPORT_SECONDS, artifact_operation_lock
from research_workbench.research import ResearchStore
from research_workbench.research.engine_client import EngineError
from research_workbench.research.files import ArtifactFileError


@pytest.fixture
def env(tmp_path):
    yield from source_env.__wrapped__(tmp_path)


def rows(env, sql, args=()):
    with env.store._connection() as c:
        return [dict(r) for r in c.execute(sql, args)]


def reopened(env):
    return ResearchStore(
        env.store.path,
        member_resolver=env.store.member_resolver,
        config=env.store.config,
        clock=lambda: env.clock[0],
    )


def test_one_private_file_per_format_and_no_sqlite_payload(env):
    study = env.study()
    job = env.job(study)
    raw = env.finish(job)
    report = env.store.get_job("A", study["id"], job["id"])
    assert report["reportId"] == job["id"] and len(report["report"]) == 3
    assert {
        key: report["quality"][key]
        for key in ("synthesisStatus", "reviewStatus", "issues", "issuesTruncated")
    } == dict(
        synthesisStatus="insufficient_evidence",
        reviewStatus="needs_revision",
        issues=[],
        issuesTruncated=False,
    )
    assert report["qualityStatus"] == report["quality"]["qualityStatus"] == "unknown"
    directory = rows(env, "SELECT * FROM wb_research_artifacts")
    assert len(directory) == 3
    for item in directory:
        path = env.store.files.root / item["storage_key"]
        assert path.read_bytes() == raw[item["format"]]
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.name == hashlib.sha256(report["reportVersion"].encode()).hexdigest()
    assert rows(env, "SELECT report_json,html,pdf FROM wb_research_jobs") == [
        dict(report_json=None, html=None, pdf=None)
    ]
    assert len(list((env.store.files.root / "objects").rglob("report.*"))) == 3
    assert rows(env, "SELECT manifest_json,state FROM wb_artifact_operations") == [
        dict(manifest_json="{}", state="complete")
    ]


@pytest.mark.parametrize("delta,expected", [(-0.001, 200), (0, 410), (1, 410)])
def test_exact_utc_30_days_three_formats_get_head_roles_without_maintenance(env, delta, expected):
    study = env.study()
    job = env.job(study)
    raw = env.finish(job)
    finished = rows(env, "SELECT finished_at FROM wb_research_reports")[0]["finished_at"]
    env.clock[0] = finished + ONLINE_REPORT_SECONDS + delta
    assert (
        rows(env, "SELECT archive_state FROM wb_research_reports")[0]["archive_state"] == "online"
    )
    make, _ = website(env)
    for fmt in raw:
        member = f"/api/research/studies/{study['id']}/jobs/{job['id']}/report.{fmt}"
        admin = f"/api/admin/research/reports/{job['id']}/report.{fmt}"
        for method in ("get", "head"):
            for token, url, status in (
                ("a1", member, expected),
                ("b", member, 404),
                ("m", member, 404),
                ("none", member, 401),
                ("m", admin, 200),
                ("a1", admin, 403),
                ("none", admin, 401),
            ):
                with make(token) as http:
                    response = getattr(http, method)(url)
                    assert response.status_code == status, (
                        delta,
                        token,
                        method,
                        url,
                        response.text,
                    )
                    assert response.headers["cache-control"] == "no-store"
                    if method == "get" and status == 200:
                        assert response.content == raw[fmt]
                    if method == "head":
                        assert response.content == b""
    # Reading and admin access never shift the cutoff or run archive maintenance.
    assert (
        rows(env, "SELECT user_readable_until FROM wb_research_reports")[0]["user_readable_until"]
        == finished + ONLINE_REPORT_SECONDS
    )


def test_natural_parent_cleanup_keeps_forever_archive_and_independent_owner_delete(env):
    study = env.study()
    job = env.job(study)
    raw = env.finish(job)
    env.clock[0] += 500 * 86400
    env.store.prune()
    assert env.store.list_studies("A")["total"] == 0
    assert rows(env, "SELECT id FROM wb_research_jobs") == []
    entry = env.store.list_archives("A")["reports"][0]
    assert set(entry) == {
        "reportId",
        "studyId",
        "studyName",
        "number",
        "finishedAt",
        "userReadableUntil",
        "archivedAt",
        "deleteState",
    }
    assert "PRIVATE_QUESTION" not in str(entry) or "studyName" in entry
    assert env.store.admin_reports("M", archive="archived")["reports"][0]["query"]
    for fmt in raw:
        stream, _ = env.store.open_artifact("M", job["id"], fmt, admin=True)
        with stream:
            assert stream.read() == raw[fmt]
    error("not_found", lambda: env.store.delete_archive("B", job["id"]))
    deleted = env.store.delete_archive("A", job["id"])
    assert deleted["deleteState"] == "pending"
    assert env.store.delete_archive("A", job["id"])["operationId"] == deleted["operationId"]
    for fmt in raw:
        error("not_found", lambda: env.store.open_artifact("M", job["id"], fmt, admin=True))
    assert env.store.process_artifact_operations()["completed"] == 1
    assert env.store.delete_archive("A", job["id"])["deleteState"] == "complete"
    assert env.store.list_archives("A")["reports"] == []
    assert not (env.store.files.root / "objects" / job["id"]).exists()
    assert not (env.store.files.root / "staging" / job["id"]).exists()
    assert not rows(env, "SELECT * FROM wb_research_reports")
    assert not rows(env, "SELECT * FROM wb_research_artifacts")
    assert rows(env, "SELECT charged FROM wb_research_usage")[0]["charged"] == 1


def test_disabled_target_still_readable_by_active_admin_without_owner_write_bypass(env):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    env.member("A", status="disabled")
    error("member_inactive", lambda: env.store.list_archives("A"))
    assert env.store.admin_report("M", job["id"])["userId"] == "A"
    assert env.store.admin_record("M", job["id"])["query"]
    stream, _ = env.store.open_artifact("M", job["id"], "json", admin=True)
    stream.close()
    error("not_found", lambda: env.store.delete_archive("M", job["id"]))
    error("not_found", lambda: env.store.delete_job("M", study["id"], job["id"]))
    make, _ = website(env)
    with make("m") as http:
        for method in ("post", "put", "patch", "delete"):
            assert (
                getattr(http, method)(f"/api/admin/research/reports/{job['id']}").status_code == 405
            )
    audit = rows(
        env,
        "SELECT actor_user_id,target_user_id,actor_kind,artifact_format FROM wb_research_audit WHERE action='report.admin_read' ORDER BY sequence",
    )
    assert audit[-1] == dict(
        actor_user_id="M", target_user_id="A", actor_kind="member", artifact_format="json"
    )
    env.member("M", status="disabled")
    error("member_inactive", lambda: env.store.admin_report("M", job["id"]))


def test_all_retained_generation_states_include_disabled_failed_question_and_bound_cursor(env):
    study = env.study()
    complete = env.job(study, query="controlled success")
    env.finish(complete)
    failed = env.job(study, query="controlled failure")
    env.accept(failed)
    env.engine.fail(failed["id"], started=False)
    for _ in range(3):
        env.tick()
    running = env.job(study, query="controlled running")
    env.accept(running)
    env.engine.running(running["id"])
    env.tick()
    env.job(study, query="controlled queued")
    env.member("A", status="disabled")
    result = env.store.admin_records("M")
    assert {j["status"] for j in result["jobs"]} == {"complete", "failed", "running", "queued"}
    f = next(j for j in result["jobs"] if j["id"] == failed["id"])
    assert f["query"] == "controlled failure" and f["reportId"] is None
    assert not {"answer", "html", "report_json"} & set(f)
    seen = []
    cursor = None
    while True:
        page = env.store.admin_records("M", user_id="A", limit=1, cursor=cursor)
        seen.extend(j["id"] for j in page["jobs"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 4 and len(set(seen)) == 4
    page = env.store.admin_records("M", user_id="A", limit=1)
    error(
        "invalid_input",
        lambda: env.store.admin_records("M", user_id="B", limit=1, cursor=page["next_cursor"]),
    )
    for kwargs in (
        {"from_": "notutc"},
        {"from_": "2026-12-01T00:00:00Z", "until": "2026-11-01T00:00:00Z"},
        {"status": "invented"},
        {"cursor": "!!!"},
    ):
        error("invalid_input", lambda: env.store.admin_records("M", **kwargs))
    assert env.store.admin_records("M", status="failed")["jobs"][0]["id"] == failed["id"]
    # Explicitly deleting a failed record also removes its only private question.
    env.member("A", status="active")
    env.store.delete_job("A", study["id"], failed["id"])
    env.store.process_artifact_operations()
    error("not_found", lambda: env.store.admin_record("M", failed["id"]))
    assert (
        rows(env, "SELECT refunded FROM wb_research_usage WHERE job_id=?", (failed["id"],))[0][
            "refunded"
        ]
        == 1
    )


def test_study_delete_covers_online_and_cold_reports_and_keeps_unique_ledger(env):
    study = env.study()
    first = env.job(study)
    env.finish(first)
    env.clock[0] += 31 * 86400
    second = env.job(study, query="second controlled report")
    env.finish(second)
    assert len(env.store.admin_reports("M")["reports"]) == 2
    env.store.delete_study("A", study["id"])
    assert env.store.admin_reports("M")["reports"] == []
    assert env.store.process_artifact_operations()["completed"] == 2
    for identity in (first["id"], second["id"]):
        assert not (env.store.files.root / "objects" / identity).exists()
    assert len(rows(env, "SELECT job_id,charged FROM wb_research_usage")) == 2
    env.store = reopened(env)
    assert env.store.admin_reports("M")["reports"] == []
    assert env.store.process_artifact_operations()["completed"] == 0


def test_partial_files_and_restart_resume_original_execution_without_ack_or_double_charge(
    env, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    env.engine.complete(job["id"])
    original = env.client.artifact_chunks

    def broken(snapshot, fmt):
        if fmt == "json":
            yield b"{"
            raise EngineError("engine_unavailable")
        yield from original(snapshot, fmt)

    monkeypatch.setattr(env.client, "artifact_chunks", broken)
    env.tick()
    assert env.engine.row(job["id"])["state"] == "complete"
    assert rows(env, "SELECT report_id FROM wb_research_reports") == []
    operation = rows(env, "SELECT operation_id FROM wb_artifact_operations WHERE kind='publish'")[
        0
    ]["operation_id"]
    monkeypatch.setattr(env.client, "artifact_chunks", original)
    env.store = reopened(env)
    env.dispatcher.store = env.store
    for _ in range(3):
        env.tick()
    assert env.store.get_job("A", study["id"], job["id"])["status"] == "complete"
    assert env.engine.count() == 1 and env.engine.row(job["id"])["state"] == "cleared"
    assert (
        rows(env, "SELECT operation_id FROM wb_artifact_operations WHERE kind='publish'")[0][
            "operation_id"
        ]
        == operation
    )
    assert env.store.usage("A")["charged"] == 1


def test_durable_files_survive_catalog_transaction_failure_then_reconcile_without_refetch(
    env, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    raw = env.engine.complete(job["id"])
    with env.store._connection(write=True) as c:
        c.execute(
            "CREATE TRIGGER controlled_catalog_fault BEFORE INSERT ON wb_research_reports BEGIN SELECT RAISE(ABORT,'controlled'); END"
        )
    env.tick()
    assert rows(env, "SELECT report_id FROM wb_research_reports") == []
    assert len(list((env.store.files.root / "objects" / job["id"]).rglob("report.*"))) == 3
    assert env.engine.row(job["id"])["state"] == "complete"
    with env.store._connection(write=True) as c:
        c.execute("DROP TRIGGER controlled_catalog_fault")

    def unavailable(snapshot, fmt):
        raise AssertionError("durable complete files should be verified locally")
        yield b""

    monkeypatch.setattr(env.client, "artifact_chunks", unavailable)
    env.store = reopened(env)
    env.dispatcher.store = env.store
    for _ in range(3):
        env.tick()
    assert env.engine.row(job["id"])["state"] == "cleared"
    assert env.store.artifacts("A", study["id"], job["id"])[1].encode() == raw["html"]
    assert env.engine.count() == 1 and env.store.usage("A")["charged"] == 1


def test_delete_fact_during_publish_wins_and_clears_staging_and_snapshots(env, monkeypatch):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    env.engine.complete(job["id"])
    original = env.store.files.publish

    def race(*args, **kwargs):
        verified = kwargs["verified"]

        def revoke(version):
            verified(version)
            with env.store._connection(write=True) as c:
                # Authoritative deletion from a newer terminal snapshot overtakes this restored receive.
                accounting = dict(
                    c.execute(
                        "SELECT * FROM wb_research_usage WHERE job_id=?", (job["id"],)
                    ).fetchone()
                )
                accounting["outcome"] = "complete"
                fact = dict(
                    kind="job",
                    objectId=job["id"],
                    ownerUserId="A",
                    studyId=study["id"],
                    at=env.clock[0],
                    reason="deleted",
                    accounting=accounting,
                )
                with env.store.journal.open("a") as stream:
                    stream.write(json.dumps(fact) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                env.store._apply_fact(c, fact)

        kwargs["verified"] = revoke
        return original(*args, **kwargs)

    monkeypatch.setattr(env.store.files, "publish", race)
    env.tick()
    assert rows(env, "SELECT report_id FROM wb_research_reports") == []
    error("not_found", lambda: env.store.get_job("A", study["id"], job["id"]))
    env.store.process_artifact_operations()
    assert not (env.store.files.root / "staging" / job["id"]).exists()
    assert not (env.store.files.root / "objects" / job["id"]).exists()
    assert not any(
        "PRIVATE_QUESTION" in str(r) for r in rows(env, "SELECT * FROM wb_artifact_operations")
    )
    for _ in range(3):
        env.tick()
    assert env.engine.count() == 1 and env.store.admin_reports("M")["reports"] == []


def test_member_disable_during_receive_preserves_failed_question_for_admin(env, monkeypatch):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    env.engine.complete(job["id"])
    original = env.client.artifact_chunks

    def disabling(snapshot, fmt):
        if fmt == "json":
            env.member("A", status="disabled")
        yield from original(snapshot, fmt)

    monkeypatch.setattr(env.client, "artifact_chunks", disabling)
    env.tick()
    env.store.process_artifact_operations()
    record = env.store.admin_record("M", job["id"])
    assert record["status"] == "failed" and record["reportId"] is None and record["query"]
    assert record["errorCode"] == "member_inactive"
    assert rows(env, "SELECT * FROM wb_research_reports") == []
    assert not (env.store.files.root / "staging" / job["id"]).exists()
    assert rows(env, "SELECT charged,refunded FROM wb_research_usage")[0] == dict(
        charged=1, refunded=0
    )


def test_purge_interruption_is_denied_immediately_and_resumed_same_operation_after_restart(
    env, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    deleted = env.store.delete_archive("A", job["id"])
    original = env.store.files._remove
    once = [True]

    def interrupted(directory, name):
        original(directory, name)
        if name.endswith(".html") and once[0]:
            once[0] = False
            raise OSError("controlled")

    monkeypatch.setattr(env.store.files, "_remove", interrupted)
    assert env.store.process_artifact_operations()["failed"] == 1
    error("not_found", lambda: env.store.open_artifact("M", job["id"], "pdf", admin=True))
    env.store = reopened(env)
    env.clock[0] += 3
    assert env.store.process_artifact_operations()["completed"] == 1
    assert env.store.delete_archive("A", job["id"])["operationId"] == deleted["operationId"]
    assert env.store.delete_archive("A", job["id"])["deleteState"] == "complete"
    assert not (env.store.files.root / "objects" / job["id"]).exists()


def test_backup_file_lock_does_not_delay_authorization_denial(env):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    entered = Event()

    def purge():
        entered.set()
        return env.store.process_artifact_operations()

    with ThreadPoolExecutor(1) as pool:
        with artifact_operation_lock(env.store.files.root):
            deleted = env.store.delete_archive("A", job["id"])
            assert deleted["deleteState"] == "pending"
            future = pool.submit(purge)
            assert entered.wait(2)
            error("not_found", lambda: env.store.open_artifact("M", job["id"], "html", admin=True))
            assert (env.store.files.root / "objects" / job["id"]).exists()
        assert future.result(timeout=5)["completed"] == 1


def test_high_frequency_lists_status_counts_and_scan_never_select_legacy_blobs_or_open_files(
    env, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    original = env.store._connection
    from contextlib import contextmanager

    @contextmanager
    def checked(*args, **kwargs):
        with original(*args, **kwargs) as c:

            def authorizer(action, table, column, *rest):
                if (
                    action == sqlite3.SQLITE_READ
                    and table == "wb_research_jobs"
                    and column in {"report_json", "html", "pdf"}
                ):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            c.set_authorizer(authorizer)
            yield c

    monkeypatch.setattr(env.store, "_connection", checked)

    def no_file(*args, **kwargs):
        raise AssertionError("metadata API must not open a report")

    monkeypatch.setattr(env.store.files, "open", no_file)
    env.store.list_studies("A")
    env.store.get_study("A", study["id"])
    env.store.list_jobs("A", study["id"])
    env.store.get_job("A", study["id"], job["id"])
    env.store.list_archives("A")
    env.store.admin_records("M")
    env.store.admin_reports("M")
    env.store.admin_queue("M")
    env.store.admin_usage("M")
    env.store.prune()


def test_symlink_hardlink_and_arbitrary_keys_cannot_escape_private_root(env, tmp_path):
    study = env.study()
    job = env.job(study)
    raw = env.finish(job)
    item = rows(env, "SELECT * FROM wb_research_artifacts WHERE format='html'")[0]
    outside = tmp_path / "outside-secret"
    outside.write_bytes(b"do not alter")
    outside.chmod(0o600)
    path = env.store.files.root / item["storage_key"]
    path.unlink()
    path.symlink_to(outside)
    for key in (item["storage_key"], str(outside), "https://internal/private", "../outside-secret"):
        with pytest.raises((ArtifactFileError, OSError)):
            env.store.files.open(
                key,
                dict(bytes=len(raw["html"]), sha256=item["sha256"]),
                report_id=job["id"],
                fmt="html",
            )
    path.unlink()
    os.link(outside, path)
    with pytest.raises(ArtifactFileError):
        env.store.files.open(
            item["storage_key"],
            dict(bytes=12, sha256=item["sha256"]),
            report_id=job["id"],
            fmt="html",
        )
    # A staging hardlink is unlinked before a fresh exclusive file is written, never truncated.
    with (
        env.store.files._root() as root,
        env.store.files._walk(root, ("staging", job["id"]), create=True) as directory,
    ):
        os.link(outside, env.store.files.root / "staging" / job["id"] / "report.html")
        descriptor = env.store.files._regular(directory, "report.html", write=True)
        os.write(descriptor, b"controlled new file")
        os.close(descriptor)
    assert outside.read_bytes() == b"do not alter"
    env.store.delete_archive("A", job["id"])
    env.store.process_artifact_operations()
    assert outside.read_bytes() == b"do not alter"


def test_quality_reasons_are_bounded_without_loading_full_report_for_job_metadata(env):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    env.engine.complete(job["id"])
    raw = json.loads(env.engine.row(job["id"])["structured"])
    raw["review"]["issues"] = ["原因" * 600 for _ in range(20)]
    with env.engine.conn() as c:
        c.execute(
            "UPDATE executions SET structured=? WHERE id=?",
            (json.dumps(raw, ensure_ascii=False).encode(), job["id"]),
        )
    env.tick()
    quality = env.store.get_job("A", study["id"], job["id"])["quality"]
    assert (
        len(quality["issues"]) == 8
        and max(map(len, quality["issues"])) == 512
        and quality["issuesTruncated"]
    )
    assert len(json.dumps(quality, ensure_ascii=False).encode()) <= 16384
    assert (
        env.store.artifacts("A", study["id"], job["id"])[0]["review"]["issues"]
        == raw["review"]["issues"]
    )


def test_late_delivery_keeps_engine_finished_cutoff_and_becomes_admin_only_archive(env):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    raw = env.engine.complete(job["id"])
    finished = env.clock[0]
    env.clock[0] += 35 * 86400
    env.tick()
    report = env.store.admin_report("M", job["id"])
    assert report["reportArchived"]
    directory = rows(
        env, "SELECT finished_at,user_readable_until,archive_state FROM wb_research_reports"
    )[0]
    assert directory == dict(
        finished_at=finished,
        user_readable_until=finished + ONLINE_REPORT_SECONDS,
        archive_state="archived",
    )
    error(
        "report_archived",
        lambda: env.store.open_artifact("A", job["id"], "html", study_id=study["id"]),
    )
    stream, _ = env.store.open_artifact("M", job["id"], "html", admin=True)
    with stream:
        assert stream.read() == raw["html"]
    assert env.engine.count() == 1 and env.engine.row(job["id"])["state"] == "cleared"


def test_archive_delete_http_confirmed_pending_repeat_complete_and_csrf(env):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    make, _ = website(env)
    url = f"/api/research/archives/{job['id']}"
    with make("a1") as http:
        http.headers["x-csrf-token"] = "wrong"
        assert http.delete(url).status_code == 403
    for token, status in (("b", 404), ("m", 404), ("none", 401)):
        with make(token) as http:
            assert http.delete(url).status_code == status
    with make("a1") as http:
        metadata = http.get("/api/research/archives").json()["reports"][0]
        assert not {"query", "quality", "formats", "report", "storage_key"} & set(metadata)
        first = http.delete(url)
        assert first.status_code == 202 and first.json()["deleteState"] == "pending"
        assert http.delete(url).json() == first.json()
    with make("m") as http:
        assert http.get(f"/api/admin/research/reports/{job['id']}/report.json").status_code == 404
    env.store.process_artifact_operations()
    with make("a1") as http:
        last = http.delete(url)
        assert last.status_code == 200 and last.json()["deleteState"] == "complete"
        assert last.json()["operationId"] == first.json()["operationId"]


def test_archive_mark_and_owner_delete_race_never_revives_catalog(env):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    env.clock[0] += 31 * 86400
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(env.store.prune)
        b = pool.submit(env.store.delete_archive, "A", job["id"])
        a.result(timeout=5)
        b.result(timeout=5)
    assert env.store.admin_reports("M")["reports"] == []
    env.store.process_artifact_operations()
    env.store.prune()
    assert not rows(env, "SELECT * FROM wb_research_reports")
    assert not (env.store.files.root / "objects" / job["id"]).exists()


def test_old_archive_backup_replay_revokes_before_purge_and_preserves_accounting(env, tmp_path):
    import shutil
    from dataclasses import replace

    study = env.study()
    job = env.job(study)
    raw = env.finish(job)
    backup = tmp_path / "isolated-backup"
    backup.mkdir(mode=0o700)
    database = backup / "website.sqlite3"
    with sqlite3.connect(env.store.path) as source, sqlite3.connect(database) as target:
        source.backup(target)
    database.chmod(0o600)
    root = backup / "report-artifacts"
    shutil.copytree(env.store.files.root, root)
    env.store.delete_archive("A", job["id"])
    env.store.process_artifact_operations()
    restored = ResearchStore(
        database,
        member_resolver=env.store.member_resolver,
        config=replace(env.store.config, artifact_root=root, deletion_journal=env.store.journal),
        clock=lambda: env.clock[0],
    )
    error("not_found", lambda: restored.admin_report("M", job["id"]))
    for fmt in raw:
        error("not_found", lambda: restored.open_artifact("M", job["id"], fmt, admin=True))
    assert (
        root / "objects" / job["id"]
    ).exists()  # still unreadable while physical cleanup is pending
    assert restored.process_artifact_operations()["completed"] == 1
    assert not (root / "objects" / job["id"]).exists()
    assert restored.usage("A")["charged"] == 1 and restored.usage("A")["accepted"] == 1


def test_missing_selected_format_is_real_unavailable_error_and_head_never_reads_payload(
    env, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.finish(job)
    original = env.store.files.open
    flags = []

    def checked(*args, **kwargs):
        flags.append(kwargs.get("verify"))
        return original(*args, **kwargs)

    monkeypatch.setattr(env.store.files, "open", checked)
    stream, _ = env.store.open_artifact("A", job["id"], "html", study_id=study["id"], head=True)
    stream.close()
    assert flags == [False]
    item = rows(env, "SELECT storage_key FROM wb_research_artifacts WHERE format='pdf'")[0]
    (env.store.files.root / item["storage_key"]).unlink()
    error(
        "artifact_unavailable", lambda: env.store.open_artifact("M", job["id"], "pdf", admin=True)
    )
    assert rows(env, "SELECT content_state FROM wb_research_reports")[0]["content_state"] == "ready"


def test_report_snapshot_uses_submission_name_and_final_structured_issues(env):
    study = env.study()
    job = env.job(study)
    env.store.update_study("A", study["id"], name="renamed later")
    env.accept(job)
    env.engine.complete(job["id"])
    raw = json.loads(env.engine.row(job["id"])["structured"])
    raw["review"]["issues"] = [
        "actual plain reason",
        {"reason": "actual structured reason"},
        {"claim": "no reason"},
    ]
    raw["review"]["checks"] = [{"issues": ["resolved earlier reason"]}]
    with env.engine.conn() as c:
        c.execute(
            "UPDATE executions SET structured=? WHERE id=?", (json.dumps(raw).encode(), job["id"])
        )
    env.tick()
    metadata = env.store.admin_report("M", job["id"])
    assert metadata["studyName"] == study["name"]
    assert metadata["quality"]["issues"] == ["actual plain reason", "actual structured reason"]


@pytest.mark.parametrize(
    "original,expected",
    [
        (
            {"startDate": "2020-01-02", "endDate": "2020-02-01"},
            {"startDate": "2020-01-02", "endDate": "2020-02-01"},
        ),
        (
            {"startDate": "2020-02-30", "endDate": "2020-03-01"},
            {"startDate": None, "endDate": "2020-03-01"},
        ),
        ({}, {"startDate": None, "endDate": None}),
        (
            {"startDate": "2020-04-01", "endDate": "2020-03-01"},
            {"startDate": None, "endDate": None},
        ),
    ],
)
def test_small_coverage_projection_preserves_original_valid_dates_without_body_fetch(
    env, original, expected, monkeypatch
):
    study = env.study()
    job = env.job(study)
    env.accept(job)
    env.engine.complete(job["id"])
    raw = json.loads(env.engine.row(job["id"])["structured"])
    raw["coverage"] = original
    with env.engine.conn() as c:
        c.execute(
            "UPDATE executions SET structured=? WHERE id=?", (json.dumps(raw).encode(), job["id"])
        )
    env.tick()

    def forbidden(*args, **kwargs):
        raise AssertionError("range metadata cannot fetch report bytes")

    monkeypatch.setattr(env.store.files, "open", forbidden)
    assert env.store.get_job("A", study["id"], job["id"])["coverage"] == expected
    assert env.store.admin_report("M", job["id"])["coverage"] == expected
    assert "coverage" not in env.store.list_archives("A")["reports"][0]
    assert (
        len(rows(env, "SELECT coverage_json FROM wb_research_reports")[0]["coverage_json"].encode())
        <= 512
    )


def test_invalid_unicode_metadata_is_rejected_without_publishing_private_paths():
    import io

    from research_workbench.research.files import content_metadata

    for value in ({"version": chr(0xD800)}, {"version": "ok", "review": {"issues": [chr(0xD800)]}}):
        raw = json.dumps(value).encode()
        with pytest.raises(ArtifactFileError):
            content_metadata(io.BytesIO(raw))
