"""Original TXT selections preserve whitespace and immutable file authorization."""

import copy
from uuid import uuid4

import test_local_files as harness

from research_workbench.agent_notes import build_agent_notes_router
from research_workbench.auth.models import AuthConfig

OWNER, ready = harness.OWNER, harness.ready
env, files, no_network = harness.env, harness.files, harness.no_network


def notes_client(files, env):
    client = files[0]
    router = build_agent_notes_router(
        member_dependency=lambda request: env.members[OWNER],
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        auth_config=AuthConfig(harness.harness.ORIGIN),
        clock=env.clock,
    )
    client.app.include_router(router)
    return client


def event_for(files, file, text):
    segment = files[1].content(OWNER, file["fileId"], session_id=files[4])["segments"][0]
    start, end = text.index("标题"), text.index("尾段") + 2
    return dict(
        externalNoteId=str(uuid4()),
        sourceApp="workbench-web",
        version=1,
        operation="upsert",
        visibility="private",
        target=dict(
            fileId=file["fileId"],
            parseVersion=file["parseVersion"],
            locationId=segment["locationId"],
            sessionId=files[4],
            textSelection=dict(start=start, end=end),
        ),
        highlightText=text[start:end],
        noteMarkdown="保留自写批注",
        tags=[],
        color="yellow",
        createdAt="2026-12-01T09:00:00Z",
        updatedAt="2026-12-01T09:00:00Z",
    )


def put(client, event):
    path = "/api/notes/v1/items/" + event["externalNoteId"] + "?sourceApp=workbench-web"
    return client.put(path, json=event, headers={"Idempotency-Key": str(uuid4())}), path


def test_original_selection_preserves_indentation_newlines_and_redacts_after_delete(files, env):
    text = "标题😀\n\n  缩进甲\n\t保留制表符\n\n尾段\n"
    file = ready(files, text=text.replace("\n", "\r\n").encode("utf-16"), filename="original.txt")
    client = notes_client(files, env)
    event = event_for(files, file, text)
    wrote, path = put(client, event)
    assert wrote.status_code == 200, wrote.text
    read = client.get(path).json()
    assert read["target"]["textSelection"] == event["target"]["textSelection"]
    assert read["highlightText"] == event["highlightText"]
    assert "\n\n  " in read["highlightText"] and "\n\t" in read["highlightText"]
    files[1].delete(OWNER, file["fileId"])
    deleted = client.get(path).json()
    assert deleted["sourceState"] == "deleted"
    assert deleted["highlightText"] == ""
    assert deleted["noteMarkdown"] == "保留自写批注"


def test_original_selection_rejects_spoofed_quotes_ranges_and_other_scope(files, env):
    text = "标题😀\n\n  缩进甲\n\n尾段"
    file = ready(files, text=text)
    client = notes_client(files, env)
    event = event_for(files, file, text)
    for patch in ("quote", "bounds", "both", "scope"):
        altered = copy.deepcopy(event)
        altered["externalNoteId"] = str(uuid4())
        if patch == "quote":
            altered["highlightText"] = "伪造文字"
        elif patch == "bounds":
            altered["target"]["textSelection"]["end"] = len(text) + 1
        elif patch == "both":
            altered["target"]["selection"] = dict(start=0, end=1)
        else:
            altered["target"]["sessionId"] = env.kb.create_session(OWNER)
        response, _ = put(client, altered)
        assert response.status_code in (400, 404, 422), (patch, response.text)
