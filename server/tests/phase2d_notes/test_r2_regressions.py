"""R2 ceiling-redaction semantics and owned DNS helper lifecycles."""

import gc
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from functools import partial

import dns_helpers
import pytest
import test_phase2d_security_and_pull as support

from research_workbench.agent_notes.validation import MAX_SAFE_INTEGER
from research_workbench.agent_storage.note_targets import sanitize_report_target

api = support.api
api_factory = support.api_factory
database_factory = support.database_factory
database_templates = support.database_templates
python_signer = support.python_signer
OWNER, NOW, INTEGRATION = support.OWNER, support.NOW, support.INTEGRATION


def _ceiling_note(api, *, deleted_null=False, legacy=False):
    event = support.harness.note_event(
        "ceiling", MAX_SAFE_INTEGER, target=api.report(), projectId=support.harness.PROJECT
    )
    if deleted_null:
        event["deletedAt"] = None
    assert api.put(event).status_code == 200
    if legacy:
        # Restore a pre-normalization wire target, including searchable context.
        with api.kb.transaction(OWNER) as db:
            row = db.execute(
                "SELECT node_id,body FROM kb_nodes WHERE kind='notes_wire_metadata'"
            ).fetchone()
            wire = json.loads(row["body"])
            wire["target"].update(
                sectionId="section-one", anchor="paragraph-one", context="legacyexcerptmarker"
            )
            db.execute(
                "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
                (json.dumps(wire), "legacyexcerptmarker", row["node_id"]),
            )
    return event


def _assert_erased(db, original):
    row = db.execute("SELECT * FROM highlight_notes WHERE external_note_id='ceiling'").fetchone()
    assert row["highlight_text"] == ""
    assert row["note_markdown"] == original["noteMarkdown"]
    assert row["source_archived"] == 1 and row["deleted_at"] is None
    assert row["version"] == MAX_SAFE_INTEGER
    assert not db.execute(
        "SELECT 1 FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
        (row["note_id"],),
    ).fetchone()
    nodes = db.execute("SELECT * FROM kb_nodes WHERE note_id=?", (row["note_id"],)).fetchall()
    assert "legacyexcerptmarker" not in json.dumps([dict(node) for node in nodes])
    assert not db.execute(
        "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'legacyexcerptmarker'"
    ).fetchall()
    for block in db.execute("SELECT block FROM kb_nodes_fts_data"):
        assert b"legacyexcerptmarker" not in bytes(block[0])
    wire = json.loads(next(node["body"] for node in nodes if node["kind"] == "notes_wire_metadata"))
    assert wire["target"] == sanitize_report_target(original["target"])
    for field in ("tags", "color", "projectId", "createdAt"):
        assert wire[field] == original[field]


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize("deleted_null", [False, True], ids=["incoming-null", "stored-null"])
@pytest.mark.parametrize("legacy", [False, True], ids=["canonical", "legacy"])
def test_h2_semantic_redaction_erases_before_any_checkpoint(
    api, monkeypatch, reconcile, deleted_null, legacy
):
    notes = support.service(api)
    event = _ceiling_note(api, deleted_null=deleted_null, legacy=legacy)
    redacted = {**event, "highlightText": "", "updatedAt": "2026-12-01T12:00:00Z"}
    if deleted_null:
        redacted.pop("deletedAt")
    else:
        redacted["deletedAt"] = None
    if reconcile:
        notes.start_pull_reconciliation(support.principal(), OWNER)
    checkpoints = []
    write = notes._write_pull

    def checkpoint(db, integration, kind, value):
        if kind in {"state", "reconcile"}:
            # Inspect the same transaction immediately BEFORE checkpoint writes.
            _assert_erased(db, event)
            checkpoints.append(kind)
        return write(db, integration, kind, value)

    monkeypatch.setattr(notes, "_write_pull", checkpoint)
    result = notes.apply_pull_page(support.principal(), OWNER, support.page([redacted]))
    assert result == {
        "events_applied": 1,
        "events_rejected": 0,
        "reconciliations_completed": int(reconcile),
    }
    assert checkpoints == (["reconcile", "state"] if reconcile else ["state"])
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "next"
    assert notes.read_pull_reconciliation(OWNER, INTEGRATION) is None
    with api.kb.connection(OWNER) as db:
        _assert_erased(db, event)
    assert api.put(redacted).json()["status"] == "duplicate"
    assert api.put(event).status_code == 409


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize(
    "field",
    [
        "noteMarkdown",
        "highlightText",
        "tags",
        "color",
        "projectId",
        "createdAt",
        "updatedAt",
        "target",
    ],
)
def test_h2_ceiling_redaction_rejects_other_mutations(api, monkeypatch, reconcile, field):
    notes = support.service(api)
    event = _ceiling_note(api, deleted_null=True)
    redacted = {**event, "highlightText": ""}
    redacted.pop("deletedAt")
    changes = {
        "noteMarkdown": "replacement body",
        "highlightText": "replacement excerpt",
        "tags": ["replacement"],
        "color": "blue",
        "projectId": None,
        "createdAt": "2026-12-01T08:00:00Z",
        "updatedAt": "2026-12-01T09:00:00Z",
        "target": {"dailyReportId": "daily-2026-12-01", "anchor": "elsewhere"},
    }
    if field == "projectId":
        redacted.pop(field)
    else:
        redacted[field] = changes[field]
    if reconcile:
        notes.start_pull_reconciliation(support.principal(), OWNER)
    outcomes = []
    outcome = notes._outcome

    def observe(*args, **kwargs):
        result = outcome(*args, **kwargs)
        outcomes.append(result["status"])
        return result

    monkeypatch.setattr(notes, "_outcome", observe)
    result = notes.apply_pull_page(support.principal(), OWNER, support.page([redacted]))
    assert result["events_applied"] == 0 and result["events_rejected"] == 1
    assert outcomes == ["version_conflict"]
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE external_note_id='ceiling'"
        ).fetchone()
        assert row["note_markdown"] == event["noteMarkdown"]
        assert row["highlight_text"] == event["highlightText"]
        assert row["source_archived"] == 0
        assert db.execute(
            "SELECT 1 FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
            (row["note_id"],),
        ).fetchone()
        wire = json.loads(
            db.execute(
                "SELECT body FROM kb_nodes WHERE node_id=?", ("note:" + row["note_id"] + ":wire",)
            ).fetchone()[0]
        )
        assert wire == {
            key: value
            for key, value in event.items()
            if key not in {"highlightText", "noteMarkdown"}
        }


def _descriptor_baseline():
    # Reap unrelated test garbage before measuring. Do not collect after DNS:
    # its own resources must be closed synchronously by the implementation.
    gc.collect()
    return len(os.listdir("/proc/self/fd"))


def _assert_reaped(processes):
    assert processes
    for proc in processes:
        assert proc.poll() is not None and proc.stdout.closed
        with pytest.raises(ChildProcessError):
            os.waitpid(proc.pid, os.WNOHANG)
    assert not any(thread.name == "notes-pull-dns" for thread in threading.enumerate())


@pytest.fixture
def dns_processes(monkeypatch):
    processes = []
    popen = support.pull_sync.subprocess.Popen

    def launch(args, **kwargs):
        assert args[:5] == [sys.executable, "-I", "-S", "-B", "-c"]
        assert kwargs == {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        proc = popen(args, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(support.pull_sync.subprocess, "Popen", launch)
    yield processes
    # Cleanup must already be finished by the caller, including error paths.
    _assert_reaped(processes)


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("ignore_term", [False, True])
@pytest.mark.parametrize("wait", [False, True], ids=["sleep", "event"])
def test_h4_blocking_pickled_resolver_is_killed_and_reaped(
    api, tmp_path, dns_processes, stop, ignore_term, wait
):
    marker = tmp_path / "entered"
    pull = support.NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=support.service(api),
        secret_resolver=api.resolve_secret,
        providers=[support.provider(timeout_seconds=30 if stop else 0.3)],
        enabled=True,
        dns_resolver=partial(
            dns_helpers.blocked, marker=str(marker), ignore_term=ignore_term, wait=wait
        ),
        clock=lambda: NOW,
    )
    start = time.monotonic()
    try:
        if stop:
            pull.start()
            until = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < until:
                threading.Event().wait(0.01)
            assert marker.exists()
            start = time.monotonic()
            pull.stop(timeout_seconds=0.5)
            assert not pull._thread.is_alive()
            assert pull.health()["last_error_code"] == "provider_unavailable"
        else:
            assert pull.tick()["errors"] == 1
            assert marker.exists()
            assert pull.health()["last_error_code"] == "provider_timeout"
        assert time.monotonic() - start < 1
        assert pull._budget is None
        _assert_reaped(dns_processes)
        assert dns_processes[0].returncode == (-signal.SIGKILL if ignore_term else -signal.SIGTERM)
    finally:
        pull.stop()


def test_h4_timed_out_resolver_cannot_starve_next_lookup(tmp_path, dns_processes):
    resolver = support.pull_sync._BoundedDNS(
        partial(dns_helpers.blocked_once, marker=str(tmp_path / "entered"))
    )
    stop = threading.Event()
    descriptors = _descriptor_baseline()
    with pytest.raises(support.pull_sync._PullFailure) as error:
        resolver.resolve(
            "provider.example", 443, budget=support.pull_sync._RequestBudget(0.3, stop)
        )
    assert error.value.code == "provider_timeout"
    _assert_reaped(dns_processes)
    result = resolver.resolve(
        "provider.example", 443, budget=support.pull_sync._RequestBudget(2, stop)
    )
    assert result[0][4] == ["8.8.8.8", 443]
    assert len(dns_processes) == 2
    assert len(os.listdir("/proc/self/fd")) == descriptors


@pytest.mark.parametrize(
    "resolver", [socket.getaddrinfo, dns_helpers.public, dns_helpers.large, dns_helpers.failed]
)
def test_h4_production_and_module_resolvers_leave_no_resources(dns_processes, resolver):
    dns = support.pull_sync._BoundedDNS(resolver)
    descriptors = _descriptor_baseline()
    for _ in range(3):
        budget = support.pull_sync._RequestBudget(2, threading.Event())
        if resolver is dns_helpers.failed:
            with pytest.raises(support.pull_sync._PullFailure) as error:
                dns.resolve("localhost", 443, budget=budget, type=socket.SOCK_STREAM)
            assert str(error.value) == "provider_network_error"
        else:
            assert dns.resolve("localhost", 443, budget=budget, type=socket.SOCK_STREAM)
        assert budget.processes == []
        _assert_reaped(dns_processes)
    assert len(os.listdir("/proc/self/fd")) == descriptors


def test_h4_monkeypatched_getaddrinfo_is_not_mistaken_for_production(monkeypatch, dns_processes):
    monkeypatch.setattr(socket, "getaddrinfo", dns_helpers.public)
    dns = support.pull_sync._BoundedDNS(socket.getaddrinfo)
    result = dns.resolve(
        "provider.example", 443, budget=support.pull_sync._RequestBudget(2, threading.Event())
    )
    assert result[0][4] == ["8.8.8.8", 443]


@pytest.mark.parametrize("stop", [False, True])
def test_h4_production_dispatch_cancels_and_reaps_stuck_helper(
    api, monkeypatch, tmp_path, dns_processes, stop
):
    # Keep the exact production dispatch and lifecycle; substitute a blocked
    # libc lookup inside its isolated interpreter, with no external network.
    marker = tmp_path / "entered"
    helper = support.pull_sync._DNS_HELPER
    prefix = (
        "import socket, time\n"
        "def blocked(*args, **kwargs):\n"
        f"    with open({str(marker)!r}, 'w') as ready: ready.write('ready')\n"
        "    time.sleep(3600)\n"
        "socket.getaddrinfo = blocked\n"
    )
    monkeypatch.setattr(support.pull_sync, "_DNS_HELPER", prefix + helper)
    pull = support.NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=support.service(api),
        secret_resolver=api.resolve_secret,
        providers=[support.provider(timeout_seconds=30 if stop else 0.3)],
        enabled=True,
        clock=lambda: NOW,
    )
    try:
        if stop:
            pull.start()
            until = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < until:
                threading.Event().wait(0.01)
            assert marker.exists()
            pull.stop(timeout_seconds=0.5)
            assert not pull._thread.is_alive()
        else:
            assert pull.tick()["errors"] == 1
            assert marker.exists()
            assert pull.health()["last_error_code"] == "provider_timeout"
        _assert_reaped(dns_processes)
    finally:
        pull.stop()


def test_h4_three_blocked_runners_stop_without_releasing_resolvers(api, tmp_path, dns_processes):
    pulls = []
    try:
        for index in range(3):
            marker = tmp_path / str(index)
            pull = support.NotesPullSyncRunner(
                control_store=api.control,
                kb_store=api.kb,
                notes_service=support.service(api),
                secret_resolver=api.resolve_secret,
                providers=[support.provider(timeout_seconds=30)],
                enabled=True,
                dns_resolver=partial(dns_helpers.blocked, marker=str(marker), ignore_term=True),
                clock=lambda: NOW,
            )
            pulls.append(pull)
            pull.start()
            until = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < until:
                threading.Event().wait(0.01)
            assert marker.exists()
        start = time.monotonic()
        for pull in pulls:
            pull.stop(timeout_seconds=0.5)
            assert not pull._thread.is_alive()
        assert time.monotonic() - start < 1.5
        assert len(dns_processes) == 3
        _assert_reaped(dns_processes)
    finally:
        for pull in pulls:
            pull.stop()


def test_h4_unsafe_unpicklable_resolver_is_rejected_without_invocation():
    calls = []

    def blocked(*args, **kwargs):
        calls.append(True)
        threading.Event().wait()

    with pytest.raises(ValueError, match="cancel_event or timeout"):
        support.pull_sync._BoundedDNS(blocked)
    assert calls == []
    assert not any(thread.name == "notes-pull-dns" for thread in threading.enumerate())


def test_h4_timeout_only_test_double_retries_without_threads():
    calls = []

    def dns(host, port, *, timeout, **kwargs):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError
        return dns_helpers.public(host, port)

    resolver = support.pull_sync._BoundedDNS(dns)
    assert resolver.resolve(
        "provider.example", 443, budget=support.pull_sync._RequestBudget(1, threading.Event())
    )
    assert len(calls) == 2 and all(0 < timeout <= 0.01 for timeout in calls)
    assert not any(thread.name == "notes-pull-dns" for thread in threading.enumerate())
