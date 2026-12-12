"""Offline deployment contract for the opt-in P2 adapter and its wallet."""

import inspect
import json
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from research_execution import app as application
from research_execution.budget_recovery import BudgetJournal
from research_execution.runner import load_configuration
from research_execution.site_budget import BudgetTransport
from research_execution.storage import EngineStore
from sage_vllm_daily.agents import harness
from sage_vllm_daily.config import ModelConfig
from sage_vllm_daily.topics import query


def settings(**overrides):
    from research_execution.research_policy import ResearchExecutionConfig

    return ResearchExecutionConfig(**overrides)


def test_sufficient_defaults_and_legacy_signature(monkeypatch):
    monkeypatch.setenv("RESEARCH_MODEL_BACKEND", "opencode-go")
    captured = {}

    class Client:
        def __init__(self, config, *, transport):
            captured.update(config=config)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def run(text, *, days, model, progress, max_seconds):
        captured["max_seconds"] = max_seconds
        return {"ok": True}

    monkeypatch.setattr(harness, "LLMClient", Client)
    monkeypatch.setattr(query, "run_query", run)
    monkeypatch.setattr(
        "research_execution.site_budget.BudgetTransport",
        lambda *a, **kw: SimpleNamespace(exhausted=False),
    )
    assert invoke() == {"ok": True}
    assert captured["config"].max_tokens == 16384
    assert captured["config"].timeout_seconds == 240
    assert captured["max_seconds"] == 1800


def invoke(**kwargs):
    return application._query(
        "KV cache",
        days=30,
        progress=lambda _: None,
        journal=None,
        execution_id=str(uuid4()),
        budget_origin="http://127.0.0.1:8767",
        budget_token="private-callback-token",
        **kwargs,
    )


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("max_tokens", 0),
        ("max_tokens", 16385),
        ("timeout_seconds", 241),
        ("max_seconds", 2401),
        ("max_attempts", 65),
        ("max_attempts", 23),
        ("max_attempts", True),
        ("max_seconds", float("nan")),
        ("timeout_seconds", -1),
        ("max_tokens", True),
        ("stage_policy", 1),
    ],
)
def test_strict_bounds(field, invalid):
    with pytest.raises(ValueError):
        settings(**{field: invalid})


@pytest.mark.parametrize(
    "route",
    [
        {"model": "Kimi-k3.1-pro"},
        {"model": "unknown"},
        {"model": []},
        {"reasoning_effort": "none"},
        {"max_tokens": 16385},
        {"max_tokens": True},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": 241},
        {"stage_tokens": 128001},
        {"stage_tokens": -1},
        {"stage_tokens": 1},
        {"base_url": "https://evil.test"},
        {"api_key": "never-accepted"},
    ],
)
def test_stage_route_strict_validation(route):
    from research_execution.research_policy import ResearchExecutionConfig

    with pytest.raises(ValueError):
        ResearchExecutionConfig.from_env(
            {"RESEARCH_STAGE_POLICY": "1", "RESEARCH_STAGE_ROUTES": json.dumps({"reading": route})}
        )


def test_false_execution_configuration_is_rejected():
    with pytest.raises(ValueError):
        invoke(execution_config=False)


def test_absolute_wallet_deadline_bounds_stalled_dns_without_provider_io(tmp_path, monkeypatch):
    from research_execution import http_deadline

    monkeypatch.setattr(http_deadline, "_DNS_PROGRAM", "import time; time.sleep(5)")
    monkeypatch.setattr(
        "socket.socket.connect", lambda *a: pytest.fail("DNS deadline must prevent network connect")
    )
    store = EngineStore(tmp_path / "engine")
    identity = str(uuid4())
    with store.connection(write=True) as db:
        db.execute(
            "INSERT INTO executions(id,digest,config_id,status,created,updated) VALUES(?,?,?,'running',1,1)",
            (identity, "0" * 64, "default"),
        )
    callbacks = []

    def callback(req):
        callbacks.append((req.url.path.rsplit("/", 1)[1], json.loads(req.content)))
        return httpx.Response(200, json={})

    config = ModelConfig.for_report("opencode-go")
    started = monotonic()
    adapter = BudgetTransport(
        config,
        origin="http://127.0.0.1:8767",
        token="private",
        progress=None,
        journal=BudgetJournal(store),
        execution_id=identity,
        deadline=started + 0.2,
        upstream=httpx.HTTPTransport(trust_env=False, retries=0),
        callback=httpx.MockTransport(callback),
    )
    with httpx.Client(transport=adapter) as client, pytest.raises(httpx.TimeoutException):
        client.post(
            config.base_url + "/chat/completions",
            json={"model": config.model, "messages": [], "max_tokens": 100, "stream": False},
            timeout=10,
        )
    assert monotonic() - started < 2
    assert [a for a, _ in callbacks] == ["reserve", "sent", "settle"]
    assert callbacks[-1][1]["not_sent"] is True


def test_route_json_rejects_duplicates_and_deep_nesting():
    from research_execution.research_policy import ResearchExecutionConfig

    for raw in ('{"reading":{},"reading":{}}', "[" * 1100 + "0" + "]" * 1100):
        with pytest.raises(ValueError):
            ResearchExecutionConfig.from_env(
                {"RESEARCH_STAGE_POLICY": "1", "RESEARCH_STAGE_ROUTES": raw}
            )


def test_runner_accepts_only_validated_private_research_configuration(tmp_path):
    path = tmp_path / "engine.json"
    value = dict(
        ENGINE_SERVER_TOKEN="x" * 32,
        ENGINE_DATA_DIR=str(tmp_path / "data"),
        RESEARCH_MODEL_BACKEND="opencode-go",
        OPENCODE_GO_API_KEY="never-paid",
        RESEARCH_STAGE_POLICY="1",
        RESEARCH_MAX_ATTEMPTS="32",
        RESEARCH_MAX_SECONDS="1800",
        RESEARCH_MAX_TOKENS="16384",
        RESEARCH_TIMEOUT_SECONDS="240",
        RESEARCH_STAGE_ROUTES=json.dumps(
            {"reading": {"model": "deepseek-v4.1-flash", "reasoning_effort": "high"}}
        ),
    )
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    assert load_configuration(path) == value
    for key, invalid in [
        ("RESEARCH_MAX_ATTEMPTS", "true"),
        ("RESEARCH_MAX_SECONDS", "NaN"),
        ("RESEARCH_MAX_TOKENS", "9999999999"),
        ("RESEARCH_STAGE_POLICY", "yes"),
        ("RESEARCH_STAGE_ROUTES", '{"reading":{"base_url":"https://evil.test"}}'),
    ]:
        path.write_text(json.dumps({**value, key: invalid}))
        with pytest.raises(ValueError):
            load_configuration(path)


def test_opt_in_exact_p2_contract_and_no_credential_in_policy(monkeypatch, caplog):
    monkeypatch.setenv("RESEARCH_MODEL_BACKEND", "opencode-go")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "api-secret-never-in-argv")
    from research_execution.research_policy import ResearchExecutionConfig

    policy = ResearchExecutionConfig.from_env(
        {"RESEARCH_STAGE_POLICY": "1", "RESEARCH_MAX_ATTEMPTS": "32"}
    )
    captured = {}

    class Stage:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class Policy:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    import sage_vllm_daily.config as config_module

    monkeypatch.setattr(config_module, "ResearchStageConfig", Stage, raising=False)
    monkeypatch.setattr(config_module, "ResearchStagePolicy", Policy, raising=False)

    class Client:
        def __init__(self, config, *, transport, research_stage_policy=None):
            captured["policy"] = research_stage_policy

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def transport(*args, **kwargs):
        captured["allowed_models"] = kwargs["allowed_models"]
        return SimpleNamespace(exhausted=False)

    monkeypatch.setattr(harness, "LLMClient", Client)
    monkeypatch.setattr("research_execution.site_budget.BudgetTransport", transport)
    monkeypatch.setattr(query, "run_query", lambda *a, **kw: kw["max_seconds"])
    assert invoke(execution_config=policy) == 1800
    p = captured["policy"]
    assert p.max_attempts == 32 and p.reading.model == "kimi-k3.1-pro"
    assert p.synthesis.max_tokens == 16384 and p.review.timeout_seconds == 180
    assert captured["allowed_models"] == {"deepseek-v4.1-flash", "kimi-k3.1-pro"}
    capped = replace(policy, max_tokens=1024, timeout_seconds=30).upstream_policy(Client)
    assert capped.synthesis.max_tokens == 1024 and capped.reading.timeout_seconds == 30
    assert "api-secret" not in repr(captured) + caplog.text
    assert "api_key" not in inspect.getsource(application._query).lower()


def test_opt_in_old_upstream_fails_before_transport(monkeypatch):
    import sage_vllm_daily.config as config_module

    monkeypatch.delattr(config_module, "ResearchStagePolicy", raising=False)
    monkeypatch.setattr(
        "research_execution.site_budget.BudgetTransport",
        lambda *a, **kw: pytest.fail("must validate before opening transport"),
    )
    with pytest.raises(ValueError, match="P2"):
        invoke(execution_config=settings(stage_policy=True))


def test_absolute_deadline_blocks_late_result(monkeypatch):
    clock = [0]
    monkeypatch.setattr(application, "monotonic", lambda: clock[0], raising=False)

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def late(*a, **kw):
        clock[0] = 1801
        return {"must_not_publish": True}

    monkeypatch.setattr(harness, "LLMClient", Client)
    monkeypatch.setattr(query, "run_query", late)
    monkeypatch.setattr(
        "research_execution.site_budget.BudgetTransport",
        lambda *a, **kw: SimpleNamespace(exhausted=False),
    )
    with pytest.raises(TimeoutError):
        invoke()


@pytest.mark.parametrize(
    "change",
    [
        dict(model="Kimi-k3.1-pro"),
        dict(model="unreviewed"),
        dict(base_url="https://opencode.ai/inference/free/v1"),
        dict(base_url="https://evil.test/v1"),
    ],
)
def test_unreviewed_models_or_urls_fail_before_io(change):
    config = replace(ModelConfig.for_report("opencode-go"), **change)
    with pytest.raises(ValueError):
        BudgetTransport(
            config,
            origin="http://127.0.0.1:8767",
            token="private",
            progress=None,
            journal=None,
            execution_id="unused",
        )


@pytest.mark.parametrize("attempts", [24, 32, 64])
def test_real_p2_stages_share_budget_transport(tmp_path, monkeypatch, attempts):
    import sage_vllm_daily.config as config_module

    if not hasattr(config_module, "ResearchStagePolicy"):
        pytest.skip("P2 opt-in is unavailable on the currently locked legacy producer")
    from sage_vllm_daily.agents.harness import Budget, LLMClient
    from sage_vllm_daily.topics.model_budget import CountedModel
    from sage_vllm_daily.topics.verification import Deadline

    policy = settings(stage_policy=True, max_attempts=attempts).upstream_policy(LLMClient)
    engine = EngineStore(tmp_path / "engine")
    identity = str(uuid4())
    with engine.connection(write=True) as db:
        db.execute(
            "INSERT INTO executions(id,digest,config_id,status,created,updated) VALUES(?,?,?,'running',1,1)",
            (identity, "0" * 64, "default"),
        )
    calls, callbacks = [], []

    def callback(req):
        callbacks.append(req.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={})

    def provider(req):
        calls.append((json.loads(req.content), req.extensions["timeout"]["read"]))
        assert callbacks[-1] == "sent"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "opencode": {"billing_source": "go", "list_cost": "0.00001"},
                },
            },
        )

    base = ModelConfig.for_report("opencode-go")
    adapter = BudgetTransport(
        base,
        origin="http://127.0.0.1:8767",
        token="private",
        progress=None,
        journal=BudgetJournal(engine),
        execution_id=identity,
        allowed_models={"deepseek-v4.1-flash", "kimi-k3.1-pro"},
        upstream=httpx.MockTransport(provider),
        callback=httpx.MockTransport(callback),
    )
    with LLMClient(
        base, api_key="offline-fixture", transport=adapter, research_stage_policy=policy
    ) as client:
        counted = CountedModel(client, Deadline(1800))
        assert counted.max_attempts == attempts
        for stage, role in [("topic-query-plan", "research")] * 11 + [
            ("topic-evidence-reading", "research"),
            ("topic-research-synthesis", "research"),
            ("topic-research-review", "review"),
        ]:
            counted.complete(role, [], Budget(stage))
    assert [row[0]["model"] for row in calls] == ["deepseek-v4.1-flash"] * 11 + [
        "kimi-k3.1-pro"
    ] * 3
    assert [row[0]["max_tokens"] for row in calls] == [4096] * 11 + [8192, 16384, 8192]
    assert [row[1] for row in calls] == pytest.approx([90] * 11 + [180, 240, 180], abs=0.1)
    assert callbacks == ["reserve", "sent", "settle"] * 14
