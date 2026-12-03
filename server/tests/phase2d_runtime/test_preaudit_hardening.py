"""Peer audit #254 regressions, restricted to the Track 2 integration boundaries."""

import asyncio
import contextlib
import importlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import httpx
import pytest

from research_workbench import config, runner
from research_workbench.agent_notes.secret_resolver import SecretNotFoundError
from research_workbench.agent_runtime import answer_llm, session_service, workers
from research_workbench.retrieval.systemone_client import (
    AsyncSystemOneDecisionClient,
    SystemOneDecisionClient,
)

SECRET = "private-test-secret-do-not-log"
SSE = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("kind", ["answer", "decision_async", "decision_sync"])
def test_pooled_clients_never_store_or_send_upstream_cookies(kind):
    sent = []

    def upstream(request):
        sent.append(request.headers.get_list("cookie"))
        headers = {"set-cookie": "session=abc; Path=/"}
        body = SSE
        if kind == "answer":
            headers["content-type"] = "text/event-stream"
        else:
            body = json.dumps(
                dict(
                    model="jev-1.14",
                    answers={"q": {"type": "noul", "noul": 0.5}},
                    usage={"input_tokens": 1, "output_tokens": 0},
                )
            ).encode()
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))

    transport = httpx.MockTransport(upstream)
    if kind == "decision_sync":
        with SystemOneDecisionClient(SECRET, transport=transport) as client:
            for _ in range(2):
                client.noul("state", {"q": "instructions"})
                assert not client._http.cookies
    else:

        async def scenario():
            client = (
                answer_llm.OpenAICompatibleAnswerLLMClient(
                    answer_llm.AnswerLLMConfig(api_key=SECRET), transport=transport
                )
                if kind == "answer"
                else AsyncSystemOneDecisionClient(SECRET, transport=transport)
            )
            async with client:
                for _ in range(2):
                    if kind == "answer":
                        await client.complete([])
                    else:
                        await client.noul("state", {"q": "instructions"})
                    assert not client._http.cookies

        asyncio.run(scenario())
    assert sent == [[], []]


def test_answer_slow_drip_has_total_deadline_and_closes_stream():
    async def scenario():
        closed = asyncio.Event()
        chunks = []

        class Drip(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(1000):
                    await asyncio.sleep(0.005)
                    chunks.append(1)
                    yield b": private-test-secret-do-not-log\n\n"

            async def aclose(self):
                closed.set()

        async with answer_llm.OpenAICompatibleAnswerLLMClient(
            answer_llm.AnswerLLMConfig(api_key=SECRET, timeout_s=0.08),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, stream=Drip(), headers={"content-type": "text/event-stream"}
                )
            ),
        ) as client:
            # Even a much larger HTTP read timeout cannot extend the total deadline.
            client._http.timeout = httpx.Timeout(1.0)
            with pytest.raises(answer_llm.AnswerLLMError, match="^timeout$") as caught:
                await asyncio.wait_for(client.complete([]), timeout=2)
            assert caught.value.retryable and caught.value.delivery_state == "sent_unknown"
            assert caught.value.__context__ is None
            assert SECRET not in repr(caught.value)
            assert chunks and closed.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("buffered_lines", [False, True])
def test_answer_monotonic_deadline_covers_non_yielding_chunks_and_lines(
    monkeypatch, buffered_lines
):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(answer_llm, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class Buffered(httpx.AsyncByteStream):
        async def __aiter__(self):
            if buffered_lines:
                yield b": heartbeat\n" * 20 + SSE
            else:
                for _ in range(20):
                    clock.now += 0.2
                    yield b": heartbeat\n"
                yield SSE

    if buffered_lines:

        def monotonic():
            clock.now += 0.2
            return clock.now

        monkeypatch.setattr(answer_llm, "time", SimpleNamespace(monotonic=monotonic))

    async def scenario():
        async with answer_llm.OpenAICompatibleAnswerLLMClient(
            answer_llm.AnswerLLMConfig(api_key=SECRET, timeout_s=1.0),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, stream=Buffered(), headers={"content-type": "text/event-stream"}
                )
            ),
        ) as client:
            with pytest.raises(answer_llm.AnswerLLMError, match="^timeout$") as caught:
                await client.complete([])
            assert caught.value.retryable and caught.value.__context__ is None

    asyncio.run(scenario())


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("source", ["json", "file"])
def test_notes_flat_and_nested_secrets_validate_and_resolve(tmp_path, nested, source):
    keys = {"old": SECRET, "active": SECRET + "-new"}
    raw = json.dumps({"provider": {"keys": keys, "active_key_id": "active"} if nested else keys})
    assert config.parse_notes_secrets(raw) == {"provider": keys}
    environment = dict(
        WORKBENCH_ORIGIN="https://workbench.example.test",
        WORKBENCH_DATA_DIR=str(tmp_path / "data"),
    )
    if source == "file":
        path = tmp_path / "keys.json"
        path.write_text(raw)
        path.chmod(0o600)
        environment["WORKBENCH_NOTES_SECRETS_FILE"] = str(path)
    else:
        environment["WORKBENCH_NOTES_SECRETS_JSON"] = raw
    notes = config.WorkbenchConfig.from_env(environment).notes
    resolver = workers.build_notes_secret_resolver(notes)
    assert resolver("provider", "old") == SECRET.encode()
    assert resolver("provider", "active") == (SECRET + "-new").encode()
    with pytest.raises(SecretNotFoundError):
        resolver("other", "active")
    assert SECRET not in repr(notes) + repr(resolver)


@pytest.mark.parametrize("active", ["", 42, "bad key"])
def test_nested_notes_reject_invalid_active_key(active):
    with pytest.raises(ValueError, match="^invalid notes secret configuration$"):
        config.parse_notes_secrets(
            json.dumps({"provider": {"keys": {"v1": SECRET}, "active_key_id": active}})
        )


@pytest.mark.parametrize("notes", [False, True])
def test_private_read_rejects_symlink_ancestors_and_anchors_swapped_directory(
    tmp_path, monkeypatch, notes
):
    trusted, hostile = tmp_path / "trusted", tmp_path / "hostile"
    trusted.mkdir(mode=0o700)
    hostile.mkdir(mode=0o700)
    name = "keys.json" if notes else "site.json"
    good = {"provider": {"v1": SECRET}} if notes else {"WORKBENCH_WEB_DIR": "/reviewed"}
    bad = {"provider": {"v1": SECRET + "-hostile"}} if notes else {"WORKBENCH_WEB_DIR": "/bad"}
    for root, data in ((trusted, good), (hostile, bad)):
        (root / name).write_text(json.dumps(data))
        (root / name).chmod(0o600)
    read = config.read_notes_secrets if notes else runner.load_configuration
    link = tmp_path / "link"
    link.symlink_to(trusted, target_is_directory=True)
    with pytest.raises(ValueError):
        read(link / name)

    original_open = os.open

    def swapping_open(path, flags, *args, **kwargs):
        if path == name:
            trusted.rename(tmp_path / "detached")
            trusted.symlink_to(hostile, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swapping_open)
    assert read(trusted / name) == good


def test_runner_configuration_read_does_not_import_runtime(tmp_path, monkeypatch):
    path = tmp_path / "site.json"
    settings = {"WORKBENCH_WEB_DIR": "/reviewed"}
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    monkeypatch.setitem(sys.modules, "research_workbench.config", None)
    assert runner.load_configuration(path) == settings


@pytest.mark.parametrize(
    "module_name,symbol",
    [
        ("research_workbench.agent_storage.revocation_log", "record_revocation"),
        ("research_workbench.agent_storage.revocation_log", "recovery_ready"),
        ("research_workbench.agent_storage.writer_metrics", "get_writer_metrics_snapshot"),
        ("research_workbench.agent_notes.secret_resolver", "EnvOrFileIntegrationSecretResolver"),
        ("research_workbench.agent_notes.pull_sync", "NotesPullSyncRunner"),
        ("research_workbench.agent_notes.pull_sync", "PullSyncProviderConfig"),
        ("research_workbench.agent_notes.pull_sync", "parse_pull_sync_providers"),
    ],
)
@pytest.mark.parametrize("value", ["absent", None])
def test_existing_partial_optional_module_never_uses_package_fallback(
    monkeypatch, module_name, symbol, value
):
    module = ModuleType(module_name)
    if value is None:
        setattr(module, symbol, None)
    monkeypatch.setitem(sys.modules, module_name, module)
    package_name = module_name.rsplit(".", 1)[0]
    package = importlib.import_module(package_name)
    monkeypatch.setattr(package, symbol, lambda: pytest.fail("unsafe fallback"), raising=False)
    with pytest.raises((AttributeError, ImportError)):
        workers.optional_attribute(module_name, symbol, legacy_modules=(package_name,))


def test_partial_optional_modules_fail_closed_at_call_sites(monkeypatch):
    from research_workbench.agent_storage import control_schema

    monkeypatch.delattr(control_schema, "seed_default_agent_quotas")
    for suffix in (
        "agent_storage.revocation_log",
        "agent_storage.writer_metrics",
        "agent_notes.secret_resolver",
        "agent_notes.pull_sync",
    ):
        name = "research_workbench." + suffix
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    for call in (
        lambda: session_service._record_session_revocation(None, "owner", "session"),
        workers.writer_metrics_snapshot,
        workers.default_quota_seeder,
        lambda: workers.build_notes_secret_resolver(config.NotesConfig()),
        lambda: workers.build_notes_pull_runner(config.NotesConfig(), None, None, None),
    ):
        with pytest.raises((AttributeError, ImportError)):
            call()


@pytest.fixture
def common():
    spec = importlib.util.spec_from_file_location(
        "preaudit_common", ROOT / "scripts/phase2d/_common.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("helper_source", ["runtime", "offline"])
@pytest.mark.parametrize("missing", ["submodule", "parent", "dependency", "import_error"])
def test_only_genuinely_missing_optional_modules_permit_fallback(
    monkeypatch, common, helper_source, missing
):
    name = "research_workbench.agent_notes.pull_sync"
    missing_name = {
        "submodule": name,
        "parent": name.rsplit(".", 1)[0],
        "dependency": "private_dependency",
    }
    error = (
        ImportError(SECRET)
        if missing == "import_error"
        else ModuleNotFoundError(SECRET, name=missing_name[missing])
    )

    def broken_import(module_name):
        assert module_name == name
        raise error

    monkeypatch.setattr(importlib, "import_module", broken_import)
    helper = workers.optional_module if helper_source == "runtime" else common.optional_module
    if missing in {"submodule", "parent"}:
        assert helper(name) is None
    else:
        with pytest.raises(ImportError) as caught:
            helper(name)
        assert caught.value is error


def test_offline_recovery_rejects_installed_partial_module(monkeypatch, common):
    name = "research_workbench.agent_storage.revocation_log"
    monkeypatch.setitem(sys.modules, name, ModuleType(name))

    def execute_probe(args, argv):
        monkeypatch.setattr(sys, "argv", ["-c", *argv[2:]])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exec(compile(argv[1], "<recovery-probe>", "exec"), {})
        return output.getvalue().encode()

    monkeypatch.setattr(common, "target_command", execute_probe)
    with pytest.raises(common.Refused, match="^native_recovery_failed$") as caught:
        common.native_recovery(Path("/unused"))
    assert caught.value.exit_code == 8


def test_offline_operations_reject_partially_advertised_v4_contract(monkeypatch, common):
    monkeypatch.setattr(common, "target_command", lambda *_: b"commands: migrate-v4")
    operations = common.Operations()
    for _ in range(2):
        with pytest.raises(common.Refused, match="^v4_cli_contract_incomplete$"):
            operations.supports("backup-v4")


def test_native_quota_seeder_requires_canonical_symbol(monkeypatch):
    import research_workbench.agent_storage as storage
    import research_workbench.agent_storage.control_schema as schema

    name = "research_workbench.agent_storage.revocation_log"
    monkeypatch.setitem(sys.modules, name, ModuleType(name))
    monkeypatch.delattr(schema, "seed_default_agent_quotas", raising=False)
    monkeypatch.setattr(
        storage,
        "seed_default_agent_quotas",
        lambda *_: pytest.fail("unsafe fallback"),
        raising=False,
    )
    with pytest.raises(AttributeError):
        workers.default_quota_seeder()


@pytest.mark.parametrize("native", [False, True])
def test_legacy_operations_require_absent_track1_module(monkeypatch, common, native):
    def probe(args, argv):
        return (
            b"true"
            if argv[0] == "-c" and native
            else b"false"
            if argv[0] == "-c"
            else b"legacy backup inventory"
        )

    monkeypatch.setattr(common, "target_command", probe)
    operations = common.Operations()
    if native:
        for _ in range(2):
            with pytest.raises(common.Refused, match="^v4_cli_contract_missing$"):
                operations.supports("backup-v4")
    else:
        assert operations.supports("backup-v4") is False
