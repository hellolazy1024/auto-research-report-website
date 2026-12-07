"""Security and recovery checks kept inside Track 3's ownership boundary."""

import hashlib
import importlib
import json
import os
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace

import httpcore
import httpx
import pytest

from research_workbench import agent_storage
from research_workbench.agent_notes import (
    BoundedRateLimiter,
    EnvOrFileIntegrationSecretResolver,
    HMACAuthenticator,
    IntegrationPrincipal,
    NotesError,
    NotesPullSyncRunner,
    NotesSecurityLimits,
    NotesService,
    PullSyncProviderConfig,
    SecretNotFoundError,
    generate_nonce,
    parse_pull_sync_providers,
    pull_sync,
    sign_request_headers,
    validate_pull_base_url,
    verify,
)
from research_workbench.agent_notes.memories_api import MemoriesService
from research_workbench.agent_notes.validation import MAX_SAFE_INTEGER, json_bytes

# Reuse the existing real SQLite fixture without modifying its owning track.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_notes_memory_and_rbac_api as harness  # noqa: E402

api = harness.api
api_factory = harness.api_factory
database_factory = harness.database_factory
database_templates = harness.database_templates
python_signer = harness.python_signer
OWNER, NOW, INTEGRATION, SOURCE = (
    harness.OWNER,
    harness.NOW,
    harness.INTEGRATION,
    harness.SOURCE_APP,
)


def service(api, **kwargs):
    return NotesService(
        member_dependency=None,
        control_store=api.control,
        kb_store=api.kb,
        clock=lambda: NOW,
        **kwargs,
    )


def provider(**kwargs):
    return PullSyncProviderConfig(
        integration_id=INTEGRATION, base_url="https://provider.example", **kwargs
    )


def runner(api, notes, handler, **kwargs):
    return NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=notes,
        secret_resolver=api.resolve_secret,
        providers=[provider()],
        enabled=True,
        http_transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        **kwargs,
    )


def page(events=(), cursor="next", more=False):
    return {
        "identity": {"kind": "workbench_user_id", "value": OWNER},
        "events": list(events),
        "nextCursor": cursor,
        "hasMore": more,
    }


def principal():
    return IntegrationPrincipal(INTEGRATION, SOURCE, "", "GET", "/notes/export")


def assert_code(code, callable_, *args, **kwargs):
    with pytest.raises(NotesError) as error:
        callable_(*args, **kwargs)
    assert error.value.code == code


def test_secrets_rotation_precedence_permissions_and_redaction(tmp_path, monkeypatch):
    path = tmp_path / "secrets"

    def write(secret):
        path.write_text(
            json.dumps({"integrations": {"demo": {"active_key_id": "v2", "keys": {"v2": secret}}}})
        )
        path.chmod(0o600)

    write("B" * 16)
    resolver = EnvOrFileIntegrationSecretResolver(
        secrets_file=path,
        env={
            "WORKBENCH_NOTES_SECRETS_JSON": json.dumps(
                {"demo": {"active_key_id": "v1", "keys": {"v1": "A" * 16, "v2": "X" * 16}}}
            ),
            "WORKBENCH_NOTES_SECRET_demo__v3": "C" * 16,
        },
    )
    assert resolver.resolve_active("demo") == ("v2", b"B" * 16)
    assert resolver("demo", "v1") == b"A" * 16
    assert resolver("demo", "v3") == b"C" * 16
    calls = []
    import research_workbench.agent_notes.secret_resolver as module

    original = module.hmac.compare_digest
    monkeypatch.setattr(
        module.hmac, "compare_digest", lambda a, b: calls.append(1) or original(a, b)
    )
    resolver("demo", "v1")
    assert len(calls) == 3
    replacement = tmp_path / "replacement"
    replacement.write_text(json.dumps({"demo": {"keys": {"v2": "D" * 16}}}))
    replacement.chmod(0o600)
    os.replace(replacement, path)
    assert resolver("demo", "v2") == b"D" * 16
    for mode in (0o644, 0o640):
        path.chmod(mode)
        with pytest.raises(SecretNotFoundError) as error:
            resolver("demo", "v1")
        assert str(error.value) == "integration secret unavailable"
    path.unlink()
    path.symlink_to(replacement)
    with pytest.raises(SecretNotFoundError):
        resolver.configured_integrations()
    assert repr(resolver) == str(resolver) == "EnvOrFileIntegrationSecretResolver(<redacted>)"


@pytest.mark.parametrize(
    "raw",
    [
        '{"a":{"keys":{"v":"short"}}}',
        '{"a":{"keys":{},"unknown":1}}',
        '{"a":{},"a":{}}',
        '{"a b":{"keys":{}}}',
        "[1]",
        '{"a":{"keys":{"v":null}}}',
    ],
)
def test_invalid_secret_documents_fail_closed(raw):
    with pytest.raises(SecretNotFoundError):
        EnvOrFileIntegrationSecretResolver(env={"WORKBENCH_NOTES_SECRETS_JSON": raw})


@pytest.mark.parametrize("empty", ["", " \t\n"])
def test_empty_optional_environment_configuration(empty):
    env = {"WORKBENCH_NOTES_SECRETS_FILE": empty, "WORKBENCH_NOTES_SECRETS_JSON": empty}
    assert EnvOrFileIntegrationSecretResolver.from_env(env).configured_integrations() == ()
    assert (
        EnvOrFileIntegrationSecretResolver(secrets_file=empty, env={}).configured_integrations()
        == ()
    )
    assert parse_pull_sync_providers(empty) == ()
    with pytest.raises(SecretNotFoundError):
        EnvOrFileIntegrationSecretResolver.from_env(
            {**env, "WORKBENCH_NOTES_SECRET_demo__v1": empty}
        )


def test_limiter_capacity_regression_and_atomic_concurrency():
    clock = [100]
    limiter = BoundedRateLimiter(limit_per_window=10, max_buckets=1, clock=lambda: clock[0])
    with ThreadPoolExecutor(max_workers=16) as pool:
        decisions = list(pool.map(lambda _: limiter.check_and_consume("private-id")[0], range(100)))
    assert sum(decisions) == 10
    assert not limiter.check_only("other")[0]
    assert all(isinstance(key, bytes) and len(key) == 32 for key in limiter._buckets)
    clock[0] = 90
    assert limiter.check_only("private-id") == (False, 60)
    clock[0] = 160
    assert limiter.check_and_consume("other") == (True, 0)
    for invalid in (0, -1, True, "1"):
        with pytest.raises(ValueError):
            NotesSecurityLimits(max_nonces=invalid)
    with pytest.raises(ValueError):
        NotesSecurityLimits.from_env({"WORKBENCH_NOTES_MAX_NONCES": " 1"})


@pytest.mark.parametrize("style", ["legacy", "modern"])
def test_signing_roundtrip(style):
    fields = dict(
        integration_id="demo",
        timestamp=NOW,
        nonce=generate_nonce(),
        method="GET",
        path_and_query="/notes/export?since_cursor=a%2Fb",
    )
    headers = sign_request_headers(b"a" * 16, **fields, key_id="v1", header_style=style)
    assert len(fields["nonce"]) == 32 and "Content-Type" not in headers
    assert verify(
        headers["X-WB-Signature" if style == "modern" else "X-Signature-256"], b"a" * 16, **fields
    )


def test_nonce_replay_rate_capacity_and_disabled_precedence(api):
    auth = HMACAuthenticator(
        api.control, clock=lambda: NOW, webhook_rate_limit_per_minute=1, max_nonces=1
    )
    auth._consume_nonce_with_limits(INTEGRATION, "one", str(NOW - 300))
    assert_code("replay_detected", auth._consume_nonce_with_limits, INTEGRATION, "one", str(NOW))
    assert_code("rate_limited", auth._consume_nonce_with_limits, INTEGRATION, "two", str(NOW))
    auth = HMACAuthenticator(api.control, clock=lambda: NOW, max_nonces=1)
    assert_code(
        "storage_unavailable", auth._consume_nonce_with_limits, INTEGRATION, "two", str(NOW)
    )
    with api.control.connection() as db:
        rows = db.execute("SELECT nonce_digest,expires_at FROM wb_integration_nonces").fetchall()
        assert [tuple(row) for row in rows] == [("one", NOW + 601)]
    with api.control.transaction() as db:
        db.execute("UPDATE wb_external_integrations SET enabled=0")
    assert_code("invalid_signature", auth._consume_nonce_with_limits, INTEGRATION, "one", str(NOW))


def test_invalid_pat_prelookup_and_owner_budget(api, monkeypatch):
    notes = service(
        api,
        limits=NotesSecurityLimits(
            pat_invalid_rate_limit_per_minute=2, pat_rate_limit_per_minute=2
        ),
    )
    token = "wb_pat_aaaaaaaaaaaa_" + "A" * 43
    for _ in range(2):
        assert_code("unauthenticated", notes._pat, token, "GET")

    def no_db():
        pytest.fail("exhausted prefix must not query SQLite")

    monkeypatch.setattr(api.control, "connection", no_db)
    assert_code("rate_limited", notes._pat, token, "GET")
    for number in range(2):
        notes._consume_pat_limits({"token_id": str(number), "user_id": OWNER})
    assert_code("rate_limited", notes._consume_pat_limits, {"token_id": "third", "user_id": OWNER})
    assert notes.pat_rate_limiter.check_only("token:third")[0]


@pytest.mark.parametrize(
    "url",
    [
        "http://public.example",
        "https://127.0.0.1",
        "https://[::1]",
        "https://[::ffff:127.0.0.1]",
        "https://169.254.169.254",
        "https://100.64.1.1",
        "https://localhost",
        "https://a.internal",
        "https://a.local",
        "https://2130706433",
        "https://0177.0.0.1",
        "https://0x7f000001",
        "https://user:password@public.example",
        "https://public.example?secret",
        "https://public.example/#fragment",
    ],
)
def test_ssrf_blocks_unsafe_urls(url):
    with pytest.raises(ValueError):
        validate_pull_base_url(url)


def test_ssrf_dns_and_config_validation():
    def dns(*args, **kwargs):
        return [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", ("10.0.0.1", 443))]

    with pytest.raises(ValueError):
        validate_pull_base_url("https://public.example", resolve_dns=True, dns_resolver=dns)
    assert (
        validate_pull_base_url("http://127.0.0.1:9999", allow_loopback=True)
        == "http://127.0.0.1:9999"
    )
    parsed = parse_pull_sync_providers(
        '{"providers":[{"integration_id":"demo","base_url":"https://public.example","batch_limit":2,"timeout_seconds":1.5}]}'
    )
    assert parsed[0].page_limit == 2 and parsed[0].timeout_seconds == 1.5
    with pytest.raises(ValueError):
        parse_pull_sync_providers(
            [{"integration_id": "demo", "base_url": "https://public.example", "unknown": "secret"}]
        )


@pytest.mark.parametrize(
    "rebound", ["169.254.169.254", "127.0.0.1", "::ffff:127.0.0.1", "100.64.0.1"]
)
def test_pinned_backend_blocks_connect_time_dns_rebinding(api, monkeypatch, rebound):
    lookups = []

    def dns(host, port, *, cancel_event, **kwargs):
        lookups.append((host, port))
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))
        # URL preflight sees public DNS. Connection-time DNS also includes an
        # unsafe answer; validate all answers before dialing the public one.
        return (
            [public]
            if len(lookups) == 1
            else [public, (socket.AF_INET, socket.SOCK_STREAM, 6, "", (rebound, port))]
        )

    def no_socket(*args, **kwargs):
        pytest.fail("unsafe DNS answer must be rejected before opening a socket")

    monkeypatch.setattr(pull_sync.socket, "socket", no_socket)
    notes = service(api)
    pull = NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=notes,
        secret_resolver=api.resolve_secret,
        providers=[provider()],
        enabled=True,
        dns_resolver=dns,
        clock=lambda: NOW,
    )
    assert pull.tick()["errors"] == 1
    assert lookups == [("provider.example", 443)] * 2
    assert pull.health()["last_error_code"] == "provider_ssrf_blocked"
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] is None
    assert pull._client is None


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111"])
def test_pinned_backend_dials_literal_once_and_preserves_tls_hostname(monkeypatch, address):
    lookups, connections, tls, sent, closed = [], [], [], [], []

    class Socket:
        def __init__(self, family, kind):
            assert family == (socket.AF_INET6 if ":" in address else socket.AF_INET)
            assert kind == socket.SOCK_STREAM

        def settimeout(self, timeout):
            pass

        def setsockopt(self, *args):
            pass

        def connect(self, target):
            connections.append(target)

        def send(self, data):
            sent.append(bytes(data))
            return len(data)

        def recv(self, size):
            return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"

        def close(self):
            closed.append(True)

    def dns(host, port, **kwargs):
        lookups.append((host, port))
        assert len(lookups) == 1
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def unexpected_dns(*args, **kwargs):
        pytest.fail("connecting a validated literal must not perform another DNS lookup")

    def start_tls(stream, ssl_context, server_hostname=None, timeout=None):
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        tls.append(server_hostname)
        return stream

    monkeypatch.setattr(pull_sync.socket, "socket", Socket)
    monkeypatch.setattr(pull_sync.socket, "getaddrinfo", unexpected_dns)
    monkeypatch.setattr(pull_sync.SyncStream, "start_tls", start_tls)
    with httpx.Client(transport=pull_sync._PinnedHTTPTransport(dns), trust_env=False) as client:
        assert client.get("https://provider.example/notes/export").status_code == 200
    assert lookups == [("provider.example", 443)]
    assert connections == [(address, 443)]
    assert tls == ["provider.example"]
    assert b"Host: provider.example\r\n" in b"".join(sent)
    assert closed


@pytest.mark.parametrize(
    "error,expected",
    [
        (OSError("connect failed"), httpcore.ConnectError),
        (socket.timeout("timeout"), httpcore.ConnectTimeout),
    ],
)
def test_pinned_backend_closes_failed_connections(monkeypatch, error, expected):
    closed = []

    class Socket:
        def __init__(self, *args):
            pass

        def settimeout(self, timeout):
            pass

        def setsockopt(self, *args):
            pass

        def connect(self, target):
            raise error

        def close(self):
            closed.append(True)

    monkeypatch.setattr(pull_sync.socket, "socket", Socket)
    backend = pull_sync._PinnedNetworkBackend(
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    )
    with pytest.raises(expected):
        backend.connect_tcp("provider.example", 443, timeout=1)
    assert closed == [True]


def test_pull_reconciliation_preserves_concurrent_notes_and_deletes_ceiling(api):
    notes = service(api)
    for external, version in (
        ("missing", 1),
        ("concurrent", 1),
        ("ceiling", MAX_SAFE_INTEGER),
        ("seen", 1),
    ):
        assert api.put(harness.note_event(external, version)).status_code == 200
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": "expired"})
    responses = iter(
        [
            httpx.Response(410, json={"error": {"code": "cursor_expired"}}),
            httpx.Response(200, json=page([harness.note_event("seen")], "scan", True)),
            httpx.Response(200, json=page([], "complete")),
        ]
    )
    requests = []

    def handle(request):
        requests.append(request)
        return next(responses)

    pull = runner(api, notes, handle)
    pull.providers = (replace(provider(), max_pages_per_tick=2),)
    try:
        first = pull.tick()
        assert first["errors"] == 0 and first["reconciliations_completed"] == 0
        assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "expired"
        assert api.put(harness.note_event("concurrent", 2)).status_code == 200
        assert api.put(harness.note_event("new", 1)).status_code == 200
        second = pull.tick()
        assert second["reconciliations_completed"] == 1 and second["errors"] == 0
        assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "complete"
        with api.kb.connection(OWNER) as db:
            deleted = {
                row[0]: row[1]
                for row in db.execute(
                    "SELECT external_note_id,version FROM highlight_notes WHERE deleted_at IS NOT NULL"
                )
            }
            assert deleted == {"missing": 2, "ceiling": MAX_SAFE_INTEGER}
            keys = [
                row[0]
                for row in db.execute(
                    "SELECT source_app FROM note_sync_cursors WHERE source_app GLOB '@notes-v1:pull-*'"
                )
            ]
            assert keys == [
                "@notes-v1:pull-state:" + hashlib.sha256(INTEGRATION.encode()).hexdigest()
            ]
        assert len({request.headers["X-Nonce"] for request in requests}) == 3
        assert "since_cursor" not in requests[1].url.params
        assert requests[2].url.params["since_cursor"] == "scan"
        health = pull.health()
        assert health["total_reconciliations"] == 1
        assert OWNER not in json.dumps(health) and INTEGRATION not in json.dumps(health)
    finally:
        pull.stop()


@pytest.mark.parametrize("refreshed", [False, True])
@pytest.mark.parametrize("reconcile", [False, True])
def test_page_failure_leaves_durable_intent_and_no_partial_changes(
    api, monkeypatch, refreshed, reconcile
):
    notes = service(api)
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": "old"})
    if reconcile:
        notes.start_pull_reconciliation(principal(), OWNER)
    since = None if reconcile else "old"
    payload = page([harness.note_event("one"), harness.note_event("two")])
    commit = notes._commit

    def fail_second(db, member, event, **kwargs):
        if event["externalNoteId"] == "two":
            raise RuntimeError("private exception sentinel")
        return commit(db, member, event, **kwargs)

    monkeypatch.setattr(notes, "_commit", fail_second)
    with pytest.raises(RuntimeError):
        notes.apply_pull_page(principal(), OWNER, payload, since_cursor=since)
    intent = notes.read_pull_intent(OWNER, INTEGRATION)
    assert intent["from_cursor"] == since
    assert intent["scope"] == (
        notes.read_pull_reconciliation(OWNER, INTEGRATION)["scanId"] if reconcile else None
    )
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "old"
    if reconcile:
        assert notes.read_pull_reconciliation(OWNER, INTEGRATION)["scanCursor"] is None
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM highlight_notes").fetchone()[0] == 0
    restarted = service(api)
    if refreshed:
        payload = page([*payload["events"], harness.note_event("three")], "fresher")
    assert restarted.apply_pull_page(principal(), OWNER, payload, since_cursor=since)[
        "events_applied"
    ] == (3 if refreshed else 2)
    assert (
        restarted.apply_pull_page(principal(), OWNER, payload, since_cursor=since)["events_applied"]
        == 0
    )
    assert restarted.read_pull_intent(OWNER, INTEGRATION) is None
    assert restarted.read_pull_state(OWNER, INTEGRATION)["cursor"] == payload["nextCursor"]
    changed = {**payload, "events": [harness.note_event("changed")]}
    assert_code(
        "idempotency_conflict",
        restarted.apply_pull_page,
        principal(),
        OWNER,
        changed,
        since_cursor=since,
    )


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize("rejection", ["source_deleted", "report_archived", "version_conflict"])
def test_pull_terminal_item_rejections_commit_and_advance_cursor(api, reconcile, rejection):
    notes = service(api)
    if rejection == "version_conflict":
        assert api.put(harness.note_event("rejected")).status_code == 200
        rejected = harness.note_event("rejected", noteMarkdown="Conflicting body")
    else:
        target = api.report(
            deleted=rejection == "source_deleted",
            cutoff=NOW - 1 if rejection == "report_archived" else NOW + 86400,
        )
        rejected = harness.note_event("rejected", target=target)
    assert api.put(harness.note_event("remove")).status_code == 200
    if reconcile:
        notes.start_pull_reconciliation(principal(), OWNER)
    payload = page(
        [
            harness.note_event("one"),
            rejected,
            harness.delete_event("remove"),
            harness.note_event("two"),
        ],
        "advanced",
        more=reconcile,
    )
    outcome = notes.apply_pull_page(principal(), OWNER, payload)
    assert outcome == {"events_applied": 3, "events_rejected": 1, "reconciliations_completed": 0}
    assert notes.read_pull_intent(OWNER, INTEGRATION) is None
    if reconcile:
        assert notes.read_pull_reconciliation(OWNER, INTEGRATION)["scanCursor"] == "advanced"
        assert notes.read_pull_state(OWNER, INTEGRATION).get("cursor") is None
    else:
        assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "advanced"
    with api.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM highlight_notes WHERE external_note_id IN ('one','two') AND deleted_at IS NULL"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT deleted_at FROM highlight_notes WHERE external_note_id='remove'"
            ).fetchone()[0]
            is not None
        )
        if rejection == "source_deleted":
            assert (
                db.execute(
                    "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='note' AND source_id=?",
                    (api.kb._note_tombstone_id(SOURCE, "rejected"),),
                ).fetchone()[0]
                == 1
            )
    # Subsequent pages progress, and a daily-report retarget cannot undo the latch.
    next_events = [harness.note_event("rejected", 2)] if rejection == "source_deleted" else []
    next_outcome = notes.apply_pull_page(
        principal(), OWNER, page(next_events, "finished"), since_cursor="advanced"
    )
    assert next_outcome["events_rejected"] == int(rejection == "source_deleted")
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "finished"


@pytest.mark.parametrize("target_kind", ["report", "project"])
@pytest.mark.parametrize("foreign", [False, True])
def test_pull_preflight_still_rejects_unknown_or_foreign_targets(api, target_kind, foreign):
    notes = service(api)
    target = {
        "reportId": harness.REPORT,
        "sectionId": "/sections/0",
        "anchor": "/sections/0/paragraphs/0",
    }
    if foreign:
        api.report()
        with api.control.transaction() as db:
            table = "wb_research_reports" if target_kind == "report" else "wb_research_studies"
            db.execute(f"UPDATE {table} SET owner_user_id=?", (harness.OTHER,))
    changes = {"target": target} if target_kind == "report" else {"projectId": harness.PROJECT}
    payload = page([harness.note_event("valid"), harness.note_event("invalid", **changes)])
    assert_code("not_found", notes.apply_pull_page, principal(), OWNER, payload)
    assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] is None
    with api.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM highlight_notes").fetchone()[0] == 0


@pytest.mark.parametrize(
    "response,code",
    [
        (
            httpx.Response(302, headers={"location": "http://127.0.0.1"}),
            "provider_redirect_blocked",
        ),
        (httpx.Response(429, headers={"Retry-After": "23"}), "provider_rate_limited"),
        (httpx.Response(200, content=b'{"identity":1,"identity":2}'), "provider_invalid_json"),
        (httpx.Response(200, json=page([], "next", 1)), "provider_invalid_schema"),
    ],
)
def test_provider_failure_backoff_does_not_advance_cursor(api, response, code):
    notes = service(api)
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": "old"})
    pull = runner(api, notes, lambda request: response)
    try:
        assert pull.tick()["errors"] == 1
        state = notes.read_pull_state(OWNER, INTEGRATION)
        assert state["cursor"] == "old" and state["last_error_code"] == code
        assert state["next_retry_at"] == NOW + (23 if response.status_code == 429 else 5)
        assert pull.tick()["processed_targets"] == 0
    finally:
        pull.stop()


def test_disabled_runner_never_opens_transport_or_thread(api):
    notes = service(api)
    pull = NotesPullSyncRunner(
        control_store=api.control, kb_store=api.kb, notes_service=notes, secret_resolver=None
    )
    pull.start()
    assert pull.tick() == {
        "enabled": False,
        "status": "disabled",
        "processed_targets": 0,
        "pages_fetched": 0,
        "events_applied": 0,
        "reconciliations_completed": 0,
        "errors": 0,
    }
    assert pull._thread is None and pull._client is None
    pull.stop()


@pytest.mark.parametrize("failure", ["expired", "page_limit", "invalid", "oversized"])
def test_failed_full_snapshot_never_sweeps_and_can_resume(api, failure):
    notes = service(api)
    assert api.put(harness.note_event("keep")).status_code == 200
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": "old"})
    responses = [
        httpx.Response(410, json={"error": {"code": "cursor_expired"}}),
        httpx.Response(200, json=page([], "scan", True)),
    ]
    expected = {
        "expired": "reconcile_cursor_expired",
        "page_limit": "reconcile_page_limit_exceeded",
        "invalid": "provider_invalid_schema",
        "oversized": "provider_payload_too_large",
    }[failure]
    responses.append(
        {
            "expired": httpx.Response(410, json={"error": {"code": "cursor_expired"}}),
            "page_limit": httpx.Response(200, json=page([], "scan-two", True)),
            "invalid": httpx.Response(
                200,
                json={**page(), "identity": {"kind": "workbench_user_id", "value": harness.OTHER}},
            ),
            "oversized": httpx.Response(200, content=b"a" * 1025),
        }[failure]
    )
    response_iter = iter(responses)
    pull = runner(api, notes, lambda request: next(response_iter))
    pull.providers = (replace(provider(), max_reconcile_pages=1, max_response_bytes=1024),)
    try:
        assert pull.tick()["errors"] == 1
        assert notes.read_pull_state(OWNER, INTEGRATION)["cursor"] == "old"
        assert pull.health()["last_error_code"] == expected
        with api.kb.connection(OWNER) as db:
            assert db.execute("SELECT deleted_at FROM highlight_notes").fetchone()[0] is None
        reconciliation = notes.read_pull_reconciliation(OWNER, INTEGRATION)
        assert (reconciliation is None) == (failure in {"expired", "page_limit"})
    finally:
        pull.stop()


def test_successful_identical_empty_page_clears_backoff(api):
    notes = service(api)
    payload = page([], "same")
    notes.apply_pull_page(principal(), OWNER, payload)
    notes.apply_pull_page(principal(), OWNER, payload, since_cursor="same")
    state = notes.read_pull_state(OWNER, INTEGRATION)
    state.update(consecutive_failures=3, last_error_code="provider_timeout", next_retry_at=NOW)
    notes.write_pull_state(OWNER, INTEGRATION, state)
    notes.apply_pull_page(principal(), OWNER, payload, since_cursor="same", now=NOW + 60)
    state = notes.read_pull_state(OWNER, INTEGRATION)
    assert state["consecutive_failures"] == 0 and state["next_retry_at"] == 0
    assert state["last_success_at"] == NOW + 60


def test_modern_signing_rotation_and_encoded_cursor(api):
    notes = service(api)
    notes.write_pull_state(OWNER, INTEGRATION, {"cursor": "a/b?c=& ü"})
    secret = {"kid": "v1", "value": b"A" * 32}

    class Resolver:
        def resolve_active(self, integration):
            return secret["kid"], secret["value"]

    requests = []

    def handle(request):
        requests.append(request)
        assert verify(
            request.headers["X-WB-Signature"],
            secret["value"],
            integration_id=INTEGRATION,
            timestamp=request.headers["X-WB-Timestamp"],
            nonce=request.headers["X-WB-Nonce"],
            method="GET",
            path_and_query=request.url.raw_path.decode("ascii"),
        )
        return httpx.Response(200, json=page([], "next"))

    pull = runner(api, notes, handle)
    pull.secret_resolver = Resolver()
    pull.providers = (
        replace(provider(), header_style="modern", base_url="https://provider.example/api"),
    )
    try:
        assert pull.tick()["errors"] == 0
        secret.update(kid="v2", value=b"B" * 32)
        assert pull.tick()["errors"] == 0
        assert [r.headers["X-WB-Key-Id"] for r in requests] == ["v1", "v2"]
        assert requests[0].url.params["since_cursor"] == "a/b?c=& ü"
        assert requests[0].url.path == "/api/notes/export"
    finally:
        pull.stop()


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("kb_directory", [False, True])
def test_bypass_revocations_match_track_one_contract(
    api, monkeypatch, tmp_path, automatic, kb_directory
):
    calls = []
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "Root memory")
    api.kb.confirm_memory(OWNER, memory)
    child = api.kb.propose_memory(OWNER, session, "Derived memory", source_ids=["memory:" + memory])
    api.kb.confirm_memory(OWNER, child)
    with api.kb.connection(OWNER) as db:
        nodes = sorted(row[0] for row in db.execute("SELECT node_id FROM kb_nodes"))
    memories = sorted([memory, child])

    def record_revocation(
        data_dir,
        *,
        kind,
        owner_user_id,
        target_id,
        min_version=1,
        identity_aliases=(),
        revocation_dir=None,
        now_ns=None,
    ):
        assert data_dir == api.kb.data_dir
        assert owner_user_id == OWNER
        if kind == "memory_suppression":
            assert (
                target_id.startswith("memory_suppression:")
                and len(target_id.rsplit(":", 1)[1]) == 64
            )
            assert len(identity_aliases) == 2 and now_ns is not None and min_version > NOW
            return
        assert identity_aliases == () and now_ns is None
        assert revocation_dir == tmp_path / (
            "kb-revocations" if kb_directory else "auth-revocations"
        )
        with api.kb.connection(OWNER) as db:
            if kind in {"memory", "kb_node"}:
                # All records must be durable before the first destructive SQL.
                assert (
                    db.execute(
                        "SELECT count(*) FROM agent_memories WHERE state='committed'"
                    ).fetchone()[0]
                    == 2
                )
                assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == len(nodes)
            else:
                assert (
                    db.execute("SELECT 1 FROM kb_tombstones WHERE source_type='note'").fetchone()
                    is None
                )
        calls.append((kind, target_id, min_version))

    identities = []
    if automatic:
        native = importlib.import_module("research_workbench.agent_storage.revocation_log")
        module = ModuleType(native.__name__)
        module.__dict__.update(vars(native))
        module.record_revocation = record_revocation

        def note_identity(source, external):
            identities.append((source, external))
            return "note:" + hashlib.sha256(json_bytes([source, external])).hexdigest()

        module.note_revocation_identity = note_identity
        monkeypatch.setitem(sys.modules, module.__name__, module)
        monkeypatch.setattr(agent_storage, "revocation_log", module)
    if kb_directory:
        monkeypatch.setattr(api.kb, "revocation_dir", tmp_path / "kb-revocations", raising=False)
    notes = service(
        api,
        revocation_recorder=None if automatic else record_revocation,
        auth_config=SimpleNamespace(revocation_dir=tmp_path / "auth-revocations"),
    )
    member = api.control.get_member_authz(OWNER)
    MemoriesService(notes).transition(member, memory, "undo")
    target = api.report(deleted=True)
    outcome = notes.apply_pull_page(
        principal(), OWNER, page([harness.note_event("blocked", 7, target=target)])
    )
    assert outcome["events_rejected"] == 1
    target_id = "note:" + hashlib.sha256(json_bytes([SOURCE, "blocked"])).hexdigest()
    assert calls == [("memory", identity, 1) for identity in memories] + [
        ("kb_node", identity, 1) for identity in nodes
    ] + [("note", target_id, 7)]
    if automatic:
        assert identities == [(SOURCE, "blocked")]


def test_bypass_revocation_supports_object_id_keyword(api):
    calls = []

    def recorder(
        data_dir,
        *,
        kind,
        owner_user_id,
        object_id,
        min_version=1,
        identity_aliases=(),
        revocation_dir=None,
        now_ns=None,
    ):
        calls.append((data_dir, kind, owner_user_id, object_id, min_version))

    notes = service(api, revocation_recorder=recorder)
    notes.record_bypass_revocation(
        kind="memory", owner_user_id=OWNER, target_id="memory-id", min_version=2
    )
    assert calls == [(api.kb.data_dir, "memory", OWNER, "memory-id", 2)]


@pytest.mark.parametrize("stale", [False, True])
def test_rejected_memory_requests_emit_no_revocations(api, monkeypatch, stale):
    calls = []
    notes = service(api, revocation_recorder=lambda *args, **kwargs: calls.append(kwargs))
    session = api.kb.create_session(OWNER)
    memory = api.kb.propose_memory(OWNER, session, "Keep memory")
    api.kb.confirm_memory(OWNER, memory)
    member = api.control.get_member_authz(OWNER)
    if stale:
        current_member = notes.current_member
        checks = 0

        def recheck(snapshot, **kwargs):
            nonlocal checks
            checks += 1
            if checks == 3:
                api.role("viewer")
            return current_member(snapshot, **kwargs)

        monkeypatch.setattr(notes, "current_member", recheck)
    assert_code(
        "authz_stale" if stale else "state_conflict",
        MemoriesService(notes).transition,
        member,
        memory,
        "undo" if stale else "reject",
    )
    assert calls == []
    with api.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()[:] == ("committed", "Keep memory")


def test_public_storage_deletions_do_not_duplicate_bypass_revocations(api):
    calls = []
    notes = service(api, revocation_recorder=lambda *args, **kwargs: calls.append(kwargs))
    member = api.control.get_member_authz(OWNER)
    token = notes.issue_token(member, {"scopes": ["notes:read"]})
    notes.revoke_token(member, token["tokenId"])
    notes.apply_pull_page(principal(), OWNER, page([harness.note_event()]))
    notes.apply_pull_page(
        principal(), OWNER, page([harness.delete_event(version=2)], "delete"), since_cursor="next"
    )
    assert calls == []


def test_runner_lifecycle_and_concurrent_ticks(api):
    from threading import Event

    notes = service(api)
    requested, closed = Event(), Event()

    class Transport(httpx.BaseTransport):
        def handle_request(self, request):
            requested.set()
            return httpx.Response(200, json=page())

        def close(self):
            closed.set()

    pull = NotesPullSyncRunner(
        control_store=api.control,
        kb_store=api.kb,
        notes_service=notes,
        secret_resolver=api.resolve_secret,
        providers=[provider()],
        enabled=True,
        http_transport=Transport(),
        clock=lambda: NOW,
    )
    try:
        pull.start()
        thread = pull._thread
        pull.start()
        assert pull._thread is thread and requested.wait(5)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: pull.tick(), range(8)))
        assert all(result["errors"] == 0 for result in results)
    finally:
        pull.stop()
        pull.stop()
    assert closed.is_set() and not pull.health()["running"]


@pytest.mark.parametrize("failure", [False, True])
def test_direct_ticks_close_transports_without_stop(api, monkeypatch, failure):
    closed = []

    def no_client(**kwargs):
        pytest.fail("pull must not allocate an HTTPX client or CookieJar")

    monkeypatch.setattr(pull_sync.httpx, "Client", no_client)

    class Transport(httpx.MockTransport):
        def close(self):
            closed.append(True)

    pull = runner(api, service(api), lambda request: None)
    pull._transport = Transport(
        lambda request: httpx.Response(503) if failure else httpx.Response(200, json=page())
    )
    assert pull.tick()["errors"] == int(failure)
    assert pull._client is None and len(closed) == 1
    assert pull.tick(now=NOW + 300)["errors"] == int(failure)
    assert pull._client is None and len(closed) == 2


def test_runner_context_manager_stops_on_exception(api, monkeypatch):
    from threading import Event

    requested = Event()

    def handle(request):
        requested.set()
        return httpx.Response(200, json=page())

    pull = runner(api, service(api), handle)
    with pytest.raises(RuntimeError, match="context failure"), pull as entered:
        assert entered is pull
        pull.start()
        assert requested.wait(5)
        raise RuntimeError("context failure")
    assert pull._stop.is_set() and not pull._thread.is_alive() and pull._client is None
