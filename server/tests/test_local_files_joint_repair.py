"""Regression cases from the #174 real joint acceptance failures."""

from uuid import uuid4

import pytest
import test_local_files as harness

OWNER, ready, upload = harness.OWNER, harness.ready, harness.upload
env, files = harness.env, harness.files
no_network, pdf_samples = harness.no_network, harness.pdf_samples


def ask(files, file, query="32 ms latency"):
    client, _, _, runtime, session = files
    if runtime.answer_generator is None:
        runtime.answer_generator = harness.controlled_file_answer
    created = client.post(
        f"/api/agent/sessions/{session}/turns",
        json=dict(
            message=query,
            references=[
                dict(
                    id=file["fileId"],
                    kind="local_file",
                    label=file["filename"],
                    fileId=file["fileId"],
                )
            ],
        ),
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert created.status_code == 201, created.text
    turn = created.json()
    events = client.get(turn["eventsUrl"])
    status = client.get("/api/agent/turns/" + turn["turnId"]).json()
    return turn, events, status


def assistant(files, turn):
    detail = files[0].get("/api/agent/sessions/" + files[-1])
    assert detail.status_code == 200, detail.text
    return next(
        m
        for m in detail.json()["messages"]
        if m["turnId"] == turn["turnId"] and m["role"] == "assistant"
    )


@pytest.mark.parametrize("with_model", [False, True])
def test_ordinary_file_question_displays_only_the_answer_and_source_links(files, with_model):
    client, _, _, runtime, session = files
    file = ready(files)
    query = "哪种方案的延迟是 9 ms？"
    expected = "暂时无法生成回答。"
    if with_model:
        expected = "方案乙的延迟为 9 ms。"

        def generate(*, context, query, evidence):
            return dict(text=expected, citations=list(evidence.citations[:1]))

        runtime.answer_generator = generate
    created = client.post(
        f"/api/agent/sessions/{session}/turns",
        json=dict(
            message=query,
            tool="auto_retrieval",
            arguments=dict(query=query, automatic=True),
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
    assert created.status_code == 201
    turn = created.json()
    assert client.get(turn["eventsUrl"]).status_code == 200
    message = assistant(files, turn)
    assert message["body"] == expected
    assert bool(message["citations"]) is with_model
    assert all(
        c.get("fileId") == file["fileId"] and c.get("locationId") and c.get("parseVersion")
        for c in message["citations"]
    )


def test_answer_citations_are_durable_and_distinct_from_retrieved_hits(files):
    file = ready(files)

    async def generate(**kwargs):
        hits = [
            segment
            for file in kwargs["evidence"].data["selectedFiles"]
            for segment in file["segments"]
        ]
        assert len(hits) > 1
        return dict(text=hits[0]["text"], citations=[dict(resourceId=hits[0]["resourceId"])])

    files[3].answer_generator = generate
    turn, events, status = ask(files, file, "概述全文")
    assert status["state"] == "completed", events.text
    first = assistant(files, turn)
    assert len(first["citations"]) == 1
    citation = first["citations"][0]
    assert all(citation.get(k) for k in ("fileId", "parseVersion", "locationId", "location"))
    sources = files[0].get("/api/agent/turns/" + turn["turnId"] + "/sources").json()
    assert len(sources["hits"]) > len(first["citations"])
    assert all(hit["locationId"] for hit in sources["hits"])
    # Expired SSE events must not remove the saved answer's citation list.
    with files[1].kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE turn_id=?", (turn["turnId"],))
    assert assistant(files, turn)["citations"] == first["citations"]


def test_legacy_same_message_citations_and_unavailable_position(files):
    turn, events, status = ask(files, ready(files))
    assert status["state"] == "completed", events.text
    original = assistant(files, turn)["citations"]
    files[3].journal.update_metadata(OWNER, turn["turnId"], answerCitations=None)
    assert assistant(files, turn)["citations"] == original
    with files[1].kb.transaction(OWNER) as db:
        db.execute(
            "DELETE FROM agent_turn_events WHERE turn_id=? AND event_type='citation.attached'",
            (turn["turnId"],),
        )
    legacy = assistant(files, turn)
    assert legacy["body"] and not legacy["citations"]
    assert "原位置不可用" in legacy["citationNotice"]


def test_old_version_and_revoked_scope_gate_both_historical_paths(files, pdf_samples):
    file = ready(files, text=pdf_samples.read_bytes(), filename="versioned.pdf")
    turn, events, status = ask(files, file, "第 8 页表格")
    assert status["state"] == "completed", events.text
    original = assistant(files, turn)["citations"]
    files[1].retry(OWNER, file["fileId"], retry_missing=True)
    assert files[2].run_once()
    assert files[1].detail(OWNER, file["fileId"])["file"]["parseVersion"] == "v2"
    assert assistant(files, turn)["citations"] == original
    files[1].unbind(OWNER, file["fileId"], file["bindings"][0]["bindingId"])
    denied = assistant(files, turn)
    assert denied["sourceRedacted"] and not denied["body"] and not denied["citations"]
    sources = files[0].get("/api/agent/turns/" + turn["turnId"] + "/sources").json()
    assert not sources["hits"] and sources["status"] == "unavailable"


def test_switching_selected_files_and_exclusions_does_not_fail_completion(files):
    a = ready(files)
    b = ready(files, filename="second.txt", text="Second file: 32 requests; B latency 9 ms.")
    for file in (a, b, a):
        turn, events, status = ask(files, file)
        assert status["state"] == "completed", events.text
    client = files[0]
    turn = client.post(
        f"/api/agent/sessions/{files[-1]}/turns",
        json=dict(message="latency", excludedFileIds=[a["fileId"], b["fileId"]]),
        headers={"Idempotency-Key": str(uuid4())},
    ).json()
    events = client.get(turn["eventsUrl"])
    assert client.get("/api/agent/turns/" + turn["turnId"]).json()["state"] == "completed", (
        events.text
    )
    assert "citation.attached" not in events.text


def test_real_pdf_after_txt_finishes_once_and_keeps_unreviewed_table_notice(files, pdf_samples):
    first, events, status = ask(files, ready(files))
    assert status["state"] == "completed", events.text
    response = upload(files, text=pdf_samples.read_bytes(), filename="mixed-scanned-table.pdf")
    assert response.status_code == 202
    assert files[2].run_once()
    pdf = files[1].detail(OWNER, response.json()["file"]["fileId"])["file"]
    turn, events, status = ask(files, pdf, "第 8 页并发 32 时的表格延迟？")
    assert status["state"] == "completed", events.text
    assert events.text.count("event: turn.completed") == 1
    message = assistant(files, turn)
    assert "该表读数待复核" in message["body"]
    assert "12 ms" not in message["body"]  # Do not invent the manually known values.
    assert message["citations"][0]["location"]["page"] == 8
    assert message["citations"][0]["aiReviewed"] is False
    replay = files[0].get(turn["eventsUrl"])
    assert replay.text.count("event: turn.completed") == 1
    assert assistant(files, turn)["citations"] == message["citations"]


@pytest.mark.parametrize("chunked", [False, True])
def test_oversize_rejection_leaves_no_reservation_and_allows_next_upload(files, chunked):
    limit = 1024
    settings = files[1].limits()
    settings["singleFileBytes"]["txt"] = limit
    files[1].set_limits(settings)
    before = files[1].usage(OWNER)
    raw = b"x" * (limit + 1)
    response = upload(files, text=iter([raw[:600], raw[600:]]) if chunked else raw)
    assert response.status_code == 413 and response.json()["detail"]["code"] == "file_too_large"
    assert files[1].usage(OWNER) == before
    with files[1].kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM local_file_uploads WHERE state='receiving' OR reserved_bytes!=0 OR reserved_files!=0"
        ).fetchone()
    assert ready(files, text="Legal next upload")["state"] == "ready"


def test_retrieval_without_an_answer_citation_adds_neither_citations_nor_legacy_warning(files):
    async def generate(**kwargs):
        return dict(text="No claim is made from the retrieved material.", citations=[])

    files[3].answer_generator = generate
    turn, events, status = ask(files, ready(files))
    assert status["state"] == "completed", events.text
    message = assistant(files, turn)
    assert message["citations"] == [] and message["citationNotice"] is None
    sources = files[0].get("/api/agent/turns/" + turn["turnId"] + "/sources").json()
    assert sources["hits"]
