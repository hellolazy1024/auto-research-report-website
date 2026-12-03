"""R1 wire authority, live capacity, Track 3 contracts, and retry-budget probes."""

import asyncio
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpcore
import httpx
import pytest
from httpcore._backends.auto import AutoBackend
from httpcore._backends.sync import SyncBackend

from research_workbench import config, runner
from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
    _PublicTransport,
)
from research_workbench.agent_runtime.workers import build_notes_secret_resolver
from research_workbench.retrieval import tree_cache
from research_workbench.retrieval.systemone_client import (
    AsyncSystemOneDecisionClient,
    SystemOneConfig,
    SystemOneDecisionClient,
)
from research_workbench.retrieval.tree_builder import build_report_tree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
runtime = importlib.import_module("test_agent_runtime_and_sse")
outbox = importlib.import_module("test_research_skill_and_outbox")
matrix = importlib.import_module("test_phase2b_fault_matrix_e2e")
runner_tests = importlib.import_module("test_website_runner")
wiring = importlib.import_module("test_p0_2_config_llm_wiring")
env = runtime.env
private_configuration = runner_tests.private_configuration
templates, worlds = matrix.templates, matrix.worlds
SECRET = "private-r1-test-credential"


def tree(text="needle", identity="r1"):
    return build_report_tree({"sections": [{"title": "Section", "body": text}]}, report_id=identity)


def sqlite_bytes(index):
    return (
        index._connection.execute("PRAGMA page_count").fetchone()[0]
        * index._connection.execute("PRAGMA page_size").fetchone()[0]
    )


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("proxy", ["http://proxy.example:8080", "https://proxy.example:8443"])
def test_systemone_proxy_connect_authority_is_hostname(monkeypatch, kind, proxy):
    writes, tls_names, connections = [], [], []
    payload = json.dumps(
        {
            "model": "jev-1.14",
            "answers": {"q": {"type": "noul", "noul": 0.8}},
            "usage": {"input_tokens": 10, "output_tokens": 0},
        }
    ).encode()
    reads = [
        b"HTTP/1.1 200 Connection established\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(payload)).encode()
        + b"\r\nConnection: close\r\n\r\n"
        + payload,
    ]

    class Stream(httpcore.MockStream):
        def write(self, buffer, timeout=None):
            writes.append(buffer)
            return super().write(buffer, timeout)

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            assert ssl_context.check_hostname
            tls_names.append(server_hostname)
            return super().start_tls(ssl_context, server_hostname, timeout)

    class AsyncStream(httpcore.AsyncMockStream):
        async def write(self, buffer, timeout=None):
            writes.append(buffer)
            return await super().write(buffer, timeout)

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            assert ssl_context.check_hostname
            tls_names.append(server_hostname)
            return await super().start_tls(ssl_context, server_hostname, timeout)

    if kind == "sync":
        stream = Stream(reads)

        def connect(_backend, host, port, **kwargs):
            connections.append((host, port))
            return stream

        monkeypatch.setattr(SyncBackend, "connect_tcp", connect)
        with SystemOneDecisionClient(SECRET, config=SystemOneConfig(proxy=proxy)) as client:
            assert client.noul("state", {"q": "relevant?"}).scores["q"] == 0.8
    else:
        stream = AsyncStream(reads)

        async def connect(_backend, host, port, **kwargs):
            connections.append((host, port))
            return stream

        monkeypatch.setattr(AutoBackend, "connect_tcp", connect)

        async def scenario():
            async with AsyncSystemOneDecisionClient(
                SECRET, config=SystemOneConfig(proxy=proxy)
            ) as client:
                assert (await client.noul("state", {"q": "relevant?"})).scores["q"] == 0.8

        asyncio.run(scenario())
    proxy_url = httpx.URL(proxy)
    assert connections == [(proxy_url.host, proxy_url.port)]
    assert b"CONNECT opencode.ai:443 HTTP/1.1" in b"".join(writes)
    assert tls_names == ([proxy_url.host] if proxy_url.scheme == "https" else []) + ["opencode.ai"]
    assert stream._closed


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "100.64.0.1"]
)
def test_direct_rebinding_resolution_is_blocked(monkeypatch, address):
    async def scenario():
        resolved = ["93.184.216.34", address]
        seen = []

        async def resolve(host, port, **kwargs):
            return [(2, 1, 6, "", (resolved.pop(0), port))]

        async def send(_self, request):
            seen.append(
                (request.url.host, request.headers["host"], request.extensions["sni_hostname"])
            )
            return httpx.Response(200)

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
        async with _PublicTransport(trust_env=False) as transport:
            response = await transport.handle_async_request(
                httpx.Request("POST", "https://opencode.ai/test")
            )
            await response.aclose()
            with pytest.raises(AnswerLLMError, match="endpoint_blocked"):
                await transport.handle_async_request(
                    httpx.Request("POST", "https://opencode.ai/test")
                )
        assert seen == [("93.184.216.34", "opencode.ai", "opencode.ai")]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/v1",
        "https://169.254.169.254/v1",
        "https://[::1]/v1",
        "https://private.local/v1",
        "http://opencode.ai/v1",
        "https://224.0.0.1/v1",
    ],
)
def test_proxy_still_validates_target_syntax(endpoint):
    with pytest.raises(AnswerLLMError):
        AnswerLLMConfig(base_url=endpoint, strict_zdr=False, proxy="http://127.0.0.1:8080")


@pytest.mark.parametrize("billing", ["free", "balance", "byok", "go", "go-plus", "go-teams"])
def test_paid_billing_guard_with_strict_zdr_disabled(tmp_path, billing):
    settings = config.WorkbenchConfig.from_env(
        {
            "WORKBENCH_ORIGIN": "https://workbench.example.test",
            "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
            "WORKBENCH_ANSWER_LLM_API_KEY": SECRET,
            "WORKBENCH_ANSWER_LLM_STRICT_ZDR": "0",
        }
    )
    assert not settings.answer_llm.strict_zdr

    async def scenario():
        async with OpenAICompatibleAnswerLLMClient(
            settings.answer_llm,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    content=wiring.wire(billing_source=billing),
                    headers={"content-type": "text/event-stream"},
                )
            ),
        ) as client:
            if billing.startswith("go"):
                assert (await client.complete([])).text == "hello world"
            else:
                with pytest.raises(AnswerLLMError, match="^non_go_billing_source$"):
                    await client.complete([])

    asyncio.run(scenario())


@pytest.mark.parametrize("envelope", [False, True])
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("source", ["json", "file"])
def test_notes_documents_pass_config_runner_and_app(
    private_configuration, monkeypatch, capsys, worlds, envelope, structured, source
):
    path, settings = private_configuration
    entry = {"keys": {"k1": SECRET}, "active_key_id": "k1"} if structured else {"k1": SECRET}
    document = {"obsidian": entry}
    raw = json.dumps({"integrations": document} if envelope else document)
    if source == "file":
        secret_file = path.parent / "notes.json"
        secret_file.write_text(raw)
        secret_file.chmod(0o600)
        settings["WORKBENCH_NOTES_SECRETS_FILE"] = str(secret_file)
    else:
        settings["WORKBENCH_NOTES_SECRETS_JSON"] = raw
    settings["WORKBENCH_MINIMUM_FREE_BYTES"] = "0"
    path.write_text(json.dumps(settings))
    parsed = config.WorkbenchConfig.from_env(settings)
    assert build_notes_secret_resolver(parsed.notes)("obsidian", "k1") == SECRET.encode()
    monkeypatch.setattr(os, "environ", dict(os.environ))
    runner.main(["--config", str(path), "--check"])
    assert "Configuration validated" in capsys.readouterr().out
    original = matrix.create_app

    def create(**kwargs):
        kwargs["config"] = config.WorkbenchConfig.from_env(
            {
                **settings,
                "WORKBENCH_DATA_DIR": str(kwargs["config"].data_dir),
                "WORKBENCH_ORIGIN": kwargs["config"].origin,
            }
        )
        kwargs["integration_secret_resolver"] = None
        return original(**kwargs)

    monkeypatch.setattr(matrix, "create_app", create)
    world = worlds()
    assert world.client.get("/readyz").status_code == 200


@pytest.mark.parametrize(
    "document",
    [
        {"integrations": {"obsidian": {"k1": SECRET}}, "unexpected": SECRET},
        {"integrations": []},
        {"obsidian": {"keys": {"k1": SECRET}, "unexpected": SECRET}},
        {"obsidian": {"keys": SECRET}},
        {"obsidian": {"keys": {"k1": SECRET}, "active_key_id": None}},
        {"obsidian": {"bad key": SECRET}},
    ],
)
def test_invalid_notes_documents_are_sanitized(document):
    with pytest.raises(ValueError, match="^invalid notes secret configuration$") as caught:
        config.parse_notes_secrets(json.dumps(document))
    assert SECRET not in str(caught.value)


def test_notes_parser_matches_merged_track3():
    reference = (
        Path(__file__).resolve().parents[2]
        / "src/research_workbench/agent_notes/secret_resolver.py"
    )
    assert reference.is_file()
    spec = importlib.util.spec_from_file_location(
        "research_workbench.agent_notes._r1_reference", reference
    )
    module = importlib.util.module_from_spec(spec)
    # Compile the reference in memory: never create bytecode in Track 3.
    exec(compile(reference.read_bytes(), str(reference), "exec"), module.__dict__)
    for entry in [
        {"k1": SECRET},
        {"keys": {"k1": SECRET}, "active_key_id": "k1"},
        {"keys": {}},
        {"keys": {"k1": SECRET}, "active_key_id": "future"},
        {"unicode/key": "汉字" * 8},
    ]:
        for envelope in [False, True]:
            document = {"集成/obsidian": entry}
            raw = json.dumps({"integrations": document} if envelope else document)
            native = module.EnvOrFileIntegrationSecretResolver(
                env={"WORKBENCH_NOTES_SECRETS_JSON": raw}
            )
            actual = native._loaded()
            assert config.parse_notes_secrets(raw) == {
                name: {key: secret.decode() for key, secret in value["keys"].items()}
                for name, value in actual.items()
            }
    for raw in ['{"obsidian":{"k1":"' + SECRET + '","k1":"' + SECRET + '"}}', '{"x":NaN}']:
        with pytest.raises(ValueError):
            config.parse_notes_secrets(raw)
        with pytest.raises(module.SecretNotFoundError):
            module.EnvOrFileIntegrationSecretResolver(env={"WORKBENCH_NOTES_SECRETS_JSON": raw})


@pytest.mark.parametrize(
    "timeout,batch,valid", [(120, 100, True), (121, 100, False), (120, 101, False)]
)
def test_notes_pull_track3_boundaries(tmp_path, timeout, batch, valid):
    environment = {
        "WORKBENCH_ORIGIN": "https://workbench.example.test",
        "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
        "WORKBENCH_NOTES_PULL_TIMEOUT_SECONDS": str(timeout),
        "WORKBENCH_NOTES_PULL_BATCH_LIMIT": str(batch),
    }
    if valid:
        notes = config.WorkbenchConfig.from_env(environment).notes
        assert (notes.pull_timeout_seconds, notes.pull_batch_limit) == (120.0, 100)
    else:
        with pytest.raises(ValueError):
            config.WorkbenchConfig.from_env(environment)


def test_expiry_deferrals_never_consume_quarantine_budget(tmp_path):
    world = outbox.World(tmp_path / "outbox", version=4)
    try:
        identity, cutoff = str(uuid4()), world.now() + 3600
        world.kb.upsert_kb_source(outbox.OWNER, identity, readable_until=cutoff)
        world.kb.upsert_kb_node(
            outbox.OWNER, identity + ":leaf", identity, source_version=1, body="needle", level=3
        )
        event_id = world.event(identity, "source_expired")
        worker = world.worker(max_retries=1)
        for _ in range(3):
            assert worker.run_once()["failed"] == 0
            row = world.rows("SELECT * FROM wb_agent_outbox WHERE event_id=?", (event_id,))[0]
            assert (row["state"], row["attempts"], row["next_at"], row["error_code"]) == (
                "pending",
                0,
                cutoff,
                "source_archived",
            )
            assert worker.run_once()["claimed"] == 0
            # Reproduce repeated early delivery without changing the source cutoff.
            with world.control.transaction() as db:
                db.execute(
                    "UPDATE wb_agent_outbox SET next_at=? WHERE event_id=?", (world.now(), event_id)
                )
        world.clock[0] = cutoff + 1
        assert worker.run_once()["acked"] == 1
        row = world.rows("SELECT * FROM wb_agent_outbox WHERE event_id=?", (event_id,))[0]
        # The control-store ACK retains the last informational scheduling reason.
        assert (row["state"], row["attempts"], row["error_code"]) == ("done", 1, "source_archived")
        assert worker.health()["quarantined_total"] == worker.health()["retried_total"] == 0
    finally:
        world.kb.pool.close_all()


@pytest.mark.parametrize("max_retries", [1, 2])
def test_real_failures_still_quarantine(tmp_path, monkeypatch, max_retries):
    world = outbox.World(tmp_path / "failures", version=4)
    try:
        event_id = world.event(str(uuid4()), "source_deleted")
        worker = world.worker(max_retries=max_retries)

        def fail(_):
            raise RuntimeError(SECRET)

        monkeypatch.setattr(worker, "_prepare", fail)
        for _ in range(max_retries):
            assert worker.run_once()["failed"] == 1
            world.clock[0] += 100
        row = world.rows("SELECT * FROM wb_agent_outbox WHERE event_id=?", (event_id,))[0]
        assert (row["state"], row["attempts"], row["error_code"]) == (
            "done",
            max_retries,
            "quarantined:internal_error",
        )
    finally:
        world.kb.pool.close_all()


def test_pinned_audit_probe_rejects_uncharged_indexes(monkeypatch):
    value = tree()
    budget = tree_cache.estimate_tree_entry_bytes(value)
    cache = tree_cache.KBTreeCache(max_bytes=budget)
    original = tree_cache.LocalFTS5Index
    indexes = []

    def create(*args, **kwargs):
        index = original(*args, **kwargs)
        indexes.append(index)
        return index

    monkeypatch.setattr(tree_cache, "LocalFTS5Index", create)
    try:
        with cache.acquire("a", 1, "first", lambda: value) as pinned:
            for n in range(4):
                with (
                    pytest.raises(tree_cache.TreeCacheCapacityError),
                    cache.acquire("b", 1, str(n), lambda: value),
                ):
                    pytest.fail("full pinned cache must not allocate")
            assert len(indexes) == 1
            assert sqlite_bytes(pinned.index) <= cache.stats()["live_bytes"] <= budget
            assert cache.stats()["peak_bytes"] <= budget
    finally:
        cache.close()
    assert cache.stats()["live_bytes"] == cache.stats()["reserved_bytes"] == 0


@pytest.mark.parametrize("pinned", [False, True])
def test_disk_fallback_is_charged_bounded_and_unlinked(tmp_path, monkeypatch, pinned):
    monkeypatch.setattr(tree_cache.tempfile, "tempdir", str(tmp_path))
    value = tree("needle " * 50)
    estimated = tree_cache.estimate_tree_entry_bytes(value)
    budget = estimated * 2 - 4096 if pinned else estimated - 4096
    cache = tree_cache.KBTreeCache(max_bytes=budget)
    builder_bytes = tree_cache.estimate_tree_entry_bytes(value, include_fts_estimate=False)
    try:
        with ExitStack() as stack:
            if pinned:
                stack.enter_context(cache.acquire("a", 1, "pinned", lambda: value))
            with cache.acquire("b", 1, "disk", lambda: value, builder_bytes=builder_bytes) as entry:
                index = entry.index
                filename = Path(index._connection.execute("PRAGMA database_list").fetchone()[2])
                assert filename.is_file() and filename.parent.stat().st_mode & 0o777 == 0o700
                assert index._connection.execute("PRAGMA cache_size").fetchone()[0] == -128
                assert index._connection.execute("PRAGMA mmap_size").fetchone()[0] == 0
                assert index._connection.execute("PRAGMA temp_store").fetchone()[0] == 1
                assert index.search("needle")
                stats = cache.stats()
                assert stats["disk_fallbacks"] == 1
                assert stats["live_bytes"] == stats["current_bytes"] + stats["transient_bytes"]
                assert 0 < stats["transient_bytes"] <= stats["live_bytes"] <= budget
                assert stats["peak_bytes"] <= budget
            assert not filename.exists() and not filename.parent.exists()
            with pytest.raises(sqlite3.ProgrammingError):
                index.search("needle")
    finally:
        cache.close()
    assert not list(tmp_path.iterdir())
    assert cache.stats()["live_bytes"] == 0


def test_admission_wait_reuses_capacity_released_by_other_thread():
    value = tree()
    cache = tree_cache.KBTreeCache(max_bytes=tree_cache.estimate_tree_entry_bytes(value))
    started = Event()

    def contender():
        started.set()
        with cache.acquire("b", 1, "second", lambda: value) as entry:
            return bool(entry.index.search("needle"))

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with cache.acquire("a", 1, "first", lambda: value):
                pending = pool.submit(contender)
                assert started.wait(1)
            assert pending.result(timeout=2)
        assert cache.stats()["peak_bytes"] <= cache.max_bytes
    finally:
        cache.close()


def test_construction_reserved_before_builder_and_failure_releases_it():
    cache = tree_cache.KBTreeCache()

    def fail():
        assert 0 < cache.stats()["reserved_bytes"] <= cache.max_bytes
        assert cache.stats()["live_bytes"] == 0
        raise RuntimeError("builder failed")

    try:
        with (
            pytest.raises(RuntimeError, match="builder failed"),
            cache.acquire("a", 1, "fail", fail),
        ):
            pass
        assert cache.stats()["live_bytes"] == 0
    finally:
        cache.close()


def test_tiny_cache_runtime_uses_existing_fts_and_reauthorizes(env, monkeypatch):
    async def scenario():
        runtime.add_report(env, cutoff=env.clock() + 5)
        service = runtime.service(env)
        service.tree_cache.close()
        service.tree_cache = tree_cache.KBTreeCache(max_bytes=1024)
        monkeypatch.setattr(
            service.skills, "_tree", lambda _: pytest.fail("tiny cache must not build a tree")
        )
        try:
            context, _ = runtime.context_for(env, service)
            result = await service.skills.kb_decision_search(context, "evidence")
            assert result.data["hits"] and result.data["capacityFallback"]
            assert service.tree_cache.stats()["disk_fallbacks"] == 1
            env.clock.now += 5
            fresh, _ = runtime.context_for(env, service, session=context.session_id)
            assert not (await service.skills.kb_decision_search(fresh, "evidence")).data["hits"]
            assert service.tree_cache.stats()["live_bytes"] == 0
        finally:
            await service.aclose()

    asyncio.run(scenario())


def test_sqlite_page_limit_prevents_underestimated_growth_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(tree_cache.tempfile, "tempdir", str(tmp_path))
    value = tree()
    cache = tree_cache.KBTreeCache(
        max_bytes=tree_cache.estimate_tree_entry_bytes(value) + 512 * 1024
    )
    original = tree_cache.LocalFTS5Index
    samples, memory_indexes = [], []

    class GrowingIndex(original):
        def index_tree(self, value):
            memory_indexes.append(self)
            super().index_tree(value)
            self._connection.execute("CREATE TABLE growth_probe(body BLOB)")
            # Simulate unexpectedly large SQLite postings. The connection must
            # raise SQLITE_FULL before its allocation exceeds its reservation.
            for _ in range(1000):
                with self._connection:
                    self._connection.execute("INSERT INTO growth_probe VALUES(zeroblob(32768))")
                samples.append(sqlite_bytes(self))
                stats = cache.stats()
                assert samples[-1] <= stats["reserved_bytes"]
                assert stats["live_bytes"] + stats["reserved_bytes"] <= cache.max_bytes
            pytest.fail("SQLite page growth was not capped")

    monkeypatch.setattr(tree_cache, "LocalFTS5Index", GrowingIndex)
    try:
        with cache.acquire("a", 1, "grow", lambda: value) as entry:
            assert samples and entry.index.search("needle")
            assert entry.index._connection.execute("PRAGMA database_list").fetchone()[2]
            assert cache.stats()["disk_fallbacks"] == 1
            with pytest.raises(sqlite3.ProgrammingError):
                memory_indexes[0].search("needle")
        assert cache.stats()["live_bytes"] == cache.stats()["reserved_bytes"] == 0
        assert not list(tmp_path.iterdir())
    finally:
        cache.close()


@pytest.mark.parametrize("during_build", [False, True])
def test_disk_fallback_cleanup_on_failure(tmp_path, monkeypatch, during_build):
    monkeypatch.setattr(tree_cache.tempfile, "tempdir", str(tmp_path))
    value = tree()
    cache = tree_cache.KBTreeCache(max_bytes=tree_cache.estimate_tree_entry_bytes(value) - 4096)

    def fail(*_):
        raise RuntimeError("controlled failure")

    if during_build:
        monkeypatch.setattr(tree_cache._DiskIndex, "index_tree", fail)
    try:
        with (
            pytest.raises(RuntimeError, match="controlled failure"),
            cache.acquire("a", 1, "fail", lambda: value),
        ):
            fail()
        assert cache.stats()["live_bytes"] == cache.stats()["reserved_bytes"] == 0
        assert not list(tmp_path.iterdir())
    finally:
        cache.close()


def test_exact_r1_594598_byte_probe_with_pinned_and_oversized_trees(tmp_path, monkeypatch):
    monkeypatch.setattr(tree_cache.tempfile, "tempdir", str(tmp_path))
    cache = tree_cache.KBTreeCache(max_bytes=594_598)
    small, oversized = tree(), tree("needle " * 5000)
    accepted, rejected = [], []
    try:
        with ExitStack() as leases:
            for n in range(6):
                try:
                    entry = leases.enter_context(cache.acquire("a", 1, str(n), lambda: small))
                except tree_cache.TreeCacheCapacityError:
                    rejected.append(n)
                else:
                    accepted.append(entry)
                    assert entry.index.search("needle")
                stats = cache.stats()
                assert stats["live_bytes"] + stats["reserved_bytes"] <= 594_598
                assert stats["peak_bytes"] <= 594_598
                assert sum(sqlite_bytes(entry.index) for entry in accepted) <= 594_598
            assert accepted and rejected
            with (
                pytest.raises(tree_cache.TreeCacheCapacityError),
                cache.acquire("a", 1, "oversized", lambda: oversized),
            ):
                pytest.fail("oversized allocation must not bypass pinned capacity")
        assert cache.stats()["live_bytes"] == 0
        with (
            pytest.raises(tree_cache.TreeCacheCapacityError),
            cache.acquire("b", 1, "oversized", lambda: oversized),
        ):
            pytest.fail("oversized tree plus disk pager must fit its reservation")
        assert cache.stats()["live_bytes"] == cache.stats()["reserved_bytes"] == 0
        assert cache.stats()["oversized_bypasses"] > 0
    finally:
        cache.close()
    assert not list(tmp_path.iterdir())


def test_concurrent_two_mib_expansion_never_enters_small_tree_reservation(env, monkeypatch):
    from research_workbench.agent_storage import UserKBStore

    async def scenario():
        service = runtime.service(env, tree_cache=tree_cache.KBTreeCache(max_bytes=512 * 1024))
        context, _ = runtime.context_for(env, service)
        writer = UserKBStore(env.kb.data_dir, clock=env.clock)
        original_size = service.skills._tree_bytes
        original_tree = service.skills._tree
        builds, estimates = [], []
        identity = str(uuid4())

        def preflight(db):
            size = original_size(db)
            assert db.in_transaction
            estimates.append(size)
            if len(estimates) == 1:
                # An independent pool commits in WAL while the reader holds the
                # snapshot that produced the 256 KiB empty-tree estimate.
                writer.upsert_kb_source(runtime.OWNER, identity, readable_until=env.clock() + 3600)
                with writer.transaction(runtime.OWNER) as other:
                    for n in range(128):
                        body = "evidence " + "x" * 16384
                        other.execute(
                            "INSERT INTO kb_nodes(node_id,source_id,level,kind,retention_class,body,search_text,created_at,updated_at) VALUES(?,?,3,'chunk','source_excerpt',?,?,?,?)",
                            (f"{identity}:{n}", identity, body, body, env.clock(), env.clock()),
                        )
            return size

        def build(context, *, db, reserved_bytes):
            assert db.in_transaction
            assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
            assert reserved_bytes == service.tree_cache.stats()["reserved_bytes"] == 262144
            value = original_tree(context, db=db, reserved_bytes=reserved_bytes)
            actual = tree_cache.estimate_tree_entry_bytes(value[0], include_fts_estimate=False)
            builds.append(actual)
            assert actual <= reserved_bytes
            return value

        monkeypatch.setattr(service.skills, "_tree_bytes", preflight)
        monkeypatch.setattr(service.skills, "_tree", build)
        try:
            result = await service.skills.kb_decision_search(context, "evidence")
            assert result.data["capacityFallback"] and result.data["hits"]
            assert estimates == [262144] and builds
            stats = service.tree_cache.stats()
            assert stats["live_bytes"] <= stats["max_bytes"]
            assert stats["peak_bytes"] <= stats["max_bytes"]
            assert stats["reserved_bytes"] == 0
            assert env.kb.pool.stats()["in_use_count"] == writer.pool.stats()["in_use_count"] == 0
            with env.kb.connection(runtime.OWNER) as db:
                assert not db.in_transaction
                assert (
                    db.execute("SELECT sum(length(body)) FROM kb_nodes").fetchone()[0]
                    > 2 * 1024 * 1024
                )
            # A subsequent snapshot rejects the expansion before invoking _tree.
            result = await service.skills.kb_decision_search(context, "evidence")
            assert result.data["capacityFallback"] and result.data["hits"]
            assert len(builds) == 1
        finally:
            writer.pool.close_all()
            await service.aclose()
        assert (
            service.tree_cache.stats()["live_bytes"]
            == service.tree_cache.stats()["reserved_bytes"]
            == 0
        )

    asyncio.run(scenario())


def test_pinned_snapshot_never_waits_for_another_tree_builder(env):
    entered, release = Event(), Event()
    cache = tree_cache.KBTreeCache(max_bytes=2 * 1024 * 1024)
    service = runtime.service(env, tree_cache=cache)
    runtime.add_report(env)
    context, _ = runtime.context_for(env, service)

    def builder():
        entered.set()
        assert release.wait(5)
        return tree()

    def occupied():
        with cache.acquire("other", 1, "busy", builder, builder_bytes=262144):
            pass

    async def scenario():
        try:
            with ThreadPoolExecutor(max_workers=1) as workers:
                pending = workers.submit(occupied)
                assert entered.wait(2)
                try:
                    result = await service.skills.kb_decision_search(context, "evidence")
                    assert result.data["capacityFallback"] and result.data["hits"]
                    assert env.kb.pool.stats()["in_use_count"] == 0
                finally:
                    release.set()
                pending.result(timeout=2)
            assert cache.stats()["reserved_bytes"] == 0
            assert cache.stats()["peak_bytes"] <= cache.max_bytes
        finally:
            await service.aclose()

    asyncio.run(scenario())
