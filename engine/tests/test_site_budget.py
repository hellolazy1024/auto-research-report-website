"""Every HTTP attempt, including producer retries, must pre-reserve."""

import json
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from research_execution.budget_recovery import BudgetJournal
from research_execution.site_budget import BudgetTransport
from research_execution.storage import EngineStore


@pytest.fixture
def budget_context(tmp_path):
    store = EngineStore(tmp_path / "engine")
    identity = str(uuid4())
    with store.connection(write=True) as db:
        db.execute(
            "INSERT INTO executions(id,digest,config_id,status,created,updated) VALUES(?,?,?,'running',1,1)",
            (identity, "0" * 64, "default"),
        )
    return BudgetJournal(store), identity


def transport(provider, budget_context, *, deny=False, progress=None):
    calls = []

    def callback(request):
        action = request.url.path.rsplit("/", 1)[1]
        calls.append((action, json.loads(request.content)))
        return httpx.Response(429 if deny and action == "reserve" else 200, json={})

    config = SimpleNamespace(
        provider="opencode-go",
        model="deepseek-v4.1-flash",
        base_url="https://opencode.ai/inference/go/openai/v1",
        proxy=None,
    )
    adapter = BudgetTransport(
        config,
        origin="http://127.0.0.1:8767",
        token="test",
        progress=progress,
        journal=budget_context[0],
        execution_id=budget_context[1],
        upstream=httpx.MockTransport(provider),
        callback=httpx.MockTransport(callback),
    )
    return adapter, calls


def request(adapter):
    with httpx.Client(transport=adapter) as client:
        return client.post(
            "https://opencode.ai/inference/go/openai/v1/chat/completions",
            json={
                "model": "deepseek-v4.1-flash",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 100,
                "stream": False,
            },
        )


def test_definitive_usage_settled_and_unused_reservation_released(budget_context):
    def provider(req):
        assert [x[0] for x in calls] == ["reserve", "sent"]
        journal, execution_id = budget_context
        with journal.store.connection() as db:
            intent = journal._read(db, calls[0][1]["identity"])
        assert intent["phase"] == "sent_unknown"
        assert intent["execution_id"] == execution_id
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "opencode": {"billing_source": "go", "list_cost": "0.00001"},
                }
            },
        )

    adapter, calls = transport(provider, budget_context)
    assert request(adapter).status_code == 200
    assert calls[-1][1] == dict(
        identity=calls[0][1]["identity"], tokens=30, cost_nusd=10000, not_sent=False
    )


def test_exhausted_never_reaches_provider(budget_context):
    def provider(req):
        pytest.fail("paid request must not be sent")

    adapter, calls = transport(provider, budget_context, deny=True)
    with pytest.raises(ValueError, match="site_budget_exhausted"):
        request(adapter)
    assert adapter.exhausted
    assert [action for action, _ in calls] == ["reserve", "settle"]
    assert calls[-1][1]["not_sent"] is True


@pytest.mark.parametrize("error,release", [(httpx.ConnectError, True), (httpx.ReadTimeout, False)])
def test_failure_only_refunds_when_provably_unsent(error, release, budget_context):
    def provider(req):
        raise error("failure")

    adapter, calls = transport(provider, budget_context)
    with pytest.raises(error):
        request(adapter)
    assert [x[0] for x in calls] == ["reserve", "sent"] + (["settle"] if release else [])


def test_missing_usage_remains_reserved(budget_context):
    adapter, calls = transport(
        lambda req: httpx.Response(200, json={"choices": []}), budget_context
    )
    with pytest.raises(ValueError):
        request(adapter)
    assert [x[0] for x in calls] == ["reserve", "sent"]


def test_error_after_response_headers_never_refunds_a_possible_send(budget_context):
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ConnectError("ambiguous failure after response headers")
            yield b""  # pragma: no cover

    adapter, calls = transport(
        lambda req: httpx.Response(200, stream=Interrupted()), budget_context
    )
    with pytest.raises(httpx.ConnectError):
        request(adapter)
    assert [action for action, _ in calls] == ["reserve", "sent"]


def test_cancel_after_reserving_refunds_without_sending(budget_context):
    count = 0

    def progress(stage):
        nonlocal count
        count += 1
        if count == 2:
            raise RuntimeError("cancelled")

    adapter, calls = transport(
        lambda req: pytest.fail("must not send"), budget_context, progress=progress
    )
    with pytest.raises(RuntimeError, match="cancelled"):
        request(adapter)
    assert [x[0] for x in calls] == ["reserve", "settle"]


def test_startup_replays_callbacks_without_reexecuting_provider(budget_context, monkeypatch):
    import research_execution.app as application
    from fastapi.testclient import TestClient
    from research_execution.budget_recovery import BudgetClient

    journal, task = budget_context
    preparing = journal.create(task, tokens=100, cost_nusd=100)
    completed = journal.create(task, tokens=100, cost_nusd=100)
    journal.sent(completed)
    journal.receipt(completed, tokens=10, cost_nusd=10, not_sent=False)
    unknown = journal.create(task, tokens=100, cost_nusd=100)
    journal.sent(unknown)
    replayed, ready = [], Event()

    def callback(req):
        assert req.url.path.endswith("/settle")
        replayed.append(json.loads(req.content))
        if len(replayed) == 2:
            ready.set()
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        application,
        "BudgetClient",
        lambda origin, token: BudgetClient(origin, token, transport=httpx.MockTransport(callback)),
    )
    app = application.create_app(
        data_dir=journal.store.directory,
        token="x" * 32,
        query=lambda *args, **kwargs: pytest.fail("recovery must not reexecute model"),
    )
    with TestClient(app):
        assert ready.wait(5)
    assert {row["identity"] for row in replayed} == {preparing, completed}
    assert next(row for row in replayed if row["identity"] == preparing)["not_sent"] is True
    assert next(row for row in replayed if row["identity"] == completed)["tokens"] == 10
    with journal.store.connection() as db:
        assert journal._read(db, unknown)["phase"] == "sent_unknown"
    assert journal.pending() == []
    with TestClient(app):
        pass
    assert len(replayed) == 2
