"""Scoped PDF recovery, immutable provenance, and unchanged authorization gates."""

import copy
import json
import sqlite3

import pytest
import test_local_files as harness

from research_workbench.local_files import parsing
from research_workbench.local_files.errors import issue
from research_workbench.local_files.retry import merge_result, retry_plan

OWNER = harness.OWNER
env, files, no_network, pdf_samples = (
    harness.env,
    harness.files,
    harness.no_network,
    harness.pdf_samples,
)


def loc(page=2, bbox=None):
    return dict(
        kind="pdf",
        page=page,
        bbox=bbox or [40, 100, 500, 300],
        pageWidth=595,
        pageHeight=842,
        rotation=0,
    )


def segment(text, page=2, bbox=None, representation="ocr", reviewed=True):
    return dict(
        text=text,
        title=f"第 {page} 页",
        representation=representation,
        aiReviewed=reviewed,
        location=loc(page, bbox),
    )


def coverage(missing, issues=None):
    return dict(totalPages=10, usablePages=[1, 2], missing=missing, issues=issues or [])


def test_scope_expands_cell_to_table_and_deduplicates_diagnostics():
    table = segment("Already usable cells")
    problem = {**issue("unrecognized_region", "unrecognized"), **loc(bbox=[50, 150, 70, 170])}
    old = coverage([problem, copy.deepcopy(problem)])
    plan = retry_plan("pdf", "v1", old, [table])
    assert plan["targets"] == [dict(page=2, regions=[[40, 100, 500, 300]])]
    assert old["missing"][0]["bbox"] == [50, 150, 70, 170]


@pytest.mark.parametrize(
    "problem,mode,reason",
    [
        ({"page": 7}, "partial", "located_diagnostics"),
        ({"page": 7, "bbox": [float("nan"), 0, 1, 1]}, "partial", "located_diagnostics"),
        ({"bbox": [0, 0, 10, 10]}, "full", "diagnostic_page_unavailable"),
        ({"page": 11}, "full", "diagnostic_page_unavailable"),
    ],
)
def test_scope_fallbacks_are_explicit(problem, mode, reason):
    plan = retry_plan("pdf", "v1", coverage([problem]), [segment("Published")])
    assert (plan["mode"], plan["reason"]) == (mode, reason)
    if mode == "partial":
        assert plan["targets"] == [dict(page=7, regions=None)]
    assert retry_plan("pdf", None, coverage([problem]), [])["mode"] == "full"


def test_empty_delta_retains_usable_text_and_failed_coverage():
    base = [
        segment("Stable native", page=1, representation="native"),
        segment("Safe cells [待复核]"),
    ]
    gap = {**issue("vision_unconfigured", "configuration", retryable=True), **loc()}
    old = coverage([gap])
    plan = retry_plan("pdf", "v1", old, base)
    snapshot = copy.deepcopy((base, old))
    delta = dict(segments=[], coverage=coverage([gap]), metrics=dict(ocrCalls=1, visionCalls=0))
    merged = merge_result(base, old, delta, plan)
    assert (base, old) == snapshot
    assert len(merged["segments"]) == 2
    assert merged["coverage"]["missing"] == [gap]
    assert merged["metrics"]["reusedSegments"] == 2


def test_verified_replacement_reuses_native_and_neighboring_figure():
    base = [
        segment("native", representation="native"),
        segment("safe figure", bbox=[40, 400, 500, 600]),
        segment("Safe cells [待复核]"),
    ]
    gap = {**issue("unrecognized_region", "unrecognized"), **loc()}
    old = coverage([gap])
    plan = retry_plan("pdf", "v1", old, base)
    delta = dict(
        segments=[segment("Safe cells and recovered number 9")], coverage=coverage([]), metrics={}
    )
    merged = merge_result(base, old, delta, plan)
    assert {s["text"] for s in merged["segments"]} == {
        "native",
        "safe figure",
        "Safe cells and recovered number 9",
    }
    assert merged["coverage"]["missing"] == []
    assert merged["metrics"]["reusedSegments"] == 2


def test_legacy_schema_installs_scope_without_changing_jobs():
    from research_workbench.local_files.schema import DDL, install_schema

    with sqlite3.connect(":memory:") as db:
        for statement in DDL:
            db.execute(statement)
        db.execute(
            "INSERT INTO local_files(file_id,filename,format,byte_length,sha256,state,phase,created_at,updated_at) VALUES('f','f.pdf','pdf',1,'h','processing','queued',0,0)"
        )
        db.execute(
            "INSERT INTO local_file_jobs(job_id,file_id,parse_version,state,created_at,updated_at) VALUES('j','f','v1','queued',0,0)"
        )
        install_schema(db)
        install_schema(db)
        assert db.execute(
            "SELECT job_id,parse_version,state,retry_plan_json FROM local_file_jobs"
        ).fetchone() == ("j", "v1", "queued", "{}")


def set_parser(files, pdf, monkeypatch):
    """Real PDF/native geometry; repeatable OCR and vision protocol substitutes."""
    client, service, worker, runtime, session = files
    calls = []
    stage = {"phase": 1}

    def ocr(image, options):
        return "", [], None

    def vision(image, ocr_text, uncertain, context, options):
        calls.append((stage["phase"], image.size))
        # p7 stays unreadable; p8 recovers after the initial publication.
        index = len(calls) - 1
        page = [7, 8, 9][index % 3] if stage["phase"] == 1 else None
        if stage["phase"] == 1 and page in (7, 8):
            return dict(type="transcription", text="", verified=False, missing=[]), None
        if stage["phase"] == 2:
            # The scoped parser emits p7 then p8, both retain exact image frames.
            if sum(c[0] == 2 for c in calls) == 1:
                return dict(type="transcription", text="", verified=False, missing=[]), None
        return dict(
            type="transcription",
            text="Recovered table Alpha 12 ms Beta 9 ms",
            verified=True,
            missing=[],
        ), None

    monkeypatch.setattr(parsing, "ocr_image", ocr)
    monkeypatch.setattr(parsing, "vision_image", vision)

    def parse(owner, job):
        plan = json.loads(job["retry_plan_json"])
        result = parsing.parse_document(
            str(pdf), "pdf", {"retryPlan": plan} if plan.get("mode") == "partial" else {}
        )
        return dict(ok=True, result=result)

    worker.parser = parse
    file = harness.ready(files, text=pdf.read_bytes(), filename="partial.pdf")
    return file, stage, calls


def test_real_scope_claim_atomic_publish_two_old_versions_and_failed_retry(
    files, env, pdf_samples, monkeypatch
):
    file, stage, calls = set_parser(files, pdf_samples, monkeypatch)
    client, service, worker, runtime, session = files
    fid = file["fileId"]
    old1 = service.content(OWNER, fid, session_id=session)["segments"][0]
    old_coverage = service.content(OWNER, fid, session_id=session)["coverage"]
    # The only retained diagnostic for p7 deliberately has page-level precision.
    with service.kb.transaction(OWNER) as db:
        value = json.loads(
            db.execute(
                "SELECT coverage_json FROM local_files_read WHERE file_id=?", (fid,)
            ).fetchone()[0]
        )
        value["missing"] = [
            (
                {
                    k: v
                    for k, v in m.items()
                    if k
                    not in {"bbox", "regionBBox", "pageWidth", "pageHeight", "rotation", "kind"}
                }
                if m["page"] == 7
                else m
            )
            for m in value["missing"]
        ]
        db.execute(
            "UPDATE local_file_versions SET coverage_json=? WHERE file_id=? AND parse_version=(SELECT parse_version FROM local_files WHERE file_id=local_file_versions.file_id)",
            (json.dumps(value), fid),
        )
    old_coverage = value
    queued = service.retry(OWNER, fid, retry_missing=True)["file"]
    assert queued["parseVersion"] == "v1" and queued["phase"] == "queued"
    assert service.content(OWNER, fid, session_id=session)["segments"][0] == old1
    claimed_owner, job = worker.claim()
    plan = json.loads(job["retry_plan_json"])
    assert plan["targets"] == [
        dict(page=7, regions=None),
        dict(page=8, regions=[[40, 293, 555, 572]]),
    ]
    # Duplicate retry while running cannot enqueue a second job.
    service.retry(OWNER, fid, retry_missing=True)
    assert worker.claim() is None
    stage["phase"] = 2
    output = worker.parse(claimed_owner, job)
    assert output["result"]["metrics"]["processedPages"] == [7, 8]
    assert output["result"]["metrics"]["processedRegions"] == 2
    assert service.detail(OWNER, fid)["file"]["parseVersion"] == "v1"
    assert worker.publish(claimed_owner, job, output)
    assert not worker.publish(claimed_owner, job, output)
    v2 = service.detail(OWNER, fid)["file"]
    assert v2["parseVersion"] == "v2" and v2["state"] == "ready"
    assert {m["page"] for m in v2["coverage"]["missing"]} == {7}
    assert service.content(OWNER, fid, session_id=session, version="v1")["coverage"] == old_coverage
    old2 = service.content(OWNER, fid, session_id=session)["segments"][0]
    # A third version only retries the still-unreadable p7 frame.
    service.retry(OWNER, fid, retry_missing=True)
    owner, job3 = worker.claim()
    assert [t["page"] for t in json.loads(job3["retry_plan_json"])["targets"]] == [7]
    empty = dict(
        ok=True,
        result=dict(
            segments=[],
            coverage=coverage(
                [{**issue("unrecognized_region", "unrecognized"), **loc(7, [40, 293, 555, 572])}]
            ),
            metrics=dict(ocrCalls=1, visionCalls=1),
        ),
    )
    assert worker.publish(owner, job3, empty)
    assert service.detail(OWNER, fid)["file"]["parseVersion"] == "v3"
    for old in (old1, old2):
        assert service.location(OWNER, fid, old["locationId"], session_id=session)["segment"] == old
    # Current FTS reads include each successful unit once; historical versions
    # remain queryable only when explicitly selected.
    from test_local_files_joint_repair import ask

    turn, events, status = ask(files, service.detail(OWNER, fid)["file"], "Recovered")
    assert status["state"] == "completed", events.text
    hits = client.get(f"/api/agent/turns/{turn['turnId']}/sources").json()["hits"]
    assert all(h.get("parseVersion") == "v3" for h in hits if h.get("fileId"))
    # A failed child preserves the last publication and a retryable error.
    service.retry(OWNER, fid, retry_missing=True)
    owner, failed_job = worker.claim()
    assert worker.publish(
        owner, failed_job, dict(ok=False, error=issue("parse_timeout", "service", retryable=True))
    )
    failed = service.detail(OWNER, fid)["file"]
    assert (failed["state"], failed["phase"], failed["parseVersion"]) == ("ready", "failed", "v3")
    service.retry(OWNER, fid, retry_missing=True)
    owner, late = worker.claim()
    service.unbind(OWNER, fid, file["bindings"][0]["bindingId"])
    with pytest.raises(Exception) as denied:
        service.location(OWNER, fid, old1["locationId"], session_id=session)
    assert denied.value.status_code == 403
    service.delete(OWNER, fid)
    assert not worker.publish(owner, late, empty)


def test_pool_upgrades_existing_scope_less_database_on_reopen(files, env):
    from research_workbench.agent_storage.user_kb_store import UserKBStore

    file = harness.ready(files)
    fid = file["fileId"]
    env.kb.pool.close_all()
    path = env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE local_file_jobs DROP COLUMN retry_plan_json")
    reopened = UserKBStore(env.kb.data_dir, clock=env.clock)
    try:
        with reopened.connection(OWNER) as db:
            assert "retry_plan_json" in {
                r[1] for r in db.execute("PRAGMA table_info(local_file_jobs)")
            }
            assert (
                db.execute(
                    "SELECT parse_version FROM local_files WHERE file_id=?", (fid,)
                ).fetchone()[0]
                == "v1"
            )
            assert (
                db.execute(
                    "SELECT retry_plan_json FROM local_file_jobs WHERE file_id=?", (fid,)
                ).fetchone()[0]
                == "{}"
            )
    finally:
        reopened.pool.close_all()


def test_readonly_recovery_accepts_complete_schema_before_and_after_scope(files, env):
    from research_workbench.agent_storage.recovery import _verify_private

    harness.ready(files)
    env.kb.pool.close_all()
    path = env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
    # Recovery verifies a backup image without migrating that image.
    with sqlite3.connect(path) as db:
        _verify_private(db, OWNER)
        db.execute("ALTER TABLE local_file_jobs DROP COLUMN retry_plan_json")
        _verify_private(db, OWNER)
        assert "retry_plan_json" not in {
            r[1] for r in db.execute("PRAGMA table_info(local_file_jobs)")
        }


def test_failed_index_transaction_leaves_no_partial_version(files, pdf_samples, monkeypatch):
    file, stage, calls = set_parser(files, pdf_samples, monkeypatch)
    service, worker, session = files[1], files[2], files[-1]
    fid = file["fileId"]
    old = service.content(OWNER, fid, session_id=session)
    service.retry(OWNER, fid, retry_missing=True)
    owner, job = worker.claim()
    stage["phase"] = 2
    output = worker.parse(owner, job)
    with service.kb.transaction(OWNER) as db:
        # Fail after nodes and positions start writing, before version publication.
        db.execute(
            "CREATE TRIGGER fail_partial_publication BEFORE INSERT ON local_file_versions WHEN NEW.parse_version='v2' BEGIN SELECT RAISE(ABORT,'injected publication failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        worker.publish(owner, job, output)
    assert service.detail(OWNER, fid)["file"]["parseVersion"] == "v1"
    with service.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM local_file_locations WHERE file_id=? AND parse_version='v2'", (fid,)
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM local_file_pages WHERE file_id=? AND parse_version='v2'", (fid,)
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE node_id LIKE ?", (f"local:{fid}:v2:%",)
        ).fetchone()
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
    assert service.content(OWNER, fid, session_id=session)["segments"] == old["segments"]
    assert worker.publish(
        owner, job, dict(ok=False, error=issue("index_failed", "storage", retryable=True))
    )
    failed = service.detail(OWNER, fid)["file"]
    assert (failed["state"], failed["phase"], failed["parseVersion"]) == ("ready", "failed", "v1")


def test_missing_published_geometry_requires_explained_full_retry():
    legacy = segment("Previously published")
    legacy["location"].pop("bbox")
    plan = retry_plan("pdf", "v1", coverage([dict(page=7)]), [legacy])
    assert plan == dict(mode="full", reason="published_geometry_unavailable", baseVersion="v1")


def test_retry_clears_diagnostic_using_frame_when_pixel_rounding_exceeds_crop():
    base = [
        segment("Stable native", page=1, representation="native"),
        segment("Safe cells [待复核]"),
    ]
    gap = {
        **issue("vision_unconfigured", "configuration", retryable=True),
        **loc(bbox=[499, 299, 500.5, 300.5]),
        "regionBBox": [40, 100, 500, 300],
    }
    old = coverage([gap])
    plan = retry_plan("pdf", "v1", old, base)
    delta = dict(segments=[segment("Recovered table")], coverage=coverage([]), metrics={})
    merged = merge_result(base, old, delta, plan)
    assert merged["coverage"]["missing"] == []
    assert {s["text"] for s in merged["segments"]} == {"Stable native", "Recovered table"}
