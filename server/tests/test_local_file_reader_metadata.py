"""Compact reader authorization and response size; full management contracts stay intact."""

import json

import pymupdf
import pytest
import test_agent_runtime_and_sse as harness
import test_local_files as local

OWNER, OTHER = local.OWNER, local.OTHER
env, files, no_network = local.env, local.files, local.no_network
ready, upload = local.ready, local.upload


def test_reader_projects_an_existing_pdf_without_whole_book_diagnostics(files, monkeypatch):
    client, service, worker, runtime, session = files
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((40, 60), "Ordinary previously uploaded scientific PDF. " * 4)
        original = document.tobytes()
    file = ready(files, text=original, filename="ordinary.pdf")
    identity = file["fileId"]
    coverage = dict(
        totalPages=1,
        usablePages=[1],
        missing=[],
        issues=[dict(message="whole-book diagnostic " * 15, page=1) for _ in range(2000)],
    )
    with service.kb.connection(OWNER) as db:
        db.execute(
            "UPDATE local_file_versions SET coverage_json=? WHERE file_id=? AND parse_version=(SELECT parse_version FROM local_files WHERE file_id=local_file_versions.file_id)",
            (json.dumps(coverage), identity),
        )
    full = client.get(f"/api/agent/local-files/{identity}", params=dict(sessionId=session))
    assert full.status_code == 200
    assert full.json()["file"]["coverage"] == coverage
    assert len(full.content) > 400_000
    # A compact read must not call the management serializer as a hidden fallback.
    monkeypatch.setattr(service, "_view", lambda *args: pytest.fail("full detail was serialized"))
    response = client.get(
        f"/api/agent/local-files/{identity}/reader", params=dict(sessionId=session)
    )
    assert response.status_code == 200, response.text
    assert response.json() == dict(
        file=dict(
            fileId=identity,
            filename="ordinary.pdf",
            format="pdf",
            byteLength=len(original),
            parseVersion=file["parseVersion"],
            totalPages=1,
        )
    )
    assert len(response.content) < 512
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == "Cookie"


def test_reader_preserves_unparsed_and_text_file_version_facts(files):
    client, service, worker, runtime, session = files
    file = upload(files).json()["file"]
    path = f"/api/agent/local-files/{file['fileId']}/reader"
    queued = client.get(path, params=dict(sessionId=session))
    assert queued.status_code == 200
    assert queued.json()["file"]["parseVersion"] is None
    assert queued.json()["file"]["totalPages"] == 0
    assert "coverage" not in queued.json()["file"]
    assert worker.run_once()
    result = client.get(path, params=dict(sessionId=session))
    assert result.status_code == 200
    assert (
        result.json()["file"]["parseVersion"]
        == service.detail(OWNER, file["fileId"])["file"]["parseVersion"]
    )


def test_reader_reuses_detail_scope_and_owner_checks_and_reports_deletion(files, env):
    client, service, worker, runtime, session = files
    file = ready(files)
    identity = file["fileId"]
    path = f"/api/agent/local-files/{identity}/reader"
    unrelated = env.kb.create_session(OWNER)
    assert client.get(path, params=dict(sessionId=unrelated)).status_code == 403
    assert client.get(path).status_code == 200  # Account management read.
    study = env.studies[OWNER]
    assert client.get(path, params=dict(studyId=study)).status_code == 403
    service.bind(OWNER, identity, dict(scope="study", studyId=study))
    assert client.get(path, params=dict(studyId=study)).status_code == 200
    assert client.get(path, params=dict(sessionId=session, studyId=study)).status_code == 400
    assert client.get(path, params=dict(sessionId=session, include="coverage")).status_code == 400
    with pytest.raises(Exception) as error:
        service.reader(OTHER, identity)
    assert error.value.status_code == 404
    service.delete(OWNER, identity)
    deleted = client.get(path, params=dict(sessionId=session))
    assert deleted.status_code == 410
    assert deleted.json()["detail"]["code"] == "source_deleted"


def test_reader_requires_a_current_authenticated_cookie(files, env):
    client, service, worker, runtime, session = files
    file = ready(files)
    path = f"/api/agent/local-files/{file['fileId']}/reader"
    assert (
        client.get(path, params=dict(sessionId=session), headers={"Cookie": ""}).status_code == 401
    )
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_sessions SET authz_version=0 WHERE token_hash=?",
            (harness.fingerprint(env.tokens[OWNER]),),
        )
    response = client.get(path, params=dict(sessionId=session))
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "authz_stale"
