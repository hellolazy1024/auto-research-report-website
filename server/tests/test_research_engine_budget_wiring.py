"""Paid research model receipts settle through the unchanged SQLite site wallet."""

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest


@pytest.mark.parametrize("model", ["kimi-k3.1-pro", "deepseek-v4.1-flash"])
def test_reviewed_routes_reserve_and_settle_exact_usage(tmp_path, model, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "engine" / "src"))
    import sqlite3
    from contextlib import contextmanager

    from research_execution.budget_recovery import BudgetJournal
    from research_execution.site_budget import BudgetTransport
    from research_execution.storage import EngineStore

    from research_workbench.site_budget import SiteBudget

    # Use the real site wallet; no provider HTTP leaves MockTransport.
    path = tmp_path / "site.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    class Store:
        @contextmanager
        def connection(self):
            with sqlite3.connect(path) as db:
                yield db

        @contextmanager
        def transaction(self):
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    store = Store()
    wallet = SiteBudget(store)
    engine = EngineStore(tmp_path / "engine")
    execution_id = str(uuid4())
    with engine.connection(write=True) as db:
        db.execute(
            "INSERT INTO executions(id,digest,config_id,status,created,updated) VALUES(?,?,?,'running',1,1)",
            (execution_id, "0" * 64, "default"),
        )
    calls = []

    def callback(req):
        action = req.url.path.rsplit("/", 1)[1]
        data = json.loads(req.content)
        calls.append((action, data))
        identity = data.pop("identity")
        if action == "reserve":
            wallet.reserve(identity, track="research", **data)
        elif action == "sent":
            wallet.sent(identity, track="research")
        else:
            wallet.settle(identity, track="research", **data)
        return httpx.Response(200, json={})

    def provider(req):
        assert wallet.summary()["reserved"]["tokens"] > 16384
        assert calls[-1][0] == "sent"
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 100,
                    "opencode": {"billing_source": "go", "list_cost": "0.001234567"},
                }
            },
        )

    config = SimpleNamespace(
        provider="opencode-go",
        model=model,
        base_url="https://opencode.ai/inference/go/openai/v1",
        proxy=None,
    )
    adapter = BudgetTransport(
        config,
        origin="http://127.0.0.1:8767",
        token="private",
        progress=None,
        journal=BudgetJournal(engine),
        execution_id=execution_id,
        upstream=httpx.MockTransport(provider),
        callback=httpx.MockTransport(callback),
    )
    with httpx.Client(transport=adapter) as client:
        client.post(
            config.base_url + "/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
                "max_tokens": 16384,
            },
        )
    assert [c[0] for c in calls] == ["reserve", "sent", "settle"]
    assert wallet.summary()["used"] == {"tokens": 300, "cost_nusd": 1234567}
    assert wallet.summary()["reserved"] == {"tokens": 0, "cost_nusd": 0}
