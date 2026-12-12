"""Single-page source transport: real PDFs, unchanged authorization and bounded fallback."""

import asyncio
import json
import os
import threading
from urllib.parse import urlencode
from uuid import uuid4

import pymupdf
import pytest
import test_local_files as harness
from fastapi import HTTPException
from starlette.requests import Request

from research_workbench.local_files import api, page_transport

OWNER = harness.OWNER
env, files, no_network = harness.env, harness.files, harness.no_network


def document(*, special=False):
    with pymupdf.open() as doc:
        for number in range(3):
            page = doc.new_page(width=420, height=560)
            page.insert_text(
                (48, 70),
                f"PAGE-{number + 1}: source transport preserves physical pages and original text.",
                fontsize=9,
            )
            page.insert_text(
                (48, 90), "Original research content, experiment evidence and results."
            )
        page = doc[1]
        page.set_cropbox(pymupdf.Rect(20, 30, 400, 530))
        page.set_rotation(90)
        page.add_highlight_annot(pymupdf.Rect(28, 28, 270, 45)).update()
        note = page.add_freetext_annot(
            pymupdf.Rect(55, 120, 290, 160), "VISIBLE ANNOTATION", fontsize=11
        )
        note.update()
        widget = pymupdf.Widget()
        widget.field_name = "research-field"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_value = "VISIBLE FORM FIELD"
        widget.rect = pymupdf.Rect(50, 180, 290, 220)
        widget.text_fontsize = 11
        page.add_widget(widget)
        if special:
            doc.add_ocg("optional-layer")
        return doc.tobytes()


def published(files, *, special=False):
    raw = document(special=special)
    file = harness.ready(files, text=raw, filename="original.pdf")
    return raw, file


def page_route(files):
    for group in files[0].app.routes:
        for route in getattr(getattr(group, "original_router", None), "routes", [group]):
            if getattr(route, "name", "") == "page_original":
                return route
    raise AssertionError("Page route not installed")


def target(file, page=2):
    return f"/api/agent/local-files/{file['fileId']}/pages/{page}"


def context(files, file):
    return dict(sessionId=files[4], parseVersion=file["parseVersion"])


def raw_path(files, file):
    return files[1].root / "private-agents" / OWNER / "local-files" / (file["fileId"] + ".raw")


def assert_private(response):
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["vary"] == "Cookie"


def test_extracts_exact_physical_page_with_crop_rotation_fonts_annotations_and_widget(files):
    raw, file = published(files)
    response = files[0].get(target(file), params=context(files, file))
    assert response.status_code == 200, response.text
    assert_private(response)
    assert response.headers["content-type"] == "application/pdf"
    assert int(response.headers["content-length"]) == len(response.content)
    with (
        pymupdf.open(stream=raw, filetype="pdf") as source,
        pymupdf.open(stream=response.content, filetype="pdf") as output,
    ):
        assert len(output) == 1
        original, copied = source[1], output[0]
        assert "PAGE-2" in copied.get_text() and "PAGE-1" not in copied.get_text()
        assert copied.mediabox == original.mediabox
        assert copied.cropbox == original.cropbox
        assert copied.rotation == original.rotation == 90
        assert {f[3] for f in copied.get_fonts()} == {f[3] for f in original.get_fonts()}
        assert [(a.type[0], tuple(a.rect)) for a in copied.annots()] == [
            (a.type[0], tuple(a.rect)) for a in original.annots()
        ]
        assert [(w.field_name, w.field_value, tuple(w.rect)) for w in copied.widgets()] == [
            (w.field_name, w.field_value, tuple(w.rect)) for w in original.widgets()
        ]
        # Compare real rendered pixels with visible annotations and widget appearances.
        for scale in (1, 1.5):
            expected = original.get_pixmap(matrix=pymupdf.Matrix(scale, scale), annots=True)
            actual = copied.get_pixmap(matrix=pymupdf.Matrix(scale, scale), annots=True)
            assert (actual.width, actual.height) == (expected.width, expected.height)
            assert actual.samples == expected.samples
    original = files[0].get(
        f"/api/agent/local-files/{file['fileId']}/original",
        params=context(files, file),
        headers={"Range": "bytes=0-15"},
    )
    assert original.status_code == 206 and original.content == raw[:16]


def test_head_uses_saved_physical_page_count_and_does_not_extract(files, monkeypatch):
    _, file = published(files)

    def forbidden(*args, **kwargs):
        raise AssertionError("Known page-count HEAD must not extract or reparse")

    monkeypatch.setattr(api, "extract_page", forbidden)
    response = files[0].head(target(file, 3), params=context(files, file))
    assert response.status_code == 200 and not response.content
    assert_private(response)
    assert "content-length" not in response.headers
    assert files[0].head(target(file, 4), params=context(files, file)).status_code == 404


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_scope_login_version_and_delete_semantics(files, env, method):
    _, file = published(files)
    request = files[0].request
    params = context(files, file)
    assert request(method, target(file), params=params, headers={"Cookie": ""}).status_code == 401
    unavailable = dict(params, sessionId=env.kb.create_session(OWNER))
    assert request(method, target(file), params=unavailable).status_code == 403
    assert (
        request(method, target(file), params=dict(params, parseVersion="retired")).status_code
        == 409
    )
    assert request(method, target(file), params=dict(sessionId=files[4])).status_code == 400
    assert (
        request(method, target(dict(file, fileId=str(uuid4()))), params=params).status_code == 404
    )
    assert (
        request(method, target(file), params=dict(manage="true", parseVersion="v1")).status_code
        == 200
    )
    files[1].delete(OWNER, file["fileId"])
    assert request(method, target(file), params=params).status_code == 410


@pytest.mark.parametrize("page,status", [(0, 400), (-1, 400), ("bad", 400), (4, 404), (99999, 404)])
def test_invalid_or_outside_physical_pages(files, page, status):
    _, file = published(files)
    for method in ("GET", "HEAD"):
        response = files[0].request(method, target(file, page), params=context(files, file))
        assert response.status_code == status
        assert_private(response)


def test_historical_version_and_legacy_missing_count_use_original_not_indexed_page_guess(
    files, monkeypatch
):
    _, file = published(files)
    with files[1].kb.transaction(OWNER) as db:
        # Model an older published version lacking coverage metadata. The latest
        # version's coverage must not be substituted for that historical source.
        db.execute(
            "UPDATE local_file_versions SET coverage_json='{}' WHERE file_id=?",
            (file["fileId"],),
        )
        db.execute(
            "INSERT INTO local_file_versions VALUES(?,'v2',?)",
            (file["fileId"], json.dumps(dict(totalPages=1))),
        )
        db.execute("UPDATE local_files SET parse_version='v2' WHERE file_id=?", (file["fileId"],))
    calls = []
    real = api.extract_page

    def tracked(*args, **kwargs):
        calls.append(kwargs.get("probe", False))
        return real(*args, **kwargs)

    monkeypatch.setattr(api, "extract_page", tracked)
    params = context(files, file)
    assert files[0].head(target(file, 3), params=params).status_code == 200
    assert files[0].head(target(file, 4), params=params).status_code == 404
    assert files[0].get(target(file, 3), params=params).status_code == 200
    assert calls == [True, True, False]


def test_optional_layers_use_explicit_503_fallback_and_original_range_still_works(files):
    raw, file = published(files, special=True)
    response = files[0].get(target(file), params=context(files, file))
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == dict(
        code="page_unavailable",
        message="单页原文暂不可用，请使用受控原件读取。",
        reason="unsupported_structure",
    )
    assert_private(response)
    assert files[0].head(target(file), params=context(files, file)).status_code == 200
    fallback = files[0].get(
        f"/api/agent/local-files/{file['fileId']}/original",
        params=context(files, file),
        headers={"Range": "bytes=0-31"},
    )
    assert fallback.status_code == 206 and fallback.content == raw[:32]


@pytest.mark.parametrize("mode", ["busy", "timeout", "output_limit"])
def test_bounded_concurrency_time_and_output_return_recoverable_503(files, monkeypatch, mode):
    _, file = published(files)
    if mode == "busy":
        assert page_transport._PAGE_SLOTS.acquire(blocking=False)
        assert page_transport._PAGE_SLOTS.acquire(blocking=False)
    elif mode == "timeout":
        monkeypatch.setattr(page_transport, "PAGE_TIMEOUT", 0.000001)
    else:
        monkeypatch.setattr(page_transport, "MAX_PAGE_BYTES", 8)
    try:
        response = files[0].get(target(file), params=context(files, file))
    finally:
        if mode == "busy":
            page_transport._PAGE_SLOTS.release()
            page_transport._PAGE_SLOTS.release()
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "page_unavailable"
    assert response.json()["detail"]["reason"] == (
        "resource_limit" if mode == "output_limit" else mode
    )
    assert_private(response)
    assert not any(
        "local-file-page" in os.readlink(f"/proc/self/fd/{fd}")
        for fd in os.listdir("/proc/self/fd")
        if os.path.exists(f"/proc/self/fd/{fd}")
    )


@pytest.mark.parametrize(
    "action,status", [("scope", 403), ("delete", 410), ("version", 409), ("login", 401)]
)
def test_revalidates_authority_after_extraction_before_returning_bytes(
    files, env, monkeypatch, action, status
):
    _, file = published(files)
    real = api.extract_page

    def changed(*args, **kwargs):
        output = real(*args, **kwargs)
        if action == "scope":
            files[1].unbind(OWNER, file["fileId"], file["bindings"][0]["bindingId"])
        elif action == "delete":
            files[1].delete(OWNER, file["fileId"])
        elif action == "version":
            with env.kb.transaction(OWNER) as db:
                db.execute("DELETE FROM local_file_locations WHERE file_id=?", (file["fileId"],))
        else:
            with env.control.transaction() as db:
                db.execute("UPDATE wb_auth_sessions SET revoked_at=1 WHERE user_id=?", (OWNER,))
        return output

    monkeypatch.setattr(api, "extract_page", changed)
    response = files[0].get(target(file), params=context(files, file))
    assert response.status_code == status, response.text
    assert not response.content.startswith(b"%PDF")
    assert_private(response)


def test_revalidates_during_stream_and_closes_both_fds(files, env, monkeypatch):
    _, file = published(files)
    route = page_route(files)
    request = Request(
        dict(
            type="http",
            method="GET",
            path=target(file),
            scheme="https",
            server=("workbench.sage.org.ai", 443),
            query_string=urlencode(context(files, file)).encode(),
            app=files[0].app,
            headers=[
                (k.lower().encode(), v.encode()) for k, v in harness.harness.headers(env).items()
            ],
        )
    )
    real = os.pread
    monkeypatch.setattr(api.os, "pread", lambda fd, count, offset: real(fd, min(count, 16), offset))

    async def exercise():
        response = await route.endpoint(file["fileId"], "2", request, env.members[OWNER])
        first = await anext(response.body_iterator)
        assert first.startswith(b"%PDF") and len(first) == 16
        files[1].delete(OWNER, file["fileId"])
        with pytest.raises(HTTPException) as error:
            await anext(response.body_iterator)
        assert error.value.status_code == 410
        await response.background()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "mutation,expected", [("missing", 404), ("hardlink", 503), ("symlink", 503), ("size", 503)]
)
def test_reuses_secure_original_fd_checks(files, tmp_path, mutation, expected):
    raw, file = published(files)
    path = raw_path(files, file)
    if mutation == "missing":
        path.unlink()
    elif mutation == "hardlink":
        os.link(path, tmp_path / "linked")
    elif mutation == "symlink":
        path.unlink()
        source = tmp_path / "external.pdf"
        source.write_bytes(raw)
        path.symlink_to(source)
    else:
        path.write_bytes(raw + b"changed")
    for method in ("GET", "HEAD"):
        response = files[0].request(method, target(file), params=context(files, file))
        assert response.status_code == expected, (mutation, response.text)
        assert_private(response)


def test_rechecks_original_fd_metadata_after_extraction(files, monkeypatch):
    _, file = published(files)
    real = api.extract_page

    def changed(*args, **kwargs):
        output = real(*args, **kwargs)
        with raw_path(files, file).open("ab") as original:
            original.write(b"mutation")
        return output

    monkeypatch.setattr(api, "extract_page", changed)
    response = files[0].get(target(file), params=context(files, file))
    assert (
        response.status_code == 503 and response.json()["detail"]["code"] == "storage_unavailable"
    )


def test_other_owner_cannot_read_or_probe_same_file(files, env):
    _, file = published(files)
    dependency = page_route(files).dependant.dependencies[0].call
    files[0].app.dependency_overrides[dependency] = lambda: env.members[harness.OTHER]
    try:
        for method in ("GET", "HEAD"):
            response = files[0].request(
                method,
                target(file),
                params=dict(manage="true", parseVersion="v1"),
                headers=harness.harness.headers(env, harness.OTHER),
            )
            assert response.status_code == 404
            assert_private(response)
    finally:
        del files[0].app.dependency_overrides[dependency]


def test_project_and_global_scope_reuse_same_page_and_revocation(files, env):
    _, file = published(files)
    service = files[1]
    project_session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    independent = env.kb.create_session(OWNER)
    study_binding = service.bind(
        OWNER, file["fileId"], dict(scope="study", studyId=env.studies[OWNER])
    )
    binding = next(b for b in study_binding["file"]["bindings"] if b["scope"] == "study")
    params = dict(sessionId=project_session, parseVersion="v1")
    for method in ("GET", "HEAD"):
        assert files[0].request(method, target(file), params=params).status_code == 200
    service.unbind(OWNER, file["fileId"], binding["bindingId"])
    assert files[0].get(target(file), params=params).status_code == 403
    value = service.bind(OWNER, file["fileId"], dict(scope="global"))
    global_binding = next(b for b in value["file"]["bindings"] if b["scope"] == "global")
    params["sessionId"] = independent
    assert files[0].get(target(file), params=params).status_code == 200
    service.unbind(OWNER, file["fileId"], global_binding["bindingId"])
    assert files[0].head(target(file), params=params).status_code == 403
    # The original conversation association remains valid.
    assert files[0].head(target(file), params=context(files, file)).status_code == 200


@pytest.mark.parametrize(
    "style,expected",
    [
        ("zero_bs", 200),
        ("zero_border", 200),
        ("visible", 503),
        ("appearance", 503),
        ("uncertain", 503),
    ],
)
def test_cross_page_links_only_allow_proven_invisible_canvas_appearance(files, style, expected):
    with pymupdf.open(stream=document(), filetype="pdf") as doc:
        doc[1].insert_link(
            dict(
                kind=pymupdf.LINK_GOTO,
                **{"from": pymupdf.Rect(50, 80, 160, 110), "page": 0, "to": pymupdf.Point(20, 20)},
            )
        )
        intermediate = doc.tobytes()
    with pymupdf.open(stream=intermediate, filetype="pdf") as doc:
        xref = doc[1].get_links()[0]["xref"]
        if style == "zero_border":
            doc.xref_set_key(xref, "BS", "null")
            doc.xref_set_key(xref, "Border", "[0 0 0]")
        elif style == "visible":
            doc.xref_set_key(xref, "BS", "<< /W 1 /S /S >>")
        elif style == "appearance":
            appearance = doc.get_new_xref()
            doc.update_object(appearance, "<< /Type /XObject /Subtype /Form /BBox [0 0 110 30] >>")
            doc.update_stream(appearance, b"1 0 0 rg 0 0 110 30 re f")
            doc.xref_set_key(xref, "AP", f"<< /N {appearance} 0 R >>")
        elif style == "uncertain":
            doc.xref_set_key(xref, "BS", "null")
            doc.xref_set_key(xref, "Border", "null")
        raw = doc.tobytes()
    file = harness.ready(files, text=raw, filename="cross-page-links.pdf")
    response = files[0].get(target(file), params=context(files, file))
    assert response.status_code == expected, response.text
    if expected == 503:
        assert response.json()["detail"]["reason"] == "unsupported_structure"
        return
    with (
        pymupdf.open(stream=raw, filetype="pdf") as source,
        pymupdf.open(stream=response.content, filetype="pdf") as copied,
    ):
        assert len(copied) == 1 and not copied[0].get_links()
        for scale in (1, 1.5):
            before = source[1].get_pixmap(matrix=pymupdf.Matrix(scale, scale), annots=True)
            after = copied[0].get_pixmap(matrix=pymupdf.Matrix(scale, scale), annots=True)
            assert (after.width, after.height, after.samples) == (
                before.width,
                before.height,
                before.samples,
            )


def test_slow_responses_hold_slots_until_artifacts_are_closed(files, env):
    _, file = published(files)
    route = page_route(files)
    request = Request(
        dict(
            type="http",
            method="GET",
            path=target(file),
            scheme="https",
            server=("workbench.sage.org.ai", 443),
            query_string=urlencode(context(files, file)).encode(),
            app=files[0].app,
            headers=[
                (k.lower().encode(), v.encode()) for k, v in harness.harness.headers(env).items()
            ],
        )
    )

    async def exercise():
        responses = []
        try:
            for _ in range(2):
                responses.append(
                    await route.endpoint(file["fileId"], "2", request, env.members[OWNER])
                )
            with pytest.raises(HTTPException) as error:
                await route.endpoint(file["fileId"], "2", request, env.members[OWNER])
            assert error.value.status_code == 503 and error.value.detail["reason"] == "busy"
        finally:
            for response in responses:
                # Covers a response abandoned before its body iterator even starts.
                await response.background()

    asyncio.run(exercise())
    assert files[0].get(target(file), params=context(files, file)).status_code == 200


def test_cancelled_request_keeps_worker_source_fd_valid_and_discards_output(
    files, env, monkeypatch
):
    _, file = published(files)
    route = page_route(files)
    request = Request(
        dict(
            type="http",
            method="GET",
            path=target(file),
            scheme="https",
            server=("workbench.sage.org.ai", 443),
            query_string=urlencode(context(files, file)).encode(),
            app=files[0].app,
            headers=[
                (k.lower().encode(), v.encode()) for k, v in harness.harness.headers(env).items()
            ],
        )
    )
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    failures = []
    real = api.extract_page

    def delayed(descriptor, *args, **kwargs):
        started.set()
        try:
            assert release.wait(5)
            assert os.fstat(descriptor).st_size == file["byteLength"]
            return real(descriptor, *args, **kwargs)
        except BaseException as error:
            failures.append(error)
            raise
        finally:
            done.set()

    monkeypatch.setattr(api, "extract_page", delayed)

    async def exercise():
        task = asyncio.create_task(route.endpoint(file["fileId"], "2", request, env.members[OWNER]))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        assert await asyncio.to_thread(done.wait, 5)
        await asyncio.sleep(0)

    asyncio.run(exercise())
    assert not failures
    acquired = 0
    try:
        for _ in range(2):
            assert page_transport._PAGE_SLOTS.acquire(blocking=False)
            acquired += 1
    finally:
        for _ in range(acquired):
            page_transport._PAGE_SLOTS.release()
