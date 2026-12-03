"""Executable reproductions of all seven independent R1 audit findings."""

import importlib.abc
import importlib.util
import json
import logging
import os
import socket
import sys
import threading
import time
from dataclasses import replace
from types import ModuleType

import httpx
import pytest
import test_phase2d_security_and_pull as support

from research_workbench import agent_storage
from research_workbench.agent_notes import EnvOrFileIntegrationSecretResolver, SecretNotFoundError
from research_workbench.agent_notes import service as service_module
from research_workbench.agent_notes.memories_api import MemoriesService
from research_workbench.agent_notes.validation import MAX_SAFE_INTEGER

api = support.api
api_factory = support.api_factory
database_factory = support.database_factory
database_templates = support.database_templates
python_signer = support.python_signer
OWNER, NOW, INTEGRATION = support.OWNER, support.NOW, support.INTEGRATION
REVOCATION_MODULE = "research_workbench.agent_storage.revocation_log"


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("file_input", [False, True])
def test_h1_both_secret_formats_rotation_and_active_keys(tmp_path, structured, wrapped, file_input):
    path = tmp_path / "credentials"

    def load(keys, active=None):
        entry = {"keys": keys} if structured else keys
        if active is not None:
            entry["active_key_id"] = active
        document = {"demo": entry}
        if wrapped:
            document = {"integrations": document}
        raw = json.dumps(document)
        if file_input:
            replacement = tmp_path / "replacement"
            replacement.write_text(raw)
            replacement.chmod(0o600)
            os.replace(replacement, path)
            return EnvOrFileIntegrationSecretResolver(secrets_file=path, env={})
        return EnvOrFileIntegrationSecretResolver.from_env({"WORKBENCH_NOTES_SECRETS_JSON": raw})

    resolver = load({"k1": "A" * 16})
    assert resolver.resolve_active("demo") == ("k1", b"A" * 16)
    rotated = load({"k1": "A" * 16, "k2": "B" * 16})
    if not file_input:
        resolver = rotated
    assert resolver.resolve("demo", "k1") == b"A" * 16
    assert resolver.resolve("demo", "k2") == b"B" * 16
    with pytest.raises(SecretNotFoundError):
        resolver.resolve_active("demo")
    if structured:
        rotated = load({"k1": "A" * 16, "k2": "C" * 16}, active="k2")
        if not file_input:
            resolver = rotated
        assert resolver.resolve_active("demo") == ("k2", b"C" * 16)
    rotated = load({"k2": "D" * 16})
    if not file_input:
        resolver = rotated
    assert resolver.resolve_active("demo") == ("k2", b"D" * 16)
    with pytest.raises(SecretNotFoundError):
        resolver.resolve("demo", "k1")


@pytest.mark.parametrize("file_input", [False, True])
@pytest.mark.parametrize(
    "entry",
    [
        "{}",
        '{"k1":null}',
        '{"k1":{}}',
        '{"k1":16}',
        '{"k 1":"AAAAAAAAAAAAAAAA"}',
        '{"k1":"short"}',
        '{"k1":"AAAAAAAAAAAAAAAA","k\\u0031":"BBBBBBBBBBBBBBBB"}',
        '{"keys":{"k1":"AAAAAAAAAAAAAAAA"},"extra":"BBBBBBBBBBBBBBBB"}',
        '{"keys":"AAAAAAAAAAAAAAAA"}',
        '{"keys":{"k1":"AAAAAAAAAAAAAAAA","k1":"BBBBBBBBBBBBBBBB"}}',
    ],
)
def test_h1_malformed_or_ambiguous_secrets_fail_closed(tmp_path, entry, file_input):
    raw = '{"demo":' + entry + "}"
    path = tmp_path / "credentials"
    path.write_text(raw)
    path.chmod(0o600)
    with pytest.raises(SecretNotFoundError):
        EnvOrFileIntegrationSecretResolver(
            env={} if file_input else {"WORKBENCH_NOTES_SECRETS_JSON": raw},
            secrets_file=path if file_input else None,
        )


@pytest.mark.parametrize("relative", [False, True])
def test_m1_parent_symlink_hot_reload_fails_closed_without_fd_leaks(
    tmp_path, monkeypatch, relative
):
    parent = tmp_path / "private"
    parent.mkdir()
    path = parent / "credentials"
    path.write_text(json.dumps({"demo": {"k1": "A" * 16}}))
    path.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    resolver = EnvOrFileIntegrationSecretResolver(
        secrets_file="private/credentials" if relative else path, env={}
    )
    assert resolver.resolve("demo", "k1") == b"A" * 16
    parent.rename(tmp_path / "older")
    parent.symlink_to(tmp_path / "older", target_is_directory=True)
    descriptors = len(os.listdir("/proc/self/fd"))
    for _ in range(50):
        with pytest.raises(SecretNotFoundError):
            resolver.resolve("demo", "k1")
    assert len(os.listdir("/proc/self/fd")) == descriptors
    with pytest.raises(SecretNotFoundError):
        EnvOrFileIntegrationSecretResolver(secrets_file="older/../older/credentials", env={})


@pytest.mark.parametrize("reconcile", [False, True])
def test_h2_ceiling_tombstone_commits_before_checkpoint(api, reconcile):
    notes = support.service(api)
    event = support.harness.note_event("ceiling", MAX_SAFE_INTEGER)
    assert api.put(event).status_code == 200
    deletion = support.harness.delete_event("ceiling", MAX_SAFE_INTEGER)
    # These public paths must retain ordinary same-version conflicts.
    assert api.delete("ceiling", version=MAX_SAFE_INTEGER).status_code == 409
    assert api.batch([deletion]).json()["results"][0]["status"] == "version_conflict"
    if reconcile:
        notes.start_pull_reconciliation(support.principal(), OWNER)
    payload = support.page([deletion], cursor="retained")
    result = notes.apply_pull_page(support.principal(), OWNER, payload)
    assert result == {
        "events_applied": 1,
        "events_rejected": 0,
        "reconciliations_completed": int(reconcile),
    }
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE external_note_id='ceiling'"
        ).fetchone()
        assert row["deleted_at"] is not None and row["version"] == MAX_SAFE_INTEGER
        assert row["highlight_text"] == row["note_markdown"] == ""
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE note_id=?", (row["note_id"],)
        ).fetchone()
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "retained"
    assert notes.read_pull_reconciliation(OWNER, INTEGRATION) is None
    assert notes.apply_pull_page(support.principal(), OWNER, payload)["events_applied"] == 0


@pytest.mark.parametrize("reconcile", [False, True])
def test_h2_ceiling_archival_redaction_erases_excerpt_only(api, reconcile):
    notes = support.service(api)
    event = support.harness.note_event("ceiling", MAX_SAFE_INTEGER, target=api.report())
    assert api.put(event).status_code == 200
    redacted = {**event, "highlightText": "", "updatedAt": "2026-12-01T12:00:00Z"}
    assert api.put(redacted).status_code == 409
    assert api.batch([redacted]).json()["results"][0]["status"] == "version_conflict"
    if reconcile:
        notes.start_pull_reconciliation(support.principal(), OWNER)
    result = notes.apply_pull_page(support.principal(), OWNER, support.page([redacted]))
    assert result["events_applied"] == 1 and result["events_rejected"] == 0
    with api.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE external_note_id='ceiling'"
        ).fetchone()
        assert row["highlight_text"] == "" and row["note_markdown"] == event["noteMarkdown"]
        assert row["source_archived"] == 1 and row["version"] == MAX_SAFE_INTEGER
        assert row["deleted_at"] is None
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
            (row["note_id"],),
        ).fetchone()
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "next"
    assert api.put(event).status_code == 409  # No restoration of the erased excerpt.
    assert api.put(redacted).json()["status"] == "duplicate"


@pytest.mark.parametrize("change", ["body", "target", "nonreport"])
def test_h2_trusted_ceiling_path_cannot_overwrite_unrelated_content(api, change):
    notes = support.service(api)
    event = support.harness.note_event("ceiling", MAX_SAFE_INTEGER)
    if change != "nonreport":
        event["target"] = api.report()
    assert api.put(event).status_code == 200
    redacted = {**event, "highlightText": ""}
    if change == "body":
        redacted["noteMarkdown"] = "replacement body"
    elif change == "target":
        redacted["target"] = {
            **event["target"],
            "sectionId": "/sections/1",
            "anchor": "/sections/1/paragraphs/0",
        }
    result = notes.apply_pull_page(support.principal(), OWNER, support.page([redacted]))
    assert result["events_rejected"] == 1 and result["events_applied"] == 0


def _install_revocation_failure(monkeypatch, failure):
    native = importlib.import_module(REVOCATION_MODULE)
    monkeypatch.delitem(sys.modules, REVOCATION_MODULE, raising=False)
    monkeypatch.delattr(agent_storage, "revocation_log")
    if failure.startswith("missing_"):
        module = ModuleType(REVOCATION_MODULE)
        module.__dict__.update(vars(native))
        module.record_revocation = lambda *args, **kwargs: None
        module.note_revocation_identity = lambda *args: "identity"
        delattr(module, failure.removeprefix("missing_"))
        monkeypatch.setitem(sys.modules, REVOCATION_MODULE, module)
        monkeypatch.setattr(agent_storage, "revocation_log", module, raising=False)
        return AttributeError

    class BrokenModule(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == REVOCATION_MODULE:
                return importlib.util.spec_from_loader(fullname, self)

        def create_module(self, spec):
            return None

        def exec_module(self, module):
            if failure == "internal_import":
                raise ModuleNotFoundError("broken dependency", name="revocation_dependency")
            raise RuntimeError("broken initialization")

    monkeypatch.setattr(sys, "meta_path", [BrokenModule(), *sys.meta_path])
    return ModuleNotFoundError if failure == "internal_import" else RuntimeError


@pytest.mark.parametrize(
    "failure",
    [
        "internal_import",
        "initialization",
        "missing_record_revocation",
        "missing_note_revocation_identity",
    ],
)
@pytest.mark.parametrize("operation", ["memory", "barrier"])
def test_h3_present_broken_revocation_module_never_commits(api, monkeypatch, failure, operation):
    notes = support.service(api)
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "Must survive failed erasure")
    api.kb.confirm_memory(OWNER, memory)
    event = support.harness.note_event("blocked", target=api.report(deleted=True))
    with monkeypatch.context() as patch:
        expected = _install_revocation_failure(patch, failure)
        with pytest.raises(expected):
            if operation == "memory":
                MemoriesService(notes).transition(
                    api.control.get_member_authz(OWNER), memory, "undo"
                )
            else:
                notes.apply_pull_page(support.principal(), OWNER, support.page([event]))
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM agent_memories WHERE memory_id=?", (memory,)).fetchone()[
                0
            ]
            == "committed"
        )
        assert db.execute("SELECT 1 FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()
        assert not db.execute("SELECT 1 FROM kb_tombstones WHERE source_type='note'").fetchone()
    assert notes.read_pull_state(OWNER, INTEGRATION).get("cursor") is None


def test_h3_exact_premerge_module_absence_is_allowed(api, monkeypatch):
    importlib.import_module(REVOCATION_MODULE)
    original = importlib.util.find_spec
    monkeypatch.delitem(sys.modules, REVOCATION_MODULE, raising=False)
    monkeypatch.delattr(agent_storage, "revocation_log")
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: None if name == REVOCATION_MODULE else original(name),
    )
    assert service_module._revocation_log() is None
    notes = support.service(api)
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "Erase on premerge branch")
    api.kb.confirm_memory(OWNER, memory)
    MemoriesService(notes).transition(api.control.get_member_authz(OWNER), memory, "undo")
    event = support.harness.note_event("blocked", target=api.report(deleted=True))
    assert (
        notes.apply_pull_page(support.principal(), OWNER, support.page([event]))["events_rejected"]
        == 1
    )
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM agent_memories WHERE memory_id=?", (memory,)).fetchone()[
                0
            ]
            == "retracted"
        )
        assert db.execute("SELECT 1 FROM kb_tombstones WHERE source_type='note'").fetchone()


def test_h4_slow_drip_body_exceeds_total_deadline(api):
    closed = threading.Event()

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            for byte in json.dumps(support.page()).encode():
                if closed.wait(0.01):
                    return
                yield bytes([byte])

        def close(self):
            closed.set()

    pull = support.runner(
        api, support.service(api), lambda request: httpx.Response(200, stream=Drip())
    )
    pull.providers = (replace(support.provider(), timeout_seconds=0.08),)
    start = time.monotonic()
    assert pull.tick()["errors"] == 1
    assert 0.06 <= time.monotonic() - start < 0.6
    assert pull.health()["last_error_code"] == "provider_timeout"
    assert closed.is_set() and pull._client is None


@pytest.mark.parametrize("stop", [False, True])
def test_h4_dns_deadline_and_stop_reclaim_worker(api, stop):
    entered, finished = threading.Event(), threading.Event()
    calls = []

    def dns(*args, cancel_event, **kwargs):
        calls.append(threading.current_thread())
        entered.set()
        try:
            cancel_event.wait()
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        finally:
            finished.set()

    pull = support.NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=support.service(api),
        secret_resolver=api.resolve_secret,
        providers=[support.provider(timeout_seconds=30 if stop else 0.08)],
        enabled=True,
        dns_resolver=dns,
        clock=lambda: NOW,
    )
    try:
        start = time.monotonic()
        if stop:
            pull.start()
            assert entered.wait(2)
            start = time.monotonic()
            pull.stop(timeout_seconds=0.5)
            assert not pull._thread.is_alive()
        else:
            assert pull.tick()["errors"] == 1
            assert pull.health()["last_error_code"] == "provider_timeout"
            # Cancellation reclaims the lookup so the same runner can retry.
            assert pull.tick(now=NOW + 300)["errors"] == 1
            assert len(calls) == 2
        assert time.monotonic() - start < 0.7
        assert finished.is_set()
        assert not any(thread.name == "notes-pull-dns" for thread in threading.enumerate())
    finally:
        pull.stop()


@pytest.mark.parametrize("phase", ["tls", "headers", "body", "drip"])
@pytest.mark.parametrize("stop", [False, True])
def test_h4_real_socket_deadline_and_stop_interrupt_blocked_io(api, monkeypatch, phase, stop):
    # Real socketpair I/O under the production budget stream: no external network.
    client, peer = socket.socketpair()
    entered = threading.Event()

    def connect(backend, *args, **kwargs):
        backend._budget.track(client)
        return support.pull_sync._DeadlineStream(client, backend._budget)

    # Retain the production transport/header/body processing while substituting
    # only its dial and TLS step with a local connected socket.
    monkeypatch.setattr(support.pull_sync._PinnedNetworkBackend, "connect_tcp", connect)
    if phase != "tls":
        monkeypatch.setattr(
            support.pull_sync._DeadlineStream, "start_tls", lambda stream, *a, **kw: stream
        )

    def respond():
        peer.settimeout(2)
        try:
            peer.recv(65536)
            if phase in {"body", "drip"}:
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{")
            entered.set()
            if phase == "drip":
                for _ in range(1000):
                    time.sleep(0.01)
                    peer.sendall(b" ")
            peer.recv(1)  # Wakes when cancellation shuts down the client socket.
        except OSError:
            pass
        finally:
            peer.close()

    server = threading.Thread(target=respond, daemon=True)
    server.start()
    pull = support.NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=support.service(api),
        secret_resolver=api.resolve_secret,
        providers=[support.provider(timeout_seconds=30 if stop else 0.1)],
        enabled=True,
        dns_resolver=lambda *a, cancel_event, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        ],
        clock=lambda: NOW,
    )
    try:
        start = time.monotonic()
        if stop:
            pull.start()
            assert entered.wait(2)
            start = time.monotonic()
            pull.stop(timeout_seconds=0.5)
            assert not pull._thread.is_alive()
        else:
            assert pull.tick()["errors"] == 1
            assert pull.health()["last_error_code"] == "provider_timeout"
        assert time.monotonic() - start < 0.7
        assert client.fileno() == -1
    finally:
        pull.stop()
        client.close()
        server.join(3)
        assert not server.is_alive()


def test_h5_hundreds_of_provider_cookies_are_never_stored_or_sent(api, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Pull Sync must have no HTTPX client or cookie jar")

    monkeypatch.setattr(httpx, "Client", forbidden)
    monkeypatch.setattr(httpx, "Cookies", forbidden)
    requests = []

    def handle(request):
        requests.append(request)
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            headers=[
                ("Set-Cookie", f"cookie_{len(requests)}_{n}=value; Max-Age=86400")
                for n in range(400)
            ],
            json=support.page(cursor=f"page-{len(requests)}", more=len(requests) < 3),
        )

    pull = support.runner(api, support.service(api), handle)
    assert pull.tick()["pages_fetched"] == 3
    assert len(requests) == 3 and pull._client is None
    assert not hasattr(pull._transport, "cookies")


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_m2_root_handlers_never_receive_cursor_or_query_secrets(api, monkeypatch, level):
    sentinel = "SENSITIVE_CURSOR_TOKEN_12345"
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    client, peer = socket.socketpair()
    requests = []

    def connect(backend, *args, **kwargs):
        backend._budget.track(client)
        return support.pull_sync._DeadlineStream(client, backend._budget)

    monkeypatch.setattr(support.pull_sync._PinnedNetworkBackend, "connect_tcp", connect)
    monkeypatch.setattr(
        support.pull_sync._DeadlineStream, "start_tls", lambda stream, *a, **kw: stream
    )

    def respond():
        peer.settimeout(2)
        try:
            requests.append(peer.recv(65536))
            body = json.dumps(support.page()).encode()
            # The real httpcore DEBUG trace includes these response headers
            # unless redacted before handlers. Providers can echo any token.
            peer.sendall(
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nX-Echo: {sentinel}\r\n\r\n".encode()
                + body
            )
        finally:
            peer.close()

    server = threading.Thread(target=respond, daemon=True)
    server.start()

    notes = support.service(api)
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": sentinel})
    pull = support.NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=notes,
        secret_resolver=api.resolve_secret,
        providers=[support.provider()],
        enabled=True,
        dns_resolver=lambda *a, cancel_event, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        ],
        clock=lambda: NOW,
    )
    root = logging.getLogger()
    previous = root.level
    handler = Capture()
    root.addHandler(handler)
    root.setLevel(level)
    try:
        assert pull.tick()["errors"] == 0
        assert b"since_cursor=" + sentinel.encode() in b"".join(requests)
        assert sentinel not in "\n".join(records)
        assert "since_cursor" not in "\n".join(records)
        logging.getLogger("httpcore.http11").log(level, "unrelated request remains visible")
        # Track 2's process-wide guard preserves transport metadata and strips
        # arbitrary messages even outside the pull request's thread-local guard.
        assert records[-1] in {"unrelated request remains visible", "http_transport_event"}
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)
        pull.stop()
        client.close()
        server.join(3)
        assert not server.is_alive()
