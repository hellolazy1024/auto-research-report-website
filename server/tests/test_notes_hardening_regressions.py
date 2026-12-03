"""Adversarial legacy-data, lifecycle and cross-runtime Notes regressions."""

import gzip
import hashlib
import hmac
import json
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from time import perf_counter
from urllib.parse import quote

import pytest
import test_notes_memory_and_rbac_api as harness
from test_notes_memory_and_rbac_api import (
    INTEGRATION,
    NOW,
    OWNER,
    PROJECT,
    REPORT,
    ROOT,
    SOURCE_APP,
    assert_error,
    delete_event,
    item_path,
    note_event,
)

from research_workbench.agent_notes import NotesService
from research_workbench.agent_notes.memories_api import MemoriesService
from research_workbench.agent_notes.service import _get, _item_key, _key, _put
from research_workbench.agent_notes.validation import MAX_SAFE_INTEGER, NotesError, json_bytes
from research_workbench.agent_storage.cold_retention import (
    apply_report_cold_archive,
    archive_inactive_sessions,
    load_cold_session,
    purge_deleted_report,
)
from research_workbench.agent_storage.note_sync import EXPORT_READ_INDEXES, EXPORT_SEQUENCE_INDEXES
from research_workbench.agent_storage.note_targets import sanitize_report_target
from research_workbench.research import ResearchStore
from research_workbench.research.config import ResearchConfig
from research_workbench.research.journal import records
from research_workbench.retrieval.tree_builder import build_report_tree

SECRET = "qzretainedsecretexcerpt"
POSITION = "wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=0&e=1"
api = harness.api
api_factory = harness.api_factory
database_factory = harness.database_factory
database_templates = harness.database_templates
python_signer = harness.python_signer


def service(api, now=NOW):
    return NotesService(
        member_dependency=None,
        control_store=api.control,
        kb_store=api.kb,
        clock=lambda: now,
    )


def export(api, notes, cursor=None):
    return notes.list_items(
        api.control.get_member_authz(OWNER),
        source=SOURCE_APP,
        tombstones=True,
        integration=INTEGRATION,
        cursor=cursor,
    )


def inject_target(api, target, *, legacy_digest=False):
    with api.kb.transaction(OWNER) as db:
        row = db.execute(
            "SELECT node_id,body FROM kb_nodes WHERE kind='notes_wire_metadata'"
        ).fetchone()
        wire = json.loads(row["body"])
        wire["target"] = target
        db.execute(
            "UPDATE kb_nodes SET body=? WHERE node_id=?", (json_bytes(wire).decode(), row[0])
        )
        if legacy_digest:
            note = db.execute("SELECT * FROM highlight_notes").fetchone()
            event = {
                **wire,
                "highlightText": note["highlight_text"],
                "noteMarkdown": note["note_markdown"],
            }
            record = _get(db, _item_key(SOURCE_APP, "note-one"))
            record["digest"] = hmac.new(_key(db), json_bytes(event), hashlib.sha256).hexdigest()
            record.pop("semanticDigestVersion", None)
            _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])


def add_reports(api, specifications):
    """Clone only the test catalog fixture; each tuple supplies identity/number/expiry/state."""
    with api.control.transaction() as db:
        template = dict(
            db.execute("SELECT * FROM wb_research_reports WHERE report_id=?", (REPORT,)).fetchone()
        )
        for report_id, number, cutoff, state in specifications:
            row = {
                **template,
                "report_id": report_id,
                "job_id": report_id,
                "job_number": number,
                "user_readable_until": cutoff,
                "archive_state": state,
            }
            db.execute(
                f"INSERT INTO wb_research_reports({','.join(row)}) VALUES({','.join('?' for _ in row)})",
                list(row.values()),
            )


def seed_scaling_notes(api, monkeypatch, events):
    """Run real commits with verified handles during read-scaling fixture setup.

    The large read-scaling datasets do not need thousands of independent HTTP
    requests, idempotency receipts or nested pool checkouts. Keep authorization,
    preflight, provenance, digest and storage-trigger processing; the autocommit
    catalog still observes current state. Restore normal connection handling
    before any measured read or lifecycle assertion.
    """
    notes = service(api)
    with (
        api.control.connection() as catalog,
        api.kb.transaction(OWNER) as private,
        monkeypatch.context() as patch,
    ):

        @contextmanager
        def connection():
            yield catalog

        @contextmanager
        def private_connection(owner):
            assert owner == OWNER
            yield private

        patch.setattr(api.control, "connection", connection)
        patch.setattr(api.kb, "connection", private_connection)
        member = api.control.get_member_authz(OWNER)
        for event in events:
            notes._preflight(private, OWNER, event)
            result = notes._commit(private, member, event, raw_event=event)
            assert result["status"] == ("deleted" if event["operation"] == "delete" else "applied")


@pytest.fixture(scope="session")
def location_vectors():
    script = (
        "import { REPORT_TARGET_VECTORS } from './docs/contracts/notes-integration/mock_server.mjs';"
        "process.stdout.write(JSON.stringify(REPORT_TARGET_VECTORS));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=10,
    )
    return json.loads(result.stdout)


NONREPORT_TARGETS = [
    {"dailyReportId": "daily-independent", "anchor": '{"pre":"' + SECRET + '"}'},
    {
        "url": "https://example.test/" + SECRET,
        "title": "External",
        "selectors": [
            {"type": "TextQuoteSelector", "exact": SECRET, "prefix": SECRET, "suffix": SECRET}
        ],
    },
]


@pytest.mark.parametrize("target", NONREPORT_TARGETS)
@pytest.mark.parametrize("transport", ["put", "batch"])
def test_report_provenance_rejects_nonreport_retarget_without_affecting_independent_notes(
    api, target, transport
):
    event = note_event(target=api.report())
    assert api.put(event).status_code == 200
    retarget = {**event, "version": 2, "target": target}
    response = api.put(retarget) if transport == "put" else api.batch([retarget])
    if transport == "put":
        assert_error(response, 409, "version_conflict")
    else:
        assert response.status_code == 200
        assert response.json()["results"][0]["status"] == "version_conflict"
    assert api.request("GET", item_path()).json()["target"] == event["target"]
    assert api.put(note_event("independent", target=target)).status_code == 200
    assert api.request("GET", item_path("independent")).json()["target"] == target


@pytest.mark.parametrize("target", NONREPORT_TARGETS)
@pytest.mark.parametrize("sweep", [False, True])
def test_preexisting_retargets_use_report_hygiene_in_archived_reads_sweeps_and_cold_rewrites(
    api, target, sweep
):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    inject_target(api, target)
    session_id = api.kb.create_session(OWNER, source_ids=[REPORT])
    api.kb.append_message(OWNER, session_id, json.dumps({"target": target}), source_ids=[REPORT])
    assert archive_inactive_sessions(api.kb, OWNER, now=NOW, inactive_seconds=0) == 1
    with api.kb.connection(OWNER) as db:
        key = db.execute(
            "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (session_id,)
        ).fetchone()[0]
    path = api.kb.data_dir / "private-agents" / OWNER / key
    assert SECRET not in json.dumps(load_cold_session(api.kb, OWNER, session_id, now=cutoff))
    notes = service(api, cutoff)
    if sweep:
        assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
        with gzip.open(path, "rt") as stream:
            assert SECRET not in stream.read()
    view = notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
    assert view["target"] == {"reportId": REPORT, "sectionId": "/", "anchor": "/"}
    assert view["highlightText"] == "" and view["noteMarkdown"] == note_event()["noteMarkdown"]
    assert SECRET not in json.dumps(export(api, notes))
    with api.kb.connection(OWNER) as db:
        assert (
            SECRET
            not in db.execute(
                "SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'"
            ).fetchone()[0]
        )


def test_expired_job_purge_then_explicit_archive_delete_denies_notes_immediately_and_replays_monotonically(
    api,
):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    research = ResearchStore(
        api.path,
        member_resolver=lambda owner, connection: dict(
            connection.execute("SELECT * FROM wb_auth_members WHERE user_id=?", (owner,)).fetchone()
        ),
        config=ResearchConfig(),
        clock=lambda: cutoff,
    )
    with research._connection(write=True) as db:
        research._journal_fact(db, "job", REPORT, OWNER, PROJECT, "expired")
    research.process_artifact_operations()
    with research._connection() as db:
        assert (
            db.execute("SELECT state FROM wb_artifact_operations WHERE kind='purge'").fetchone()[0]
            == "complete"
        )
    archived = api.request("GET", item_path())
    assert archived.status_code == 200 and archived.json()["highlightText"] == ""
    result = research.delete_archive(OWNER, REPORT)
    assert result["deleteState"] == "complete"
    with research._connection() as db:
        assert (
            db.execute(
                "SELECT state FROM wb_agent_outbox WHERE kind='source_deleted' AND source_id=?",
                (REPORT,),
            ).fetchone()[0]
            == "pending"
        )
    assert_error(api.request("GET", item_path()), 404, "not_found")
    assert_error(
        api.put(
            note_event(
                version=archived.json()["version"] + 1,
                target={"dailyReportId": "daily", "anchor": "/"},
            )
        ),
        410,
        "source_deleted",
    )
    with research._connection() as db:
        assert (
            db.execute(
                "SELECT reason FROM wb_research_tombstones WHERE kind='job' AND object_id=?",
                (REPORT,),
            ).fetchone()[0]
            == "deleted"
        )
    with research.journal.open("rb") as stream:
        facts = [fact for _, fact in records(stream)]
    assert [fact["reason"] for fact in facts] == ["expired", "deleted"]
    with research._connection(write=True) as db:
        # Restore/replay ordering can repeat either fact, including stale expiry.
        for fact in [facts[1], facts[0], facts[1], facts[0]]:
            research._apply_fact(db, fact)
        assert (
            db.execute(
                "SELECT reason FROM wb_research_tombstones WHERE kind='job' AND object_id=?",
                (REPORT,),
            ).fetchone()[0]
            == "deleted"
        )
    assert_error(api.request("GET", item_path()), 404, "not_found")


@pytest.mark.parametrize("repair", ["read", "export", "sweep"])
@pytest.mark.parametrize("legacy_revision", [False, True])
def test_already_synced_archival_repairs_publish_one_versioned_incremental_event(
    api, repair, legacy_revision
):
    cutoff = NOW + 1
    target = {**api.report(cutoff=cutoff), "anchor": POSITION}
    assert api.put(note_event(target=target)).status_code == 200
    notes = service(api, cutoff)
    previous = export(api, notes)
    old = previous["events"][0]
    inject_target(api, {**target, "anchor": POSITION + "&pre=" + SECRET})
    # Model an older server which already exported its archival transition.
    with api.kb.transaction(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        if legacy_revision:
            record.pop("archivalRedactionRevision", None)
        assert record["archivalRedactionSynced"] is True
        _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])
    if repair == "read":
        notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
    elif repair == "sweep":
        assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    updated = export(api, notes, previous["nextCursor"])
    assert len(updated["events"]) == 1
    assert updated["events"][0]["version"] == old["version"] + 1
    assert updated["events"][0]["target"] == target
    for _ in range(2):
        notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
        apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
        assert export(api, notes, updated["nextCursor"])["events"] == []


@pytest.mark.parametrize("transport", ["put", "batch"])
def test_preupgrade_semantic_digest_retries_are_duplicates_but_modified_events_conflict(
    api, transport
):
    target = {**api.report(), "anchor": POSITION + "&pre=" + SECRET + "&suf=legacy"}
    original = note_event(target=target)
    assert api.put(original).status_code == 200
    inject_target(api, target, legacy_digest=True)
    response = api.put(original) if transport == "put" else api.batch([original])
    assert response.status_code == 200
    outcome = response.json() if transport == "put" else response.json()["results"][0]
    assert outcome["status"] == "duplicate" and outcome["currentVersion"] == 1
    changed = {**original, "noteMarkdown": "Actually modified"}
    response = api.put(changed) if transport == "put" else api.batch([changed])
    if transport == "put":
        assert_error(response, 409, "version_conflict")
    else:
        assert response.json()["results"][0]["status"] == "version_conflict"
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["semanticDigestVersion"] == 2
        assert (
            SECRET
            not in db.execute(
                "SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'"
            ).fetchone()[0]
        )


def test_report_tombstone_semantic_normalization_preserves_raw_receipts_and_permanent_barriers(api):
    target = {**api.report(), "anchor": POSITION + "&pre=" + SECRET}
    original = note_event(target=target)
    assert api.batch([original]).json()["results"][0]["status"] == "applied"
    clean = {**original, "target": sanitize_report_target(target)}
    assert api.batch([clean]).json()["results"][0]["status"] == "duplicate"
    tombstone = {**delete_event(), "target": target}
    assert (
        api.batch([tombstone], key="delete-normalized").json()["results"][0]["status"] == "deleted"
    )
    retry = {**tombstone, "target": {**target, "anchor": POSITION + "&pre=changed"}}
    assert api.batch([retry]).json()["results"][0]["status"] == "duplicate"
    assert_error(api.batch([retry], key="delete-normalized"), 409, "idempotency_conflict")
    assert (
        api.batch([{**original, "version": 3}]).json()["results"][0]["status"] == "source_deleted"
    )
    assert_error(api.request("GET", item_path()), 404, "not_found")


def test_successive_batch_tombstones_retain_all_report_provenance_after_source_erasure(api):
    target_a = api.report()
    report_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    report_c = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    add_reports(
        api,
        [(report_b, 2, NOW + 86400, "online"), (report_c, 3, NOW + 86400, "online")],
    )
    assert api.put(note_event(target=target_a)).status_code == 200
    for version, report in [(2, report_b), (3, report_c)]:
        event = {**delete_event(version=version), "target": {**target_a, "reportId": report}}
        assert api.batch([event]).json()["results"][0]["status"] == "deleted"
    notes = service(api)
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["provenanceReportIds"] == sorted([REPORT, report_b, report_c])
        assert notes._reports(db, {}, record) == {REPORT, report_b, report_c}
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE note_id=?", (record["noteId"],)
        ).fetchone()

    # Missing authoritative B must still block a subsequent delete targeting C.
    with api.control.transaction() as db:
        db.execute("DELETE FROM wb_research_reports WHERE report_id=?", (report_b,))
    next_delete = {**delete_event(version=4), "target": {**target_a, "reportId": report_c}}
    assert_error(api.batch([next_delete]), 404, "not_found")
    with api.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_tombstones VALUES('report',?,?,?,?, 'deleted')",
            (report_b, OWNER, PROJECT, NOW),
        )
    assert api.batch([next_delete]).json()["results"][0]["status"] == "deleted"
    assert_error(
        api.put(note_event(version=5, target={**target_a, "reportId": report_c})),
        410,
        "source_deleted",
    )
    assert purge_deleted_report(api.kb, OWNER, REPORT, now=NOW)
    # A fresh service, source erasure and another target-free tombstone preserve
    # the full content-free list even when the original ancestry is gone.
    assert api.batch([delete_event(version=6)]).json()["results"][0]["status"] == "deleted"
    notes = service(api)
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["provenanceReportIds"] == sorted([REPORT, report_b, report_c])
        assert notes._reports(db, {}, record) == {REPORT, report_b, report_c}


def test_shared_location_vectors_normalize_equal_version_tombstones_without_resurrection(
    api, location_vectors
):
    api.report()
    for index, vector in enumerate(location_vectors):
        external = f"shared-delete-{index}"
        target = {"reportId": REPORT, **vector["input"]}
        expected = {"reportId": REPORT, **vector["expected"]}
        original = note_event(external, target=target)
        assert api.batch([original]).json()["results"][0]["status"] == "applied"
        tombstone = {**delete_event(external), "target": target}
        assert api.batch([tombstone]).json()["results"][0]["status"] == "deleted"
        assert (
            api.batch([{**tombstone, "target": expected}]).json()["results"][0]["status"]
            == "duplicate"
        )
        assert (
            api.batch([{**original, "version": 3}]).json()["results"][0]["status"]
            == "source_deleted"
        )
        assert_error(api.request("GET", item_path(external)), 404, "not_found")


def test_preupgrade_tombstone_digest_migrates_only_after_proven_identical_retry(api):
    target = {**api.report(), "anchor": POSITION + "&pre=" + SECRET}
    tombstone = {**delete_event(), "target": target}
    assert api.batch([tombstone]).json()["results"][0]["status"] == "deleted"
    with api.kb.transaction(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        record["digest"] = hmac.new(_key(db), json_bytes(tombstone), hashlib.sha256).hexdigest()
        record.pop("semanticDigestVersion", None)
        _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])
    changed = {**tombstone, "target": {**target, "anchor": POSITION.replace("e=1", "e=2")}}
    assert api.batch([changed]).json()["results"][0]["status"] == "version_conflict"
    assert api.batch([tombstone]).json()["results"][0]["status"] == "duplicate"
    assert (
        api.batch([{**tombstone, "target": sanitize_report_target(target)}]).json()["results"][0][
            "status"
        ]
        == "duplicate"
    )
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["semanticDigestVersion"] == 2
        assert SECRET not in json.dumps(record)
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE kind='notes_wire_metadata'").fetchone()
    assert_error(api.put(note_event(version=3, target=target)), 410, "source_deleted")


@pytest.mark.parametrize("transport", ["put", "batch"])
@pytest.mark.parametrize("already_scrubbed", [False, True])
@pytest.mark.parametrize("republish", [False, True])
def test_legacy_digest_retention_before_first_retry(api, transport, already_scrubbed, republish):
    cutoff = NOW + 1
    target = {**api.report(cutoff=cutoff), "anchor": POSITION + "&pre=" + SECRET}
    original = note_event(target=target, highlightText="Q")
    assert api.put(original).status_code == 200
    inject_target(api, target, legacy_digest=True)
    with api.kb.transaction(OWNER) as db:
        legacy = _get(db, _item_key(SOURCE_APP, "note-one"))["digest"]
        if already_scrubbed:
            # Model a pre-fix worker which erased the body before migrating it.
            db.execute("UPDATE highlight_notes SET highlight_text='',source_archived=1")
    assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        if already_scrubbed:
            assert record["digest"] == legacy and "semanticDigestVersion" not in record
        else:
            assert record["semanticDigestVersion"] == 2
        assert (
            SECRET
            not in db.execute(
                "SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'"
            ).fetchone()[0]
        )

    def send(event, expected):
        response = api.put(event) if transport == "put" else api.batch([event])
        if transport == "put" and expected == "version_conflict":
            assert_error(response, 409, expected)
        else:
            assert response.status_code == 200, response.text
            outcome = response.json() if transport == "put" else response.json()["results"][0]
            assert outcome["status"] == expected

    if republish:
        notes = service(api, cutoff)
        published = export(api, notes)["events"][0]
        assert published["version"] == 2 and published["highlightText"] == ""
        send(original, "ignored_stale")
        send({**original, "highlightText": ""}, "ignored_stale")
        send(published, "duplicate")
        send({**published, "noteMarkdown": "Changed authored body"}, "version_conflict")
    else:
        # A redacted projection is not the original accepted v1 event.
        send({**original, "highlightText": ""}, "version_conflict")
        send(original, "duplicate")
        send({**original, "target": sanitize_report_target(target)}, "duplicate")
        send({**original, "highlightText": ""}, "version_conflict")


@pytest.mark.parametrize("repair", ["get", "export", "sweep"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("authored", [False, True])
def test_archival_version_ceiling_is_exportable_and_preserves_delete_concurrency(
    api, repair, legacy, authored
):
    cutoff = NOW + 1
    target = {**api.report(cutoff=cutoff), "anchor": POSITION}
    event = note_event(
        version=MAX_SAFE_INTEGER, target=target, noteMarkdown="Author" if authored else ""
    )
    assert api.put(event).status_code == 200
    notes = service(api)
    previous = export(api, notes)
    if legacy:
        inject_target(api, {**target, "anchor": POSITION + "&pre=" + SECRET})
        with api.kb.transaction(OWNER) as db:
            record = _get(db, _item_key(SOURCE_APP, "note-one"))
            record.update(archivalRedactionSynced=True, digest="")
            record.pop("archivalRedactionRevision", None)
            _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])
    notes = service(api, cutoff)
    member = api.control.get_member_authz(OWNER)
    if repair == "get":
        if authored:
            assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == MAX_SAFE_INTEGER
        else:
            with pytest.raises(NotesError) as exc:
                notes.get_item(member, SOURCE_APP, "note-one")
            assert exc.value.code == "not_found"
    elif repair == "sweep":
        assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    updated = export(api, notes, previous["nextCursor"])
    assert len(updated["events"]) == 1
    published = updated["events"][0]
    assert published["version"] == MAX_SAFE_INTEGER
    assert published["operation"] == ("upsert" if authored else "delete")
    assert SECRET not in json.dumps(published)
    if authored:
        assert published["highlightText"] == ""
        assert notes.get_item(member, SOURCE_APP, "note-one") == {
            **published,
            "noteId": api.request("GET", item_path()).json()["noteId"],
            "indexState": "pending",
        }
        assert api.put(published).json()["status"] == "duplicate"
        assert (
            api.batch([{**published, "highlightText": "Q"}]).json()["results"][0]["status"]
            == "version_conflict"
        )
        # Same-version client DELETE remains a conflict, even at the ceiling.
        assert_error(api.delete(version=MAX_SAFE_INTEGER), 409, "version_conflict")
    else:
        assert api.delete(version=MAX_SAFE_INTEGER).json()["status"] == "duplicate"
        assert_error(api.request("GET", item_path()), 404, "not_found")
    assert_error(api.delete(version=MAX_SAFE_INTEGER + 1), 422, "validation_failed")
    assert export(api, notes, updated["nextCursor"])["events"] == []
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["digest"] and record["version"] == MAX_SAFE_INTEGER
        assert (
            db.execute("SELECT max(version) FROM highlight_notes").fetchone()[0] == MAX_SAFE_INTEGER
        )


@pytest.mark.parametrize("retained", ["verified", "missing", "unverified"])
def test_legacy_retarget_repair_agrees_with_report_filtered_lists(api, retained):
    target_a = api.report(cutoff=NOW + 1)
    report_b = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    with api.control.transaction() as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(wb_research_reports)")]
        row = dict(
            db.execute("SELECT * FROM wb_research_reports WHERE report_id=?", (REPORT,)).fetchone()
        )
        row.update(
            report_id=report_b, job_id=report_b, job_number=2, user_readable_until=NOW + 86400
        )
        db.execute(
            f"INSERT INTO wb_research_reports({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            [row[c] for c in columns],
        )
    assert REPORT < report_b
    assert api.put(note_event(target=target_a)).status_code == 200
    target_b = {**target_a, "reportId": report_b}
    assert api.put(note_event(version=2, target=target_b)).status_code == 200
    inject_target(api, NONREPORT_TARGETS[0])
    if retained != "verified":
        with api.kb.transaction(OWNER) as db:
            record = _get(db, _item_key(SOURCE_APP, "note-one"))
            record["reportId"] = (
                None if retained == "missing" else "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
            )
            _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])
    canonical = report_b if retained == "verified" else REPORT
    notes = service(api, NOW + 1)
    member = api.control.get_member_authz(OWNER)
    view = notes.get_item(member, SOURCE_APP, "note-one")
    assert view["target"] == {"reportId": canonical, "sectionId": "/", "anchor": "/"}
    assert notes.list_items(member, report=canonical)["items"] == [view]
    other = REPORT if canonical == report_b else report_b
    assert notes.list_items(member, report=other)["items"] == []
    with api.kb.connection(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["reportId"] == canonical
        assert notes._reports(db, {}, record) == {REPORT, report_b}
    # Archiving A still restricts highlights after canonicalizing the target to B.
    with api.control.transaction() as db:
        db.execute(
            "UPDATE wb_research_reports SET archive_state='archived' WHERE report_id=?", (REPORT,)
        )
    assert_error(
        api.put(note_event(version=view["version"] + 1, target=target_b)), 410, "report_archived"
    )


def test_all_bundled_tree_pointers_survive_with_offsets_and_hostile_keys_fail_closed():
    reports = sorted((ROOT / "public/word-reports/topic-reports").rglob("report.json"))
    count = 0
    targets = []
    for path in reports:
        tree = build_report_tree(json.loads(path.read_text()), report_id=REPORT)
        pointers = {node.source_path for node in tree.nodes if node.level == 3}
        for pointer in pointers:
            anchor = f"wb-sel:v1?ptr={quote(pointer, safe='')}&s=1&e=3"
            target = {"reportId": REPORT, "sectionId": pointer, "anchor": anchor}
            assert sanitize_report_target(target) == target, (path, pointer)
            targets.append(target)
            count += 1
    assert len(reports) == 4 and count == 394
    script = (
        "import { sanitizeReportTarget } from './docs/contracts/notes-integration/mock_server.mjs';"
        "import { readFileSync } from 'node:fs';"
        "process.stdout.write(JSON.stringify(JSON.parse(readFileSync(0, 'utf8')).map(sanitizeReportTarget)));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        input=json.dumps(targets),
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert json.loads(result.stdout) == targets
    for key in [
        "privateReportText",
        "__proto__",
        "constructor",
        "原文",
        "a~1b",
        "inclusionCriteriaInjected",
    ]:
        pointer = "/methodology/" + key + "/0"
        assert (
            sanitize_report_target(
                {
                    "reportId": REPORT,
                    "sectionId": "/methodology",
                    "anchor": f"wb-sel:v1?ptr={pointer}&s=1&e=3",
                }
            )["anchor"]
            == "/methodology"
        )


@pytest.mark.parametrize("count", [240, 800])
def test_clean_archived_reads_skip_repairs_and_writes_in_under_100ms(api, monkeypatch, count):
    cutoff = NOW + 1
    target = api.report(cutoff=cutoff)
    seed_scaling_notes(
        api, monkeypatch, [note_event(f"fast-{i}", target=target) for i in range(count)]
    )
    notes = service(api, cutoff)
    member = api.control.get_member_authz(OWNER)
    previous = export(api, notes)
    # Complete the entire initial repair, including records beyond the first page.
    assert previous["hasMore"]
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM highlight_notes WHERE version=2 AND source_archived=1"
            ).fetchone()[0]
            == count
        )
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app GLOB '@notes-v1:dirty-*'"
        ).fetchone()

    def unexpected(*args, **kwargs):
        pytest.fail("Clean reads must skip physical scrub and reverse provenance repair")

    monkeypatch.setattr(api.kb, "_redact_note_metadata", unexpected)
    monkeypatch.setattr("research_workbench.agent_notes.service._derived_sources", unexpected)
    # A new service instance also uses the durable completed/dirty checks.
    notes = service(api, cutoff)
    with api.kb.connection(OWNER) as db:
        changes = db.total_changes
        statements = []
        db.set_trace_callback(statements.append)
        try:
            durations = []
            for _ in range(3):
                start = perf_counter()
                assert notes.get_item(member, SOURCE_APP, "fast-0")["highlightText"] == ""
                durations.append(perf_counter() - start)
            assert notes.list_items(member, limit=1)["items"]
            assert export(api, notes)["events"]
        finally:
            db.set_trace_callback(None)
        assert db.total_changes == changes
        assert max(durations) < 0.1, durations
        assert not any(sql.startswith(("UPDATE ", "INSERT ", "DELETE ")) for sql in statements)
        assert not any(sql.upper().startswith("BEGIN IMMEDIATE") for sql in statements)
        print(
            f"{count} archived notes: max unchanged GET {max(durations) * 1000:.2f}ms, zero writes"
        )


@pytest.mark.parametrize("reopen", [False, True])
def test_clean_get_list_and_export_succeed_under_reserved_wal_writer_lock(api, reopen):
    assert api.put(note_event(target=api.report(cutoff=NOW + 1))).status_code == 200
    notes = service(api, NOW + 1)
    member = api.control.get_member_authz(OWNER)
    export(api, notes)
    if reopen:
        assert api.kb.pool.evict(OWNER)
    path = api.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        writer.execute("BEGIN IMMEDIATE")
        try:
            assert notes.get_item(member, SOURCE_APP, "note-one")["highlightText"] == ""
            assert notes.list_items(member)["items"]
            assert export(api, notes)["events"]
        finally:
            writer.rollback()


def test_completed_archival_report_counts_do_not_increase_discovery_or_clean_get_queries(
    api, monkeypatch
):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    member = api.control.get_member_authz(OWNER)
    measurements = []
    previous = 1
    for count in (100, 1000):
        add_reports(
            api,
            [
                (f"{number:08x}-aaaa-4aaa-8aaa-aaaaaaaaaaaa", number, cutoff, "archived")
                for number in range(previous + 1, count + 1)
            ],
        )
        notes = service(api, cutoff)
        export(api, notes)
        with api.kb.transaction(OWNER) as db:
            for number in range(previous + 1, count + 1):
                _put(db, f"reconciled-report:{number:08x}-aaaa-4aaa-8aaa-aaaaaaaaaaaa", True, 0)
        statements = []
        connection = notes._research_connection

        @contextmanager
        def traced_catalog():
            with connection() as catalog:
                catalog.set_trace_callback(statements.append)
                try:
                    yield catalog
                finally:
                    catalog.set_trace_callback(None)

        monkeypatch.setattr(notes, "_research_connection", traced_catalog)
        with api.kb.connection(OWNER) as db:
            db.set_trace_callback(statements.append)
            try:
                candidates, dirty, due, _ = notes._repair_candidates(db, OWNER, now=cutoff)
                assert not candidates and not dirty and not due
                discovery_count = sum(sql.startswith("SELECT ") for sql in statements)
                statements.clear()
                assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == 2
                get_count = sum(sql.startswith("SELECT ") for sql in statements)
            finally:
                db.set_trace_callback(None)
        assert not any(
            sql.startswith(("BEGIN IMMEDIATE", "INSERT ", "UPDATE ", "DELETE "))
            for sql in statements
        )
        measurements.append((discovery_count, get_count))
        previous = count
    assert measurements[0] == measurements[1], measurements
    assert measurements[1][0] <= 8 and measurements[1][1] <= 40, measurements
    print(f"100/1,000 completed reports: discovery/GET SELECT counts {measurements}")


def test_lifecycle_discovery_uses_primary_key_revision_and_due_cutoff_indexes(api):
    api.report()
    notes = service(api)
    with api.kb.connection(OWNER) as db:
        dirty = db.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM note_sync_cursors WHERE source_app>=? AND source_app<? LIMIT 1",
            ("@notes-v1:dirty-", "@notes-v1:dirty."),
        ).fetchall()
        due = db.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM note_sync_cursors INDEXED BY notes_expiry_due "
            "WHERE source_app GLOB '@notes-v1:due-*' AND updated_at<=? LIMIT 1",
            (NOW,),
        ).fetchall()
    with notes._research_connection() as db:
        revisions = db.execute(
            "EXPLAIN QUERY PLAN SELECT value FROM wb_runtime_meta WHERE key GLOB '@notes-v1:lifecycle:change:*' "
            "AND json_extract(value,'$.owner')=? AND json_extract(value,'$.revision')>?",
            (OWNER, 0),
        ).fetchall()
    assert "source_app>? AND source_app<?" in " ".join(row[3] for row in dirty)
    assert "notes_expiry_due (updated_at<?)" in " ".join(row[3] for row in due)
    assert "wb_notes_lifecycle_changes (<expr>=? AND <expr>>?)" in " ".join(
        row[3] for row in revisions
    )


@pytest.mark.parametrize("keep_export_sequence", [False, True])
def test_export_sequence_indexes_initialize_and_migrate_without_changing_schema_contract(
    api, keep_export_sequence
):
    assert api.put(note_event()).status_code == 200
    with api.control.connection() as db:
        control_schema = list(db.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
        assert (
            db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 36
        )
    with api.kb.connection(OWNER) as db:
        indexes = {}
        for (filters, tombstones), index in EXPORT_SEQUENCE_INDEXES.items():
            assert [row[2] for row in db.execute(f"PRAGMA index_info({index})")] == [
                *([None] * len(filters)),
                "updated_at",
                "source_app",
            ]
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (index,)).fetchone()[0]
            assert "WHERE source_app GLOB '@notes-v1:item:*'" in sql
            assert ("json_extract(cursor,'$.operation')!='delete'" in sql) == (not tombstones)
            for field in filters:
                json_field = {"source": "sourceApp", "project": "projectId", "report": "reportId"}[
                    field
                ]
                assert f"json_extract(cursor,'$.{json_field}')" in sql
            indexes[index] = sql
        assert [row[2] for row in db.execute("PRAGMA index_info(notes_tombstone_source)")] == [
            "source_id",
            "source_type",
            "permanently_blocked",
        ]
        indexes["notes_tombstone_source"] = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='notes_tombstone_source'"
        ).fetchone()[0]
        assert set(indexes) == set(EXPORT_READ_INDEXES)
        tables = list(
            db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
        )
        metadata = tuple(db.execute("SELECT * FROM agent_kb_meta").fetchone())
        records = list(db.execute("SELECT * FROM note_sync_cursors ORDER BY source_app"))
        db.execute("PRAGMA user_version=73")
        # Tracking migrations already ran, and R4 may already have the base index.
        for index in indexes:
            if not keep_export_sequence or index != "notes_export_sequence":
                db.execute(f"DROP INDEX {index}")
    assert api.kb.pool.evict(OWNER)
    with api.kb.connection(OWNER) as db:
        assert {
            index: db.execute("SELECT sql FROM sqlite_master WHERE name=?", (index,)).fetchone()[0]
            for index in indexes
        } == indexes
        assert (
            list(db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name"))
            == tables
        )
        assert tuple(db.execute("SELECT * FROM agent_kb_meta").fetchone()) == metadata
        assert list(db.execute("SELECT * FROM note_sync_cursors ORDER BY source_app")) == records
        assert db.execute("PRAGMA user_version").fetchone()[0] == 73
    with api.control.connection() as db:
        assert (
            list(db.execute("SELECT name,sql FROM sqlite_master ORDER BY name")) == control_schema
        )


def test_clean_get_list_and_empty_export_have_bounded_sqlite_vm_steps(api, monkeypatch):
    cutoff = NOW + 1
    target = api.report(cutoff=cutoff)
    member = api.control.get_member_authz(OWNER)
    measurements = []
    query_plans = []
    item_plans = []
    previous = 0
    for count in (100, 1000):
        report_ids = [REPORT] + [
            f"{number:08x}-aaaa-4aaa-8aaa-aaaaaaaaaaaa" for number in range(2, count + 1)
        ]
        add_reports(
            api,
            [
                (report_ids[i - 1], i, cutoff, "online")
                for i in range(max(2, previous + 1), count + 1)
            ],
        )
        seed_scaling_notes(
            api,
            monkeypatch,
            [
                note_event(f"vm-{i + 1}", target={**target, "reportId": report_ids[i]})
                for i in range(previous, count)
            ],
        )
        notes = service(api, cutoff)
        checkpoint = None
        while True:
            page = export(api, notes, checkpoint)
            checkpoint = page["nextCursor"]
            if not page["hasMore"]:
                break
        with api.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM highlight_notes WHERE source_archived=1 AND version=2"
                ).fetchone()[0]
                == count
            )
            assert not notes._pending_repairs(db, OWNER)

        steps = {"private": 0, "catalog": 0}
        statements = []

        def private_step():
            steps["private"] += 1
            return 0

        def catalog_step():
            steps["catalog"] += 1
            return 0

        connection = notes._research_connection

        @contextmanager
        def measured_catalog():
            with connection() as db:
                changes = db.total_changes
                db.set_progress_handler(catalog_step, 1)
                db.set_trace_callback(statements.append)
                try:
                    yield db
                finally:
                    db.set_trace_callback(None)
                    db.set_progress_handler(None, 0)
                assert db.total_changes == changes

        monkeypatch.setattr(notes, "_research_connection", measured_catalog)
        operations = {
            "GET": lambda: notes.get_item(member, SOURCE_APP, "vm-1"),
            "list(limit=1)": lambda: notes.list_items(member, limit=1),
            "empty export": lambda: export(api, notes, checkpoint),
        }
        measured = {}
        with api.kb.connection(OWNER) as db:
            changes = db.total_changes
            for name, operation in operations.items():
                steps.update(private=0, catalog=0)
                db.set_progress_handler(private_step, 1)
                db.set_trace_callback(statements.append)
                try:
                    result = operation()
                finally:
                    db.set_trace_callback(None)
                    db.set_progress_handler(None, 0)
                measured[name] = dict(steps)
                if name == "GET":
                    assert result["version"] == 2 and result["highlightText"] == ""
                elif name == "list(limit=1)":
                    assert len(result["items"]) == 1 and result["hasMore"]
                else:
                    assert result["events"] == [] and not result["hasMore"]
            assert db.total_changes == changes
            for sql in set(statements):
                if sql.startswith("SELECT ") and "FROM note_sync_cursors" in sql:
                    plan = " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
                    query_plans.append(plan)
                    if "ORDER BY updated_at,source_app" in sql:
                        item_plans.append(plan)
        assert not any(
            sql.upper().startswith(
                ("BEGIN IMMEDIATE", "INSERT ", "UPDATE ", "DELETE ", "REPLACE ", "CREATE ")
            )
            for sql in statements
        )
        measurements.append(measured)
        previous = count
    print(f"100/1,000 reports, one archived note each; SQLite VM steps: {measurements}")
    expected_indexes = ("notes_active_sequence", "notes_export_source_sequence")
    assert len(item_plans) == 4
    assert all(
        any(f"SEARCH note_sync_cursors USING INDEX {index} " in plan for index in expected_indexes)
        for plan in item_plans
    ), item_plans
    assert all("SCAN " not in plan and "TEMP B-TREE" not in plan for plan in query_plans), (
        query_plans
    )
    for name in operations:
        for database in steps:
            small, large = (measurement[name][database] for measurement in measurements)
            assert large <= small + 32, (name, database, small, large)
            assert max(small, large) <= (2000 if database == "private" else 6000), (
                name,
                database,
                small,
                large,
            )


@pytest.mark.parametrize("unrelated_tombstones", [False, True])
def test_filtered_list_and_empty_export_seek_only_matching_entries(
    api, monkeypatch, unrelated_tombstones
):
    target = api.report()
    assert api.put(note_event("matching", target=target, projectId=PROJECT)).status_code == 200
    member = api.control.get_member_authz(OWNER)
    notes = service(api)
    checkpoint = export(api, notes)["nextCursor"]
    measurements = []
    previous = 1
    for count in (100, 1000):
        report_ids = {
            i: f"{i:08x}-aaaa-4aaa-8aaa-aaaaaaaaaaaa" for i in range(previous + 1, count + 1)
        }
        add_reports(api, [(rid, i, NOW + 86400, "online") for i, rid in report_ids.items()])
        events = []
        for i, rid in report_ids.items():
            event = note_event(
                f"unrelated-{i}", sourceApp="other-reader", target={**target, "reportId": rid}
            )
            events.append(event)
            if unrelated_tombstones:
                events.append(
                    {**delete_event(event["externalNoteId"]), "sourceApp": "other-reader"}
                )
        seed_scaling_notes(api, monkeypatch, events)
        # Complete dirty bookkeeping before measuring the unchanged read path.
        assert notes.get_item(member, SOURCE_APP, "matching")["version"] == 1
        steps = {"private": 0, "catalog": 0}
        statements = []

        def private_step():
            steps["private"] += 1
            return 0

        def catalog_step():
            steps["catalog"] += 1
            return 0

        connection = notes._research_connection

        @contextmanager
        def measured_catalog():
            with connection() as db:
                changes = db.total_changes
                db.set_progress_handler(catalog_step, 1)
                try:
                    yield db
                finally:
                    db.set_progress_handler(None, 0)
                assert db.total_changes == changes

        filters = {"source": SOURCE_APP, "project": PROJECT, "report": REPORT}
        operations = {}
        for mask in range(8):
            selected = {
                field: value
                for bit, (field, value) in enumerate(filters.items())
                if mask & (1 << bit)
            }
            for tombstones in (False, True):
                if selected or (unrelated_tombstones and not tombstones):
                    name = f"list({','.join(selected) or 'all'}; tombstones={tombstones})"
                    operations[name] = {**selected, "tombstones": tombstones}
        operations["empty export"] = {
            "source": SOURCE_APP,
            "tombstones": True,
            "cursor": checkpoint,
            "integration": INTEGRATION,
        }
        measured = {}
        with monkeypatch.context() as patch, api.kb.connection(OWNER) as db:
            patch.setattr(notes, "_research_connection", measured_catalog)
            changes = db.total_changes
            for name, parameters in operations.items():
                steps.update(private=0, catalog=0)
                db.set_progress_handler(private_step, 1)
                db.set_trace_callback(statements.append)
                try:
                    result = notes.list_items(member, limit=1, **parameters)
                finally:
                    db.set_trace_callback(None)
                    db.set_progress_handler(None, 0)
                measured[name] = dict(steps)
                assert not result["hasMore"]
                if name == "empty export":
                    assert result["events"] == []
                else:
                    assert [item["externalNoteId"] for item in result["items"]] == ["matching"]
            assert db.total_changes == changes
            plans, guard_plans = [], []
            for sql in set(statements):
                if sql.startswith("SELECT cursor FROM note_sync_cursors INDEXED BY "):
                    plan = " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
                    filter_count = sum(
                        f"json_extract(cursor,'$.{field}')=" in sql
                        for field in ("sourceApp", "projectId", "reportId")
                    )
                    assert plan.count("<expr>=?") == filter_count, (sql, plan)
                    plans.append(plan)
                elif sql.startswith("SELECT ") and "FROM kb_tombstones" in sql:
                    guard_plans.append(
                        " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
                    )
        assert len(plans) == len(operations)
        assert all("SEARCH note_sync_cursors USING INDEX " in plan for plan in plans), plans
        assert any("notes_tombstone_source" in plan for plan in guard_plans), guard_plans
        assert all(
            "SCAN " not in plan and "TEMP B-TREE" not in plan for plan in plans + guard_plans
        ), plans + guard_plans
        measurements.append(measured)
        previous = count
    reported = [
        {
            name: measurement[name]
            for name in (
                "list(report; tombstones=False)",
                "list(project; tombstones=False)",
                "empty export",
            )
        }
        for measurement in measurements
    ]
    print(f"100/1,000 reports; unrelated tombstones={unrelated_tombstones}; VM steps: {reported}")
    for name in measured:
        for database in steps:
            small, large = (measurement[name][database] for measurement in measurements)
            assert large <= small + 32, (name, database, small, large)
            assert max(small, large) <= (2000 if database == "private" else 7000)


@pytest.mark.parametrize("read", ["GET", "list", "export"])
def test_clock_rollback_after_deadline_discovery_completes_redaction_and_publication(
    api, monkeypatch, read
):
    cutoff = NOW + 1
    original = note_event(target=api.report(cutoff=cutoff))
    assert api.put(original).status_code == 200
    notes = service(api)
    first = export(api, notes)
    assert first["events"][0]["version"] == 1
    member = api.control.get_member_authz(OWNER)
    clock = [cutoff]
    monkeypatch.setattr(notes, "clock", lambda: clock[0])
    discover = notes._repair_candidates
    deadlines = []

    def rollback_after_discovery(*args, **kwargs):
        result = discover(*args, **kwargs)
        assert result[2]
        deadlines.append(result[2])
        clock[0] = cutoff - 1
        return result

    monkeypatch.setattr(notes, "_repair_candidates", rollback_after_discovery)
    if read == "GET":
        notes.get_item(member, SOURCE_APP, "note-one")
    elif read == "list":
        notes.list_items(member, limit=1)
    else:
        export(api, notes, first["nextCursor"])
    assert len(deadlines) == 1
    clock[0] = cutoff
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT highlight_text,source_archived,version,updated_at FROM highlight_notes"
        ).fetchone()
        assert tuple(row) == ("", 1, 2, cutoff)
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        assert record["archivalRedactionSynced"] and not record["archivalRedactionPending"]
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors INDEXED BY notes_expiry_due "
            "WHERE source_app GLOB '@notes-v1:due-*' AND updated_at<=?",
            (cutoff,),
        ).fetchone()
        assert not notes._pending_repairs(db, OWNER)
    view = notes.get_item(member, SOURCE_APP, "note-one")
    assert view["version"] == 2 and view["highlightText"] == ""
    assert view["noteMarkdown"] == original["noteMarkdown"]
    changed = export(api, notes, first["nextCursor"])
    assert len(changed["events"]) == 1
    assert changed["events"][0]["version"] == 2
    assert changed["events"][0]["highlightText"] == ""
    assert export(api, notes, changed["nextCursor"])["events"] == []


def test_unfinished_deadlines_survive_until_their_notes_are_redacted(api, monkeypatch):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    notes = service(api)
    checkpoint = export(api, notes)["nextCursor"]
    notes = service(api, cutoff)
    report_state, source_state = notes.report_state, api.kb._source

    def unfinished_report(*args, **kwargs):
        return {**report_state(*args, **kwargs), "archived": False}

    def unfinished_source(*args, **kwargs):
        source, _ = source_state(*args, **kwargs)
        return source, False

    with monkeypatch.context() as patch:
        patch.setattr(notes, "report_state", unfinished_report)
        patch.setattr(api.kb, "_source", unfinished_source)
        with api.kb.transaction(OWNER) as db:
            notes._reconcile_cold_archived_notes(db, OWNER)
            assert notes._pending_repairs(db, OWNER)
            assert (
                db.execute(
                    "SELECT count(*) FROM note_sync_cursors INDEXED BY notes_expiry_due "
                    "WHERE source_app GLOB '@notes-v1:due-*' AND updated_at<=?",
                    (cutoff,),
                ).fetchone()[0]
                == 2
            )
            assert tuple(
                db.execute("SELECT version,source_archived FROM highlight_notes").fetchone()
            ) == (1, 0)
    member = api.control.get_member_authz(OWNER)
    assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == 2
    changed = export(api, notes, checkpoint)
    assert len(changed["events"]) == 1 and changed["events"][0]["highlightText"] == ""
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)


def test_deleted_catalog_report_still_completes_due_physical_archival(api):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    checkpoint = export(api, service(api))["nextCursor"]
    with api.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_tombstones VALUES('job',?,?,?,?, 'deleted')",
            (REPORT, OWNER, PROJECT, NOW),
        )
    notes = service(api, cutoff)
    assert export(api, notes, checkpoint)["events"] == []
    with api.kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT highlight_text,source_archived,version FROM highlight_notes"
            ).fetchone()
        ) == ("", 1, 2)
        assert not notes._pending_repairs(db, OWNER)


def test_clean_owner_discovers_due_30_day_expiry_and_new_backdated_tombstones(api):
    cutoff = NOW + 30 * 86400
    target = api.report(cutoff=cutoff)
    report_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    add_reports(api, [(report_b, 2, cutoff + 30 * 86400, "online")])
    assert api.put(note_event(target=target)).status_code == 200
    assert api.put(note_event("later", target={**target, "reportId": report_b})).status_code == 200
    notes = service(api, cutoff - 1)
    member = api.control.get_member_authz(OWNER)
    checkpoint = export(api, notes)["nextCursor"]
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)
    notes = service(api, cutoff)
    assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == 2
    changed = export(api, notes, checkpoint)
    assert [(event["externalNoteId"], event["version"]) for event in changed["events"]] == [
        ("note-one", 2)
    ]
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)
    with api.control.transaction() as db:
        # Timestamps predate the prior reconciliation; revisions still discover it.
        db.execute(
            "INSERT INTO wb_research_tombstones VALUES('job',?,?,?,?, 'expired')",
            (report_b, OWNER, PROJECT, NOW - 86400),
        )
    view = notes.get_item(member, SOURCE_APP, "later")
    assert view["version"] == 2 and view["highlightText"] == ""
    changed = export(api, notes, changed["nextCursor"])
    assert [(event["externalNoteId"], event["version"]) for event in changed["events"]] == [
        ("later", 2)
    ]
    with api.control.transaction() as db:
        # The same tombstone row (same rowid/time) can become a permanent deletion.
        db.execute(
            "UPDATE wb_research_tombstones SET reason='deleted' WHERE object_id=?", (report_b,)
        )
    with pytest.raises(NotesError) as exc:
        notes.get_item(member, SOURCE_APP, "later")
    assert exc.value.code == "not_found"
    assert_error(
        api.put(note_event("later", version=3, target={**target, "reportId": report_b})),
        410,
        "source_deleted",
    )


def test_due_queue_survives_clock_regression_and_backdated_catalog_cutoff_change(api):
    assert api.put(note_event(target=api.report())).status_code == 200
    member = api.control.get_member_authz(OWNER)
    export(api, service(api, NOW + 1000))
    with api.control.transaction() as db:
        db.execute(
            "UPDATE wb_research_reports SET user_readable_until=? WHERE report_id=?",
            (NOW - 500, REPORT),
        )
    notes = service(api, NOW - 1000)
    assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == 1
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)
    notes = service(api, NOW - 500)
    view = notes.get_item(member, SOURCE_APP, "note-one")
    assert view["version"] == 2 and view["highlightText"] == ""
    notes = service(api, NOW - 2000)
    assert notes.get_item(member, SOURCE_APP, "note-one")["version"] == 2
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)


def test_read_rechecks_pending_work_after_releasing_snapshot_and_acquiring_writer(api, monkeypatch):
    assert api.put(note_event(target=api.report(cutoff=NOW + 1))).status_code == 200
    export(api, service(api))
    notes = service(api, NOW + 1)
    transaction = api.kb.transaction
    reconcile = notes._reconcile_cold_archived_notes
    acquisitions = []

    @contextmanager
    def competing_repair(owner):
        with transaction(owner) as db:
            assert db.execute("PRAGMA query_only").fetchone()[0] == 0
            # Model another reader completing the repair before this request's
            # writer recheck. Its initial read snapshot must already be gone.
            reconcile(db, owner)
            acquisitions.append(owner)
            yield db

    def redundant_repair(*args):
        pytest.fail("The writer recheck must skip a repair another reader already completed")

    monkeypatch.setattr(api.kb, "transaction", competing_repair)
    monkeypatch.setattr(notes, "_reconcile_cold_archived_notes", redundant_repair)
    view = notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
    assert view["version"] == 2 and view["highlightText"] == ""
    assert acquisitions == [OWNER]


def test_legacy_owner_without_repair_tracking_enqueues_existing_notes_once_on_reopen(api):
    target = api.report(cutoff=NOW + 1)
    assert api.put(note_event(target=target)).status_code == 200
    export(api, service(api))
    with api.kb.transaction(OWNER) as db:
        triggers = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND (name GLOB 'notes_dirty_*' OR name GLOB 'notes_expiry_*')"
            )
        ]
        for trigger in triggers:
            db.execute(f"DROP TRIGGER {trigger}")
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app IN (?,?)",
            ("@notes-v1:migration:repair-tracking-v1", "@notes-v1:migration:expiry-tracking-v1"),
        )
    inject_target(api, {**target, "anchor": POSITION + "&pre=" + SECRET})
    assert api.kb.pool.evict(OWNER)
    notes = service(api, NOW + 1)
    view = notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
    assert view["version"] == 2 and view["highlightText"] == ""
    assert view["target"]["anchor"] == POSITION
    with api.kb.connection(OWNER) as db:
        assert not notes._pending_repairs(db, OWNER)
        assert (
            SECRET
            not in db.execute(
                "SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'"
            ).fetchone()[0]
        )


@pytest.mark.parametrize("transport", ["put", "batch"])
def test_preexisting_redacted_head_with_empty_digest_is_repaired_without_reinterpreting_original(
    api, transport
):
    cutoff = NOW + 1
    target = {**api.report(cutoff=cutoff), "anchor": POSITION}
    original = note_event(target=target, highlightText="Q")
    assert api.put(original).status_code == 200
    notes = service(api, cutoff)
    previous = export(api, notes)
    head = previous["events"][0]
    assert head["version"] == 2 and head["highlightText"] == ""
    with api.kb.transaction(OWNER) as db:
        record = _get(db, _item_key(SOURCE_APP, "note-one"))
        record["digest"] = ""
        _put(db, _item_key(SOURCE_APP, "note-one"), record, record["sequence"])
    assert (
        notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")["version"] == 2
    )
    assert export(api, notes, previous["nextCursor"])["events"] == []
    for event, expected in [
        (original, "ignored_stale"),
        (head, "duplicate"),
        ({**head, "highlightText": "Q"}, "version_conflict"),
    ]:
        response = api.put(event) if transport == "put" else api.batch([event])
        if transport == "put" and expected == "version_conflict":
            assert_error(response, 409, "version_conflict")
        else:
            assert response.status_code == 200
            assert (response.json() if transport == "put" else response.json()["results"][0])[
                "status"
            ] == expected


@pytest.mark.parametrize("first_read", ["list", "export"])
def test_empty_digest_repair_preserves_distinct_sequences_and_single_item_pages(api, first_read):
    cutoff = NOW + 1
    target = api.report(cutoff=cutoff)
    response = api.batch([note_event(external, target=target) for external in ("first", "second")])
    assert response.status_code == 200
    assert all(item["status"] == "applied" for item in response.json()["results"])
    notes = service(api, cutoff)
    member = api.control.get_member_authz(OWNER)
    assert len(export(api, notes)["events"]) == 2
    with api.kb.transaction(OWNER) as db:
        records = sorted(
            (_get(db, _item_key(SOURCE_APP, external)) for external in ("first", "second")),
            key=lambda record: record["sequence"],
        )
        assert [record["sequence"] for record in records] == [7, 8]
        assert db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0] == 8
        lower = records[0]
        lower["digest"] = ""
        _put(db, _item_key(SOURCE_APP, lower["externalNoteId"]), lower, lower["sequence"])
    expected = [record["externalNoteId"] for record in records]
    for read in (first_read, "export" if first_read == "list" else "list"):
        cursor = None
        seen = []
        for page_number in range(2):
            page = notes.list_items(
                member,
                source=SOURCE_APP,
                limit=1,
                cursor=cursor,
                tombstones=read == "export",
                integration=INTEGRATION if read == "export" else None,
            )
            seen.extend(
                item["externalNoteId"] for item in page["events" if read == "export" else "items"]
            )
            assert page["hasMore"] == (page_number == 0)
            cursor = page["nextCursor"]
        assert seen == expected
        if read == "export":
            assert export(api, notes, cursor)["events"] == []
    with api.kb.connection(OWNER) as db:
        repaired = [_get(db, _item_key(SOURCE_APP, external)) for external in expected]
        assert [record["sequence"] for record in repaired] == [7, 8]
        assert repaired[0]["digest"]
        assert [
            row[0]
            for row in db.execute(
                "SELECT updated_at FROM note_sync_cursors WHERE source_app GLOB '@notes-v1:item:*' ORDER BY updated_at"
            )
        ] == [7, 8]
        assert db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0] == 8
        assert not notes._pending_repairs(db, OWNER)


def test_archival_cleanup_of_storage_only_note_does_not_invent_wire_metadata(api):
    cutoff = NOW + 1
    assert api.put(note_event(target=api.report(cutoff=cutoff))).status_code == 200
    with api.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM kb_nodes WHERE kind='notes_wire_metadata'")
    notes = service(api, cutoff)
    assert export(api, notes)["events"] == []
    with pytest.raises(NotesError) as exc:
        notes.get_item(api.control.get_member_authz(OWNER), SOURCE_APP, "note-one")
    assert exc.value.code == "not_found"
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT highlight_text,source_archived,version FROM highlight_notes"
        ).fetchone()
        assert tuple(row) == ("", 1, 2)


def test_mandatory_source_deletion_at_version_ceiling_exports_valid_tombstone(api):
    target = api.report()
    assert api.put(note_event(version=MAX_SAFE_INTEGER, target=target)).status_code == 200
    notes = service(api)
    previous = export(api, notes)
    assert purge_deleted_report(api.kb, OWNER, REPORT, now=NOW + 1)
    changed = export(api, notes, previous["nextCursor"])
    assert len(changed["events"]) == 1
    assert changed["events"][0]["version"] == MAX_SAFE_INTEGER
    assert changed["events"][0]["operation"] == "delete"
    assert api.delete(version=MAX_SAFE_INTEGER).json()["status"] == "duplicate"
    assert api.batch(changed["events"]).json()["results"][0]["status"] == "duplicate"


def test_memory_privacy_erasure_keeps_derived_note_tombstone_within_version_ceiling(api):
    session = api.kb.create_session(OWNER)
    memory_id = api.kb.propose_memory(OWNER, session, "Authored memory")
    api.kb.confirm_memory(OWNER, memory_id)
    assert api.put(note_event(version=MAX_SAFE_INTEGER)).status_code == 200
    notes = service(api)
    previous = export(api, notes)
    with api.kb.transaction(OWNER) as db:
        source = db.execute("SELECT source_id FROM highlight_notes").fetchone()[0]
        db.execute(
            "INSERT INTO agent_source_refs VALUES(?, 'source', ?)", ("memory:" + memory_id, source)
        )
        MemoriesService(notes)._erase_memory(db, OWNER, memory_id)
    updated = export(api, notes, previous["nextCursor"])
    assert len(updated["events"]) == 1
    assert updated["events"][0]["operation"] == "delete"
    assert updated["events"][0]["version"] == MAX_SAFE_INTEGER
    assert api.delete(version=MAX_SAFE_INTEGER).json()["status"] == "duplicate"
    assert api.batch(updated["events"]).json()["results"][0]["status"] == "duplicate"
