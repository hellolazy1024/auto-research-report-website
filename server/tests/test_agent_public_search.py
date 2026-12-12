"""Actual sealed publication search and Agent citations, without network/models."""

import hashlib
import importlib
import json
from types import SimpleNamespace

import pytest
import test_phase2b_fault_matrix_e2e as matrix
import test_public_content_source as public

from research_workbench.public_content_search import search_publications
from research_workbench.public_content_source import PublicSourceResolver, SourceResolutionError

templates, worlds = matrix.templates, matrix.worlds


def write_publication(publication, path, document):
    raw = json.dumps(document, ensure_ascii=False).encode()
    destination = publication.directory / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    publication.files[path] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    return hashlib.sha256(raw).hexdigest()


def add_topic_page(publication, *, route="/topics/sample?view=analysis", text="独有专题检索词 😀"):
    document = {
        "page": "topics-sample",
        "route": route,
        "title": "专题剖析",
        "blocks": [
            {"text": text, "context": "机制"},
            {"text": "图像专属内容", "context": "图", "imageUrl": "https://example.org/image"},
        ],
    }
    version = hashlib.sha256(json.dumps(document, ensure_ascii=False).encode()).hexdigest()
    path = f"feedback-pages/documents/{version}.json"
    write_publication(publication, path, document)
    write_publication(publication, "feedback-pages/index.json", {route: version})
    return document, version, path


@pytest.fixture
def publication(tmp_path):
    files = {}
    documents = {
        "word-reports/catalog.json": {
            "days": {public.GOLDEN["daily"]["day"]: {"current": public.GOLDEN["daily"]["sha256"]}}
        },
        "word-reports/topics.json": {
            "topics": [
                {
                    "id": "sample",
                    "title": "测试专题",
                    "report": {"version": public.GOLDEN["topic"]["version"]},
                }
            ]
        },
        f"word-reports/{public.GOLDEN['daily']['day']}/{public.GOLDEN['daily']['sha256']}/report.json": public.GOLDEN[
            "daily"
        ],
        f"word-reports/topic-reports/sample/{public.GOLDEN['topic']['version']}/report.json": public.GOLDEN[
            "topic"
        ],
    }
    for path, document in documents.items():
        raw = json.dumps(document, ensure_ascii=False).encode()
        destination = tmp_path / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        files[path] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    return SimpleNamespace(directory=tmp_path, files=files)


def test_daily_and_topic_matches_have_replayable_exact_coordinates(publication):
    resolver = PublicSourceResolver(publication)
    result = search_publications(resolver, "重复")
    assert result["scannedDocuments"] == 2
    assert {row["target"]["dailyReportId"].split(":")[0] for row in result["results"]} == {
        "daily",
        "topic",
    }
    for row in result["results"]:
        assert resolver.resolve(row["target"])["highlightText"] == row["text"]
    assert not result["truncated"]


def test_unavailable_corrupt_and_empty_are_distinct(publication):
    with pytest.raises(SourceResolutionError):
        search_publications(PublicSourceResolver(), "重复")
    assert (
        search_publications(PublicSourceResolver(publication), "no-matching-technical-token")[
            "results"
        ]
        == []
    )
    (publication.directory / "word-reports/catalog.json").write_text("{}")
    with pytest.raises(SourceResolutionError, match="artifact_mismatch|source_unavailable"):
        search_publications(PublicSourceResolver(publication), "重复")


def test_scanning_limit_is_reported_instead_of_false_global_zero(publication, monkeypatch):
    module = importlib.import_module("research_workbench.public_content_search")
    monkeypatch.setattr(module, "MAX_DOCUMENTS", 1)
    result = search_publications(PublicSourceResolver(publication), "普通段落")
    assert result["results"] == [] and result["truncated"]
    assert result["scannedDocuments"] == 1 and result["totalDocuments"] == 2


def configure(worlds, publication, monkeypatch):
    module = importlib.import_module("research_workbench.app")
    monkeypatch.setattr(
        module,
        "PublicSourceResolver",
        lambda _static, *, live_manager: PublicSourceResolver(
            publication, live_manager=live_manager
        ),
    )
    return worlds()


def test_real_agent_returns_verified_public_citations(worlds, publication, monkeypatch):
    world = configure(worlds, publication, monkeypatch)
    _, response = world.run_turn("@检索公开资料 重复")
    events = matrix.frames(response.content)
    citations = [event["payload"] for event in events if "citationId" in event["payload"]]
    assert len(citations) == 2
    assert all(
        citation["publicTarget"]["anchor"].startswith("pub-sel:v1?") for citation in citations
    )
    assert "未调用回答模型" in response.text


def test_publication_changed_during_generation_cannot_stream_old_answer(
    worlds, publication, monkeypatch
):
    world = configure(worlds, publication, monkeypatch)

    def answer(**kwargs):
        result = kwargs["evidence"].data["results"][0]
        source = result["target"]["dailyReportId"]
        kind, key, version = public.parse_source_identity(source)
        folder = key if kind == "daily" else f"topic-reports/{key}"
        (publication.directory / f"word-reports/{folder}/{version}/report.json").write_text(
            "changed"
        )
        return "STALE_PUBLIC_SEARCH_MUST_NOT_STREAM"

    world.runtime.answer_generator = answer
    turn = world.reserve("重复", tool="public_daily_search")
    response = world.request("GET", turn["eventsUrl"])
    assert "STALE_PUBLIC_SEARCH_MUST_NOT_STREAM" not in response.text
    assert (
        world.private_rows("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],))[0][
            "state"
        ]
        == "failed"
    )


def test_completed_public_answer_is_redacted_when_its_source_becomes_unavailable(
    worlds, publication, monkeypatch
):
    world = configure(worlds, publication, monkeypatch)
    turn, _ = world.run_turn("@检索公开资料 重复")
    path = f"/api/agent/sessions/{turn['sessionId']}"
    before = world.request("GET", path).json()
    assert any(m["role"] == "assistant" and m["body"] for m in before["messages"])
    source_path = (
        publication.directory
        / f"word-reports/topic-reports/sample/{public.GOLDEN['topic']['version']}/report.json"
    )
    source_path.write_text("changed")
    after = world.request("GET", path).json()
    answers = [m for m in after["messages"] if m["role"] == "assistant"]
    assert answers and all(m["sourceRedacted"] and not m["body"] for m in answers)
    world.runtime.states.clear()  # Recreate turn state as on a different worker.
    replay = world.request("GET", turn["eventsUrl"])
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "stream_resume_unavailable"


def test_public_provenance_respects_settings_without_retaining_another_text_copy(
    worlds, publication, monkeypatch
):
    world = configure(worlds, publication, monkeypatch)
    turn, _ = world.run_turn("@检索公开资料 重复")
    sources = world.private_rows("SELECT * FROM kb_sources WHERE source_key LIKE 'sealed-public:%'")
    assert sources
    assert all(set(json.loads(row["source_id"])) == {"dailyReportId", "anchor"} for row in sources)
    settings = world.request(
        "PATCH",
        f"/api/agent/projects/{world.study['id']}/settings",
        json={"use_public_daily": False},
    )
    assert settings.status_code == 200 and settings.json()["use_public_daily"] is False
    after = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    answers = [m for m in after["messages"] if m["role"] == "assistant"]
    assert answers and all(m["sourceRedacted"] and not m["body"] for m in answers)


def test_archived_topic_text_is_searchable_replayable_and_not_an_image(publication):
    _, version, _ = add_topic_page(publication)
    resolver = PublicSourceResolver(publication)
    page = search_publications(resolver, "独有专题检索词")
    assert page["scannedDocuments"] == page["totalDocuments"] == 3
    assert len(page["results"]) == 1
    item = page["results"][0]
    assert item["target"]["dailyReportId"] == f"page:topics-sample@{version}"
    assert resolver.resolve(item["target"])["highlightText"] == item["text"]
    assert not search_publications(resolver, "图像专属内容")["results"]


def test_only_current_topic_snapshots_are_discovered(publication):
    _, _, old_path = add_topic_page(publication, text="olduniquetoken")
    add_topic_page(publication, text="currentuniquetoken")
    assert (publication.directory / old_path).exists()
    resolver = PublicSourceResolver(publication)
    assert not search_publications(resolver, "olduniquetoken")["results"]
    assert search_publications(resolver, "currentuniquetoken")["results"]
    add_topic_page(publication, route="/research/private", text="privatetoken")
    assert not search_publications(resolver, "privatetoken")["results"]


def test_missing_or_changed_topic_archive_is_not_reported_as_no_matches(publication):
    _, _, path = add_topic_page(publication)
    (publication.directory / path).write_text("broken")
    with pytest.raises(SourceResolutionError):
        search_publications(PublicSourceResolver(publication), "独有专题检索词")


def test_registered_topic_aliases_share_one_canonical_snapshot(publication):
    document, version, _ = add_topic_page(publication)
    alias = "/topics/sample?view=aaa-alias"
    write_publication(
        publication, "feedback-pages/index.json", {alias: version, document["route"]: version}
    )
    page = search_publications(PublicSourceResolver(publication), "独有专题检索词")
    assert page["totalDocuments"] == 3 and len(page["results"]) == 1
    # An unregistered canonical destination cannot be silently trusted.
    write_publication(publication, "feedback-pages/index.json", {alias: version})
    with pytest.raises(SourceResolutionError, match="version_mismatch"):
        search_publications(PublicSourceResolver(publication), "独有专题检索词")


def test_topic_scan_shares_limits_and_is_not_starved_by_reports(publication, monkeypatch):
    add_topic_page(publication)
    module = importlib.import_module("research_workbench.public_content_search")
    monkeypatch.setattr(module, "MAX_DOCUMENTS", 2)
    page = search_publications(PublicSourceResolver(publication), "独有专题检索词")
    assert page["results"] and page["truncated"]
    assert page["scannedDocuments"] == 2 and page["totalDocuments"] == 3


def test_real_agent_topic_selection_and_search_revalidate_archived_evidence(
    worlds, publication, monkeypatch
):
    _, _, path = add_topic_page(publication)
    resolver = PublicSourceResolver(publication)
    item = search_publications(resolver, "独有专题检索词")["results"][0]
    world = configure(worlds, publication, monkeypatch)
    chip = dict(id="topic-page", kind="public_selection", label="专题选文", **item["target"])
    turn, response = world.run_turn("@检索公开资料 独有专题检索词", references=[chip])
    assert "独有专题检索词" in response.text and "未调用回答模型" in response.text
    citations = [
        e["payload"] for e in matrix.frames(response.content) if "citationId" in e["payload"]
    ]
    assert any(c["publicTarget"] == item["target"] for c in citations)
    (publication.directory / path).write_text("changed")
    history = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    answers = [m for m in history["messages"] if m["role"] == "assistant"]
    assert answers and all(m["sourceRedacted"] and not m["body"] for m in answers)
