"""Actual metered requests: invalid retrieval links and complete compact file input."""

import json

import pytest
import test_fulltext_paragraph_answers as full
import test_local_files as h

env, files, no_network, pdf_samples = h.env, h.files, h.no_network, h.pdf_samples

BAD_LINKS = [
    "javascript:alert(1)",
    "data:text/plain,unsafe",
    "https://user:password@example.test/paper",
    "https://user%3Apassword@example.test/paper",
    "https://127.0.0.1/paper",
    "https://localhost/paper",
    "https://example.test:99999/paper",
    "https://example.test/a%0ab",
]


def catalog_row(url, index):
    return dict(
        resourceId=f"public-row-{index}",
        version="v1",
        day="2026-12-09",
        title="Evidence",
        text="Public evidence supplied this turn.",
        url=url,
        reportUrl="/#/reports/2026-12-09",
        score=1,
    )


@pytest.mark.parametrize("style", ["links", "catalog"])
@pytest.mark.parametrize("with_file", [False, True])
def test_invalid_public_items_do_not_abort_valid_answer(files, style, with_file):
    selected = [h.ready(files)] if with_file else []
    rows = [dict(text="Usable public evidence", url="https://example.test/valid")] + [
        dict(text="INVALID_SOURCE_TEXT", url=url) for url in BAD_LINKS
    ]
    if style == "catalog":
        rows = dict(results=[catalog_row(row["url"], i) for i, row in enumerate(rows)], coverage={})
    files[3].public_source_resolver = None
    files[3].public_daily_provider = lambda query: rows
    sent = []

    def supplier(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        sent.append(data)
        assert "INVALID_SOURCE_TEXT" not in request.content.decode()
        assert not any(url in request.content.decode() for url in BAD_LINKS)
        source = next(
            x["sourceId"]
            for x in data["sourceCatalog"]
            if x.get("url") == "https://example.test/valid"
        )
        return full.response(
            json.dumps(
                dict(paragraphs=[dict(text="Valid evidence remains usable.", sources=[source])])
            )
        )

    client = full.model(files, supplier)
    try:
        events, status, messages = full.ask(files, selected, "查询公开资料“evidence”。")
        assert status["state"] == "completed", events.text
        assert len(sent) == 1
        assert messages[0]["paragraphs"][0]["citations"][0]["url"] == "https://example.test/valid"
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("style", ["links", "catalog"])
def test_all_invalid_public_links_follow_empty_result_behavior(files, style):
    rows = [dict(text="INVALID_SOURCE_TEXT", url=url) for url in BAD_LINKS]
    if style == "catalog":
        rows = dict(results=[catalog_row(row["url"], i) for i, row in enumerate(rows)], coverage={})
    files[3].public_source_resolver = None
    files[3].public_daily_provider = lambda query: rows
    sent = []

    def supplier(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        sent.append(data)
        assert not data["sourceCatalog"]
        assert "INVALID_SOURCE_TEXT" not in request.content.decode()
        return full.response('{"paragraphs":[{"text":"No usable public evidence.","sources":[]}]}')

    client = full.model(files, supplier)
    try:
        events, status, messages = full.ask(files, [], "查询公开资料“evidence”。")
        assert status["state"] == "completed", events.text
        assert len(sent) == 1 and not messages[0]["citations"]
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("kind", ["pdf", "text"])
def test_compact_input_retains_complete_positions_states_and_gaps(kind):
    from research_workbench.local_files.model_context import compact_files

    if kind == "pdf":
        loc = dict(
            kind="pdf",
            page=1,
            bbox=[1.125, 2, 30, 40],
            pageWidth=612,
            pageHeight=792,
            rotation=90,
            charStart=0,
            charEnd=9,
        )
    else:
        loc = dict(
            kind="text",
            lineStart=2,
            lineEnd=3,
            paragraph=1,
            charStart=0,
            charEnd=9,
            heading="Header",
        )
    gap = dict(
        loc,
        code="vision_unconfigured",
        category="configuration",
        message="Repeated internal diagnostic.",
        retryable=True,
    )
    if kind == "pdf":
        gap["regionBBox"] = [0, 0, 100, 100]
    file = dict(
        fileId="PRIVATE_FILE_UUID",
        filename="input.pdf" if kind == "pdf" else "input.md",
        parseVersion="v3",
        coverage=dict(
            totalPages=1 if kind == "pdf" else 0,
            usablePages=[1] if kind == "pdf" else [],
            missing=[gap, gap],
            issues=[gap],
            regions=[loc],
            metrics=dict(ocrCalls=2),
            parserVersion="internal-parser",
        ),
        segments=[
            dict(
                resourceId="PRIVATE_NODE_UUID",
                citationSourceId="S1",
                text="Exact 😀 original text.",
                location=loc,
                representation="ocr",
                aiReviewed=False,
            ),
            dict(
                resourceId="PRIVATE_NODE_UUID_2",
                citationSourceId="S2",
                text="Exact image description.",
                location=loc,
                representation="visual_description",
                aiReviewed=True,
            ),
        ],
    )
    compact = compact_files([file])[0]
    assert compact["version"] == "v3"
    assert [row[0] for row in compact["segments"]] == ["S1", "S2"]
    assert [row[4] for row in compact["segments"]] == [row["text"] for row in file["segments"]]
    assert [(row[2], row[3]) for row in compact["segments"]] == [
        ("ocr", False),
        ("visual_description", True),
    ]
    assert all(full.wire_position(compact, row[1]) == loc for row in compact["segments"])
    assert sum(len(group[2]) for group in compact["coverage"]["gaps"]) == 2
    assert full.wire_position(compact, compact["coverage"]["gaps"][0][2][0]) == loc
    if kind == "pdf":
        assert len(compact["pages"]) == 1
        region = full.wire_position(compact, compact["coverage"]["gaps"][0][1])
        assert region["bbox"] == [0, 0, 100, 100]
    serialized = json.dumps(compact)
    assert "PRIVATE_" not in serialized
    assert "Repeated internal diagnostic" not in serialized
    assert "internal-parser" not in serialized


def test_compact_positions_preserve_unusual_fields_and_inconsistent_page_geometry():
    from research_workbench.local_files.model_context import PositionTable

    table = PositionTable("pdf")
    first = dict(kind="pdf", page=1, bbox=[1, 2, 3, 4], pageWidth=612, pageHeight=792, rotation=0)
    second = dict(first, pageWidth=900, customPosition="retained")
    one, two = table.pack(first), table.pack(second)
    file = dict(positionKind="pdf", pages=[[p, *dims] for p, dims in table.pages.items()])
    assert full.wire_position(file, one) == first
    assert full.wire_position(file, two) == second
    unknown = dict(kind="other", index=3)
    assert table.pack(unknown) == unknown
    assert table.pack({"page": 2}) == {"page": 2}


@pytest.mark.parametrize(
    "url", ["http://example.test/source", "https://example.test:8443/source?q=one-two"]
)
def test_existing_safe_url_policy_is_preserved(url):
    from research_workbench.agent_runtime.engine import public_url_or_none

    assert public_url_or_none(url) == url


def test_url_filter_does_not_hide_source_authorization_failure(files, env):
    from research_workbench.agent_runtime.sse import AgentRuntimeError

    source = h.harness.add_report(env)
    with env.kb.transaction(h.OWNER) as db:
        db.execute(
            "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (env.clock() - 1, source)
        )
    files[3].public_daily_provider = lambda query: [
        dict(text="MUST_NOT_SEND", url="https://example.test/allowed", source_ids=[source])
    ]
    context, _ = h.harness.context_for(env, files[3], session=files[-1])
    with pytest.raises(AgentRuntimeError):
        files[0].portal.call(files[3].skills.public_daily_search, context, "question")


def test_duplicate_coverage_is_removed_only_for_complete_selected_versions():
    from research_workbench.local_files.model_context import without_duplicate_coverage

    data = dict(
        sources=[
            dict(
                result=dict(
                    fileCoverage=[dict(fileId="selected"), dict(fileId="other")],
                    coverageNotice="scope",
                )
            )
        ],
        selectedFiles=[dict(fileId="selected", coverage=dict(missing=["exact gap"]))],
    )
    clean = without_duplicate_coverage(data, {"selected"})
    assert clean["sources"][0]["result"]["fileCoverage"] == [dict(fileId="other")]
    assert clean["selectedFiles"] == data["selectedFiles"]
    empty = without_duplicate_coverage(
        dict(fileCoverage=[dict(fileId="selected")], coverageNotice="duplicate"), {"selected"}
    )
    assert empty == {}


def test_invalid_link_filter_does_not_swallow_other_runtime_failures(monkeypatch):
    from research_workbench.agent_runtime import engine
    from research_workbench.agent_runtime.sse import AgentRuntimeError, fail

    def unavailable(value):
        raise fail("provider_unavailable")

    monkeypatch.setattr(engine, "public_url", unavailable)
    with pytest.raises(AgentRuntimeError) as error:
        engine.public_url_or_none("https://example.test/source")
    assert error.value.code == "provider_unavailable"
