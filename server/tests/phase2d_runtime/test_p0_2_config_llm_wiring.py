"""Production configuration, credential boundaries, streaming and ledger wiring."""

import asyncio
import importlib
import json
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from research_workbench import runner
from research_workbench.agent_notes.secret_resolver import SecretNotFoundError
from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.workers import build_notes_secret_resolver
from research_workbench.config import NotesConfig, WorkbenchConfig
from research_workbench.retrieval.systemone_client import (
    AsyncSystemOneDecisionClient,
    SystemOneConfig,
    SystemOneConfigError,
    SystemOneDecisionClient,
)

# Share the existing real-store harnesses when this nested suite runs alone.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
runtime_tests = importlib.import_module("test_agent_runtime_and_sse")
matrix = importlib.import_module("test_phase2b_fault_matrix_e2e")
runner_tests = importlib.import_module("test_website_runner")

SECRET = "secret-do-not-log-f98e3fbd"
PRIVATE = "private-evidence-no-log-923db"
private_configuration = runner_tests.private_configuration
env = runtime_tests.env
templates, worlds = matrix.templates, matrix.worlds


def settings(tmp_path, **env):
    return WorkbenchConfig.from_env(
        dict(
            WORKBENCH_ORIGIN="https://workbench.example.test",
            WORKBENCH_DATA_DIR=str(tmp_path / "data"),
            **env,
        )
    )


def test_defaults_and_full_key_audit(tmp_path):
    config = settings(tmp_path)
    assert config.agent.enabled and config.agent.seed_default_quotas
    assert config.agent.tree_cache_max_bytes == 512 * 1024 * 1024
    assert not config.notes.pull_enabled and config.cold_retention.inactive_days == 180
    assert not config.answer_llm.configured and not config.systemone.configured
    assert not config.systemone.enabled
    assert config.answer_llm.base_url == "https://opencode.ai/inference/go/openai/v1"
    assert config.answer_llm.model == "deepseek-v4.1-flash"
    assert config.systemone.endpoint == "https://opencode.ai/inference/go/systemone/v1/systemone"
    assert config.systemone.model == "jev-1.14"
    assert config.systemone.client_config().endpoint == config.systemone.endpoint
    legacy_endpoint = "https://api.systemone.ai/v1/decision"
    assert (
        settings(tmp_path, WORKBENCH_SYSTEMONE_ENDPOINT=legacy_endpoint).systemone.endpoint
        == legacy_endpoint
    )
    assert SystemOneConfig().endpoint == config.systemone.endpoint
    assert {
        "WORKBENCH_SYSTEMONE_ENABLED",
        "WORKBENCH_NOTES_SECRETS_FILE",
        "WORKBENCH_NOTES_SECRETS_JSON",
        "WORKBENCH_NOTES_PULL_ENABLED",
        "WORKBENCH_NOTES_PULL_PROVIDERS_JSON",
        "WORKBENCH_NOTES_PULL_INTERVAL_SECONDS",
        "WORKBENCH_NOTES_PULL_BASE_URL",
        "WORKBENCH_NOTES_PULL_SOURCE_APP",
        "WORKBENCH_NOTES_PULL_KEY_ID",
        "WORKBENCH_NOTES_PULL_TIMEOUT_SECONDS",
        "WORKBENCH_NOTES_PULL_BATCH_LIMIT",
    } <= runner.CONFIG_KEYS
    import ast
    from pathlib import Path

    root = Path(__file__).parents[2] / "src/research_workbench"
    for name in ("config.py", "engine_protocol.py", "research/config.py"):
        tree = ast.parse((root / name).read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                key = node.args[0].value
                if isinstance(key, str) and key.startswith(("WORKBENCH_", "OPENCODE_")):
                    assert key in runner.CONFIG_KEYS


@pytest.mark.parametrize(
    "key,value",
    [
        ("WORKBENCH_AGENT_ENABLED", "true"),
        ("WORKBENCH_SYSTEMONE_PROXY", "ftp://example.com"),
        ("WORKBENCH_SYSTEMONE_ENDPOINT", "https://example.com"),
        ("WORKBENCH_SYSTEMONE_MODEL", "unknown-model"),
        ("WORKBENCH_SYSTEMONE_ENABLED", "true"),
        ("WORKBENCH_AGENT_HEARTBEAT_SECONDS", "nan"),
        ("WORKBENCH_AGENT_DISCONNECT_GRACE_SECONDS", "inf"),
        ("WORKBENCH_AGENT_OUTBOX_POLL_INTERVAL_SECONDS", "0"),
        ("WORKBENCH_AGENT_OUTBOX_MAX_RETRIES", "101"),
        ("WORKBENCH_AGENT_TREE_CACHE_MAX_BYTES", str(512 * 1024 * 1024 + 1)),
        ("WORKBENCH_AGENT_TREE_CACHE_MAX_BYTES", "1023"),
        ("WORKBENCH_AGENT_TREE_CACHE_MAX_ENTRIES", "0"),
        ("WORKBENCH_ANSWER_LLM_MAX_TOKENS", "63"),
        ("WORKBENCH_ANSWER_LLM_TIMEOUT_SECONDS", "NaN"),
        ("WORKBENCH_COLD_RETENTION_INACTIVE_DAYS", "3651"),
        ("WORKBENCH_NOTES_PULL_BATCH_LIMIT", "501"),
        ("WORKBENCH_NOTES_PULL_ENABLED", "1"),
        ("WORKBENCH_NOTES_PULL_PROVIDERS_JSON", "{invalid-private-json"),
    ],
)
def test_invalid_config_is_sanitized(tmp_path, key, value):
    with pytest.raises(ValueError):
        settings(tmp_path, **{key: value})


def test_secrets_fallback_and_repr(tmp_path):
    raw = json.dumps({"provider": {"v1": SECRET}})
    config = settings(
        tmp_path,
        WORKBENCH_SYSTEMONE_API_KEY=SECRET,
        OPENCODE_GO_API_KEY=SECRET,
        WORKBENCH_NOTES_HMAC_SECRETS=raw,
    )
    assert config.answer_llm.api_key.value == SECRET
    assert SECRET not in repr(config) + str(config) + repr(config.answer_llm.api_key)
    override = settings(
        tmp_path, OPENCODE_GO_API_KEY=SECRET, WORKBENCH_ANSWER_LLM_API_KEY="explicit"
    )
    assert override.answer_llm.api_key.value == "explicit"


def test_shared_go_key_enables_both_clients_and_systemone_opt_out(tmp_path):
    config = settings(tmp_path, OPENCODE_GO_API_KEY=SECRET)
    assert config.answer_llm.configured and config.systemone.configured
    assert config.systemone.enabled and config.systemone.api_key.value == SECRET
    assert SECRET not in repr(config) + repr(config.systemone.api_key)
    config = settings(tmp_path, OPENCODE_GO_API_KEY=SECRET, WORKBENCH_SYSTEMONE_API_KEY="explicit")
    assert config.systemone.api_key.value == "explicit"
    for explicit in ({}, {"WORKBENCH_SYSTEMONE_API_KEY": "explicit"}):
        disabled = settings(
            tmp_path,
            OPENCODE_GO_API_KEY=SECRET,
            WORKBENCH_SYSTEMONE_ENABLED="0",
            **explicit,
        )
        assert disabled.answer_llm.configured and not disabled.systemone.configured
        assert not disabled.systemone.enabled


def test_notes_primary_keys_override_aliases_and_allow_provider_json(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"provider": {"v1": SECRET}}))
    path.chmod(0o600)
    providers = '[{"integration_id":"provider","base_url":"https://notes.example.test"}]'
    config = settings(
        tmp_path,
        WORKBENCH_NOTES_SECRETS_FILE=str(path),
        WORKBENCH_NOTES_SECRET_FILE="/unused/alias",
        WORKBENCH_NOTES_SECRETS_JSON=json.dumps({"provider": {"v2": SECRET}}),
        WORKBENCH_NOTES_HMAC_SECRETS="unused-invalid-alias",
        WORKBENCH_NOTES_PULL_ENABLED="1",
        WORKBENCH_NOTES_PULL_PROVIDERS_JSON=providers,
        WORKBENCH_NOTES_PULL_INTERVAL_SECONDS="60.5",
    )
    assert config.notes.secret_file == path and config.notes.pull_enabled
    assert config.notes.pull_providers_json == providers
    assert config.notes.pull_interval_seconds == 60.5
    assert SECRET not in repr(config)


@pytest.mark.parametrize("location", ["package", "submodule"])
def test_track3_secret_resolver_uses_from_env(tmp_path, monkeypatch, location):
    from types import ModuleType

    import research_workbench.agent_notes as notes

    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"provider": {"v1": SECRET}}))
    path.chmod(0o600)
    config = NotesConfig(secret_file=path, hmac_secrets=json.dumps({"provider": {"v2": SECRET}}))
    resolved = object()

    class Resolver:
        @classmethod
        def from_env(cls, env, *, secrets_file):
            assert secrets_file == path
            assert env["WORKBENCH_NOTES_SECRETS_FILE"] == str(path)
            assert json.loads(env["WORKBENCH_NOTES_SECRETS_JSON"])["provider"]["v2"] == SECRET
            return resolved

    module = notes
    if location == "package":
        from research_workbench.agent_runtime import workers

        original = workers.optional_module
        monkeypatch.setattr(
            workers,
            "optional_module",
            lambda name: None
            if name == "research_workbench.agent_notes.secret_resolver"
            else original(name),
        )
    if location == "submodule":
        module = ModuleType("research_workbench.agent_notes.secret_resolver")
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(module, "EnvOrFileIntegrationSecretResolver", Resolver, raising=False)
    assert build_notes_secret_resolver(config) is resolved


@pytest.mark.parametrize(
    "proxy",
    [
        "ftp://proxy.test",
        "https://user:password@proxy.test",
        "http://proxy.test?secret=x",
        "http://proxy.test/#x",
        "http://proxy.test:bad",
        "http://proxy.test\n",
        "http://proxy.test/a",
    ],
)
def test_proxy_rejects_unsafe_values(proxy):
    with pytest.raises(SystemOneConfigError) as error:
        SystemOneConfig(proxy=proxy)
    assert proxy not in str(error.value)
    with pytest.raises(AnswerLLMError):
        AnswerLLMConfig(proxy=proxy)


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_systemone_explicit_proxy_and_transport_flags(monkeypatch, kind):
    captured = {}
    original = httpx.Client if kind == "sync" else httpx.AsyncClient

    def factory(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(httpx, "Client" if kind == "sync" else "AsyncClient", factory)
    client = (SystemOneDecisionClient if kind == "sync" else AsyncSystemOneDecisionClient)(
        SECRET, config=SystemOneConfig(proxy="http://127.0.0.1:18080")
    )
    assert captured["proxy"] == "http://127.0.0.1:18080"
    assert captured["trust_env"] is False and captured["follow_redirects"] is False
    if kind == "sync":
        client.close()
    else:
        asyncio.run(client.aclose())


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "https://169.254.169.254/v1",
        "https://127.0.0.1/v1",
        "https://localhost/v1",
        "https://[::1]/v1",
        "https://user:password@example.com/v1",
        "https://example.com/v1?x=y",
    ],
)
def test_answer_ssrf_configuration(url):
    with pytest.raises(AnswerLLMError):
        AnswerLLMConfig(base_url=url, strict_zdr=False)
    with pytest.raises(AnswerLLMError):
        AnswerLLMConfig(base_url=url, allow_private_http=True)


def test_loopback_requires_explicit_nonproduction_configuration():
    AnswerLLMConfig(base_url="http://127.0.0.1:1234/v1", allow_private_http=True, strict_zdr=False)
    with pytest.raises(AnswerLLMError):
        AnswerLLMConfig(model="non-zdr-model")


def test_check_validates_without_opening_database(private_configuration, monkeypatch, capsys):
    path, raw = private_configuration
    raw.update(
        WORKBENCH_ANSWER_LLM_API_KEY=SECRET,
        WORKBENCH_AGENT_TREE_CACHE_MAX_BYTES="1024",
        OPENCODE_GO_API_KEY=SECRET,
    )
    path.write_text(json.dumps(raw))
    import sqlite3

    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: pytest.fail("--check opened a DB"))
    monkeypatch.setattr(os, "environ", {})
    runner.main(["--config", str(path), "--check"])
    assert "Configuration validated" in capsys.readouterr().out
    assert not WorkbenchConfig.from_env(raw).data_dir.exists()
    raw["WORKBENCH_NOTES_HMAC_SECRETS"] = SECRET + "\n"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        runner.load_configuration(path)


def test_private_notes_file_rotation_and_isolation(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"provider": {"v1": SECRET}}))
    path.chmod(0o600)
    config = NotesConfig(secret_file=path)
    resolver = build_notes_secret_resolver(config)
    assert resolver("provider", "v1") == SECRET.encode()
    with pytest.raises(SecretNotFoundError):
        resolver("other-provider", "v1")
    assert SECRET not in repr(config) + repr(resolver)
    path.write_text(json.dumps({"provider": {"v2": SECRET + "new"}}))
    with pytest.raises(SecretNotFoundError):
        resolver("provider", "v1")
    assert resolver("provider", "v2") == (SECRET + "new").encode()
    path.chmod(0o644)
    with pytest.raises(ValueError):
        NotesConfig(secret_file=path)
    with pytest.raises(SecretNotFoundError):
        resolver("provider", "v2")
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        NotesConfig(secret_file=link)


def wire(*, usage=True, billing_source="go"):
    chunks = [
        dict(choices=[dict(delta={"content": "hello "})]),
        dict(choices=[dict(delta={"content": "world"})]),
        dict(choices=[dict(delta={}, finish_reason="stop")]),
    ]
    if usage:
        chunks.append(
            dict(
                choices=[],
                usage=dict(
                    prompt_tokens=10,
                    completion_tokens=2,
                    prompt_tokens_details={"cached_tokens": 3},
                    opencode={
                        "list_cost": "0.000012",
                        **(
                            {"billing_source": billing_source} if billing_source is not None else {}
                        ),
                    },
                ),
            )
        )
    return (
        "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    ).encode()


@pytest.mark.parametrize("usage", [False, True])
def test_streaming_adapter_and_log_guard(usage, caplog):
    async def scenario():
        def upstream(request):
            assert request.headers["authorization"] == "Bearer " + SECRET
            session = request.headers["x-opencode-session"]
            assert len(session) == 32 and UUID(hex=session).version == 4
            payload = json.loads(request.content)
            assert payload["stream"] is True and payload["stream_options"]["include_usage"]
            assert request.url.path == "/inference/go/openai/v1/chat/completions"
            assert payload["model"] == "deepseek-v4.1-flash"
            logging.getLogger("httpcore.future.private").debug(
                "body=%s headers=%s", PRIVATE, SECRET
            )
            return httpx.Response(
                200, content=wire(usage=usage), headers={"content-type": "text/event-stream"}
            )

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET), transport=httpx.MockTransport(upstream)
        ) as client:
            result = await client.complete([dict(role="user", content=PRIVATE)])
            assert result.text == "hello world"
            assert result.cost_nusd == (12000 if usage else None)
            assert result.input_tokens == (10 if usage else None)
            assert "hello" not in repr(result)
        assert PRIVATE not in caplog.text and SECRET not in caplog.text

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())


@pytest.mark.parametrize(
    "billing_source", ["go", "go-plus", "go-teams", "free", "balance", "byok", "unknown", None]
)
def test_opencode_paid_go_billing_guard(billing_source, caplog):
    async def scenario():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    content=wire(billing_source=billing_source),
                    headers={"content-type": "text/event-stream"},
                )
            ),
        ) as client:
            if billing_source in {"go", "go-plus", "go-teams"}:
                assert (await client.complete([])).cost_nusd == 12000
            else:
                with pytest.raises(AnswerLLMError, match="^non_go_billing_source$") as caught:
                    await client.complete([])
                assert caught.value.code == "non_go_billing_source"
                assert not caught.value.retryable
                assert caught.value.__context__ is None

    asyncio.run(scenario())
    assert SECRET not in caplog.text


def test_session_header_is_opaque_and_only_sent_to_opencode(monkeypatch):
    from research_workbench.agent_runtime import answer_llm

    other = "https://other.example.test/v1"
    monkeypatch.setattr(answer_llm, "ZDR_BASE_URLS", answer_llm.ZDR_BASE_URLS | {other})

    async def scenario():
        headers = []

        def upstream(request):
            headers.append(request.headers.get("x-opencode-session"))
            return httpx.Response(
                200,
                content=wire(billing_source=None if request.url.host != "opencode.ai" else "go"),
                headers={"content-type": "text/event-stream"},
            )

        for base_url in (AnswerLLMConfig().base_url, other):
            async with OpenAICompatibleAnswerLLMClient(
                AnswerLLMConfig(api_key=SECRET, base_url=base_url),
                transport=httpx.MockTransport(upstream),
            ) as client:
                for _ in range(2):
                    await client.complete([], session_id=PRIVATE)
        assert len(headers[0]) == len(headers[1]) == 32
        assert headers[0] != headers[1] and PRIVATE not in headers
        assert headers[2:] == [None, None]

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [401, 429, 500, 302])
def test_upstream_error_sanitized_no_redirect(status):
    async def scenario():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    status, text=SECRET + PRIVATE, headers={"location": "http://127.0.0.1/secret"}
                )
            ),
        ) as client:
            with pytest.raises(AnswerLLMError) as caught:
                await client.complete([])
            assert SECRET not in str(caught.value) and PRIVATE not in repr(caught.value)
            assert caught.value.retryable is (status in {429, 500})

    asyncio.run(scenario())


def test_oversized_unterminated_line_and_cancel():
    async def scenario():
        config = AnswerLLMConfig(api_key=SECRET, max_line_bytes=64)
        async with OpenAICompatibleAnswerLLMClient(
            config,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    content=b"data: " + b"x" * 1000,
                    headers={"content-type": "text/event-stream"},
                )
            ),
        ) as client:
            with pytest.raises(AnswerLLMError, match="response_too_large"):
                await client.complete([])
        started, ended, cancel = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Blocking(httpx.AsyncByteStream):
            async def __aiter__(self):
                started.set()
                await asyncio.Event().wait()
                yield b""

            async def aclose(self):
                ended.set()

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, stream=Blocking(), headers={"content-type": "text/event-stream"}
                )
            ),
        ) as client:
            task = asyncio.create_task(client.complete([], cancel_event=cancel))
            await asyncio.wait_for(started.wait(), 2)
            cancel.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ended.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["usage", "no_usage", "transient"])
def test_answer_generator_metering_and_fallback(env, mode):
    async def scenario():
        response = (
            httpx.Response(503, text=SECRET)
            if mode == "transient"
            else httpx.Response(
                200,
                content=wire(usage=mode == "usage"),
                headers={"content-type": "text/event-stream"},
            )
        )
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET), transport=httpx.MockTransport(lambda _: response)
        ) as client:
            service = runtime_tests.service(env, answer_generator=build_answer_generator(client))
            row = runtime_tests.reserve(env)
            state = service.state(runtime_tests.OWNER, row["turn_id"])
            handle = await service.streams.connect(
                state, auth_session_hash=runtime_tests.fingerprint(env.tokens[runtime_tests.OWNER])
            )
            data = runtime_tests.frames(await runtime_tests.consume(handle))
            assert data[-1]["payload"]["status"] == "completed"
            text = "".join(
                item["payload"].get("text", "") for item in data if "text" in item["payload"]
            )
            if mode == "transient":
                # An unavailable model must not turn raw tool data into an answer.
                assert text == "暂时无法生成回答。"
            else:
                assert "hello world" in text
            with env.control.connection() as db:
                call = dict(
                    db.execute(
                        "SELECT * FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                    ).fetchone()
                )
            assert call["state"] == ("completed" if mode == "usage" else "sent_unknown")
            assert call["cost_nusd"] == (12000 if mode == "usage" else 0)
            await service.aclose()

    asyncio.run(scenario())


def test_production_client_wiring_and_cleanup(worlds, monkeypatch):
    from research_workbench.agent_runtime import answer_llm
    from research_workbench.retrieval import systemone_client

    old = matrix.WorkbenchConfig

    def config(*args, **kwargs):
        value = old(*args, **kwargs)
        return replace(
            value,
            systemone=replace(value.systemone, api_key=SECRET),
            answer_llm=AnswerLLMConfig(api_key=SECRET),
        )

    monkeypatch.setattr(matrix, "WorkbenchConfig", config)
    closed = []

    class Decision:
        def __init__(self, key, *, config):
            assert key == SECRET and config.strict_zdr
            assert config.endpoint == "https://opencode.ai/inference/go/systemone/v1/systemone"

        async def aclose(self):
            closed.append("decision")

    class Answer:
        def __init__(self, config):
            self.config = config

        async def aclose(self):
            closed.append("answer")

    monkeypatch.setattr(systemone_client, "AsyncSystemOneDecisionClient", Decision)
    monkeypatch.setattr(answer_llm, "OpenAICompatibleAnswerLLMClient", Answer)
    world = worlds()
    assert isinstance(world.runtime.systemone_client, Decision)
    assert world.runtime.answer_generator is not None
    world.client.__exit__(None, None, None)
    assert set(closed) == {"decision", "answer"}


def test_answer_egress_checks_dns_and_pins_public_address(monkeypatch):
    from research_workbench.agent_runtime.answer_llm import _PublicTransport

    async def scenario():
        loop = asyncio.get_running_loop()

        async def private(*_a, **_k):
            return [(2, 1, 6, "", ("127.0.0.1", 443))]

        async def public(*_a, **_k):
            return [(2, 1, 6, "", ("93.184.216.34", 443))]

        sent = []

        async def request(_self, value):
            sent.append(value)
            return httpx.Response(200, stream=httpx.ByteStream(b""))

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", request)
        transport = _PublicTransport(trust_env=False)
        try:
            monkeypatch.setattr(loop, "getaddrinfo", private)
            with pytest.raises(AnswerLLMError, match="endpoint_blocked"):
                await transport.handle_async_request(
                    httpx.Request("POST", "https://public.example/v1")
                )
            assert not sent
            monkeypatch.setattr(loop, "getaddrinfo", public)
            await transport.handle_async_request(httpx.Request("POST", "https://public.example/v1"))
            assert sent[0].url.host == "93.184.216.34"
            assert sent[0].headers["host"] == "public.example"
            assert sent[0].extensions["sni_hostname"] == "public.example"
        finally:
            await transport.aclose()

    asyncio.run(scenario())


def test_answer_exception_does_not_retain_raw_parser_context():
    async def scenario():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    content=("data: {" + PRIVATE + "\n\n").encode(),
                    headers={"content-type": "text/event-stream"},
                )
            ),
        ) as client:
            with pytest.raises(AnswerLLMError) as caught:
                await client.complete([])
            assert caught.value.__context__ is None and caught.value.__cause__ is None

    asyncio.run(scenario())


def test_transient_fallback_keeps_mention_selected_tool_output_private(env):
    async def scenario():
        service = runtime_tests.service(env)
        context, _ = runtime_tests.context_for(env, service)
        evidence = runtime_tests.SkillOutput(
            data={"sections": [{"title": "Section", "body": "evidence"}]}
        )
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(lambda _: httpx.Response(503)),
        ) as client:
            generate = build_answer_generator(client)
            pieces = [
                item
                async for item in generate(context=context, query="@拆解报告", evidence=evidence)
            ]
            assert "".join(piece.get("text", "") for piece in pieces) == "暂时无法生成回答。"
            assert not any(piece.get("citations") for piece in pieces)
        await service.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "proxy",
    ["http://proxy.example:8080", "https://proxy.example:8443", "https://93.184.216.34:8443"],
)
def test_answer_proxy_preserves_connect_and_verifies_both_tls_names(monkeypatch, proxy):
    import ssl

    import httpcore
    from httpcore._backends.auto import AutoBackend

    async def scenario():
        tls_names, writes, connections = [], [], []
        payload = wire()

        class Stream(httpcore.AsyncMockStream):
            async def write(self, buffer, timeout=None):
                writes.append(buffer)
                await super().write(buffer, timeout)

            async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
                assert ssl_context.check_hostname
                assert ssl_context.verify_mode == ssl.CERT_REQUIRED
                tls_names.append(server_hostname)
                return await super().start_tls(ssl_context, server_hostname, timeout)

        stream = Stream(
            [
                b"HTTP/1.1 200 Connection established\r\n\r\n",
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: "
                + str(len(payload)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + payload,
            ]
        )

        async def connect(_backend, host, port, **_kwargs):
            connections.append((host, port))
            return stream

        async def resolve(host, port, **_kwargs):
            raise AssertionError("trusted proxy must resolve the target hostname")

        monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET, proxy=proxy)
        ) as client:
            result = await client.complete([])
            assert result.text == "hello world"
        proxy_url = httpx.URL(proxy)
        assert connections == [(proxy_url.host, proxy_url.port)]
        assert tls_names == (
            [proxy_url.host, "opencode.ai"] if proxy_url.scheme == "https" else ["opencode.ai"]
        )
        assert b"CONNECT opencode.ai:443 HTTP/1.1" in b"".join(writes)
        assert b"Host: opencode.ai" in b"".join(writes)
        assert stream._closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://api.systemone.ai/v1/decision",
        "https://api.systemone.ai/v1/decision?secret=value",
        "https://api.systemone.ai/v1/decision#fragment",
        "https://user:password@api.systemone.ai/v1/decision",
        "https://api.systemone.ai/v1/decision/",
        "https://api.systemone.ai.evil.invalid/v1/decision",
    ],
)
def test_systemone_api_allowlist_remains_exact(endpoint):
    with pytest.raises(SystemOneConfigError, match="invalid_endpoint"):
        SystemOneConfig(endpoint=endpoint)
