"""Real stores, normal turn/SSE routes, and the actual metered answer adapter."""

import json
from uuid import uuid4

import httpx
import pytest
import test_local_files as h

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.answer_paragraphs import ParagraphDecoder

env, files, no_network, pdf_samples = h.env, h.files, h.no_network, h.pdf_samples


def response(text):
    frames = [
        dict(choices=[dict(delta=dict(content=text[i : i + 7]))]) for i in range(0, len(text), 7)
    ]
    frames += [
        dict(choices=[dict(delta={}, finish_reason="stop")]),
        dict(
            choices=[],
            usage=dict(
                prompt_tokens=30,
                completion_tokens=20,
                opencode=dict(list_cost="0.0001", billing_source="go-plus"),
            ),
        ),
    ]
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content="".join("data: " + json.dumps(f) + "\n\n" for f in frames) + "data: [DONE]\n\n",
    )


def ask(
    files,
    selected,
    query="请概括这篇论文的主要方法。",
    extra_references=(),
    *,
    tool="auto_retrieval",
    arguments=None,
):
    client, _, _, _, session = files
    created = client.post(
        f"/api/agent/sessions/{session}/turns",
        json=dict(
            message=query,
            **(
                dict(tool=tool, arguments=arguments or dict(query=query, automatic=True))
                if tool
                else {}
            ),
            references=[
                dict(id=f["fileId"], kind="local_file", fileId=f["fileId"], label=f["filename"])
                for f in selected
            ]
            + list(extra_references),
        ),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert created.status_code == 201, created.text
    turn = created.json()
    events = client.get(turn["eventsUrl"])
    status = client.get("/api/agent/turns/" + turn["turnId"]).json()
    messages = client.get("/api/agent/sessions/" + session).json()["messages"]
    return (
        events,
        status,
        [m for m in messages if m["turnId"] == turn["turnId"] and m["role"] == "assistant"],
    )


def model(files, provider, **options):
    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key="synthetic-fulltext-key", **options),
        transport=httpx.MockTransport(provider),
    )
    files[3].answer_generator = build_answer_generator(client)
    return client


def first_source(data):
    files = data["evidence"].get("selectedFiles", [])
    return files[0]["segments"][0][0] if files else data["sourceCatalog"][0]["sourceId"]


def wire_position(file, position):
    if position is None or isinstance(position, dict):
        return position
    kind = file["positionKind"]
    keys = (
        ["page", "bbox", "charStart", "charEnd"]
        if kind == "pdf"
        else ["lineStart", "lineEnd", "paragraph", "charStart", "charEnd", "heading"]
    )
    result = {key: value for key, value in zip(keys, position) if value is not None}
    result["kind"] = kind
    if kind == "pdf":
        page = next((p for p in file.get("pages", []) if p[0] == result.get("page")), None)
        if page:
            result.update(
                {
                    key: value
                    for key, value in zip(["pageWidth", "pageHeight", "rotation"], page[1:])
                    if value is not None
                }
            )
    if len(position) > len(keys):
        result.update(position[len(keys)])
    return result


def inspect_wire_files(data, files):
    """Inspect actual wire positions against the runtime's server-only identity map."""
    runtime = files[3]
    active = [
        state for state in runtime.states.values() if getattr(state, "answer_source_catalog", None)
    ]
    assert len(active) == 1
    registry = active[0].answer_source_catalog
    expanded = []
    with files[1].kb.connection(h.OWNER) as db:
        for index, wire in enumerate(data["evidence"].get("selectedFiles", [])):
            assert wire["file"] == f"F{index + 1}"
            segments = []
            identities = set()
            for source, position, representation, reviewed, text in wire["segments"]:
                identity = registry[source]["resourceId"]
                row = db.execute(
                    "SELECT file_id,parse_version FROM local_file_locations WHERE node_id=?",
                    (identity,),
                ).fetchone()
                assert row is not None and row["parse_version"] == wire["version"]
                identities.add(row["file_id"])
                segments.append(
                    dict(
                        resourceId=identity,
                        citationSourceId=source,
                        text=text,
                        representation=representation,
                        aiReviewed=reviewed,
                        location=wire_position(wire, position),
                    )
                )
            assert len(identities) == 1
            expanded.append(
                dict(
                    fileId=identities.pop(),
                    parseVersion=wire["version"],
                    filename=wire["name"],
                    coverage=wire.get("coverage", {}),
                    segments=segments,
                )
            )
    return expanded


@pytest.mark.parametrize(
    "question",
    [
        "为什么 Key 按通道，Value 按 token？",
        "请概括这篇论文的主要方法。",
        "请概述这份 PDF 的研究动机、方法和实验结果。",
        "  请保留原问题的空白与换行。\n",
    ],
)
def test_selected_versions_reach_actual_request_complete_ordered_and_unrouted(files, question):
    one = h.ready(
        files,
        text="\n\n".join(
            f"POSITION_{i}: Unicode 内容 😀 and Key/Value experiment {i}." for i in range(35)
        ),
        filename="first.txt",
    )
    two = h.ready(
        files,
        text="UNRELATED_FIRST: sea water.\n\nUNRELATED_LAST: This file is selected too.",
        filename="second.md",
    )
    sent, request_bytes = [], []

    def provider(request):
        request_bytes.append(request.content)
        payload = json.loads(request.content)
        sent.append(payload)
        assert "rewrite keywords" not in payload["messages"][0]["content"]
        data = json.loads(payload["messages"][-1]["content"])
        assert data["query"] == question
        actual = inspect_wire_files(data, files)
        assert [f["fileId"] for f in actual] == [one["fileId"], two["fileId"]]
        with files[1].kb.connection(h.OWNER) as db:
            for selected, got in zip([one, two], actual):
                expected = db.execute(
                    "SELECT text,node_id FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal,location_id",
                    (selected["fileId"], selected["parseVersion"]),
                ).fetchall()
                assert [s["text"] for s in got["segments"]] == [r[0] for r in expected]
                assert [s["resourceId"] for s in got["segments"]] == [r[1] for r in expected]
        assert "POSITION_34" in actual[0]["segments"][-1]["text"]
        first = actual[0]["segments"][-1]["citationSourceId"]
        last = actual[1]["segments"][-1]["citationSourceId"]
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="引用末尾的真实方法。",
                            sources=[first, first, "invented", {"sourceId": first, "page": 999}],
                        ),
                        dict(text="这段没有取材来源。", sources=[]),
                        dict(text="另一段复用两处。", sources=[first, last]),
                    ]
                ),
                ensure_ascii=False,
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [one, two], question)
        assert status["state"] == "completed", events.text
        assert len(sent) == 1
        with files[1].kb.connection(h.OWNER) as db:
            metrics = files[3].journal.metadata(db, status["turnId"])["answerContext"]
        assert metrics["inputBytes"] == len(request_bytes[0])
        assert metrics["locationCount"] == 37
        assert len(messages) == 1
        paragraphs = messages[0]["paragraphs"]
        assert [len(p["citations"]) for p in paragraphs] == [1, 0, 2]
        assert messages[0]["body"] == "\n\n".join(p["text"] for p in paragraphs)
        assert (
            paragraphs[0]["citations"][0]["resourceId"]
            == paragraphs[2]["citations"][0]["resourceId"]
        )
        frames = []
        for block in events.content.decode().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
            if "data" in fields:
                frames.append(dict(json.loads(fields["data"]), event=fields.get("event")))
        assert [
            f["payload"]["paragraphIndex"] for f in frames if f["event"] == "citation.attached"
        ] == [0, 2, 2]
        assert not any(
            "paragraphs" in f["payload"].get("text", "")
            for f in frames
            if f["event"] == "message.delta"
        )
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize(
    # The mandatory prompt fits; the single unshrinkable file segment does not.
    "options",
    [dict(max_request_bytes=4096), dict(context_window_tokens=5000, max_tokens=64)],
)
def test_required_file_over_limit_never_calls_provider_and_releases_reservation(files, options):
    file = h.ready(files, text="Long selected material with position and original text. " * 250)
    calls = []
    client = model(
        files, lambda request: calls.append(request) or response("unexpected"), **options
    )
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "failed", events.text
        assert status["errorCode"] == "local_file_context_too_large"
        assert status["settlementState"] == "settled"
        assert status["retryInput"]["message"] == "请概括这篇论文的主要方法。"
        assert not calls and not messages
        with files[3].control_store.connection() as db:
            assert not db.execute(
                "SELECT 1 FROM wb_agent_calls WHERE turn_id=?", (status["turnId"],)
            ).fetchone()
    finally:
        files[0].portal.call(client.aclose)


def test_plain_model_output_is_readable_without_inferred_citations(files):
    file = h.ready(files)
    client = model(files, lambda request: response("自然语言正文，不提供来源编号。"))
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "completed", events.text
        assert messages[0]["paragraphs"] == [
            dict(text="自然语言正文，不提供来源编号。", citations=[])
        ]
        assert messages[0]["citations"] == []
    finally:
        files[0].portal.call(client.aclose)


def test_decoder_never_exposes_structure_and_preserves_cross_chunk_unicode_and_partial_text():
    decoder = ParagraphDecoder({"S1": {"url": "https://example.test/paper"}})
    raw = json.dumps(
        dict(
            paragraphs=[
                dict(text="First 😀 paragraph", sources=["S1", "S1", "https://invented.test/"]),
                dict(text="Second", sources=[]),
            ]
        )
    )
    output = []
    for char in raw:
        output.extend(decoder.feed(char))
    assert "".join(r.get("text", "") for r in output) == "First 😀 paragraphSecond"
    assert [r["citations"] for r in output if "citations" in r] == [
        [{"url": "https://example.test/paper"}]
    ]
    decoder = ParagraphDecoder({})
    output = decoder.feed('{"paragraphs":[{"text":"visible partial')
    assert output == [dict(text="visible partial", paragraphIndex=0)]


def project_with_switches(files, env, enabled):
    with env.kb.transaction(h.OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET study_id=? WHERE session_id=?",
            (env.studies[h.OWNER], files[-1]),
        )
    env.control.upsert_project_settings(
        h.OWNER,
        env.studies[h.OWNER],
        **{
            key: enabled
            for key in ("use_reports", "use_notes", "use_public_daily", "use_global_memory")
        },
    )


@pytest.mark.parametrize("tool", ["auto_retrieval", None])
def test_explicit_file_works_with_all_material_switches_disabled(files, env, tool):
    file = h.ready(files)
    project_with_switches(files, env, False)
    sent = []

    def provider(request):
        payload = json.loads(request.content)
        sent.append(payload)
        data = json.loads(payload["messages"][-1]["content"])
        assert data["evidence"]["selectedFiles"][0]["segments"]
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="来自合法显式文件。",
                            sources=[first_source(data)],
                        )
                    ]
                ),
                ensure_ascii=False,
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [file], tool=tool)
        assert status["state"] == "completed", events.text
        assert len(sent) == 1 and messages[0]["paragraphs"][0]["citations"]
    finally:
        files[0].portal.call(client.aclose)


def test_unselected_file_keeps_original_public_routing_and_never_becomes_full_context(files):
    h.ready(files, text="UNSELECTED_FULLTEXT_MUST_NOT_BE_SENT")
    sent = []

    def provider(request):
        payload = json.loads(request.content)
        sent.append(payload)
        assert "UNSELECTED_FULLTEXT_MUST_NOT_BE_SENT" not in request.content.decode()
        if "rewrite keywords" in payload["messages"][0]["content"]:
            return response('{"queries":["paper"]}')
        data = json.loads(payload["messages"][-1]["content"])
        assert "selectedFiles" not in data["evidence"]
        assert [s["tool"] for s in data["evidence"]["sources"]] == ["public_daily_search"]
        return response('{"paragraphs":[{"text":"Public only.","sources":[]}]}')

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [])
        assert status["state"] == "completed", events.text
        assert len(sent) == 2 and messages[0]["paragraphs"][0]["citations"] == []
    finally:
        files[0].portal.call(client.aclose)


def test_only_actual_existing_external_link_is_accepted(files):
    files[3].public_daily_provider = lambda query: [
        dict(text="External evidence present this turn.", url="https://example.test/provided")
    ]

    def provider(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        existing = next(
            s["sourceId"]
            for s in data["sourceCatalog"]
            if s.get("url") == "https://example.test/provided"
        )
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="External paragraph.",
                            sources=[existing, "https://invented.test/unprovided", "S999"],
                        )
                    ]
                )
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [], "查询公开资料“external”。")
        assert status["state"] == "completed", events.text
        assert [c["url"] for c in messages[0]["paragraphs"][0]["citations"]] == [
            "https://example.test/provided"
        ]
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("known_usage", [True, False])
def test_interrupted_provider_keeps_displayed_paragraphs_and_original_billing(files, known_usage):
    file = h.ready(files)
    calls = []

    class Interrupted(httpx.AsyncByteStream):
        def __init__(self, source):
            self.source = source

        async def __aiter__(self):
            body = (
                '{"paragraphs":[{"text":"First visible paragraph.","sources":["'
                + self.source
                + '"]},{"text":"Second visible partial'
            )
            yield (
                "data: " + json.dumps(dict(choices=[dict(delta=dict(content=body))])) + "\n\n"
            ).encode()
            if known_usage:
                yield (
                    "data: "
                    + json.dumps(
                        dict(
                            choices=[],
                            usage=dict(
                                prompt_tokens=30,
                                completion_tokens=20,
                                opencode=dict(list_cost="0.0001", billing_source="go-plus"),
                            ),
                        )
                    )
                    + "\n\n"
                ).encode()
            raise httpx.ReadError("synthetic interrupted supplier")

    def provider(request):
        calls.append(1)
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Interrupted(first_source(data)),
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "failed", events.text
        assert status["settlementState"] == ("settled" if known_usage else "pending")
        assert calls == [1]
        notice = "未完成草稿（流式中断，不可作为最终结论）\n\n"
        assert messages[0]["body"] == notice + "First visible paragraph.\n\nSecond visible partial"
        assert [p["text"] for p in messages[0]["paragraphs"]] == [
            notice + "First visible paragraph.",
            "Second visible partial",
        ]
        assert [len(p["citations"]) for p in messages[0]["paragraphs"]] == [1, 0]
        assert status["errorCode"] == "answer_stream_interrupted"
        assert "sources" not in messages[0]["body"]
    finally:
        files[0].portal.call(client.aclose)


def test_finished_but_incomplete_structure_preserves_only_recognized_text(files):
    file = h.ready(files)
    client = model(
        files, lambda request: response('{"paragraphs":[{"text":"Readable unfinished paragraph')
    )
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "completed", events.text
        assert messages[0]["paragraphs"] == [
            dict(text="Readable unfinished paragraph", citations=[])
        ]
    finally:
        files[0].portal.call(client.aclose)


def test_uncited_private_answer_is_still_redacted_after_source_deletion(files):
    file = h.ready(files)
    client = model(
        files,
        lambda request: response(
            '{"paragraphs":[{"text":"Private dependent answer.","sources":[]}]}'
        ),
    )
    try:
        _, status, messages = ask(files, [file])
        assert messages[0]["body"] == "Private dependent answer."
        files[1].delete(h.OWNER, file["fileId"])
        detail = files[0].get("/api/agent/sessions/" + files[-1]).json()
        message = next(
            m
            for m in detail["messages"]
            if m["turnId"] == status["turnId"] and m["role"] == "assistant"
        )
        assert message["body"] == "", message
        assert not message.get("paragraphs")
        assert "Private dependent answer" not in json.dumps(detail)
    finally:
        files[0].portal.call(client.aclose)


def test_pdf_available_locations_and_ocr_are_all_in_actual_request(files, pdf_samples):
    file = h.ready(files, text=pdf_samples.read_bytes(), filename="mixed.pdf")
    sent = []

    def provider(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        selected = inspect_wire_files(data, files)[0]
        sent.append(selected)
        with files[1].kb.connection(h.OWNER) as db:
            rows = db.execute(
                "SELECT text,node_id,representation FROM local_file_locations_read WHERE file_id=? AND parse_version=? ORDER BY ordinal,location_id",
                (file["fileId"], file["parseVersion"]),
            ).fetchall()
            assert [
                (s["text"], s["resourceId"], s["representation"]) for s in selected["segments"]
            ] == [tuple(r) for r in rows]
        assert selected["coverage"]["totalPages"] == 10
        assert selected["segments"][-1]["location"]["page"] == 10
        return response(
            '{"paragraphs":[{"text":"Complete available locations received.","sources":[]}]}'
        )

    client = model(files, provider, max_request_bytes=512 * 1024, context_window_tokens=600000)
    try:
        events, status, _ = ask(files, [file], "请概述这份 PDF 的研究动机、方法和实验结果。")
        assert status["state"] == "completed", events.text
        assert len(sent) == 1
    finally:
        files[0].portal.call(client.aclose)


def test_hot_cold_paragraphs_and_cross_paragraph_reuse_survive_reopen(files, env):
    from research_workbench.agent_storage import archive_inactive_sessions

    file = h.ready(files)

    def provider(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        source = first_source(data)
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(text="One", sources=[source]),
                        dict(text="Two", sources=[source]),
                    ]
                )
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [file])
        hot = messages[0]
        env.clock.now += 181 * 86400
        assert archive_inactive_sessions(env.kb, h.OWNER, now=env.clock()) == 1
        cold = files[3].session_detail(h.OWNER, files[-1])
        got = next(
            m
            for m in cold["messages"]
            if m["turnId"] == status["turnId"] and m["role"] == "assistant"
        )
        assert got["paragraphs"] == hot["paragraphs"]
        assert got["body"] == "One\n\nTwo"
    finally:
        files[0].portal.call(client.aclose)


def test_explicit_note_is_required_alongside_full_file_and_disabled_note_never_sends(files, env):
    file = h.ready(files, text="COMPLETE_FILE_MARKER.\n\nCOMPLETE_TAIL_MARKER.")
    project_with_switches(files, env, True)
    env.kb.upsert_kb_source(
        h.OWNER,
        "note-source-fulltext",
        readable_until=env.clock() + 30 * 86400,
        study_id=env.studies[h.OWNER],
    )
    env.kb.upsert_highlight_note(
        h.OWNER,
        source_app="fulltext-test",
        external_note_id="selected",
        source_id="note-source-fulltext",
        version=1,
        note_markdown="REQUIRED_SELECTED_NOTE_MARKER",
    )
    with env.kb.connection(h.OWNER) as db:
        note_id = db.execute(
            "SELECT note_id FROM highlight_notes WHERE source_app='fulltext-test' AND external_note_id='selected'"
        ).fetchone()[0]
    note = dict(id=note_id, kind="note", noteId=note_id, label="selected note")
    calls = []

    def provider(request):
        calls.append(request.content)
        assert "COMPLETE_TAIL_MARKER" in request.content.decode()
        assert "REQUIRED_SELECTED_NOTE_MARKER" in request.content.decode()
        return response('{"paragraphs":[{"text":"Both explicit materials.","sources":[]}]}')

    client = model(files, provider)
    try:
        events, status, _ = ask(files, [file], extra_references=[note])
        assert status["state"] == "completed", events.text
        assert len(calls) == 1
        project_with_switches(files, env, False)
        denied = files[0].post(
            "/api/agent/sessions/" + files[-1] + "/turns",
            json=dict(
                message="Use the selected materials",
                references=[
                    dict(
                        id=file["fileId"],
                        kind="local_file",
                        fileId=file["fileId"],
                        label=file["filename"],
                    ),
                    note,
                ],
            ),
            headers={"Idempotency-Key": str(uuid4())},
        )
        if denied.status_code == 201:
            files[0].get(denied.json()["eventsUrl"])
            state = files[0].get("/api/agent/turns/" + denied.json()["turnId"]).json()
            assert state["state"] in {"failed", "cancelled"}
        else:
            assert denied.status_code in {403, 404}, denied.text
        assert len(calls) == 1
    finally:
        files[0].portal.call(client.aclose)


def test_disabled_corpus_cannot_return_through_history(files, env):
    from test_agent_conversation_history import seed

    file = h.ready(files)
    project_with_switches(files, env, True)
    env.kb.upsert_kb_source(h.OWNER, "closed-note-source", readable_until=env.clock() + 30 * 86400)
    env.kb.upsert_highlight_note(
        h.OWNER,
        source_app="fulltext-test",
        external_note_id="closed",
        source_id="closed-note-source",
        version=1,
        note_markdown="CLOSED_NOTE_SECRET",
    )
    with env.kb.connection(h.OWNER) as db:
        note_id = db.execute(
            "SELECT note_id FROM highlight_notes WHERE source_app='fulltext-test' AND external_note_id='closed'"
        ).fetchone()[0]
    env.kb.upsert_kb_source(h.OWNER, note_id, source_key="note:" + note_id, source_type="note")
    seed(
        env,
        files[-1],
        question="Older independent question",
        answer="CLOSED_NOTE_SECRET",
        refs=("note:" + note_id,),
    )
    env.control.upsert_project_settings(h.OWNER, env.studies[h.OWNER], use_notes=False)

    def provider(request):
        assert "CLOSED_NOTE_SECRET" not in request.content.decode()
        return response('{"paragraphs":[{"text":"Explicit file only.","sources":[]}]}')

    client = model(files, provider)
    try:
        events, status, _ = ask(files, [file])
        assert status["state"] == "completed", events.text
    finally:
        files[0].portal.call(client.aclose)


def test_replayed_events_do_not_regenerate_or_duplicate_paragraph_attachments(files):
    file = h.ready(files)
    calls = []

    def provider(request):
        calls.append(1)
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        source = first_source(data)
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(text="First", sources=[source]),
                        dict(text="Second", sources=[source]),
                    ]
                )
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [file])
        replay = files[0].get(status["eventsUrl"])
        assert h.harness.frames(replay.content) == h.harness.frames(events.content)
        assert calls == [1]
        detail = files[0].get("/api/agent/sessions/" + files[-1]).json()
        assert (
            len(
                [
                    m
                    for m in detail["messages"]
                    if m["turnId"] == status["turnId"] and m["role"] == "assistant"
                ]
            )
            == 1
        )
    finally:
        files[0].portal.call(client.aclose)


def test_uncited_answer_loses_access_when_its_only_binding_is_removed(files):
    file = h.ready(files)
    client = model(
        files,
        lambda request: response(
            '{"paragraphs":[{"text":"Scope-dependent answer.","sources":[]}]}'
        ),
    )
    try:
        _, status, _ = ask(files, [file])
        files[1].unbind(h.OWNER, file["fileId"], file["bindings"][0]["bindingId"])
        detail = files[0].get("/api/agent/sessions/" + files[-1]).json()
        msg = next(
            m
            for m in detail["messages"]
            if m["turnId"] == status["turnId"] and m["role"] == "assistant"
        )
        assert msg["body"] == "" and not msg.get("paragraphs")
        assert files[0].get(status["eventsUrl"]).status_code == 409
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("disconnected", [False, True])
def test_cancellation_preserves_visible_paragraph_without_resending(files, disconnected):
    import asyncio

    file = h.ready(files)
    calls = []

    class Paused(httpx.AsyncByteStream):
        async def __aiter__(self):
            async def cancel_later():
                state = next(state for state in files[3].states.values() if not state.terminal)
                # Context/authorization now runs on bounded workers. Cancel after
                # the paragraph reaches the runtime, independent of disk speed.
                async with asyncio.timeout(5):
                    while not (getattr(state, "answer_progress", None) or {}).get("paragraphs"):
                        await asyncio.sleep(0.005)
                if disconnected:
                    state.allow_new_side_effects = False
                await files[3].cancel_turn(state.turn_id)

            asyncio.create_task(cancel_later())
            yield (
                "data: "
                + json.dumps(
                    dict(
                        choices=[
                            dict(
                                delta=dict(
                                    content='{"paragraphs":[{"text":"Already displayed before cancellation.","sources":[]}'
                                )
                            )
                        ]
                    )
                )
                + "\n\n"
            ).encode()
            await asyncio.Event().wait()

    def provider(request):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Paused())

    client = model(files, provider)
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "cancelled", events.text
        assert calls == [1]
        assert messages[0]["paragraphs"] == [
            dict(text="Already displayed before cancellation.", citations=[])
        ]
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('{"paragraphs":[{"sources":[],"text":"reordered partial', "reordered partial"),
        (
            "```json"
            + chr(10)
            + '{"paragraphs":[{"text":"fenced", "sources":[]}]}'
            + chr(10)
            + "```",
            "fenced",
        ),
        (
            "```python" + chr(10) + "print(1)" + chr(10) + "```",
            "```python" + chr(10) + "print(1)" + chr(10) + "```",
        ),
        ("`inline code` answer", "`inline code` answer"),
    ],
)
def test_provider_format_edges_preserve_text_without_structural_markers(raw, expected):
    decoder = ParagraphDecoder({})
    values = []
    for char in raw:
        values.extend(decoder.feed(char))
    values.extend(decoder.feed("", final=True))
    assert "".join(v.get("text", "") for v in values) == expected


def test_duplicate_idempotent_submit_never_repeats_the_paid_answer(files):
    file = h.ready(files)
    calls = []

    def provider(request):
        calls.append(1)
        return response('{"paragraphs":[{"text":"One paid answer.","sources":[]}]}')

    client = model(files, provider)
    try:
        body = dict(
            message="Original question",
            tool="auto_retrieval",
            arguments=dict(query="Original question", automatic=True),
            references=[
                dict(
                    id=file["fileId"],
                    kind="local_file",
                    fileId=file["fileId"],
                    parseVersion=file["parseVersion"],
                    label=file["filename"],
                )
            ],
        )
        key = str(uuid4())
        path = "/api/agent/sessions/" + files[-1] + "/turns"
        first = files[0].post(path, json=body, headers={"Idempotency-Key": key})
        assert first.status_code == 201
        files[0].get(first.json()["eventsUrl"])
        second = files[0].post(path, json=body, headers={"Idempotency-Key": key})
        assert second.status_code == 201 and first.json()["turnId"] == second.json()["turnId"]
        files[0].get(second.json()["eventsUrl"])
        assert calls == [1]
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("selected", [False, True])
def test_note_only_model_answer_uses_verified_field_sources(files, env, selected):
    project_with_switches(files, env, True)
    source = h.harness.add_report(env)
    note_id = env.kb.upsert_highlight_note(
        h.OWNER,
        source_app="fulltext-field-sources",
        external_note_id="only-note",
        source_id=source,
        version=1,
        note_markdown="Actual note supplied to the answer model.",
        highlight_text="Actual source excerpt.",
    )["note_id"]
    requests = []

    def provider(request):
        requests.append(request)
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        item = data["evidence"]["notes"][0]
        assert item["noteId"] == note_id
        assert set(item["fieldSources"]) == {"note_markdown", "highlight_text"}
        assert "selectedFiles" not in data["evidence"]
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="Note explanation.",
                            sources=[item["fieldSources"]["note_markdown"]],
                        ),
                        dict(
                            text="Excerpt explanation.",
                            sources=[item["fieldSources"]["highlight_text"]],
                        ),
                    ]
                )
            )
        )

    client = model(files, provider)
    try:
        events, status, messages = ask(
            files,
            [],
            "Explain the available note",
            tool="note_lookup",
            arguments=dict(noteId=note_id),
            extra_references=[dict(id=note_id, kind="note", noteId=note_id, label="note")]
            if selected
            else [],
        )
        assert status["state"] == "completed", events.text
        assert len(requests) == 1
        paragraphs = messages[0]["paragraphs"]
        assert [len(p["citations"]) for p in paragraphs] == [1, 1]
        assert (
            paragraphs[0]["citations"][0]["resourceId"]
            != paragraphs[1]["citations"][0]["resourceId"]
        )
    finally:
        files[0].portal.call(client.aclose)


def test_report_section_catalog_preserves_business_source_id(files, env):
    project_with_switches(files, env, True)
    from research_workbench.agent_runtime.answer_context import catalogued_evidence

    source = h.harness.add_report(env)
    context, _ = h.harness.context_for(env, files[3], session=files[-1])
    node = source + ":leaf"
    item = dict(nodeId=node, sourceId=source, excerpt=h.harness.PRIVATE + " evidence")
    numbered, catalog, registry = catalogued_evidence(
        files[3],
        context.state,
        dict(sections=[item]),
        [dict(resourceId=node)],
    )
    result = numbered["sections"][0]
    assert result["sourceId"] == source
    assert result["citationSourceId"] == catalog[0]["sourceId"]
    assert registry[result["citationSourceId"]] == dict(resourceId=node)


def test_dedicated_result_is_required_with_file_when_optional_budget_is_reduced(files, env):
    from types import SimpleNamespace

    from research_workbench.agent_runtime.answer_context import request_messages

    file = h.ready(files)
    context, _ = h.harness.context_for(env, files[3], session=files[-1])
    state = context.state
    state.full_file_context = [dict(fileId=file["fileId"], segments=[])]
    state.references = [dict(kind="local_file", fileId=file["fileId"])]
    state.answer_tool = "decompose_report"
    state.source_ids = set()
    client = model(files, lambda request: response("unused"), max_request_bytes=4096)
    try:
        evidence = SimpleNamespace(
            data=dict(sections=[dict(excerpt="Required section." * 300)]), citations=()
        )
        with pytest.raises(Exception) as error:
            request_messages(client, context, "Explain the selected report", evidence)
        assert error.value.code == "local_file_context_too_large"
    finally:
        files[0].portal.call(client.aclose)


@pytest.mark.parametrize("byte_limited", [True, False])
def test_capacity_boundary_keeps_complete_required_input(files, byte_limited):
    from dataclasses import replace
    from types import SimpleNamespace

    from research_workbench.agent_runtime.answer_context import request_messages
    from research_workbench.local_files.full_context import selected_context

    file = h.ready(files)
    # Use the real turn authorization and published positions without making a supplier call.
    from research_workbench.agent_runtime.engine import SkillContext

    created = (
        files[0]
        .post(
            "/api/agent/sessions/" + files[-1] + "/turns",
            json=dict(
                message="Boundary",
                references=[
                    dict(
                        id=file["fileId"],
                        kind="local_file",
                        fileId=file["fileId"],
                        label=file["filename"],
                    )
                ],
            ),
            headers={"Idempotency-Key": str(uuid4())},
        )
        .json()
    )
    state = files[3].state(h.OWNER, created["turnId"])
    state.references = [
        dict(kind="local_file", fileId=file["fileId"], parseVersion=file["parseVersion"])
    ]
    context = SkillContext(files[3].skills, state)
    state.full_file_context = selected_context(files[3], state)
    evidence = SimpleNamespace(data={}, citations=())
    client = model(files, lambda request: response("unused"))
    try:
        _, _, encoded = request_messages(client, context, "Boundary", evidence, preflight=True)
        limit = len(encoded)
        if byte_limited:
            client.config = replace(client.config, max_request_bytes=limit)
        else:
            client.config = replace(
                client.config, context_window_tokens=limit + client.config.max_tokens + 1024
            )
        _, _, accepted = request_messages(client, context, "Boundary", evidence, preflight=True)
        assert accepted == encoded
        if byte_limited:
            client.config = replace(client.config, max_request_bytes=limit - 1)
        else:
            client.config = replace(
                client.config, context_window_tokens=limit + client.config.max_tokens + 1023
            )
        with pytest.raises(Exception) as error:
            request_messages(client, context, "Boundary", evidence, preflight=True)
        assert error.value.code == "local_file_context_too_large"
    finally:
        files[0].portal.call(client.aclose)


def test_visual_descriptions_and_pinned_version_reach_actual_answer_request(
    files, pdf_samples, monkeypatch
):
    from research_workbench.local_files import parsing

    monkeypatch.setattr(parsing, "ocr_image", lambda image, options: ("", [], None))
    monkeypatch.setattr(
        parsing,
        "vision_image",
        lambda *args: (
            dict(
                type="visual_description",
                text="Controlled description of an actual PDF region.",
                verified=True,
                missing=[],
            ),
            None,
        ),
    )
    files[2].parser = lambda owner, job: dict(
        ok=True, result=parsing.parse_document(str(pdf_samples), "pdf", {})
    )
    file = h.ready(files, text=pdf_samples.read_bytes(), filename="visual.pdf")
    seen = []

    def supplier(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        selected = inspect_wire_files(data, files)[0]
        seen.append(selected)
        expected = files[1].content(
            h.OWNER, file["fileId"], session_id=files[-1], version=file["parseVersion"]
        )["segments"]
        assert [
            (s["resourceId"], s["text"], s["representation"]) for s in selected["segments"]
        ] == [(s["resourceId"], s["text"], s["representation"]) for s in expected]
        visual = [s for s in selected["segments"] if s["representation"] == "visual_description"]
        assert len(visual) == 3
        return response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="A diagram description.", sources=[visual[-1]["citationSourceId"]]
                        )
                    ]
                )
            )
        )

    client = model(files, supplier, max_request_bytes=512 * 1024, context_window_tokens=600000)
    try:
        events, status, messages = ask(files, [file])
        assert status["state"] == "completed", events.text
        assert len(seen) == 1
        citation = messages[0]["paragraphs"][0]["citations"][0]
        assert (
            citation["representation"] == "visual_description"
            and citation["parseVersion"] == file["parseVersion"]
        )
    finally:
        files[0].portal.call(client.aclose)
