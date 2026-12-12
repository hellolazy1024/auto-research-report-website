"""Shared Golden projection plus sealed-source and real Notes HTTP checks."""

import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import test_notes_memory_and_rbac_api as harness
import test_phase2b_fault_matrix_e2e as matrix

from research_workbench.public_content_source import (
    PublicSourceResolver,
    SourceResolutionError,
    decode_public_anchor,
    parse_source_identity,
    project_daily,
    project_topic,
    resolve_document,
)
from research_workbench.report_release import SafeDirectory

GOLDEN = json.loads(
    (
        Path(__file__).resolve().parents[2] / "docs/contracts/public-content-selection/golden.json"
    ).read_text(encoding="utf-8")
)
api_factory = harness.api_factory
database_factory = harness.database_factory
database_templates = harness.database_templates
python_signer = harness.python_signer
templates = matrix.templates
worlds = matrix.worlds


def identity(kind):
    doc = GOLDEN[kind]
    return (
        f"daily:{doc['day']}@{doc['sha256']}"
        if kind == "daily"
        else f"topic:sample@{doc['version']}"
    )


def anchor(pointer, start, end):
    return f"pub-sel:v1?ptr={quote(pointer, safe='')}&s={start}&e={end}"


def test_shared_projections():
    assert project_daily(GOLDEN["daily"]) == GOLDEN["dailyBlocks"]
    assert project_topic(GOLDEN["topic"]) == GOLDEN["topicBlocks"]


@pytest.mark.parametrize("value", GOLDEN["invalidAnchors"])
def test_shared_invalid_anchors(value):
    with pytest.raises(SourceResolutionError):
        decode_public_anchor(value)


@pytest.mark.parametrize("value", GOLDEN["invalidSources"])
def test_shared_invalid_sources(value):
    with pytest.raises(SourceResolutionError):
        parse_source_identity(value)


@pytest.mark.parametrize("row", GOLDEN["selections"])
def test_shared_positions(row):
    result = resolve_document(
        identity(row["kind"]),
        anchor(row["pointer"], row["start"], row["end"]),
        GOLDEN[row["kind"]],
        row["exact"],
    )
    assert result["highlightText"] == row["exact"]


@pytest.mark.parametrize("row", GOLDEN["ranges"])
def test_multi_paragraph_ranges(row):
    first, last = quote(row["first"], safe=""), quote(row["last"], safe="")

    def resolve(a, start, b, end, exact=None):
        anchor = f"pub-sel:v2?ptr={a}&s={start}&to={b}&e={end}"
        return resolve_document(identity(row["kind"]), anchor, GOLDEN[row["kind"]], exact)

    snapshot = resolve(first, row["start"], last, row["end"], row["exact"])
    assert snapshot["endBlockPointer"] == row["last"]
    assert snapshot["highlightText"] == row["exact"]
    for a, start, b, end, exact in [
        (last, 0, first, 1, None),
        (first, 999, last, 1, None),
        (first, 0, last, 999, None),
        (first, row["start"], last, row["end"], "省略中间段"),
    ]:
        with pytest.raises(SourceResolutionError):
            resolve(a, start, b, end, exact)


@pytest.mark.parametrize(
    "suffix", ["&pre=secret", "&suf=secret", "&exact=secret", "&s=2", "&unknown=1", "\n"]
)
def test_opaque_or_context_anchors_rejected(suffix):
    with pytest.raises(SourceResolutionError):
        decode_public_anchor(anchor("/abstract", 0, 1) + suffix)


@pytest.mark.parametrize(
    "source", ["daily:2026-12-02", "topic:../private@" + "a" * 64, "daily:2026-02-30@" + "a" * 64]
)
def test_invalid_sources(source):
    with pytest.raises(SourceResolutionError):
        parse_source_identity(source)


@pytest.fixture
def sealed(tmp_path):
    folder = tmp_path / "site"
    path = f"word-reports/{GOLDEN['daily']['day']}/{GOLDEN['daily']['sha256']}/report.json"
    file = folder / path
    file.parent.mkdir(parents=True)
    raw = json.dumps(GOLDEN["daily"], ensure_ascii=False).encode()
    file.write_bytes(raw)
    static = SimpleNamespace(
        directory=folder,
        files={path: {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}},
    )
    target = {
        "dailyReportId": identity("daily"),
        "anchor": anchor("/sections/0/blocks/1/paragraphs/0", 1, 2),
    }
    return PublicSourceResolver(static), target, file, static


@pytest.mark.parametrize(
    "artifact",
    sorted((Path(__file__).resolve().parents[2] / "public/analysis-text").glob("*/*.json")),
    ids=lambda artifact: artifact.parent.name + "-" + artifact.stem[:8],
)
def test_published_analysis_uses_website_snapshot_even_with_live_reports(tmp_path, artifact):
    topic = artifact.parent.name
    version = artifact.stem
    path = f"analysis-text/{topic}/{version}.json"
    raw = artifact.read_bytes()
    quote = json.loads(raw)["sections"][0]["groups"][2]["paragraphs"][0][:12]
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    file.write_bytes(raw)
    metadata = {"sha256": version, "size": len(raw)}
    static = SimpleNamespace(directory=tmp_path, files={path: metadata})
    resolver = PublicSourceResolver(static, live_manager=lambda: pytest.fail("expected website"))
    target = {
        "dailyReportId": f"topic:{topic}@{version}",
        "anchor": anchor("/analysis/0/2/0", 0, 12),
    }
    assert resolver.resolve(target, quote)["highlightText"] == quote
    with pytest.raises(SourceResolutionError, match="quote_mismatch"):
        resolver.resolve(target, "另一段原文")
    file.write_bytes(raw + b" ")
    metadata.update(size=len(raw) + 1, sha256=hashlib.sha256(raw + b" ").hexdigest())
    with pytest.raises(SourceResolutionError, match="artifact_mismatch"):
        resolver.resolve(target, quote)


def test_sealed_artifact_and_tampering(sealed):
    resolver, target, file, _ = sealed
    assert resolver.resolve(target, "😀")["highlightText"] == "😀"
    for text in ("伪造", "", "重复"):
        with pytest.raises(SourceResolutionError, match="quote_mismatch"):
            resolver.resolve(target, text)
    with pytest.raises(SourceResolutionError):
        resolver.resolve({**target, "anchor": anchor("/intro/0", 0, 999)})
    file.write_bytes(file.read_bytes().replace(b"counts", b"countS"))
    with pytest.raises(SourceResolutionError, match="artifact_mismatch"):
        resolver.resolve(target)


def test_snapshot_lease_released_on_success_and_failure(sealed):
    _, target, _, static = sealed
    with SafeDirectory(static.directory) as root:
        released = []
        snapshot = SimpleNamespace(
            files=static.files, root=root, release=lambda: released.append(True)
        )
        resolver = PublicSourceResolver(
            live_manager=lambda: SimpleNamespace(acquire=lambda: snapshot)
        )
        assert resolver.resolve(target)["highlightText"] == "😀"
        with pytest.raises(SourceResolutionError):
            resolver.resolve(target, "伪造")
        assert len(released) == 2


@pytest.fixture
def public_api(monkeypatch, sealed, api_factory):
    resolver, target, _, _ = sealed
    original = harness.build_agent_notes_router

    def configured_router(**kwargs):
        router = original(**kwargs)
        router.service.public_source_resolver = resolver
        return router

    monkeypatch.setattr(harness, "build_agent_notes_router", configured_router)
    api = api_factory()
    return api, target


def test_real_notes_roundtrip_isolation_and_permanent_delete(public_api):
    api, target = public_api
    event = harness.note_event(target=target, highlightText="😀")
    path = harness.item_path()
    created = api.request("PUT", path, json=event, headers={"Idempotency-Key": "public-create"})
    assert created.status_code == 200, created.text
    assert (
        api.request("PUT", path, json=event, headers={"Idempotency-Key": "public-create"}).json()
        == created.json()
    )
    fetched = api.request("GET", path)
    assert fetched.status_code == 200
    assert "😀" in fetched.text and target["anchor"] in fetched.text
    assert api.request("GET", path, owner=harness.OTHER).status_code == 404
    deleted = api.request(
        "DELETE", path, headers={"Idempotency-Key": "public-delete", "X-Note-Version": "2"}
    )
    assert deleted.status_code == 200
    assert api.request("GET", path).status_code == 404
    event["version"] = 3
    assert (
        api.request(
            "PUT", path, json=event, headers={"Idempotency-Key": "public-restore"}
        ).status_code
        == 410
    )


def test_public_resolve_route_and_forged_write(public_api):
    api, target = public_api
    resolved = api.request("GET", "/api/notes/v1/public-source", params=target)
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["highlightText"] == "😀"
    assert "no-store" in resolved.headers["cache-control"]
    assert api.client.get("/api/notes/v1/public-source", params=target).status_code == 401
    event = harness.note_event(target=target, highlightText="伪造")
    assert (
        api.request(
            "PUT", harness.item_path(), json=event, headers={"Idempotency-Key": "forged"}
        ).status_code
        == 422
    )
    assert api.request("GET", harness.item_path()).status_code == 404


def test_signed_batch_cannot_bypass_public_source_validation(public_api):
    api, target = public_api
    response = api.batch(
        [
            harness.note_event("valid-public", target=target, highlightText="😀"),
            harness.note_event("forged-public", target=target, highlightText="伪造"),
        ]
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    # Contract validation rejects the batch atomically, including earlier events.
    assert api.request("GET", harness.item_path("valid-public")).status_code == 404
    assert api.request("GET", harness.item_path("forged-public")).status_code == 404


def test_origin_csrf_and_viewer_still_apply(public_api):
    api, target = public_api
    event = harness.note_event(target=target, highlightText="😀")
    headers = api.headers(csrf=False)
    headers["Idempotency-Key"] = "missing-csrf"
    assert api.client.put(harness.item_path(), json=event, headers=headers).status_code == 403
    assert (
        api.request(
            "PUT",
            harness.item_path(),
            json=event,
            headers={"Origin": "https://evil.example", "Idempotency-Key": "bad-origin"},
        ).status_code
        == 403
    )
    api.role("viewer")
    api.login()
    assert (
        api.request(
            "PUT",
            harness.item_path(),
            json=event,
            headers={"Idempotency-Key": "viewer-write"},
        ).status_code
        == 403
    )
    assert api.request("GET", "/api/notes/v1/public-source", params=target).status_code == 200


def test_public_page_media_and_table_context_are_pinned_to_sealed_bytes(tmp_path):
    pixels = b"archived graphic"
    image_hash = hashlib.sha256(pixels).hexdigest()
    document = {
        "page": "home",
        "title": "首页",
        "route": "/",
        "blocks": [
            {"text": "统计图", "context": "趋势", "media": image_hash},
            {"text": "80", "context": "吞吐 · GPU · 速率"},
        ],
    }
    raw = json.dumps(document, ensure_ascii=False).encode()
    version = hashlib.sha256(raw).hexdigest()
    path = f"feedback-pages/documents/{version}.json"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    file.write_bytes(raw)
    metadata = {"size": len(raw), "sha256": version}
    image_path = f"feedback-pages/media/{image_hash}.png"
    image = tmp_path / image_path
    image.parent.mkdir(parents=True)
    image.write_bytes(pixels)
    files = {path: metadata, image_path: {"sha256": image_hash, "size": len(pixels)}}
    resolver = PublicSourceResolver(SimpleNamespace(directory=tmp_path, files=files))
    target = {"dailyReportId": f"page:home@{version}", "anchor": anchor("/blocks/0", 0, 3)}
    result = resolver.resolve(target, "统计图")
    assert (result["media"], result["pageTitle"]) == (image_hash, "首页")
    result = resolver.resolve({**target, "anchor": anchor("/blocks/1", 0, 2)}, "80")
    assert result["context"] == "吞吐 · GPU · 速率"
    assert "media" not in result
    image.write_bytes(b"X" * len(pixels))
    with pytest.raises(SourceResolutionError, match="artifact_mismatch"):
        resolver.resolve(target)
    image.write_bytes(pixels)
    with pytest.raises(SourceResolutionError, match="quote_mismatch"):
        resolver.resolve(target, "另一图")
    with pytest.raises(SourceResolutionError, match="version_mismatch"):
        resolver.resolve({**target, "dailyReportId": f"page:topics@{version}"})
    file.write_bytes(raw + b" ")
    metadata.update(size=len(raw) + 1, sha256=hashlib.sha256(raw + b" ").hexdigest())
    with pytest.raises(SourceResolutionError, match="artifact_mismatch"):
        resolver.resolve(target)


def test_edited_page_resolves_each_quote_only_in_its_published_version(tmp_path):
    folder = tmp_path / "feedback-pages" / "documents"
    folder.mkdir(parents=True)
    files = {}
    targets = []
    route = "/topics/feedback-acceptance"
    for text in ("首版结论", "修订结论"):
        document = {
            "page": "topics-feedback-acceptance",
            "route": route,
            "title": "专题",
            "blocks": [{"text": text, "context": "专题"}],
        }
        raw = json.dumps(document, ensure_ascii=False).encode()
        version = hashlib.sha256(raw).hexdigest()
        path = folder / f"{version}.json"
        path.write_bytes(raw)
        files[path.relative_to(tmp_path).as_posix()] = {"sha256": version, "size": len(raw)}
        (folder.parent / "index.json").write_text(json.dumps({route: version}), encoding="utf-8")
        targets.append(
            {
                "dailyReportId": f"page:topics-feedback-acceptance@{version}",
                "anchor": anchor("/blocks/0", 0, 4),
            }
        )

    resolver = PublicSourceResolver(SimpleNamespace(directory=tmp_path, files=files))
    for target, excerpt in zip(targets, ("首版结论", "修订结论"), strict=True):
        assert resolver.resolve(target, excerpt)["highlightText"] == excerpt
    with pytest.raises(SourceResolutionError, match="quote_mismatch"):
        resolver.resolve(targets[0], "修订结论")


@pytest.mark.parametrize(
    ("route", "eligible"),
    [
        ("/topics/demo?view=analysis", True),
        ("/reports/2026-10-23", True),
        ("/", False),
        ("/topics", False),
        ("/contributors", False),
        ("/group-mods/demo", False),
    ],
)
def test_generation_material_requires_a_report_view_and_text(tmp_path, route, eligible):
    key = route.split("?")[0].strip("/").replace("/", "-") or "home"
    doc = {
        "page": key,
        "route": route,
        "title": "标题",
        "blocks": [
            {"text": "正文", "context": "段落"},
            {"text": "图", "context": "图注", "fingerprint": "abc"},
        ],
    }
    raw = json.dumps(doc).encode()
    version = hashlib.sha256(raw).hexdigest()
    path = f"feedback-pages/documents/{version}.json"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    file.write_bytes(raw)
    resolver = PublicSourceResolver(
        SimpleNamespace(directory=tmp_path, files={path: {"size": len(raw), "sha256": version}})
    )
    target = {"dailyReportId": f"page:{key}@{version}", "anchor": anchor("/blocks/0", 0, 2)}
    if eligible:
        assert resolver.resolve(target, "正文", for_generation=True)["highlightText"] == "正文"
    else:
        with pytest.raises(SourceResolutionError, match="not_report_body"):
            resolver.resolve(target, for_generation=True)
    with pytest.raises(SourceResolutionError, match="not_report_body"):
        resolver.resolve({**target, "anchor": anchor("/blocks/1", 0, 1)}, for_generation=True)


def test_composed_app_keeps_public_resolver_and_phase2d_services(worlds, sealed, monkeypatch):
    """Exercise the merge boundary through real app composition, auth and SQLite."""
    _, target, _, static = sealed
    app_module = importlib.import_module("research_workbench.app")
    # Supply a sealed public artifact without a full frontend build. Routing,
    # resolver, authentication, Notes transactions and workers remain real.
    monkeypatch.setattr(
        app_module,
        "PublicSourceResolver",
        lambda _static, *, live_manager: PublicSourceResolver(static, live_manager=live_manager),
    )
    api = worlds()
    response = api.request("GET", "/api/notes/v1/public-source", params=target)
    assert response.status_code == 200, response.text
    assert response.json()["highlightText"] == "😀"
    assert api.app.state.agent_outbox_worker is not None
    event = harness.note_event("composed-public", target=target, highlightText="😀")
    created = api.request(
        "PUT",
        harness.item_path("composed-public"),
        json=event,
        headers={"Idempotency-Key": "composed-public"},
    )
    assert created.status_code == 200, created.text
    assert (
        api.request("GET", harness.item_path("composed-public"), owner=matrix.OTHER).status_code
        == 404
    )
    event["highlightText"] = "伪造"
    event["version"] = 2
    rejected = api.request(
        "PUT",
        harness.item_path("composed-public"),
        json=event,
        headers={"Idempotency-Key": "composed-forged"},
    )
    assert rejected.status_code == 422, rejected.text
