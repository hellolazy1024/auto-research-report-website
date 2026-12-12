"""#174 real HTTP contracts, private SQLite, child parser and owner/scope isolation."""

import asyncio
import hashlib
import json
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as harness

from research_workbench.auth.models import AuthConfig
from research_workbench.auth.store import AuthStore
from research_workbench.local_files.api import build_local_files_router
from research_workbench.local_files.parsing import parse_document
from research_workbench.local_files.service import DEFAULT_LIMITS
from research_workbench.local_files.worker import LocalFileWorker

OWNER, OTHER, ADMIN = harness.OWNER, harness.OTHER, harness.ADMIN
env = harness.env
no_network = harness.no_network
SAMPLE = (
    "研究动机：比较相同负载下的请求延迟。\n\n实验结果：32 个并发请求，方案甲 12 ms，方案乙 9 ms。"
)


@pytest.fixture
def files(env):
    app, runtime = harness.app_for(env)
    # Keep the actual runtime authentication closure rather than an upload bypass.
    from research_workbench.agent_runtime.api import build_agent_runtime_router

    runtime_router = build_agent_runtime_router(
        member_dependency=lambda: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        clock=env.clock,
        auth_config=AuthConfig(harness.ORIGIN),
    )
    router = build_local_files_router(
        runtime_router=runtime_router,
        member_dependency=lambda: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        clock=env.clock,
        tree_cache=runtime.tree_cache,
    )
    app.include_router(router)
    from fastapi.testclient import TestClient

    session = env.kb.create_session(OWNER)
    with TestClient(app, base_url=harness.ORIGIN, headers=harness.headers(env)) as client:
        yield client, router.service, LocalFileWorker(router.service), runtime, session
        client.portal.call(runtime.aclose)
        client.portal.call(runtime_router.service.aclose)


def upload(files, text=SAMPLE, filename="sample.txt", **options):
    client, service, worker, runtime, session = files
    raw = text.encode() if isinstance(text, str) else text
    target = options.pop("target", dict(sessionId=session))
    return client.post(
        "/api/agent/local-files",
        params=dict(filename=filename, **target),
        content=raw,
        headers={
            "Content-Type": options.pop("mime", "application/octet-stream"),
            "Idempotency-Key": options.pop("key", str(uuid4())),
        },
        **options,
    )


def ready(files, **options):
    response = upload(files, **options)
    assert response.status_code == 202, response.text
    file = response.json()["file"]
    assert files[2].run_once()
    file = files[1].detail(OWNER, file["fileId"])["file"]
    assert file["state"] == "ready", file
    return file


def controlled_file_answer(*, context, query, evidence):
    """Echo supplied test evidence; exercise provenance without claiming model quality."""
    segments = [
        segment for file in evidence.data.get("selectedFiles", []) for segment in file["segments"]
    ]
    segments.extend(evidence.data.get("hits", []))
    selected = segments
    import re

    page = re.search("第 ([0-9]+) 页", query)
    if page:
        selected = [s for s in segments if s.get("location", {}).get("page") == int(page[1])]
    text = chr(10).join(s["text"] for s in selected)
    if any(s.get("representation") == "ocr" and not s.get("aiReviewed") for s in selected):
        text = "该表读数待复核。" + text
    return dict(
        text=text or "No matching evidence.",
        citations=[dict(resourceId=s["resourceId"]) for s in selected],
    )


def test_upload_parse_locations_range_and_scope(files, env):
    client, service, worker, runtime, a = files
    file = ready(files)
    identity = file["fileId"]
    version = file["parseVersion"]
    assert file["bindings"] == [
        dict(bindingId=file["bindings"][0]["bindingId"], scope="session", sessionId=a)
    ]
    assert service.usage(OWNER)["usage"]["bytes"] == len(SAMPLE.encode())
    result = client.get(
        f"/api/agent/local-files/{identity}/content", params=dict(sessionId=a, parseVersion=version)
    )
    assert result.status_code == 200, result.text
    segment = result.json()["segments"][-1]
    assert segment["location"]["lineStart"] == 3
    assert "12 ms" in segment["text"] and segment["representation"] == "native"
    assert (
        client.get(
            f"/api/agent/local-files/{identity}/original",
            params=dict(sessionId=a),
            headers={"Range": "bytes=0-9"},
        ).content
        == SAMPLE.encode()[:10]
    )
    b = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    c = env.kb.create_session(OWNER)
    assert not service.list(OWNER, session_id=b)["files"]
    denied = client.get(
        f"/api/agent/local-files/{identity}/locations/{segment['locationId']}",
        params=dict(sessionId=c),
    )
    assert denied.status_code == 403
    service.bind(OWNER, identity, dict(scope="study", studyId=env.studies[OWNER]))
    assert service.list(OWNER, session_id=b)["files"][0]["parseVersion"] == version
    service.bind(OWNER, identity, dict(scope="global"))
    assert service.list(OWNER, session_id=c)["files"]
    global_binding = next(
        x for x in service.detail(OWNER, identity)["file"]["bindings"] if x["scope"] == "global"
    )
    service.unbind(OWNER, identity, global_binding["bindingId"])
    assert not service.list(OWNER, session_id=c)["files"]
    assert worker.counters["ocrCalls"] == 0 and worker.counters["visionCalls"] == 0
    with pytest.raises(Exception) as error:
        service.detail(OTHER, identity)
    assert error.value.status_code == 404


def test_duplicate_idempotency_and_zero_binding_quota(files):
    file = ready(files)
    identity = file["fileId"]
    duplicate = upload(files, filename="same-content.txt")
    assert duplicate.status_code == 202 and duplicate.json()["reused"]
    assert duplicate.json()["file"]["fileId"] == identity
    assert files[1].usage(OWNER)["usage"]["files"] == 1
    key = str(uuid4())
    one = upload(files, text="another distinct paragraph with verified text", key=key)
    repeat = upload(files, text="another distinct paragraph with verified text", key=key)
    assert one.status_code == repeat.status_code == 202
    assert one.json()["file"]["fileId"] == repeat.json()["file"]["fileId"]
    conflict = upload(files, text="different bytes", key=key)
    assert conflict.status_code == 409
    for binding in file["bindings"]:
        files[1].unbind(OWNER, identity, binding["bindingId"])
    assert files[1].detail(OWNER, identity)["file"]["bindings"] == []
    assert files[1].usage(OWNER)["usage"]["files"] == 2


@pytest.mark.parametrize(
    "filename,text,expected",
    [
        ("sample.md", "# Methods\n\nAlpha 12 ms beta 9 ms.", "Methods"),
        (
            "sample.html",
            "<html><body><h1>Methods</h1><p>Alpha 12 ms beta 9 ms.</p><script>PRIVATE_SCRIPT</script></body></html>",
            "Alpha",
        ),
        ("utf16.txt", "研究结果".encode("utf-16"), "研究结果"),
    ],
)
def test_text_formats_and_offline_html(files, filename, text, expected):
    file = ready(files, text=text, filename=filename)
    value = files[1].content(OWNER, file["fileId"], session_id=files[-1])
    rendered = json.dumps(value, ensure_ascii=False)
    assert expected in rendered and "PRIVATE_SCRIPT" not in rendered


def test_upload_validation_and_retry(files):
    assert upload(files, text=b"%PDF-bogus", filename="fake.txt").status_code == 400
    assert upload(files, filename="bad.exe").status_code == 400
    assert upload(files, mime="image/png").status_code == 400
    assert upload(files, text=b"no pdf", filename="fake.pdf").status_code == 400
    result = upload(files, text=b"\xffbad", filename="encoding.txt")
    assert result.status_code == 202
    assert files[2].run_once()
    identity = result.json()["file"]["fileId"]
    assert files[1].detail(OWNER, identity)["file"]["error"]["code"] == "encoding_unsupported"
    assert files[1].retry(OWNER, identity)["file"]["state"] == "processing"


def test_quota_snapshot_concurrency_and_capacity_dedup(files):
    service = files[1]
    a = files[-1]
    settings = json.loads(json.dumps(DEFAULT_LIMITS))
    settings["accountFiles"] = 1
    service.set_limits(settings)
    AuthStore(service.control.database_path).update_member(
        ADMIN, OWNER, {"local_file_count_limit": 1}
    )
    file = ready(files)
    assert upload(files).json()["file"]["fileId"] == file["fileId"]
    denied = upload(files, text="new content")
    assert denied.status_code == 413 and denied.json()["detail"]["code"] == "account_files_exceeded"
    settings["accountBytes"] = 1
    service.set_limits(settings)
    AuthStore(service.control.database_path).update_member(
        ADMIN, OWNER, {"local_file_bytes_limit": 1}
    )
    assert service.content(OWNER, file["fileId"], session_id=a)["segments"]
    service.bind(OWNER, file["fileId"], dict(scope="global"))
    assert upload(files, text="another file").status_code == 413


def test_source_delete_purges_and_blocks_late_publication(files):
    file = ready(files)
    identity = file["fileId"]
    service = files[1]
    location = service.content(OWNER, identity, session_id=files[-1])["segments"][0]
    result = service.delete(OWNER, identity)
    assert result == dict(fileId=identity, state="deleted")
    assert service.usage(OWNER)["usage"]["files"] == 0
    response = files[0].get(
        f"/api/agent/local-files/{identity}/locations/{location['locationId']}",
        params=dict(sessionId=files[-1]),
    )
    assert response.status_code == 410
    with service.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM local_file_locations WHERE file_id=?", (identity,)
            ).fetchone()[0]
            == 0
        )
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE source_id=?", ("local_file:" + identity,)
        ).fetchone()
    with service.directory(OWNER) as fd:
        import os

        assert identity + ".raw" not in os.listdir(fd)
    replacement = upload(files)
    assert replacement.status_code == 202 and replacement.json()["file"]["fileId"] != identity


def test_actual_qa_evidence_selection_exclusion_and_history(files, env):
    files[3].answer_generator = controlled_file_answer
    file = ready(files)
    client, service, worker, runtime, a = files
    chip = dict(
        id="file:" + file["fileId"],
        kind="local_file",
        label="untrusted client title",
        fileId=file["fileId"],
    )
    created = client.post(
        f"/api/agent/sessions/{a}/turns",
        json=dict(message="32 ms latency 实验结果", references=[chip]),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert created.status_code == 201, created.text
    events = client.get(created.json()["eventsUrl"])
    assert events.status_code == 200, events.text
    assert (
        "fileId" in events.text
        and "locationId" in events.text
        and "citation.attached" in events.text
    )
    assert "turn.completed" in events.text, events.text[-2000:]
    # A skipped file is excluded from native tree, disk FTS, derived history and recovery.
    skipped = client.post(
        f"/api/agent/sessions/{a}/turns",
        json=dict(message="12 ms", excludedFileIds=[file["fileId"]]),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert skipped.status_code == 201, skipped.text
    payload = client.get("/api/agent/turns/" + skipped.json()["turnId"]).json()
    assert payload["excludedFileIds"] == [file["fileId"]]
    events = client.get(skipped.json()["eventsUrl"])
    assert "turn.completed" in events.text, events.text[-2000:]
    assert "citation.attached" not in events.text
    conflict = client.post(
        f"/api/agent/sessions/{a}/turns",
        json=dict(message="test", references=[chip], excludedFileIds=[file["fileId"]]),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert conflict.status_code == 400
    b = env.kb.create_session(OWNER)
    forbidden = client.post(
        f"/api/agent/sessions/{b}/turns",
        json=dict(message="test", references=[chip]),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"]["code"] == "file_scope_unavailable"
    service.delete(OWNER, file["fileId"])
    replay = client.get(created.json()["eventsUrl"])
    assert replay.status_code == 409
    restored = client.get("/api/agent/turns/" + created.json()["turnId"])
    assert restored.status_code == 200, restored.text
    assert restored.json()["sourceNotices"][0]["message"] == "来源已删除"
    assert "方案甲 12 ms" not in restored.text


def test_file_notes_quote_selection_export_and_delete(files, env):
    from research_workbench.agent_notes import build_agent_notes_router

    file = ready(files)
    client, service, worker, runtime, a = files
    app = client.app
    notes = build_agent_notes_router(
        member_dependency=lambda request: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        auth_config=AuthConfig(harness.ORIGIN),
        clock=env.clock,
    )
    app.include_router(notes)
    segment = service.content(OWNER, file["fileId"], session_id=a)["segments"][-1]
    event = dict(
        externalNoteId="local-file-note",
        sourceApp="workbench",
        version=1,
        operation="upsert",
        visibility="private",
        target=dict(
            fileId=file["fileId"],
            parseVersion=file["parseVersion"],
            locationId=segment["locationId"],
            sessionId=a,
            selection=dict(start=0, end=5),
        ),
        highlightText=segment["text"][:5],
        noteMarkdown="my annotation",
        tags=[],
        color="yellow",
        createdAt="2026-12-01T09:00:00Z",
        updatedAt="2026-12-01T09:00:00Z",
    )
    path = "/api/notes/v1/items/local-file-note?sourceApp=workbench"
    wrote = client.request("PUT", path, json=event, headers={"Idempotency-Key": str(uuid4())})
    assert wrote.status_code == 200, wrote.text
    read = client.get(path)
    assert read.status_code == 200, read.text
    assert read.json()["highlightText"] == segment["text"][:5]
    b = env.kb.create_session(OWNER)
    hidden = client.get(path + "&sessionId=" + b)
    assert (
        hidden.status_code == 200
        and hidden.json()["highlightText"] == ""
        and hidden.json()["noteMarkdown"] == ""
    )
    current = env.control.get_member_authz(OWNER)
    # Existing external export path skips file-dependent notes entirely.
    assert (
        notes.service.list_items(current, source="workbench", integration="isolated-test")["events"]
        == []
    )
    service.delete(OWNER, file["fileId"])
    deleted = client.get(path)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["sourceState"] == "deleted" and deleted.json()["highlightText"] == ""
    assert deleted.json()["noteMarkdown"] == "my annotation"
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM kb_nodes n JOIN highlight_notes h ON h.note_id=n.note_id WHERE h.external_note_id='local-file-note' AND n.retention_class='source_excerpt'"
        ).fetchone()


def test_stale_lease_recovery_and_late_deleted_job(files, env):
    response = upload(files)
    identity = response.json()["file"]["fileId"]
    worker = files[2]
    owner, job = worker.claim()
    env.clock.now += worker.timeout + 61
    second = LocalFileWorker(files[1])
    owner, new_job = second.claim()
    assert new_job["job_id"] == job["job_id"] and new_job["parse_version"] == job["parse_version"]
    parsed = second.parse(owner, new_job)
    assert not worker.publish(owner, job, parsed)
    files[1].delete(OWNER, identity)
    assert not second.publish(owner, new_job, parsed)
    assert files[1].usage(OWNER)["usage"]["files"] == 0


def test_delete_replay_erases_restored_old_file_metadata(files, env):
    file = ready(files)
    identity = file["fileId"]
    service = files[1]
    service.delete(OWNER, identity)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE local_files SET state='ready',deleted_at=NULL,filename='restored.txt' WHERE file_id=?",
            (identity,),
        )
        db.execute(
            "UPDATE kb_sources SET state='ready' WHERE source_key=?", ("local_file:" + identity,)
        )
    # Read gate detects a revocation whose old effects were undone by restore.
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM local_files WHERE file_id=?", (identity,)).fetchone()[0]
            == "deleted"
        )


def test_admin_limits_authorization_and_new_limits_visible(files, env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from research_workbench.agent_runtime.api import build_agent_runtime_router

    settings = json.loads(json.dumps(DEFAULT_LIMITS))
    settings["singleFileBytes"]["txt"] = 42
    denied = files[0].request("PUT", "/api/admin/local-files/limits", json=settings)
    assert denied.status_code == 403
    app = FastAPI()
    runtime = build_agent_runtime_router(
        member_dependency=lambda: env.members[ADMIN],
        control_store=env.control,
        kb_store=env.kb,
        clock=env.clock,
        auth_config=AuthConfig(harness.ORIGIN),
    )
    local = build_local_files_router(
        runtime_router=runtime,
        member_dependency=lambda: env.members[ADMIN],
        control_store=env.control,
        kb_store=env.kb,
        clock=env.clock,
    )
    app.include_router(local)
    with TestClient(app, base_url=harness.ORIGIN, headers=harness.headers(env, ADMIN)) as client:
        saved = client.put("/api/admin/local-files/limits", json=settings)
        assert saved.status_code == 200, saved.text
        client.portal.call(runtime.service.aclose)
    assert (
        files[0].get("/api/agent/local-files/limits").json()["limits"]["singleFileBytes"]["txt"]
        == 42
    )
    assert upload(files, text="x" * 43).status_code == 413


def test_two_concurrent_uploads_cannot_overdraw_reserved_bytes(files):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    service = files[1]
    settings = json.loads(json.dumps(DEFAULT_LIMITS))
    settings["accountBytes"] = 40
    service.set_limits(settings)
    AuthStore(service.control.database_path).update_member(
        ADMIN, OWNER, {"local_file_bytes_limit": 40}
    )
    barrier = Barrier(2)

    def transfer(index):
        raw = (str(index) * 30).encode()
        admission = service.begin(
            OWNER,
            f"{index}.txt",
            "text/plain",
            str(uuid4()),
            dict(scope="session", sessionId=files[-1]),
            len(raw),
        )
        with service.directory(OWNER) as fd:
            output = os.open(
                admission["uploadId"] + ".part",
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
                dir_fd=fd,
            )
            os.write(output, raw)
            os.close(output)
        barrier.wait(timeout=10)
        try:
            service.finish(OWNER, admission, hashlib.sha256(raw).hexdigest(), len(raw))
            return "accepted"
        except Exception as error:
            return error.detail["code"]
        finally:
            service.abort(OWNER, admission)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(transfer, [1, 2]))
    assert sorted(results) == ["accepted", "account_bytes_exceeded"]
    assert service.usage(OWNER)["usage"] == dict(
        bytes=30, files=1, reservedBytes=0, reservedFiles=0
    )


def test_accepted_limit_snapshot_and_restart_reclaims_abandoned_upload(files):
    import os

    service = files[1]
    raw = b"accepted under the original limits"
    admission = service.begin(
        OWNER,
        "snapshot.txt",
        "text/plain",
        str(uuid4()),
        dict(scope="session", sessionId=files[-1]),
        len(raw),
    )
    settings = json.loads(json.dumps(DEFAULT_LIMITS))
    settings["singleFileBytes"]["txt"] = 1
    settings["accountBytes"] = 1
    service.set_limits(settings)
    AuthStore(service.control.database_path).update_member(
        ADMIN, OWNER, {"local_file_bytes_limit": 1}
    )
    with service.directory(OWNER) as fd:
        stream = os.open(
            admission["uploadId"] + ".part", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd
        )
        os.write(stream, raw)
        os.close(stream)
    result = service.finish(OWNER, admission, hashlib.sha256(raw).hexdigest(), len(raw))
    service.abort(OWNER, admission)
    assert result["file"]["byteLength"] == len(raw)
    service.set_limits(DEFAULT_LIMITS)
    AuthStore(service.control.database_path).update_member(
        ADMIN, OWNER, {"local_file_bytes_limit": DEFAULT_LIMITS["accountBytes"]}
    )
    service.begin(
        OWNER,
        "abandoned.txt",
        "text/plain",
        str(uuid4()),
        dict(scope="session", sessionId=files[-1]),
        10,
    )
    assert service.usage(OWNER)["usage"]["reservedBytes"] == 10
    files[2].recover(startup=True)
    assert service.usage(OWNER)["usage"]["reservedBytes"] == 0


def test_restore_inventory_includes_exact_private_original(files):
    from research_workbench.agent_storage.recovery import _verify_private, referenced_files

    file = ready(files)
    from research_workbench.agent_storage.control_schema import _open_control

    with _open_control(
        files[1].root / "private-agents" / OWNER / "agent_kb.sqlite3", readonly=True
    ) as db:
        _verify_private(db, OWNER)
    inventory = referenced_files(files[1].root, files[1].root / "artifacts")
    entry = next(row for row in inventory if row[2] == "local_file_original")
    assert entry[1] == f"private-agents/{OWNER}/local-files/{file['fileId']}.raw"
    assert entry[4] == file["byteLength"] and entry[5] == file["sha256"]


@pytest.fixture
def pdf_samples(tmp_path):
    import runpy
    from pathlib import Path

    helper = runpy.run_path(str(Path(__file__).parents[1] / "scripts/local-files-samples.py"))
    return helper["make_samples"](tmp_path / "samples")


def test_pdf_native_ocr_configuration_gaps_and_pure_scan(pdf_samples):
    from research_workbench.local_files.errors import ParseError

    result = parse_document(str(pdf_samples), "pdf", {"ocrCommand": "not-installed-174"})
    assert result["coverage"]["totalPages"] == 10
    assert result["coverage"]["usablePages"] == [1, 2, 3, 4, 5, 6, 10]
    assert {m["page"] for m in result["coverage"]["missing"]} == {7, 8, 9}
    assert {i["category"] for i in result["coverage"]["issues"]} == {"configuration"}
    with pytest.raises(ParseError) as error:
        parse_document(str(pdf_samples.parent / "pure-scan.pdf"), "pdf")
    assert error.value.problem["code"] == "pure_scan_unsupported"


def test_pdf_real_ocr_and_controlled_visual_adapter(pdf_samples, monkeypatch):
    import shutil

    import research_workbench.local_files.parsing as parser

    if not shutil.which("tesseract"):
        pytest.skip("requires the documented local tesseract package")
    reviews = []

    def controlled_visual(image, ocr, uncertain, context, options):
        reviews.append((ocr, uncertain, context))
        if not ocr.strip():
            return dict(type="transcription", text="", verified=False, missing=[]), None
        if "chart" in ocr.lower():
            return dict(
                type="visual_description",
                text="Synthetic chart: concurrency on x-axis; latency in ms on y-axis; Alpha increases.",
                verified=True,
                missing=[],
            ), None
        return dict(
            type="transcription",
            text="Scheme | Median (ms)\nAlpha | 12\nBeta | 9\nConcurrent requests: 32",
            verified=True,
            missing=[],
        ), None

    monkeypatch.setattr(parser, "vision_image", controlled_visual)
    result = parser.parse_document(str(pdf_samples), "pdf", {"ocrLanguages": "eng"})
    assert result["coverage"]["usablePages"] == [1, 2, 3, 4, 5, 6, 8, 9, 10]
    assert {m["page"] for m in result["coverage"]["missing"]} == {7}
    assert any(
        s["representation"] == "ocr" and s["location"]["page"] == 8 and s["aiReviewed"]
        for s in result["segments"]
    )
    assert any(
        s["representation"] == "visual_description" and s["location"]["page"] == 9
        for s in result["segments"]
    )
    assert len(reviews) == 3 and any(uncertain for _, uncertain, _ in reviews)
    table = next(s for s in result["segments"] if s["location"]["page"] == 8)
    assert table["location"]["bbox"] == [40.0, 293.0, 555.0, 572.0]
    assert "12" in table["text"] and "9" in table["text"]


def test_visual_endpoint_policy_and_openai_payload(monkeypatch):
    import httpx
    from PIL import Image

    from research_workbench.local_files.parsing import vision_image

    image = Image.new("RGB", (30, 20), "white")
    result, problem = vision_image(
        image,
        "12",
        [{"text": "12", "confidence": 80}],
        "Header: ms",
        dict(visionUrl="https://external.example.test/v1", visionModel="vision"),
    )
    assert result is None and problem["code"] == "vision_egress_denied"
    real_client = httpx.Client
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                dict(type="transcription", text="12 ms", verified=True, missing=[])
                            )
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    result, problem = vision_image(
        image,
        "12",
        [{"text": "12", "confidence": 80}],
        "Header: ms",
        dict(visionUrl="http://127.0.0.1:9876/v1", visionModel="local-vision"),
    )
    assert problem is None and result["verified"]
    content = requests[0]["messages"][0]["content"]
    assert "Header: ms" in content[0]["text"] and "confidence" in content[0]["text"]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_supplemental_retry_preserves_old_version_and_navigation(files, env):
    files[3].answer_generator = controlled_file_answer
    file = ready(files)
    identity = file["fileId"]
    client, service, worker, runtime, a = files
    old = service.content(OWNER, identity, session_id=a)["segments"][0]
    calls = worker.counters["files"]
    assert service.retry(OWNER, identity)["file"]["parseVersion"] == "v1"
    assert not worker.run_once() and worker.counters["files"] == calls
    with env.kb.transaction(OWNER) as db:
        coverage = {
            "totalPages": 0,
            "usablePages": [],
            "missing": [{"code": "vision_unconfigured", "category": "configuration"}],
            "issues": [],
        }
        db.execute(
            "UPDATE local_file_versions SET coverage_json=? WHERE file_id=? AND parse_version=(SELECT parse_version FROM local_files WHERE file_id=local_file_versions.file_id)",
            (json.dumps(coverage), identity),
        )
    response = client.post(f"/api/agent/local-files/{identity}/retry", json={"retryMissing": True})
    assert response.status_code == 200, response.text
    assert worker.run_once()
    new = service.detail(OWNER, identity)["file"]
    assert new["parseVersion"] == "v2"
    assert (
        service.location(OWNER, identity, old["locationId"], session_id=a)["segment"][
            "parseVersion"
        ]
        == "v1"
    )
    assert (
        service.content(OWNER, identity, session_id=a, version="v1")["segments"][0]["resourceId"]
        == old["resourceId"]
    )
    turn = client.post(
        f"/api/agent/sessions/{a}/turns",
        json={
            "message": "实验结果 32 ms",
            "references": [
                {
                    "id": identity,
                    "kind": "local_file",
                    "label": "sample.txt",
                    "fileId": identity,
                    "parseVersion": "v1",
                }
            ],
        },
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert turn.status_code == 201, turn.text
    events = client.get(turn.json()["eventsUrl"])
    assert "turn.completed" in events.text and f"local:{identity}:v1:" in events.text, events.text[
        -1000:
    ]
    assert f"local:{identity}:v2:" not in events.text
    assert service.usage(OWNER)["usage"]["files"] == 1


def test_scope_filter_applies_to_tree_cache_and_disk_fts(files, env):
    async def scenario():
        file = ready(files)
        identity = file["fileId"]
        runtime = files[3]
        a = files[-1]
        context, row = harness.context_for(env, runtime, session=a)
        first = await runtime.skills._private_decision_search(context, "12 ms")
        assert any(h["resourceId"].startswith("local:") for h in first.data["hits"])
        # Revoke after the tree is cached; both cache and direct FTS must withhold it.
        files[1].unbind(OWNER, identity, file["bindings"][0]["bindingId"])
        second = await runtime.skills._private_decision_search(context, "12 ms")
        disk = await runtime.skills._search_owner_fts(context, "12 ms")
        assert not second.data["hits"] and not disk.data["hits"]
        files[1].bind(OWNER, identity, dict(scope="session", sessionId=a))
        context.state.excluded_file_ids = (identity,)
        assert not (await runtime.skills._search_owner_fts(context, "12 ms")).data["hits"]
        context.state.terminal = True

    # This direct runtime probe has no spawned execution task.
    asyncio.run(scenario())


@pytest.mark.parametrize(("legacy", "deleted"), [(False, True), (True, True), (True, False)])
def test_local_file_backup_manifest_and_deleted_restore(files, env, legacy, deleted):
    from phase2d_recovery._support import cli

    from research_workbench.agent_storage.recovery import validate_manifest
    from research_workbench.archive_backup import backup_v4

    file = ready(files)
    root = files[1].root
    from research_workbench.agent_storage.revocation_log import (
        replay_revocations,
        write_recovery_layout,
    )

    write_recovery_layout(root, artifact_root=root / "artifacts")
    assert replay_revocations(root)["ready"]
    backup = root.parent / (root.name + "-backup-174")
    saved = backup_v4(root, backup, source_commit="1" * 40, dry_run=False)
    manifest = validate_manifest(backup, saved["result"]["manifest_sha256"])
    originals = [entry for entry in manifest["files"] if entry["kind"] == "local_file_original"]
    assert len(originals) == 1 and originals[0]["sha256"] == file["sha256"]
    backup_db = backup / "private-agents" / OWNER / "agent_kb.sqlite3"
    if legacy:
        import sqlite3
        from contextlib import closing

        from test_local_file_storage_migration import legacy_storage_fixture

        from research_workbench.agent_storage.recovery import _verify_private, canonical_json

        # Model an immutable historical backup produced before compaction. Only
        # this isolated fixture's DB and matching manifest digests are rewritten;
        # the real validator and restore CLI still verify the complete bundle.
        with closing(sqlite3.connect(backup_db)) as db, db:
            legacy_storage_fixture(db)
            _verify_private(db, OWNER)
        entry = next(
            row for row in manifest["files"] if row["path"] == str(backup_db.relative_to(backup))
        )
        entry.update(
            size=backup_db.stat().st_size, sha256=hashlib.sha256(backup_db.read_bytes()).hexdigest()
        )
        raw_manifest = canonical_json(manifest)
        saved["result"]["manifest_sha256"] = hashlib.sha256(raw_manifest).hexdigest()
        (backup / "manifest.json").write_bytes(raw_manifest)
        (backup / "manifest.sha256").write_text(saved["result"]["manifest_sha256"] + "\n")
        validate_manifest(backup, saved["result"]["manifest_sha256"])
    backup_hash = hashlib.sha256(backup_db.read_bytes()).hexdigest()
    if deleted:
        files[1].delete(OWNER, file["fileId"])
    target = root.parent / (root.name + "-restored-174")
    authority = root.parent / (root.name + "-authority-174")
    process = cli(
        "restore-v4",
        "--backup-dir",
        backup,
        "--target-dir",
        target,
        "--manifest-sha256",
        saved["result"]["manifest_sha256"],
        "--current-data-dir",
        root,
        "--revocation-dir",
        authority,
        "--execute",
    )
    assert process.returncode == 0, process.stdout + process.stderr
    from research_workbench.agent_storage.control_schema import _open_control

    with _open_control(target / "private-agents" / OWNER / "agent_kb.sqlite3", readonly=True) as db:
        assert db.execute(
            "SELECT state FROM local_files WHERE file_id=?", (file["fileId"],)
        ).fetchone()[0] == ("deleted" if deleted else "ready")
    original = target / "private-agents" / OWNER / "local-files" / (file["fileId"] + ".raw")
    if deleted:
        assert not original.exists()
    else:
        assert hashlib.sha256(original.read_bytes()).hexdigest() == file["sha256"]
        from research_workbench.agent_storage import UserKBStore
        from research_workbench.local_files.schema import schema_current

        restored_kb = UserKBStore(target, revocation_dir=authority)
        try:
            with restored_kb.connection(OWNER) as db:
                assert schema_current(db)
                text = [
                    row[0]
                    for row in db.execute(
                        "SELECT text FROM local_file_locations_read WHERE file_id=? ORDER BY ordinal",
                        (file["fileId"],),
                    )
                ]
                assert "\n\n".join(text) == SAMPLE
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            restored_kb.pool.close_all()
    assert hashlib.sha256(backup_db.read_bytes()).hexdigest() == backup_hash


def test_idempotent_replays_share_the_transfer_concurrency_cap(files):
    ready(files)
    keys = [str(uuid4()) for _ in range(4)]
    for key in keys:
        assert upload(files, key=key).status_code == 202
    admissions = []
    try:
        for key in keys:
            admissions.append(
                files[1].begin(
                    OWNER,
                    "sample.txt",
                    "text/plain",
                    key,
                    dict(scope="session", sessionId=files[-1]),
                    len(SAMPLE.encode()),
                )
            )
        with pytest.raises(Exception) as error:
            files[1].begin(
                OWNER,
                "new.txt",
                "text/plain",
                str(uuid4()),
                dict(scope="session", sessionId=files[-1]),
                10,
            )
        assert error.value.detail["code"] == "upload_in_progress"
    finally:
        for admission in admissions:
            files[1].abort(OWNER, admission)
    assert upload(files, key=keys[0]).status_code == 202
    assert files[1].usage(OWNER)["usage"]["files"] == 1


def test_vector_figure_and_rotated_page_are_located(tmp_path, monkeypatch):
    import pymupdf

    import research_workbench.local_files.parsing as parser

    path = tmp_path / "vector.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (40, 80), "Synthetic experimental body compares latency under controlled conditions."
    )
    page.draw_polyline([(100, 180), (100, 650), (450, 650)], color=(0, 0, 0))
    page.draw_polyline([(110, 610), (250, 450), (430, 260)], color=(0, 0, 1))
    page.set_rotation(90)
    doc.save(path)
    doc.close()
    calls = []

    def visual(image, ocr, uncertain, context, options):
        calls.append((image.size, context))
        return dict(
            type="visual_description",
            text="Visible vector chart contains axes and an increasing blue line.",
            verified=True,
            missing=[],
        ), None

    monkeypatch.setattr(parser, "vision_image", visual)
    result = parser.parse_document(str(path), "pdf", {"ocrCommand": "not-installed-174"})
    description = next(s for s in result["segments"] if s["representation"] == "visual_description")
    assert calls and description["location"]["page"] == 1
    assert description["location"]["rotation"] == 90
    assert (
        description["location"]["pageWidth"] == 595 and description["location"]["pageHeight"] == 842
    )
    assert description["location"]["bbox"][0] < 100 and description["location"]["bbox"][2] > 450


def test_scan_with_only_copyright_watermark_is_still_pure_scan(pdf_samples):
    import pymupdf

    from research_workbench.local_files.errors import ParseError

    source = pymupdf.open(pdf_samples.parent / "pure-scan.pdf")
    source[0].insert_text(
        (30, 30),
        "Copyright 2026 Synthetic Publisher. All rights reserved. Downloaded for review.",
        fontsize=8,
    )
    path = pdf_samples.parent / "scan-watermark.pdf"
    source.save(path)
    source.close()
    with pytest.raises(ParseError) as error:
        parse_document(str(path), "pdf")
    assert error.value.problem["code"] == "pure_scan_unsupported"


def test_overview_uses_body_across_sections_and_reports_budget_omissions(files, env):
    from research_workbench.local_files.retrieval import enrich_output

    async def search(file):
        runtime = files[3]
        context, row = harness.context_for(env, runtime, session=files[-1])
        context.state.references = [
            dict(
                id=file["fileId"],
                kind="local_file",
                label=file["filename"],
                fileId=file["fileId"],
                parseVersion=file["parseVersion"],
            )
        ]
        output = await runtime.skills._private_decision_search(context, "概述这份文件")
        output = enrich_output(runtime.skills, context, output)
        context.state.terminal = True
        return output.data

    short = "\n\n".join(
        f"# Part {i:02d}\n\nAlpha Beta latency ms in section {i:02d}. "
        + ("verified scientific details " * 25)
        for i in range(32)
    )
    file = ready(files, text=short, filename="overview.md")
    data = asyncio.run(search(file))
    texts = " ".join(h["text"] for h in data["hits"])
    assert "section 00" in texts and "section 31" in texts
    assert all("Alpha Beta" in hit["text"] for hit in data["hits"])
    long = "\n\n".join(
        f"# Part {i:02d}\n\n" + ("Alpha Beta latency scientific details ms " * 70)
        for i in range(12)
    )
    file = ready(files, text=long, filename="budget.md")
    data = asyncio.run(search(file))
    assert data["returnedSections"] == len(data["hits"])
    assert data["omittedSections"] > 0 and data["truncated"]


def test_pre_local_file_backup_accepts_later_local_file_revocation(files, env):
    from phase2d_recovery._support import cli

    from research_workbench.agent_storage.revocation_log import (
        replay_revocations,
        write_recovery_layout,
    )
    from research_workbench.archive_backup import backup_v4
    from research_workbench.local_files.schema import install_schema

    root = files[1].root
    write_recovery_layout(root, artifact_root=root / "artifacts")
    assert replay_revocations(root)["ready"]
    # Exact pre-#174 owner schema, predating both the object and its deletion.
    with env.kb.transaction(OWNER) as db:
        db.execute("DROP VIEW local_files_read")
        db.execute("DROP VIEW local_file_locations_read")
        for table in (
            "local_file_storage_schema",
            "local_file_pages",
            "local_file_locations",
            "local_file_versions",
            "local_file_jobs",
            "local_file_uploads",
            "local_file_bindings",
            "local_files",
        ):
            db.execute("DROP TABLE " + table)
    backup = root.parent / (root.name + "-legacy-backup")
    saved = backup_v4(root, backup, source_commit="1" * 40, dry_run=False)
    with env.kb.transaction(OWNER) as db:
        install_schema(db)
    file = ready(files)
    files[1].delete(OWNER, file["fileId"])
    target = root.parent / (root.name + "-legacy-restore")
    authority = root.parent / (root.name + "-legacy-authority")
    process = cli(
        "restore-v4",
        "--backup-dir",
        backup,
        "--target-dir",
        target,
        "--manifest-sha256",
        saved["result"]["manifest_sha256"],
        "--current-data-dir",
        root,
        "--revocation-dir",
        authority,
        "--execute",
    )
    assert process.returncode == 0, process.stdout + process.stderr
    from research_workbench.agent_storage.control_schema import _open_control

    with _open_control(target / "private-agents" / OWNER / "agent_kb.sqlite3", readonly=True) as db:
        assert db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='local_file' AND source_id=? AND permanently_blocked=1",
            (file["fileId"],),
        ).fetchone()
    assert not (
        target / "private-agents" / OWNER / "local-files" / (file["fileId"] + ".raw")
    ).exists()


def test_processing_file_always_returns_complete_coverage_shape(files):
    response = upload(files)
    assert response.status_code == 202
    assert response.json()["file"]["coverage"] == dict(
        totalPages=0, usablePages=[], missing=[], issues=[]
    )


def test_queue_supervisor_recovers_from_transient_store_error(files, monkeypatch):
    worker = LocalFileWorker(files[1], concurrency=1)
    attempts = []

    def transient():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("synthetic transient store failure")
        worker.stopping.set()
        return False

    monkeypatch.setattr(worker, "run_once", transient)
    asyncio.run(asyncio.wait_for(worker.loop(), timeout=5))
    assert len(attempts) == 2


def test_real_pdf_notes_and_repeated_locations_add_no_parser_calls(files, env, pdf_samples):
    import shutil

    from research_workbench.agent_notes import build_agent_notes_router

    if not shutil.which("tesseract"):
        pytest.skip("requires the documented local OCR package")
    response = upload(files, text=pdf_samples.read_bytes(), filename="pdf-note-reuse.pdf")
    assert response.status_code == 202
    assert files[2].run_once()
    file = files[1].detail(OWNER, response.json()["file"]["fileId"])["file"]
    assert file["state"] == "ready"
    reader = files[1].content(OWNER, file["fileId"], session_id=files[-1], limit=100)
    table = next(s for s in reader["segments"] if s["location"].get("page") == 8)
    before = dict(files[2].counters)
    assert before["ocrCalls"] == 3 and before["visionCalls"] == 0
    notes = build_agent_notes_router(
        member_dependency=lambda request: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        auth_config=AuthConfig(harness.ORIGIN),
        clock=env.clock,
    )
    files[0].app.include_router(notes)
    for index in range(4):
        external = "same-table-" + str(index)
        event = dict(
            externalNoteId=external,
            sourceApp="workbench",
            version=1,
            operation="upsert",
            visibility="private",
            createdAt="2026-12-01T09:00:00Z",
            updatedAt="2026-12-01T09:00:00Z",
            tags=[],
            color="yellow",
            target=dict(
                fileId=file["fileId"],
                parseVersion=file["parseVersion"],
                locationId=table["locationId"],
                sessionId=files[-1],
                selection=dict(start=0, end=5),
            ),
            highlightText=table["text"][:5],
            noteMarkdown="Independent annotation " + str(index),
        )
        path = "/api/notes/v1/items/" + external + "?sourceApp=workbench"
        wrote = files[0].put(path, json=event, headers={"Idempotency-Key": str(uuid4())})
        assert wrote.status_code == 200, wrote.text
        assert files[0].get(path).json()["target"]["locationId"] == table["locationId"]
        for _ in range(2):
            located = files[1].location(
                OWNER, file["fileId"], table["locationId"], session_id=files[-1]
            )
            assert located["segment"]["location"]["page"] == 8
    files[1].bind(OWNER, file["fileId"], dict(scope="global"))
    files[1].retry(OWNER, file["fileId"])
    assert not files[2].run_once() and files[2].counters == before
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM local_file_jobs WHERE file_id=?", (file["fileId"],)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM local_file_locations WHERE location_id=?",
                (table["locationId"],),
            ).fetchone()[0]
            == 1
        )


def test_exclusion_identity_survives_file_deletion_for_retry(files):
    file = ready(files)
    identity = file["fileId"]
    client, service, worker, runtime, a = files
    service.delete(OWNER, identity)
    created = client.post(
        f"/api/agent/sessions/{a}/turns",
        json=dict(message="An independent question", excludedFileIds=[identity]),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert created.status_code == 201, created.text
    events = client.get(created.json()["eventsUrl"])
    assert "turn.completed" in events.text and "citation.attached" not in events.text
    payload = client.get("/api/agent/turns/" + created.json()["turnId"]).json()
    assert payload["excludedFileIds"] == [identity] and not payload["referencesUnavailable"]


def test_selected_note_and_local_document_are_both_evidence(files, env):
    files[3].answer_generator = controlled_file_answer
    from research_workbench.agent_notes import build_agent_notes_router

    file_a = ready(files, text="Alpha 12 ms is the selected document evidence.", filename="a.txt")
    file_b = ready(
        files,
        text="MUST_NOT_RETRIEVE the full unselected document.\n\nBeta 7 ms is a quoted note source.",
        filename="b.txt",
    )
    segment = files[1].content(OWNER, file_b["fileId"], session_id=files[-1])["segments"][-1]
    notes = build_agent_notes_router(
        member_dependency=lambda request: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        auth_config=AuthConfig(harness.ORIGIN),
        clock=env.clock,
    )
    files[0].app.include_router(notes)
    event = dict(
        externalNoteId="mixed-note",
        sourceApp="workbench",
        version=1,
        operation="upsert",
        visibility="private",
        createdAt="2026-12-01T09:00:00Z",
        updatedAt="2026-12-01T09:00:00Z",
        tags=[],
        color="yellow",
        target=dict(
            fileId=file_b["fileId"],
            parseVersion=file_b["parseVersion"],
            locationId=segment["locationId"],
            sessionId=files[-1],
            selection=dict(start=0, end=4),
        ),
        highlightText=segment["text"][:4],
        noteMarkdown="UniqueNoteMarker states 77 ms.",
    )
    path = "/api/notes/v1/items/mixed-note?sourceApp=workbench"
    wrote = files[0].put(path, json=event, headers={"Idempotency-Key": str(uuid4())})
    assert wrote.status_code == 200, wrote.text
    note = files[0].get(path).json()
    references = [
        dict(id=file_a["fileId"], kind="local_file", label="a.txt", fileId=file_a["fileId"]),
        dict(id=note["noteId"], kind="note", label="selected note", noteId=note["noteId"]),
    ]
    turn = files[0].post(
        "/api/agent/sessions/" + files[-1] + "/turns",
        json=dict(message="Alpha and UniqueNoteMarker ms", references=references),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert turn.status_code == 201, turn.text
    events = files[0].get(turn.json()["eventsUrl"]).text
    assert (
        "turn.completed" in events and "Alpha 12 ms" in events and "UniqueNoteMarker" in events
    ), events[-1500:]
    assert "MUST_NOT_RETRIEVE" not in events
